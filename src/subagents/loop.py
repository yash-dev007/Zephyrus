"""The subagent execution loop.

This is a thin orchestration loop over the harness's existing primitives:
``stream_llm_with_fallback`` for the model call, ``_resolve_tool_blocks`` for
tool parsing, ``_append_tool_results`` for native/fenced result threading,
``execute_tool_block`` for tool execution, and ``ToolPolicy`` for permissions.
It does not reimplement model adapters, tool handlers, or context trimming.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any, Awaitable, Callable, List, Optional, Tuple

from src.agent.tool_runner import _append_tool_results, _resolve_tool_blocks
from src.agent_tools import FUNCTION_TOOL_SCHEMAS, format_tool_result, strip_tool_blocks
from src.context_compactor import trim_for_context
from src.llm_core import stream_llm_with_fallback
from src.model_context import estimate_tokens
from src.prompt_security import untrusted_context_message
from src.settings import get_setting
from src.tool_execution import (
    _resolve_tool_path_in_workspace,
    execute_tool_block,
    reset_active_workspace_alias,
    set_active_workspace_alias,
)
from src.tool_policy import ToolPolicy, known_tool_names

from src.subagents.profiles import MUTATING_TOOLS, WRITE_TOOLS
from src.subagents.sandbox.base import SandboxUnavailable
from src.subagents.state import AgentRecord, AgentStatus, SubagentError, SubagentTimeout

logger = logging.getLogger(__name__)

_MAX_OUTPUT_TOKENS = 8_192
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)

# Heuristic gate for obviously destructive shell operations. This is not a
# sandbox; it stops the common accidents and forces an explicit authorization
# flag before a subagent can delete, force-push, or pipe a download into a shell.
_DESTRUCTIVE_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:"
    r"rm\s+-[a-z]*[rf]|(?:del|erase|rmdir|rd)\s+|"
    r"git\s+(?:push|reset\s+--hard|clean\s+-[a-z]*f|branch\s+-D)|"
    r"mkfs|dd\s+if=|shutdown|reboot|kill\s+-9|chmod\s+-R\s+777|"
    r"(?:curl|wget)\s+[^|]*\|\s*(?:sh|bash)"
    r")",
    re.IGNORECASE,
)


def _is_destructive(block: Any) -> bool:
    if str(getattr(block, "tool_type", "")) not in ("bash", "python"):
        return False
    return bool(_DESTRUCTIVE_RE.search(str(getattr(block, "content", "") or "")))


def _tool_schemas(allowed_tools: frozenset, policy: ToolPolicy) -> List[dict]:
    schemas = []
    for schema in FUNCTION_TOOL_SCHEMAS:
        fn = schema.get("function") if isinstance(schema, dict) else None
        name = fn.get("name") if isinstance(fn, dict) else None
        if name in allowed_tools and not policy.blocks(name):
            schemas.append(schema)
    return schemas


def _policy_for(record: AgentRecord, parent_policy: Optional[ToolPolicy]) -> ToolPolicy:
    disabled = set(known_tool_names()) - set(record.allowed_tools)
    # Recursion is never allowed, even if a spawn payload explicitly asks for
    # these tools. A subagent must not be able to create more subagents.
    disabled.update({"spawn_agent", "manage_agents", "propose_plan"})
    if parent_policy is not None:
        disabled.update(parent_policy.all_disabled_names())
    return ToolPolicy(
        disabled_tools=frozenset(disabled),
        block_all_tool_calls=bool(parent_policy and parent_policy.block_all_tool_calls),
        disable_mcp=True,
    )


def _block_args(block: Any) -> dict:
    raw = str(getattr(block, "content", "") or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _block_path(block: Any) -> str:
    """Extract the target path from either a native or fenced tool block.

    Native calls use the tool's text format (``read_file`` = plain path,
    ``write_file`` = ``path\\ncontent``), while fenced calls usually carry JSON.
    The write-conflict check must understand both or it silently skips native
    function-calling models.
    """
    tool = str(getattr(block, "tool_type", "") or "")
    raw = str(getattr(block, "content", "") or "").strip()
    if not raw:
        return ""
    if tool == "write_file":
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and parsed.get("path"):
                    return str(parsed["path"]).strip()
            except (TypeError, ValueError):
                pass
        return raw.split("\n", 1)[0].strip()
    if tool == "read_file":
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return str(parsed.get("path") or "").strip()
            except (TypeError, ValueError):
                pass
        return raw.split("\n", 1)[0].strip()
    if tool == "edit_file":
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return str(parsed.get("path") or "").strip()
        except (TypeError, ValueError):
            return ""
    args = _block_args(block)
    return str(args.get("path") or args.get("file") or "").strip()


def _file_hash(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return None


def _resolve_path(workspace: Optional[str], raw: str) -> Optional[str]:
    if not workspace or not raw:
        return None
    try:
        return _resolve_tool_path_in_workspace(workspace, raw)
    except Exception:
        return None


def _record_read_hash(record: AgentRecord, block: Any, workspace: Optional[str]) -> None:
    real = _resolve_path(workspace, _block_path(block))
    if not real:
        return
    digest = _file_hash(real)
    if digest:
        record.read_hashes[real] = digest


def _write_conflict(record: AgentRecord, block: Any, workspace: Optional[str]) -> Optional[str]:
    """Return an error when the file changed since this agent last read it."""
    real = _resolve_path(workspace, _block_path(block))
    if not real:
        return None
    current = _file_hash(real)
    if current is None:
        return None  # new file: nothing to overwrite
    expected = record.read_hashes.get(real)
    if not expected:
        return (
            f"{_block_path(block)} already exists and you have not read it. "
            "Read the file before writing so you do not overwrite existing work."
        )
    if current != expected:
        return (
            f"{_block_path(block)} changed since you read it. "
            "Re-read the file before writing so you do not overwrite another agent's work."
        )
    return None


def _record_write_hash(record: AgentRecord, block: Any, workspace: Optional[str]) -> None:
    real = _resolve_path(workspace, _block_path(block))
    if not real:
        return
    digest = _file_hash(real)
    if digest:
        record.read_hashes[real] = digest
    path = _block_path(block)
    if path and path not in record.files_modified:
        record.files_modified.append(path)


async def _collect_model(
    parent,
    messages: List[dict],
    *,
    tools: Optional[List[dict]],
    max_tokens: int,
    timeout: float,
    model: Optional[str] = None,
) -> Tuple[str, List[dict], dict]:
    """Collect one model response through the existing streaming adapter."""
    text_parts: List[str] = []
    native_calls: List[dict] = []
    usage: dict = {}
    candidates = [(parent.endpoint_url, model or parent.model, parent.headers)]
    candidates.extend(list(parent.fallbacks or ()))

    async def _consume():
        nonlocal usage
        async for chunk in stream_llm_with_fallback(
            candidates,
            messages,
            temperature=0.2,
            max_tokens=max_tokens,
            tools=tools or None,
            session_id=None,
            # Keep initial tool selection and small replies inexpensive. Once
            # evidence arrives, allow provider-default reasoning for synthesis
            # when the remaining output budget can accommodate it.
            disable_thinking=not (
                max_tokens >= 2048 and any(m.get("role") == "tool" for m in messages)
            ),
        ):
            if chunk.startswith("event: error"):
                # Surface the provider's reason instead of a bare "stream
                # failed": the common case is finish_reason=length (the
                # per-round output cap was too small for a reasoning model).
                detail = ""
                for line in chunk.splitlines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        payload = json.loads(line[6:])
                    except json.JSONDecodeError:
                        detail = line[6:].strip()
                        break
                    detail = str(
                        payload.get("error") or payload.get("text") or ""
                    ).strip()
                    break
                raise SubagentError(
                    f"The model stream failed: {detail}" if detail else "The model stream failed."
                )
            if not chunk.startswith("data: ") or chunk.startswith("data: [DONE]"):
                continue
            try:
                data = json.loads(chunk[6:])
            except json.JSONDecodeError:
                continue
            if data.get("error"):
                raise SubagentError(str(data.get("error")))
            if data.get("type") == "tool_calls":
                native_calls.extend(data.get("calls") or [])
            elif data.get("type") == "usage":
                usage = data.get("data") or {}
            elif data.get("delta") and not data.get("thinking"):
                text_parts.append(str(data["delta"]))

    await asyncio.wait_for(_consume(), timeout=max(1.0, timeout))
    return "".join(text_parts), native_calls, usage


def _extract_json_object(text: str) -> Optional[dict]:
    fenced = _JSON_FENCE_RE.findall(text or "")
    candidates = list(fenced)
    # Fall back to the last balanced {...} block in the text.
    depth = 0
    start = None
    for idx, char in enumerate(text or ""):
        if char == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                candidates.append(text[start: idx + 1])
                start = None
    for raw in reversed(candidates):
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _as_list(value: Any) -> List[str]:
    if isinstance(value, list):
        return [str(item)[:1_000] for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()[:1_000]]
    return []


def _estimate_cost(usage: dict) -> float:
    try:
        price = float(get_setting("subagents_cost_per_1k_tokens", 0.0) or 0.0)
    except (TypeError, ValueError):
        price = 0.0
    tokens = int(usage.get("input_tokens", 0) or 0) + int(usage.get("output_tokens", 0) or 0)
    return round(tokens / 1000.0 * price, 6)


def parse_structured_output(record: AgentRecord) -> None:
    """Populate the structured result fields from the agent's final text."""
    record.output = strip_tool_blocks(record.output).strip()
    data = _extract_json_object(record.output)
    if not data:
        record.summary = record.output.strip()[:4_000]
        return
    record.summary = str(data.get("summary") or "").strip()[:4_000]
    record.work_completed = str(data.get("work_completed") or "").strip()[:4_000]
    record.findings = _as_list(data.get("findings"))
    # ``files_modified`` is harness-derived from actual write tool calls.
    # The model's own list is kept separately as an unverified claim.
    record.claimed_files = _as_list(data.get("files_modified"))
    record.recommendations = _as_list(data.get("recommendations"))
    record.errors = list(dict.fromkeys(record.errors + _as_list(data.get("errors"))))
    record.blockers = _as_list(data.get("blockers"))
    record.remaining_work = _as_list(data.get("remaining_work"))
    if not record.summary:
        record.summary = record.output.strip()[:4_000]


