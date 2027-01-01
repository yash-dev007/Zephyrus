"""Tool execution and UI-event mapping for the agent loop.

The loop owns control flow; this module owns the per-tool side effects,
progress streaming, result formatting, and the SSE events the UI consumes.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Optional

from src.agent.events import sse
from src.agent.guards import _VERIFIER_EFFECTFUL_TOOLS, _tool_failure_signature
from src.agent.text import _block_args, _note_list_summary_from_tool_output
from src.agent.tool_runner import _tool_event_exit_code
from src.agent.web_evidence import collect_fetch_evidence, collect_web_evidence
from src.agent_tools import format_tool_result, strip_tool_blocks
from src.tool_utils import _truncate

logger = logging.getLogger(__name__)


@dataclass
class ToolExecutionState:
    total_tool_calls: int = 0
    budget_hit: bool = False
    tool_results: list = field(default_factory=list)
    tool_result_texts: list = field(default_factory=list)
    round_tool_succeeded: bool = False
    round_tool_failed: bool = False
    awaiting_user: bool = False
    effectful_used: bool = False
    doc_stream_create_completed: bool = False
    zephyrus_doc_tool_completed: bool = False
    zephyrus_notes_tool_completed: bool = False
    web_sources: list = field(default_factory=list)
    web_evidence: dict = field(default_factory=dict)


def _merge_search_sources(existing, sources, output):
    """Map each search's local citation labels to stable turn-wide numbers."""
    index = {row["url"]: i for i, row in enumerate(existing, 1)}
    labels = {}
    for i, row in enumerate(sources, 1):
        url = row["url"]
        if url not in index:
            existing.append(row)
            index[url] = len(existing)
        labels[str(i)] = str(index[url])

    def renumber(match):
        prefix, number = match.groups()
        return f"[{prefix}{labels.get(number, number)}]"

    return re.sub(r"(?m)^\[(CONTENT |)([0-9]+)\](?= )", renumber, output)


@dataclass
class ToolExecutionContext:
    round_num: int
    max_tool_calls: int
    tool_policy: object
    session_id: Optional[str]
    disabled_tools: set
    owner: Optional[str]
    workspace: Optional[str]
    full_response: str
    tool_events: list
    relevant_tools: Optional[set]
    failure_freq: Counter
    zephyrus_doc_stream_create_mode: bool
    zephyrus_doc_finetune_mode: bool
    execute_fn: object
    model: Optional[str] = None
    endpoint_url: Optional[str] = None
    headers: Optional[dict] = None
    fallbacks: Optional[list] = None
    context_length: int = 0
    incognito: bool = False


_PARALLEL_READS = frozenset({"read_file", "grep", "glob", "ls", "get_workspace"})


async def _invoke(block, ctx, progress_cb):
    return await ctx.execute_fn(
        block, session_id=ctx.session_id, disabled_tools=ctx.disabled_tools,
        tool_policy=ctx.tool_policy, owner=ctx.owner, progress_cb=progress_cb,
        workspace=ctx.workspace, model=ctx.model, endpoint_url=ctx.endpoint_url,
        headers=ctx.headers, fallbacks=ctx.fallbacks, context_length=ctx.context_length,
        incognito=ctx.incognito,
    )


def _read_batch(blocks, index, ctx, remaining):
    if not ctx.workspace:
        return []
    batch = []
    for candidate in blocks[index:index + min(4, remaining)]:
        if candidate.tool_type not in _PARALLEL_READS or candidate.tool_type in (ctx.disabled_tools or ()):
            break
        if ctx.tool_policy and ctx.tool_policy.blocks(candidate.tool_type):
            break
        batch.append(candidate)
    return batch


