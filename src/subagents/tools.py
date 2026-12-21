"""Agent-facing tools for spawning and managing subagents.

The handlers are registered in ``src.agent_tools.TOOL_HANDLERS`` and reached
through the existing ``execute_tool_block`` dispatcher. They read the parent
turn's model/endpoint/workspace/policy from the tool context that the agent
loop already passes to every tool.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional

from src.settings import get_setting, is_feature_enabled

from src.subagents import plans
from src.subagents.manager import AgentSpec, ParentContext, get_or_create_manager
from src.subagents.plans import PlanTask
from src.subagents.profiles import list_profiles
from src.subagents.state import SubagentError, redact_secrets

FEATURE_FLAG = "subagents"


def _parse_payload(content: str) -> dict:
    raw = str(content or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(raw[start: end + 1])
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, ValueError):
            pass
    return {}


def _parent_from_ctx(ctx: dict) -> Optional[ParentContext]:
    workspace = ctx.get("workspace") or ""
    if type(workspace) is str:
        workspace = workspace.strip()
    endpoint_url = str(ctx.get("endpoint_url") or "").strip()
    model = str(ctx.get("model") or "").strip()
    if not workspace or not endpoint_url or not model:
        return None
    return ParentContext(
        session_id=ctx.get("session_id"),
        owner=ctx.get("owner"),
        workspace=workspace,
        model=model,
        endpoint_url=endpoint_url,
        headers=ctx.get("headers") or {},
        fallbacks=tuple(ctx.get("fallbacks") or ()),
        tool_policy=ctx.get("tool_policy"),
        context_length=int(ctx.get("context_length") or 0),
        incognito=bool(ctx.get("incognito", False)),
    )


def _manager_for(ctx: dict):
    if not is_feature_enabled(FEATURE_FLAG, False):
        return None, None, {"error": "Subagents are disabled by the administrator.", "exit_code": 1}
    parent = _parent_from_ctx(ctx)
    if parent is None:
        return None, None, {
            "error": "Subagents need an active workspace, model, and endpoint.",
            "exit_code": 1,
        }
    manager = get_or_create_manager(
        parent.session_id, parent, persist=not parent.incognito,
    )
    return manager, parent, None


def _specs_from_payload(payload: dict) -> List[AgentSpec]:
    agents = payload.get("agents")
    if isinstance(agents, list):
        items = agents
    elif isinstance(agents, dict):
        items = [agents]
    else:
        items = [payload]

    specs: List[AgentSpec] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        task = str(item.get("task") or "").strip()
        if not task:
            continue
        specs.append(AgentSpec(
            name=str(item.get("name") or item.get("role") or "Agent").strip(),
            task=task,
            role=str(item.get("role") or "").strip(),
            profile=str(item.get("profile") or "").strip(),
            instructions=str(item.get("instructions") or "").strip(),
            context=str(item.get("context") or "").strip(),
            tools=item.get("tools") if isinstance(item.get("tools"), list) else None,
            model=str(item.get("model") or "inherit"),
            read_only=item.get("read_only") if isinstance(item.get("read_only"), bool) else None,
            # Destructive commands are a server-side policy, never a model
            # self-authorization. An admin enables them for the deployment.
            allow_destructive=bool(get_setting("subagents_allow_destructive", False)),
            max_rounds=item.get("max_rounds") if isinstance(item.get("max_rounds"), int) else None,
            max_tool_calls=item.get("max_tool_calls") if isinstance(item.get("max_tool_calls"), int) else None,
            max_tokens=item.get("max_tokens") if isinstance(item.get("max_tokens"), int) else None,
            max_seconds=item.get("max_seconds") if isinstance(item.get("max_seconds"), (int, float)) else None,
            network=str(item.get("network") or "").strip().lower(),
            validation_command=str(item.get("validation_command") or "").strip(),
            id=str(item.get("id") or "").strip(),
            depends_on=[
                str(dep).strip()
                for dep in (item.get("depends_on") or [])
                if str(dep).strip()
            ] if isinstance(item.get("depends_on"), list) else [],
            on_failure=str(item.get("on_failure") or "skip").strip().lower(),
            dedupe=bool(item.get("dedupe", False)),
        ))
    return specs


def _card(manager, agent_id: str) -> Optional[dict]:
    record = manager.records.get(agent_id)
    return record.card_snapshot() if record else None


def _format_records(records, *, waited: bool) -> str:
    lines: List[str] = []
    for record in records:
        lines.append(f"[{record.agent_id}] {record.name} ({record.role}) — {record.status}")
        if record.summary:
            lines.append(f"Summary: {record.summary}")
        if record.work_completed:
            lines.append(f"Work completed: {record.work_completed}")
        if record.findings:
            lines.append("Findings: " + "; ".join(record.findings))
        if record.files_modified:
            lines.append("Files modified: " + ", ".join(record.files_modified))
        if record.recommendations:
            lines.append("Recommendations: " + "; ".join(record.recommendations))
        if record.errors:
            lines.append("Errors: " + "; ".join(record.errors))
        if record.blockers:
            lines.append("Blockers: " + "; ".join(record.blockers))
        if record.remaining_work:
            lines.append("Remaining work: " + "; ".join(record.remaining_work))
        if record.claimed_files:
            lines.append("Claimed files (unverified): " + ", ".join(record.claimed_files))
        if not waited and record.status in ("pending", "initializing", "running", "blocked"):
            lines.append("Still running; use manage_agents action=status/result to inspect it.")
    return redact_secrets("\n".join(lines)) or "No agents were started."


async def handle_spawn_agent(content: str, ctx: dict) -> Dict[str, Any]:
    manager, parent, error = _manager_for(ctx)
    if error:
        return error
    payload = _parse_payload(content)
    specs = _specs_from_payload(payload)
    if not specs:
        return {
            "error": (
                "spawn_agent needs at least one agent with a name and task. "
                'Example: {"agents":[{"name":"Security Auditor","role":"security",'
                '"task":"Audit the auth flow"}]}'
            ),
            "exit_code": 1,
        }
    wait = payload.get("wait", True)
    wait = bool(wait) if isinstance(wait, bool) else str(wait).lower() not in ("false", "0", "no")

    manager.set_event_sink(ctx.get("progress_cb"))
    records = []
    try:
        records = await manager.spawn_many(specs, parent)
        if wait:
            # Bound the parent turn even if a child wedges. The per-agent
            # deadline still applies; this is the outer safety net.
            timeout = manager.limits.max_seconds * max(1, len(records)) + 10
            await manager.wait([record.agent_id for record in records], timeout=timeout)
    except asyncio.CancelledError:
        # The parent turn was stopped. Children must not outlive it.
        for record in records:
            await manager.cancel(record.agent_id)
        raise
    except SubagentError as exc:
        return {"error": str(exc), "exit_code": 1}
    finally:
        manager.set_event_sink(None)

    return {
        "agents": [record.card_snapshot() for record in records],
        "output": _format_records(records, waited=wait),
        "waited": wait,
        "exit_code": 0,
    }


def _plan_tasks(raw_tasks) -> List[PlanTask]:
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise SubagentError("A plan needs at least one task.")
    tasks: List[PlanTask] = []
    seen = set()
    for item in raw_tasks:
        if not isinstance(item, dict):
            continue
        task_id = str(item.get("id") or "").strip()
        if not task_id:
            raise SubagentError("Every plan task needs an id.")
        if task_id in seen:
            raise SubagentError(f"Duplicate plan task id: {task_id}")
        seen.add(task_id)
        tasks.append(PlanTask(
            id=task_id,
            title=str(item.get("title") or task_id).strip(),
            role=str(item.get("role") or "research").strip(),
            task=str(item.get("task") or item.get("title") or "").strip(),
            depends_on=[
                str(dep).strip()
                for dep in (item.get("depends_on") or [])
                if str(dep).strip()
            ] if isinstance(item.get("depends_on"), list) else [],
            on_failure=str(item.get("on_failure") or "skip").strip().lower(),
            read_only=item.get("read_only") if isinstance(item.get("read_only"), bool) else None,
            max_tokens=item.get("max_tokens") if isinstance(item.get("max_tokens"), int) else None,
            max_seconds=item.get("max_seconds") if isinstance(item.get("max_seconds"), (int, float)) else None,
        ))
    if not tasks:
        raise SubagentError("A plan needs at least one valid task.")
    by_id = {task.id: task for task in tasks}
    for task in tasks:
        for dep in task.depends_on:
            if dep not in by_id:
                raise SubagentError(f"Unknown plan dependency: {dep}")
    visiting, visited = set(), set()

    def visit(task_id, path):
        if task_id in visited:
            return
        if task_id in visiting:
            raise SubagentError("Plan dependency cycle: " + " -> ".join(path + [task_id]))
        visiting.add(task_id)
        for dep in by_id[task_id].depends_on:
            visit(dep, path + [task_id])
        visiting.discard(task_id)
        visited.add(task_id)

    for task in tasks:
        visit(task.id, [])
    return tasks


async def handle_propose_plan(content: str, ctx: dict) -> Dict[str, Any]:
    _manager, parent, error = _manager_for(ctx)
    if error:
        return error
    payload = _parse_payload(content)
    try:
        tasks = _plan_tasks(payload.get("tasks"))
    except SubagentError as exc:
        return {"error": str(exc), "exit_code": 1}
    plan = plans.create_plan(
        parent.session_id,
        parent.owner or "",
        str(payload.get("title") or "Task plan").strip(),
        tasks,
        persist=not parent.incognito,
    )
    return {
        "plan": plan.snapshot(),
        "output": (
            f"Proposed plan {plan.plan_id} with {len(tasks)} task(s). "
            "The user can edit, approve, or reject it in the Agents panel."
        ),
        "exit_code": 0,
    }


async def handle_manage_agents(content: str, ctx: dict) -> Dict[str, Any]:
    manager, _parent, error = _manager_for(ctx)
    if error:
        return error
    payload = _parse_payload(content)
    action = str(payload.get("action") or "").strip().lower()
    agent_id = str(payload.get("agent_id") or "").strip()

    if action in ("list", "status", ""):
        return {
            "agents": [record.card_snapshot() for record in manager.records.values()],
            "overview": manager.overview(),
            "output": _format_records(
                [record for record in manager.records.values()], waited=True
            ),
            "exit_code": 0,
        }
    if action == "profiles":
        return {"profiles": list_profiles(), "exit_code": 0}
    if action == "result":
        snapshot = manager.get(agent_id)
        if snapshot is None:
            return {"error": f"Unknown agent: {agent_id}", "exit_code": 1}
        return {"agent": _card(manager, agent_id), "output": _format_records(
            [manager.records[agent_id]], waited=True
        ), "exit_code": 0}
    if action == "message":
        instruction = str(payload.get("instruction") or payload.get("message") or "").strip()
        if not instruction:
            return {"error": "message needs an instruction.", "exit_code": 1}
        snapshot = await manager.send_instruction(agent_id, instruction)
        if snapshot is None:
            return {"error": f"Unknown agent: {agent_id}", "exit_code": 1}
        return {"agent": _card(manager, agent_id), "exit_code": 0}
    if action == "cancel":
        snapshot = await manager.cancel(agent_id)
        if snapshot is None:
            return {"error": f"Unknown agent: {agent_id}", "exit_code": 1}
        return {"agent": _card(manager, agent_id), "exit_code": 0}
    if action == "retry":
        try:
            snapshot = await manager.retry(agent_id)
        except SubagentError as exc:
            return {"error": str(exc), "exit_code": 1}
        if snapshot is None:
            return {"error": f"Unknown agent: {agent_id}", "exit_code": 1}
        return {"agent": _card(manager, agent_id), "exit_code": 0}

    return {
        "error": "Unknown action. Use list, status, result, message, cancel, retry, or profiles.",
        "exit_code": 1,
    }