def _build_messages(record: AgentRecord, profile, workspace_alias: Optional[str] = None) -> List[dict]:
    context = record.context.strip()
    instructions = record.instructions.strip()
    user_parts = [f"Assigned task:\n{record.task.strip()}"]
    if workspace_alias:
        user_parts.insert(0, (
            f"Your workspace is {workspace_alias}. The project files are copied there. "
            f"Use {workspace_alias} paths for file tools and shell commands; the original "
            "project path in the task is not accessible from this sandbox."
        ))
    if instructions:
        user_parts.append(f"Additional instructions:\n{instructions}")
    if context:
        user_parts.append(f"Relevant context:\n{context}")
    user_parts.append(
        "Return the structured JSON result described in your system prompt. "
        "Do not ask questions; if something is missing, record it under remaining_work."
    )
    return [
        {"role": "system", "content": profile.system_prompt},
        {"role": "user", "content": "\n\n".join(user_parts)},
    ]


async def run_subagent(
    record: AgentRecord,
    profile,
    parent,
    manager,
    *,
    emit: Callable[[dict], Awaitable[None]],
) -> None:
    """Run one subagent to completion, updating ``record`` in place."""
    record.status = AgentStatus.INITIALIZING.value
    await emit(manager.event("subagent_updated", record))
    record.start()
    record.add_log("status", "running")
    await emit(manager.event("subagent_updated", record))

    sandbox = None
    tool_workspace = parent.workspace
    sandbox_enabled = bool(get_setting("subagents_sandbox_enabled", True))
    if sandbox_enabled and (record.allowed_tools & MUTATING_TOOLS):
        try:
            sandbox = await manager.sandbox_manager().create(
                record.agent_id, parent.workspace, network=record.network or None,
            )
            record.sandbox_id = sandbox.sandbox_id
            record.sandbox_provider = sandbox.provider
            record.sandbox_status = sandbox.status
            record.sandbox_workspace = sandbox.workspace
            record.project_workspace = str(parent.workspace or "")
            record.sandbox_limits = (sandbox.snapshot().get("limits") or {})
            manager._sandbox_handles[record.agent_id] = sandbox
            tool_workspace = sandbox.workspace
            record.add_log("sandbox", f"{sandbox.provider}:{sandbox.sandbox_id}")
        except SandboxUnavailable as exc:
            record.finish(AgentStatus.FAILED.value, error=f"sandbox unavailable: {exc}")
            record.add_log("sandbox", str(exc))
            await emit(manager.event("subagent_finished", record))
            return
        except Exception as exc:
            record.finish(AgentStatus.FAILED.value, error=f"sandbox error: {exc}")
            record.add_log("sandbox", str(exc))
            await emit(manager.event("subagent_finished", record))
            return

    workspace_alias = (sandbox.mount_path or None) if sandbox is not None else None
    policy = _policy_for(record, parent.tool_policy)
    schemas = _tool_schemas(record.allowed_tools, policy)
    messages = _build_messages(record, profile, workspace_alias)
    if record.retries and record.read_only and record.tool_calls:
        evidence = [
            call for call in record.tool_calls[-4:]
            if call.get("tool") == "read_file" and call.get("exit_code") == 0
            and "read_file" in record.allowed_tools and not policy.blocks("read_file")
        ]
        if evidence:
            messages.insert(-1, untrusted_context_message(
                "Read observations from interrupted work. Verify stale facts before use",
                json.dumps(evidence, ensure_ascii=False)[:6000],
            ))
    budget = max(1, int(record.max_tokens))
    budget_exhausted = False

    alias_token = set_active_workspace_alias(workspace_alias)
    try:
        for round_num in range(1, max(1, record.max_rounds) + 1):
            if record.cancel_requested:
                raise asyncio.CancelledError()
            if record.remaining_seconds() <= 0:
                raise SubagentTimeout("The agent deadline was reached.")
            await manager.wait_for_resume(record)
            for instruction in record.take_instructions():
                messages.append({"role": "user", "content": f"Additional instruction:\n{instruction}"})
                record.add_log("instruction", instruction)

            remaining_budget = budget - record.token_units
            if remaining_budget <= 0:
                record.add_log("budget", "token budget reached")
                budget_exhausted = True
                break
            # Reuse the harness context trimmer instead of growing unbounded.
            # Trim to the model's context window, not the spend budget: the
            # budget caps total tokens, while this caps a single request.
            output_reserve = min(
                _MAX_OUTPUT_TOKENS, max(256, remaining_budget // 2),
            )
            try:
                messages = trim_for_context(
                    messages,
                    int(parent.context_length or 0) or 32_768,
                    reserve_tokens=output_reserve,
                )
            except Exception:
                logger.debug("subagent context trim skipped", exc_info=True)

            input_estimate = estimate_tokens(messages)
            available = remaining_budget - input_estimate
            if available <= 0:
                record.add_log("budget", "token budget reached")
                budget_exhausted = True
                break
            output_tokens = min(_MAX_OUTPUT_TOKENS, available)
            output_tokens = manager.reserve_global_tokens(input_estimate, output_tokens)
            record.token_units += input_estimate
            record.rounds_used = round_num

            record.model_calls += 1
            model_start = time.perf_counter()
            try:
                text, native_calls, usage = await _collect_model(
                    parent,
                    messages,
                    tools=schemas,
                    max_tokens=max(1, int(output_tokens)),
                    timeout=record.remaining_seconds(),
                    model=record.model,
                )
            except (Exception, asyncio.CancelledError):
                record.model_failures += 1
                record.estimated_tokens += input_estimate
                raise
            finally:
                manager.release_global_output(output_tokens)
                record.model_wait_ms += (time.perf_counter() - model_start) * 1000

            # Missing usage is common on tool streams. Account for each side
            # independently so a partial provider report cannot erase the input.
            usage = usage if isinstance(usage, dict) else {}
            reported = {}
            for key, alias in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
                value = usage.get(key, usage.get(alias))
                if type(value) is int and value >= 0:
                    reported[key] = value
            if usage.get("model"):
                reported["model"] = usage["model"]
            record.add_usage(reported)
            record.cost_usd = round(record.cost_usd + _estimate_cost(reported), 6)
            estimated = 0
            if not reported.get("input_tokens"):
                estimated += input_estimate
            if not reported.get("output_tokens") and (text or native_calls):
                estimated += estimate_tokens([{
                    "role": "assistant",
                    "content": text or "",
                    "tool_calls": native_calls or [],
                }])
            record.estimated_tokens += estimated
            charged = reported.get("input_tokens", 0) + reported.get("output_tokens", 0) + estimated
            delta = charged - input_estimate
            record.token_units += delta
            if delta:
                manager.charge_global_tokens(delta)

            blocks, used_native, converted_calls = _resolve_tool_blocks(
                text,
                native_calls,
                round_num,
                is_api_model=True,
                allow_fenced_for_api=True,
            )
            dropped = []
            if native_calls and len(converted_calls) < len(native_calls):
                # Conversion preserves the original call objects, but a failed
                # conversion can occur anywhere in the batch.
                accepted = {id(tc) for tc in converted_calls}
                dropped = [
                    str(tc.get("name") or "?")
                    for tc in native_calls if id(tc) not in accepted
                ]
            if not blocks:
                if dropped:
                    # A native call the converter could not map used to vanish
                    # silently; tell the model so it can correct instead of
                    # finishing as if the call succeeded.
                    messages.append({
                        "role": "user",
                        "content": (
                            "Tool call(s) rejected: " + ", ".join(dropped)
                            + ". They are not available for this agent."
                        ),
                    })
                    record.add_log("tool", "rejected: " + ", ".join(dropped))
                    continue
                record.output = text.strip()
                break

            tool_results: List[str] = []
            tool_result_texts: List[str] = []
            for block in blocks:
                await manager.wait_for_resume(record)
                if record.cancel_requested:
                    raise asyncio.CancelledError()
                if record.remaining_seconds() <= 0:
                    raise SubagentTimeout("The agent deadline was reached.")
                if block.tool_type not in record.allowed_tools:
                    result = {
                        "error": f"Tool '{block.tool_type}' is not allowed for this agent.",
                        "exit_code": 1,
                    }
                    desc = f"{block.tool_type}: denied"
                elif policy.blocks(block.tool_type):
                    result = {
                        "error": f"Tool '{block.tool_type}' is disabled for this turn.",
                        "exit_code": 1,
                    }
                    desc = f"{block.tool_type}: blocked"
                elif record.tool_calls_used >= record.max_tool_calls:
                    result = {"error": "Tool call budget exhausted.", "exit_code": 1}
                    desc = f"{block.tool_type}: budget"
                else:
                    record.tool_calls_used += 1
                    if block.tool_type in MUTATING_TOOLS:
                        record.pending_action = block.tool_type
                        manager._persist(record)
                    if block.tool_type in MUTATING_TOOLS and not manager.allow_parallel_writes:
                        record.status = AgentStatus.BLOCKED.value
                        await emit(manager.event("subagent_updated", record))
                        while True:
                            await manager.wait_for_resume(record)
                            async with manager.write_lock:
                                if record.pause_requested:
                                    continue
                                record.status = AgentStatus.RUNNING.value
                                await emit(manager.event("subagent_updated", record))
                                if record.pause_requested:
                                    continue
                                if record.remaining_seconds() <= 0:
                                    raise SubagentTimeout("The agent deadline was reached.")
                                result, desc = await _execute(
                                    record, block, parent, policy, manager,
                                    sandbox=sandbox, tool_workspace=tool_workspace,
                                )
                                break
                    else:
                        result, desc = await _execute(
                            record, block, parent, policy, manager,
                            sandbox=sandbox, tool_workspace=tool_workspace,
                        )

                output = str(result.get("output") or result.get("error") or result.get("stdout") or "")
                record.add_tool_call(block.tool_type, getattr(block, "content", ""), output, result.get("exit_code"))
                record.pending_action = ""
                manager._persist(record)
                record.add_log("tool", f"{block.tool_type}: {output[:400]}")
                await emit(manager.event("subagent_updated", record))
                formatted = format_tool_result(desc, result)
                tool_results.append(formatted)
                tool_result_texts.append(formatted)

            _append_tool_results(
                messages,
                text,
                converted_calls,
                tool_results,
                tool_result_texts,
                used_native,
                round_num,
            )
            if dropped:
                messages.append({
                    "role": "user",
                    "content": (
                        "Tool call(s) rejected: " + ", ".join(dropped)
                        + ". They are not available for this agent."
                    ),
                })
        else:
            record.finish(AgentStatus.FAILED.value, error="round limit reached without a final answer")
            record.add_log("status", "failed: round limit reached")
            return

        checks = []
        commands = (
            (record.validation_command or "").strip(),
            str(get_setting("subagents_validation_command", "") or "").strip(),
        )
        for validation_command in commands:
            if sandbox is None or record.read_only or not validation_command:
                continue
            await manager.wait_for_resume(record)
            try:
                validation = await manager.sandbox_manager().exec(
                    sandbox, validation_command, timeout=record.remaining_seconds(),
                )
                check = {
                    "command": validation_command,
                    "exit_code": validation.exit_code,
                    "passed": validation.exit_code == 0 and not validation.timed_out,
                    "timed_out": validation.timed_out,
                    "output": validation.output[:4_000],
                }
                record.add_log("validation", f"{validation_command} -> {validation.exit_code}")
            except Exception as exc:
                check = {
                    "command": validation_command,
                    "passed": False,
                    "error": str(exc)[:1_000],
                }
            checks.append(check)

        failed_check = next((check for check in checks if not check["passed"]), None)
        if checks:
            record.validation = dict(failed_check or checks[-1])
            if len(checks) > 1:
                record.validation["checks"] = checks

        parse_structured_output(record)
        if not record.output.strip():
            record.finish(AgentStatus.FAILED.value, error="empty result")
            record.add_log("status", "failed: empty result")
        elif failed_check:
            record.finish(AgentStatus.FAILED.value, error="validation failed")
            record.add_log("status", "failed: validation failed")
        elif budget_exhausted:
            record.finish(AgentStatus.FAILED.value, error="token budget exhausted")
            record.add_log("status", "failed: token budget exhausted")
        else:
            record.finish(AgentStatus.COMPLETED.value)
            record.add_log("status", "completed")
    except asyncio.CancelledError:
        record.finish(AgentStatus.CANCELLED.value, error="cancelled")
        record.add_log("status", "cancelled")
        raise
    except SubagentTimeout as exc:
        record.finish(AgentStatus.TIMED_OUT.value, error=str(exc)[:1_000])
        record.add_log("status", f"timed out: {exc}")
    except asyncio.TimeoutError:
        record.finish(AgentStatus.TIMED_OUT.value, error="agent timed out")
        record.add_log("status", "timed out")
    except Exception as exc:
        logger.warning("Subagent %s failed: %s", record.agent_id, exc, exc_info=True)
        record.finish(AgentStatus.FAILED.value, error=str(exc)[:1_000])
        record.add_log("status", f"failed: {exc}")
    finally:
        reset_active_workspace_alias(alias_token)
        manager._sandbox_handles.pop(record.agent_id, None)
        if sandbox is not None:
            try:
                project_workspace = record.project_workspace or parent.workspace
                staged = await manager.sandbox_manager().stage(
                    sandbox, project_workspace, record.agent_id,
                )
                record.artifacts = staged.snapshot()
                record.sandbox_status = "staged"
                record.staging_workspace = sandbox.workspace
                # Staged, not integrated: the user approves before anything
                # is written into the project workspace.
                record.files_modified = list(staged.files)
                if staged.conflicts:
                    record.integration_status = "conflict"
                    record.blockers.append(
                        "artifact conflicts (project changed during the run): "
                        + ", ".join(staged.conflicts)
                    )
                elif staged.files or staged.skipped or staged.error:
                    # Preserve the staging workspace for review/rejection when
                    # anything conflicted or could not be transferred cleanly.
                    record.integration_status = "pending"
                else:
                    record.integration_status = "not_applicable"
                    manager.sandbox_manager().discard(record.agent_id)
                    record.staging_workspace = ""
                if staged.error:
                    record.errors.append(f"artifact staging: {staged.error}")
            except Exception as exc:
                record.errors.append(f"sandbox cleanup: {exc}")
                record.sandbox_status = "cleanup-failed"
            finally:
                if manager.deleted:
                    manager.sandbox_manager().discard(record.agent_id)
        await emit(manager.event("subagent_finished", record))


async def _execute(
    record: AgentRecord,
    block: Any,
    parent,
    policy: ToolPolicy,
    manager,
    *,
    sandbox=None,
    tool_workspace: Optional[str] = None,
) -> Tuple[dict, str]:
    """Execute one tool block with write-conflict and destructive-command checks."""
    workspace = tool_workspace or parent.workspace
    if _is_destructive(block) and not record.allow_destructive:
        manager.request_approval(
            record.agent_id,
            str(getattr(block, "content", "") or "")[:500],
            "destructive command blocked",
        )
        return {
            "error": (
                "Destructive command blocked. The user must approve it in the "
                "Agents panel before you retry."
            ),
            "exit_code": 1,
        }, f"{block.tool_type}: destructive blocked"
    if block.tool_type in WRITE_TOOLS:
        conflict = _write_conflict(record, block, workspace)
        if conflict:
            return {"error": conflict, "exit_code": 1}, f"{block.tool_type}: conflict"

    if sandbox is not None and block.tool_type in ("bash", "python"):
        command = str(getattr(block, "content", "") or "")
        timeout = record.remaining_seconds()
        if block.tool_type == "python":
            result = await manager.sandbox_manager().exec_python(
                sandbox, command, timeout=timeout,
            )
        else:
            result = await manager.sandbox_manager().exec(
                sandbox, command, timeout=timeout,
            )
        payload = {"output": result.output, "exit_code": result.exit_code}
        if result.error:
            payload["error"] = result.error
        return payload, f"{block.tool_type}: sandbox"

    try:
        desc, result = await asyncio.wait_for(
            execute_tool_block(
                block,
                session_id=None,
                disabled_tools=set(policy.disabled_tools),
                owner=parent.owner,
                workspace=workspace,
                tool_policy=policy,
                scrub_env=True,
                incognito=bool(getattr(parent, "incognito", False)),
            ),
            timeout=record.remaining_seconds(),
        )
    except asyncio.TimeoutError:
        return {"error": "Tool timed out.", "exit_code": 1}, f"{block.tool_type}: timeout"
    except Exception as exc:
        return {"error": str(exc), "exit_code": 1}, f"{block.tool_type}: error"

    if block.tool_type in WRITE_TOOLS and not result.get("error"):
        _record_write_hash(record, block, workspace)
    elif block.tool_type == "read_file" and not result.get("error"):
        _record_read_hash(record, block, workspace)
    return result, desc