async def execute_tool_blocks(
    tool_blocks,
    ctx: ToolExecutionContext,
    state: ToolExecutionState,
):
    """Yield SSE events for each tool block and mutate the shared state."""
    # Only prefetch contiguous local reads. A write, shell or denied action
    # is a barrier. Consume results in call order for SSE and native tool IDs.
    tool_blocks = list(tool_blocks)
    prefetched = {}
    for index, block in enumerate(tool_blocks):
        # --- Tool budget check ---
        if ctx.max_tool_calls > 0 and state.total_tool_calls >= ctx.max_tool_calls:
            yield sse({"type": "budget_exceeded", "limit": ctx.max_tool_calls, "used": state.total_tool_calls})
            state.budget_hit = True
            break

        state.total_tool_calls += 1
        # Build a short display string for the frontend tool bubble.
        # Document tools show a brief summary instead of dumping full content.
        is_doc_tool = block.tool_type in ("create_document", "update_document", "edit_document", "suggest_document")
        full_command = block.content.strip()
        if is_doc_tool:
            cmd_display = block.content.split("\n")[0].strip()[:80]
        else:
            cmd_display = full_command

        if ctx.tool_policy and ctx.tool_policy.blocks(block.tool_type):
            desc = f"{block.tool_type}: BLOCKED"
            result = {
                "error": ctx.tool_policy.reason_for(block.tool_type),
                "exit_code": 1,
                "blocked": True,
            }
            logger.info("Tool blocked before start by policy: %s", block.tool_type)
        else:
            start = {"type": "tool_start", "tool": block.tool_type, "command": cmd_display,
                     "full_command": full_command, "round": ctx.round_num}
            if block.tool_type == "spawn_agent":
                # Compare with created_at on the server clock, including remote desktops.
                start["requested_at"] = time.time()
            yield sse(start)

            # Streaming progress for long-running tools (bash, python).
            # The bash/python branches inside _direct_fallback emit
            # periodic {elapsed_s, tail} payloads via this callback;
            # we forward each one as a `tool_progress` SSE event so
            # the UI can render live elapsed-time + tail-of-output.
            _progress_q: asyncio.Queue = asyncio.Queue()
            async def _push_progress(payload):
                await _progress_q.put(payload)

            async def _run_tool():
                try:
                    if index not in prefetched:
                        remaining = ctx.max_tool_calls - state.total_tool_calls + 1 if ctx.max_tool_calls else 4
                        batch = _read_batch(tool_blocks, index, ctx, remaining)
                        if len(batch) < 2:
                            return await _invoke(block, ctx, _push_progress)
                        results = await asyncio.gather(
                            *(_invoke(item, ctx, None) for item in batch), return_exceptions=True
                        )
                        prefetched.update(enumerate(results, index))
                    value = prefetched.pop(index)
                    if isinstance(value, BaseException):
                        raise value
                    return value
                finally:
                    # Sentinel so the drainer knows to stop.
                    await _progress_q.put(None)

            _tool_task = asyncio.create_task(_run_tool())
            try:
                # Drain progress events as they arrive — block until the
                # next event OR the tool finishes (sentinel = None).
                while True:
                    evt = await _progress_q.get()
                    if evt is None:
                        break
                    yield (
                        sse({"type": "tool_progress", "tool": block.tool_type, "round": ctx.round_num, **evt})
                    )
                desc, result = await _tool_task
            except Exception as _tool_err:
                # A raising tool used to kill the whole generator, so the
                # route never saw [DONE] and the partial reply was lost.
                # Surface it as a normal tool failure and keep the turn.
                logger.warning(
                    "[agent] tool %s raised: %s", block.tool_type, _tool_err,
                    exc_info=True,
                )
                desc = f"{block.tool_type}: error"
                result = {"error": str(_tool_err), "exit_code": 1}
            finally:
                # If the SSE client disconnects (or this generator is
                # otherwise closed) while we're awaiting a progress event
                # above, GeneratorExit is thrown in right here and the
                # `await _tool_task` on the line above never runs — the
                # task (and any subprocess execute_tool_block spawned for
                # bash/python tools) would otherwise keep running
                # orphaned with nothing left to await or cancel it.
                if not _tool_task.done():
                    _tool_task.cancel()
                    try:
                        await _tool_task
                    except (asyncio.CancelledError, Exception):
                        # Cleanup path: the generator is already closing.
                        # Swallow the child task's cancellation so aclose()
                        # can finish; the task is still cancelled/awaited.
                        pass

        # Failure accounting for the repeated-failure breaker. A
        # policy-blocked call is a deliberate denial, not a broken
        # environment, so it never counts toward the limit.
        if result.get("blocked"):
            pass
        elif _tool_event_exit_code(result) != 0:
            state.round_tool_failed = True
            ctx.failure_freq[_tool_failure_signature(block.tool_type, result)] += 1
        else:
            state.round_tool_succeeded = True
            if block.tool_type == "web_fetch" and result.get("output"):
                url = _block_args(block).get("url") or block.content.strip().partition("\n")[0]
                collect_fetch_evidence(state.web_evidence, state.web_sources, str(url).strip(), result["output"])
            # A success clears this tool's failure streak: a transient
            # error followed by success must not count toward the limit.
            for _fk in [k for k in ctx.failure_freq
                        if k.split(":", 1)[0] == block.tool_type]:
                ctx.failure_freq.pop(_fk, None)

        # A skill the model just loaded can prescribe tools that weren't
        # RAG-selected this turn (declared via requires_toolsets in its
        # frontmatter). Union them into the selection so the NEXT round's
        # schema list includes them — otherwise the model reads "use
        # grep" from the skill it fetched but has no grep schema to call.
        if (
            block.tool_type in ("manage_skills", "skill")
            and ctx.relevant_tools is not None
            and not result.get("error")
        ):
            _ms_args = _block_args(block)
            _ms_name = str(_ms_args.get("name", "") or "").strip()
            _ms_action = _ms_args.get("action")
            _read_action = (
                _ms_action in ("load", "reference")
                if block.tool_type == "skill"
                else _ms_action in ("view", "view_ref")
            )
            if _ms_name and _read_action:
                try:
                    from services.memory.skills import SkillsManager as _SkM
                    from src.constants import DATA_DIR as _DD
                    from src.tool_policy import known_tool_names as _ktn
                    _known = _ktn()
                    for _sk in _SkM(_DD).load(owner=ctx.owner):
                        if _sk.get("source") == "external":
                            continue
                        if _sk.get("name") == _ms_name:
                            _new = {
                                t for t in (_sk.get("requires_toolsets") or [])
                                if t in _known and t not in ctx.relevant_tools
                            }
                            if _new:
                                ctx.relevant_tools.update(_new)
                                logger.info(
                                    "[tool-rag] skill '%s' unlocked tools for next round: %s",
                                    _ms_name, sorted(_new),
                                )
                            break
                except Exception as _e:
                    logger.debug(f"skill requires_toolsets unlock skipped: {_e}")

        # Never interpret page text as source metadata. Send the entire
        # turn's list because the UI and saved history replace it on update.
        if block.tool_type == "web_search" and result.get("web_sources"):
            sources = result.pop("web_sources")
            result["output"] = _merge_search_sources(state.web_sources, sources, result["output"])
            collect_web_evidence(state.web_evidence, state.web_sources, result["output"])
            yield sse({"type": "web_sources", "data": state.web_sources})

        # Emit doc-specific event for document tools — the frontend
        # document panel handles this; no need to show content in chat.
        if is_doc_tool and "action" in result:
            if result["action"] == "suggest":
                yield (
                    sse({"type": "doc_suggestions", "doc_id": result["doc_id"], "suggestions": result["suggestions"]})
                )
            # doc_update is emitted once below, after tool_output, so the
            # frontend does not receive two open/update events per tool.

        # Emit ui_control event for frontend to apply UI changes
        if "ui_event" in result:
            yield (
                sse({"type": "ui_control", "data": result})
            )

        # ask_user: remember the payload now, but emit the interactive event
        # only *after* tool_output below.  Emitting it before tool_output let
        # the subsequent tool-card rewrite/scroll push the choices out of
        # view.  The payload is also copied into the persisted tool event so
        # history reload can reconstruct an unanswered card.
        _pending_ask_user_event = None
        if "ask_user" in result:
            # The question lives in the tool args. ChatMessage.to_dict()
            # replays only role+content to the model next turn — tool_event
            # metadata is dropped — so if the question is never in the saved
            # assistant text, the model can't see it already asked and will
            # loop and re-ask after the user answers. Stream it as assistant
            # text (once) so it persists and is replayed. The card shows the
            # options only, so this is the single visible copy of the question.
            _auq = result["ask_user"]
            _auq_q = (_auq.get("question") or "").strip()
            if _auq_q and _auq_q not in ctx.full_response:
                _auq_delta = ("\n\n" if ctx.full_response.strip() else "") + _auq_q
                ctx.full_response += _auq_delta
                yield sse({"delta": _auq_delta})
            _pending_ask_user_event = _auq
            state.awaiting_user = True

        # update_plan: agent wrote back to the plan (ticked a step / revised).
        # Push it to the frontend so the stored plan + docked window update
        # live. Does NOT end the turn — the agent keeps working.
        if "plan_update" in result:
            yield (
                sse({"type": "plan_update", "data": result["plan_update"]})
            )

        # Build output for frontend tool bubble.
        # Document tools get a short summary — content goes to the editor panel.
        output_text = ""
        if is_doc_tool and "action" in result:
            action = result["action"]
            title = result.get("title", "")
            ver = result.get("version", "?")
            if action == "create":
                output_text = f'Document created: "{title}" (v{ver})'
            elif action == "edit":
                output_text = f'Document edited: "{title}" (v{ver}, {result.get("applied", 0)} edit(s))'
            elif action == "update":
                output_text = f'Document updated: "{title}" (v{ver})'
        elif "stdout" in result:
            # On a bash/python timeout the result carries error + (often
            # empty) stdout/stderr; fall back to the error so the "timed
            # out" reason reaches the UI instead of a blank result.
            raw = "\n".join(filter(None, (result.get("error"), result["stdout"], result.get("stderr"))))
            output_text = _truncate(raw)
        elif "output" in result:
            # bash / python canonical result: {"output": ..., "exit_code": ...}
            raw = result["output"] or ""
            output_text = _truncate(raw)
        elif "response" in result:
            # AI interaction tools (chat_with_model, send_to_session)
            label = result.get("model", result.get("session_name", "AI"))
            output_text = _truncate(f"{label}: {result['response']}")
        elif "content" in result:
            output_text = _truncate(result["content"])
        elif "results" in result:
            output_text = _truncate(result["results"])
        elif "session_id" in result and "name" in result:
            output_text = f"Session created: {result['name']} (id: {result['session_id']})"
        elif "success" in result:
            output_text = (
                f"Written: {result.get('path', '')}"
                if result["success"]
                else f"Error: {result.get('error', '')}"
            )
        elif "error" in result:
            output_text = _truncate(result["error"])

        # Emit tool_output (include ui_event data if present)
        tool_output_data = {"type": "tool_output", "tool": block.tool_type, "command": cmd_display, "output": output_text, "exit_code": result.get("exit_code")}
        if block.tool_type == "spawn_agent" and result.get("agents"):
            # Keep only the display fields needed to reopen the right agent.
            from src.subagents.state import RECEIPT_FIELDS
            tool_output_data["agent_receipts"] = [
                {key: agent.get(key) for key in RECEIPT_FIELDS}
                for agent in result["agents"] if isinstance(agent, dict)
            ]
        if is_doc_tool and "action" in result:
            tool_output_data.update({
                "doc_id": result.get("doc_id"),
                "document_action": result.get("action"),
                "document_title": result.get("title", ""),
                "document_language": result.get("language", ""),
                "document_version": result.get("version"),
                "document_content": result.get("content", ""),
            })
        if _pending_ask_user_event:
            # Keep enough state in the streamed tool result for alternate
            # clients to render the prompt without depending on event order.
            tool_output_data["ask_user"] = _pending_ask_user_event
        if "ui_event" in result:
            tool_output_data["ui_event"] = result["ui_event"]
            for k in (
                "toggle_name", "state", "mode", "model", "endpoint_url",
                "panel",
            ):
                if k in result:
                    tool_output_data[k] = result[k]
        # Forward image data from generate_image tool
        for k in ("image_url", "image_prompt", "image_model", "image_size", "image_quality"):
            if k in result:
                tool_output_data[k] = result[k]
        # Forward screenshots from browser tools (base64 images)
        if result.get("images"):
            img = result["images"][0]
            tool_output_data["screenshot"] = f"data:{img['mimeType']};base64,{img['data']}"
        # Forward a file-write diff for inline before/after rendering
        if "diff" in result:
            tool_output_data["diff"] = result["diff"]
        if result.get("bg_job_id"):
            tool_output_data["bg_job_id"] = result["bg_job_id"]
        yield sse(tool_output_data)

        if block.tool_type == "manage_notes":
            _notes_action = str(_block_args(block).get("action") or "").lower()
            _notes_text = ""
            if not result.get("error"):
                if _notes_action in {"list", "search", "find", "view", "lis"}:
                    _notes_text = _note_list_summary_from_tool_output(
                        result.get("output") or result.get("results") or result.get("content") or ""
                    )
                elif _notes_action in {"add", "update", "delete", "toggle_item"}:
                    _notes_text = str(
                        result.get("response")
                        or result.get("output")
                        or result.get("results")
                        or ""
                    ).strip()
                    if _notes_text.startswith("AI: "):
                        _notes_text = _notes_text[4:].strip()
                    if _notes_text and not re.match(r"^(done|note|item|deleted)\b", _notes_text, re.IGNORECASE):
                        _notes_text = f"Done — {_notes_text}"
            if _notes_text:
                _clean_current = strip_tool_blocks(ctx.full_response).strip()
                if _notes_text not in _clean_current:
                    _prefix = "\n\n" if _clean_current else ""
                    ctx.full_response = (_clean_current + _prefix + _notes_text).strip()
                    yield sse({"delta": _prefix + _notes_text})
                state.zephyrus_notes_tool_completed = True

        # This must be the final UI event for ask_user: the frontend appends
        # the card below the now-settled tool node and cancels any between-
        # round spinner.  The turn ends after the current tool batch.
        if _pending_ask_user_event:
            yield (
                sse({"type": "ask_user", "data": _pending_ask_user_event})
            )

        # Native document tools open in the editor + carry the REAL doc id.
        # Emit a doc_update so the frontend opens/activates it and sends it
        # back as active_doc_id next turn (otherwise the agent can't "see"
        # the document it just created on the follow-up message).
        if block.tool_type in ("create_document", "update_document", "edit_document") and result.get("doc_id"):
            yield (
                sse({
                    "type": "doc_update",
                    "doc_id": result["doc_id"],
                    "title": result.get("title", ""),
                    "language": result.get("language", ""),
                    "content": result.get("content", ""),
                    "version": result.get("version", 1),
                })
            )

        # Inline research: emit the open-link as part of the assistant's
        # actual response text — a `#research-<id>` anchor that chatRenderer
        # turns into a regular clickable link. Saved with the message, so it
        # PERSISTS across refresh (unlike the old ephemeral injected chip).
        _rsid = result.get("research_session_id")
        if _rsid:
            _anchor = f"\n\n[Open in Deep Research](#research-{_rsid})\n"
            # Persist the link with the reply (same as the notes anchor
            # below); yielding it alone made it vanish on reload.
            ctx.full_response = (ctx.full_response.rstrip() + _anchor).strip()
            yield sse({"delta": _anchor})

        # Same pattern for notes: when manage_notes creates a note
        # and returns note_id, drop a `[View note](#note-<id>)` link
        # into the stream so chatRenderer's click handler routes to
        # the new openNote() in notes.js — opens the notes panel and
        # scrolls/flashes the matching card. Without this, the agent
        # would write "View note" as a phrase with no target.
        _nid = result.get("note_id")
        if _nid and block.tool_type == "manage_notes":
            _title = (result.get("note_title") or "").strip()
            _label = f"View note: {_title}" if _title else "View note"
            _anchor = f"\n\n[{_label}](#note-{_nid})\n"
            ctx.full_response = (ctx.full_response.rstrip() + _anchor).strip()
            yield sse({"delta": _anchor})

        # Save for history persistence
        tool_event = {
            "round": ctx.round_num,
            "tool": block.tool_type,
            "command": cmd_display,
            "output": output_text,
            # Document/UI tools return no exit_code. Normalise to the same
            # 0/1 contract the file tools use so history reload and any
            # error styling treat every tool the same way.
            "exit_code": _tool_event_exit_code(result),
        }
        if "bg_job_id" in tool_output_data:
            tool_event["bg_job_id"] = tool_output_data["bg_job_id"]
        if "agent_receipts" in tool_output_data:
            tool_event["agent_receipts"] = tool_output_data["agent_receipts"]
        if result.get("image_url"):
            for ik in ("image_url", "image_prompt", "image_model", "image_size", "image_quality"):
                if result.get(ik):
                    tool_event[ik] = result[ik]
        if result.get("doc_id"):
            tool_event["doc_id"] = result["doc_id"]
            tool_event["doc_title"] = result.get("title", "")
        # Persist the file-write/edit diff so it re-renders on reload — without
        # this the diff shows live but vanishes from saved history.
        if result.get("diff"):
            tool_event["diff"] = result["diff"]
        if _pending_ask_user_event:
            # Persist the structured question with the tool event.  On a
            # reload, chatRenderer can restore the card; a later user
            # message removes it as answered.
            tool_event["ask_user"] = _pending_ask_user_event
        ctx.tool_events.append(tool_event)
        if block.tool_type in _VERIFIER_EFFECTFUL_TOOLS:
            state.effectful_used = True

        formatted = format_tool_result(desc, result)
        state.tool_results.append(formatted)
        state.tool_result_texts.append(formatted)
        if (
            ctx.zephyrus_doc_stream_create_mode
            and block.tool_type == "create_document"
            and result.get("action") == "create"
        ):
            state.doc_stream_create_completed = True
        if (
            ctx.zephyrus_doc_finetune_mode
            and block.tool_type in ("create_document", "update_document", "edit_document", "suggest_document")
            and not result.get("error")
        ):
            state.zephyrus_doc_tool_completed = True
