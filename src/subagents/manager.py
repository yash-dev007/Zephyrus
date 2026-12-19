"""Subagent registry, lifecycle, scheduling and limits.

One manager exists per chat session. It owns the agent records, the asyncio
tasks, the concurrency semaphore, the write lock, and the event sink. The
orchestrator reaches it through the ``spawn_agent`` / ``manage_agents`` tools;
the UI reaches it through the session-scoped routes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.settings import get_setting
from src.tool_policy import ToolPolicy

from src.subagents import store
from src.subagents.loop import run_subagent
from src.subagents.profiles import AgentProfile, resolve_profile
from src.subagents.state import TERMINAL, AgentRecord, AgentStatus, SubagentError

logger = logging.getLogger(__name__)


@dataclass
class ParentContext:
    """The orchestrator turn a subagent inherits from."""

    session_id: Optional[str] = None
    owner: Optional[str] = None
    workspace: Optional[str] = None
    model: str = ""
    endpoint_url: str = ""
    headers: Optional[dict] = None
    fallbacks: tuple = ()
    tool_policy: Optional[ToolPolicy] = None
    context_length: int = 0
    parent_agent_id: str = "orchestrator"
    trace_id: str = ""
    incognito: bool = False


@dataclass(frozen=True)
class SubagentLimits:
    max_concurrent: int = 3
    global_max_concurrent: int = 6
    max_per_call: int = 6
    max_total: int = 32
    max_seconds: float = 180.0
    max_tokens: int = 400_000
    max_rounds: int = 40
    max_tool_calls: int = 80
    max_retries: int = 1
    allow_parallel_writes: bool = False


def _int_setting(name: str, default: int) -> int:
    try:
        return int(get_setting(name, default))
    except (TypeError, ValueError):
        return default


def _bool_setting(name: str, default: bool) -> bool:
    value = get_setting(name, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def configured_limits() -> SubagentLimits:
    return SubagentLimits(
        max_concurrent=max(1, _int_setting("subagents_max_concurrent", 3)),
        global_max_concurrent=max(1, _int_setting("subagents_global_max_concurrent", 6)),
        max_per_call=max(1, _int_setting("subagents_max_per_call", 6)),
        max_total=max(1, _int_setting("subagents_max_total", 32)),
        max_seconds=max(1.0, float(_int_setting("subagents_max_seconds", 180))),
        max_tokens=max(1_000, _int_setting("subagents_max_tokens", 400_000)),
        max_rounds=max(1, _int_setting("subagents_max_rounds", 40)),
        max_tool_calls=max(1, _int_setting("subagents_max_tool_calls", 80)),
        max_retries=max(0, _int_setting("subagents_max_retries", 1)),
        allow_parallel_writes=_bool_setting("subagents_allow_parallel_writes", False),
    )


@dataclass
class AgentSpec:
    name: str
    task: str
    role: str = ""
    profile: str = ""
    instructions: str = ""
    context: str = ""
    tools: Optional[List[str]] = None
    model: str = "inherit"
    read_only: Optional[bool] = None
    allow_destructive: bool = False
    max_rounds: Optional[int] = None
    max_tool_calls: Optional[int] = None
    max_tokens: Optional[int] = None
    max_seconds: Optional[float] = None
    network: str = ""
    validation_command: str = ""
    id: str = ""
    depends_on: List[str] = field(default_factory=list)
    on_failure: str = "skip"
    dedupe: bool = False


# Process-wide concurrency cap shared by every session's manager. Keyed by
# event loop so tests that call asyncio.run repeatedly do not reuse a
# loop-bound semaphore.
_GLOBAL_SEMS: Dict[int, asyncio.Semaphore] = {}
_GLOBAL_TOKENS = {"used": 0}


def _global_token_limit() -> int:
    return max(0, _int_setting("subagents_global_max_tokens", 2_000_000))


def global_budget_snapshot() -> dict:
    return {"used": _GLOBAL_TOKENS["used"], "reserved": _GLOBAL_TOKENS.get("reserved", 0),
            "limit": _global_token_limit()}


def _fingerprint(*parts) -> str:
    payload = json.dumps([str(part or "") for part in parts], sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _spec_fingerprint(spec: AgentSpec) -> str:
    return _fingerprint(spec.task, spec.role or spec.profile, spec.instructions, spec.context)


def _record_fingerprint(record: AgentRecord) -> str:
    return _fingerprint(record.task, record.role, record.instructions, record.context)


def _global_semaphore(limit: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    key = id(loop)
    sem = _GLOBAL_SEMS.get(key)
    if sem is None:
        sem = asyncio.Semaphore(limit)
        _GLOBAL_SEMS[key] = sem
    return sem


class SubagentManager:
    def __init__(
        self,
        session_id: Optional[str],
        limits: Optional[SubagentLimits] = None,
        *,
        persist: bool = False,
    ):
        self.session_id = session_id
        self.limits = limits or configured_limits()
        self.persist = persist
        self.parent: Optional[ParentContext] = None
        self.records: Dict[str, AgentRecord] = {}
        self.tasks: Dict[str, asyncio.Task] = {}
        self._done: Dict[str, asyncio.Event] = {}
        self._resume_events: Dict[str, asyncio.Event] = {}
        self._sandbox_handles: Dict[str, object] = {}
        self.write_lock = asyncio.Lock()
        self.allow_parallel_writes = self.limits.allow_parallel_writes
        self._sem = asyncio.Semaphore(self.limits.max_concurrent)
        self._event_sink = None
        self._next_id = 1
        self._seq = 0
        self.closed = False
        self.deleted = False
        self._sandbox = None

    # -- context / events --------------------------------------------------

    def set_parent(self, parent: ParentContext) -> None:
        self.parent = parent

    def set_event_sink(self, sink) -> None:
        self._event_sink = sink

    def sandbox_manager(self):
        """Lazily create the sandbox manager so read-only agents never need one."""
        if self._sandbox is None:
            from src.subagents.sandbox import SandboxManager
            self._sandbox = SandboxManager(self.session_id)
        return self._sandbox

    async def sandbox_usage(self, agent_id: str) -> dict:
        handle = self._sandbox_handles.get(agent_id)
        if handle is None:
            return {"available": False, "reason": "sandbox not running"}
        try:
            return await self.sandbox_manager().usage(handle)
        except Exception as exc:
            return {"available": False, "reason": str(exc)[:200]}

    def reserve_global_tokens(self, prompt: int, output: int) -> int:
        """Admit a child round atomically on the orchestration event loop."""
        limit = _global_token_limit()
        reserved = _GLOBAL_TOKENS.get("reserved", 0)
        if limit:
            output = min(output, limit - _GLOBAL_TOKENS["used"] - reserved - prompt)
        if output <= 0:
            raise SubagentError("global token budget exhausted")
        _GLOBAL_TOKENS["used"] += prompt
        _GLOBAL_TOKENS["reserved"] = reserved + output
        return output

    def release_global_output(self, output: int) -> None:
        _GLOBAL_TOKENS["reserved"] = max(0, _GLOBAL_TOKENS.get("reserved", 0) - output)

    def charge_global_tokens(self, units: int) -> None:
        _GLOBAL_TOKENS["used"] = max(0, _GLOBAL_TOKENS["used"] + int(units))

    def event(self, event_type: str, record: AgentRecord) -> dict:
        self._seq += 1
        return {
            "type": event_type,
            "seq": self._seq,
            "session_id": self.session_id,
            "agent_id": record.agent_id,
            "parent_agent_id": record.parent_agent_id,
            "trace_id": record.trace_id,
            "agent": record.card_snapshot(),
        }

    async def emit(self, event: dict) -> None:
        sink = self._event_sink
        if sink is None:
            return
        try:
            await sink(event)
        except Exception:
            logger.debug("subagent event sink failed", exc_info=True)

    # -- lifecycle ---------------------------------------------------------

    def _new_id(self) -> str:
        agent_id = f"a{self._next_id}"
        self._next_id += 1
        return agent_id

    def _persist(self, record: AgentRecord) -> None:
        if (
            not self.persist
            or not self.session_id
            or self.closed
            or getattr(record, "incognito", False)
        ):
            return
        try:
            store.save_record(self.session_id, record.snapshot())
        except Exception:
            logger.debug("subagent persist failed", exc_info=True)

    def _prune_completed(self, incoming: int = 1, protected_ids=None) -> None:
        """Drop the oldest terminal records so a long session stays bounded.

        A terminal record that a non-terminal agent still depends on is kept:
        pruning it would make the dependency unresolvable. The ``incoming``
        batch size is accounted for so a batch spawn can free enough slots for
        every agent in the batch, not just one.
        """
        target = max(0, self.limits.max_total - max(0, int(incoming)))
        if len(self.records) <= target:
            return
        protected = {
            dep
            for record in self.records.values()
            if record.status not in TERMINAL
            for dep in record.depends_on
        }
        protected.update(str(dep) for dep in (protected_ids or ()))
        terminal = sorted(
            (
                record for record in self.records.values()
                if record.status in TERMINAL and record.agent_id not in protected
                and not record.staging_workspace
            ),
            key=lambda record: record.finished_at or record.created_at,
        )
        for record in terminal:
            if len(self.records) <= target:
                break
            self.records.pop(record.agent_id, None)
            self.tasks.pop(record.agent_id, None)
            self._done.pop(record.agent_id, None)

    def _resolve_dependencies(self, specs: List[AgentSpec]):
        """Resolve spec handles to agent ids and reject cycles before any task starts."""
        handles: Dict[str, AgentSpec] = {}
        for index, spec in enumerate(specs):
            handle = str(spec.id or spec.name or f"#{index + 1}").strip()
            if not handle:
                raise SubagentError("Every agent needs a non-empty id or name.")
            if handle in handles:
                raise SubagentError(f"Duplicate agent handle: {handle}")
            handles[handle] = spec

        resolved: Dict[str, List[str]] = {}
        for handle, spec in handles.items():
            deps: List[str] = []
            for dep in spec.depends_on:
                dep = str(dep).strip()
                if dep in handles:
                    deps.append(dep)
                elif dep in self.records:
                    deps.append(dep)
                else:
                    raise SubagentError(f"Unknown dependency: {dep}")
            resolved[handle] = deps

        visiting: set = set()
        visited: set = set()

        def visit(handle: str, path: List[str]) -> None:
            if handle in visited:
                return
            if handle in visiting:
                raise SubagentError("Dependency cycle: " + " -> ".join(path + [handle]))
            visiting.add(handle)
            for dep in resolved.get(handle, []):
                if dep in handles:
                    visit(dep, path + [handle])
            visiting.discard(handle)
            visited.add(handle)

        for handle in handles:
            visit(handle, [])
        return handles, resolved

    async def spawn(
        self,
        spec: AgentSpec,
        parent: Optional[ParentContext] = None,
        *,
        agent_id: Optional[str] = None,
        depends_on: Optional[List[str]] = None,
        skip_prune: bool = False,
    ) -> AgentRecord:
        if self.closed:
            raise SubagentError("This session is shutting down; no new agents can start.")
        parent = parent or self.parent
        if parent is None:
            raise SubagentError("No parent context is available for this subagent.")
        self.parent = parent
        if not parent.workspace:
            raise SubagentError("Subagents need an active workspace.")
        if not skip_prune:
            self._prune_completed(incoming=1)
        if len(self.records) >= self.limits.max_total:
            raise SubagentError("The session's subagent limit has been reached.")

        profile = resolve_profile(
            spec.profile or spec.role,
            instructions=spec.instructions,
            tools=spec.tools,
            read_only=spec.read_only,
        )
        model = parent.model if str(spec.model or "").strip().lower() in ("", "inherit") else str(spec.model).strip()
        resolved_id = agent_id or self._new_id()
        record = AgentRecord(
            agent_id=resolved_id,
            task_id=spec.id or resolved_id,
            parent_agent_id=parent.parent_agent_id or "orchestrator",
            trace_id=parent.trace_id or uuid.uuid4().hex,
            owner=str(parent.owner or ""),
            name=spec.name.strip() or profile.name,
            role=profile.role,
            task=spec.task.strip(),
            instructions=spec.instructions.strip(),
            context=spec.context.strip(),
            profile=profile.name,
            allowed_tools=profile.allowed_tools,
            read_only=profile.read_only,
            allow_destructive=bool(spec.allow_destructive),
            model=model,
            max_rounds=min(spec.max_rounds or profile.max_rounds, self.limits.max_rounds),
            max_tool_calls=min(spec.max_tool_calls or profile.max_tool_calls, self.limits.max_tool_calls),
            max_tokens=min(spec.max_tokens or profile.max_tokens, self.limits.max_tokens),
            max_seconds=min(self.limits.max_seconds, spec.max_seconds or self.limits.max_seconds),
            network=str(spec.network or ""),
            validation_command=str(spec.validation_command or ""),
            depends_on=list(depends_on or []),
            on_failure=str(spec.on_failure or "skip").lower(),
            project_workspace=str(parent.workspace or ""),
            incognito=bool(getattr(parent, "incognito", False)),
        )
        self.records[record.agent_id] = record
        record.add_message(
            sender="orchestrator",
            recipient=record.agent_id,
            message_type="task_assigned",
            payload=record.task,
        )
        self._done.setdefault(record.agent_id, asyncio.Event())
        self._persist(record)
        await self.emit(self.event("subagent_spawned", record))
        if self.closed:
            self.records.pop(record.agent_id, None)
            self._done.pop(record.agent_id, None)
            raise SubagentError("This session is shutting down; no new agents can start.")
        self.tasks[record.agent_id] = asyncio.create_task(self._run(record, profile, parent))
        return record

    async def spawn_many(self, specs: List[AgentSpec], parent: Optional[ParentContext] = None) -> List[AgentRecord]:
        if self.closed:
            raise SubagentError("This session is shutting down; no new agents can start.")
        if len(specs) > self.limits.max_per_call:
            raise SubagentError(
                f"At most {self.limits.max_per_call} agents can be spawned in one call."
            )
        protected = {
            str(dep).strip()
            for spec in specs
            for dep in (spec.depends_on or [])
            if str(dep).strip() in self.records
        }
        self._prune_completed(incoming=len(specs), protected_ids=protected)
        if len(self.records) + len(specs) > self.limits.max_total:
            raise SubagentError("The session's subagent limit has been reached.")
        if len(specs) == 1 and specs[0].dedupe:
            fingerprint = _spec_fingerprint(specs[0])
            for record in self.records.values():
                if (
                    (record.status not in TERMINAL or record.status == AgentStatus.COMPLETED.value)
                    and record.project_workspace == getattr(parent or self.parent, "workspace", None)
                    and _record_fingerprint(record) == fingerprint
                ):
                    return [record]
        handles, resolved = self._resolve_dependencies(specs)

        # Assign ids and pre-create dependency events so a dependent can wait
        # even if its dependency's task has not started yet.
        id_by_handle = {}
        for handle in handles:
            id_by_handle[handle] = self._new_id()
            self._done[id_by_handle[handle]] = asyncio.Event()

        records = []
        for handle, spec in handles.items():
            deps = [
                id_by_handle[dep] if dep in id_by_handle else dep
                for dep in resolved[handle]
            ]
            records.append(await self.spawn(
                spec,
                parent,
                agent_id=id_by_handle[handle],
                depends_on=deps,
                skip_prune=True,
            ))
        return records

    async def _run(self, record: AgentRecord, profile: AgentProfile, parent: ParentContext) -> None:
        try:
            if record.depends_on:
                record.waiting_on = list(record.depends_on)
                await self.emit(self.event("subagent_updated", record))
                events = [self._done.get(dep) for dep in record.depends_on]
                events = [event for event in events if event is not None]
                if events:
                    await asyncio.wait_for(
                        asyncio.gather(*[event.wait() for event in events]),
                        timeout=record.max_seconds,
                    )
                record.waiting_on = []
                failed = [
                    dep for dep in record.depends_on
                    if self.records.get(dep) is None
                    or self.records[dep].status != AgentStatus.COMPLETED.value
                ]
                if failed and record.on_failure != "continue":
                    reason = "dependency failed: " + ", ".join(failed)
                    record.blockers.append(reason)
                    record.finish(AgentStatus.FAILED.value, error=reason)
                    await self.emit(self.event("subagent_finished", record))
                    return
            # A locally queued child must not reserve another session's capacity.
            async with self._sem:
                async with _global_semaphore(self.limits.global_max_concurrent):
                    await run_subagent(record, profile, parent, self, emit=self.emit)
        except asyncio.TimeoutError:
            record.finish(AgentStatus.TIMED_OUT.value, error="dependency wait timed out")
            await self.emit(self.event("subagent_finished", record))
        except asyncio.CancelledError:
            if record.status not in TERMINAL:
                record.finish(AgentStatus.CANCELLED.value, error="cancelled")
                await self.emit(self.event("subagent_finished", record))
            raise
        finally:
            event = self._done.get(record.agent_id)
            if event is not None:
                event.set()
            record.add_message(
                sender=record.agent_id,
                recipient="orchestrator",
                message_type=(
                    "completion"
                    if record.status == AgentStatus.COMPLETED.value
                    else "failure"
                ),
                payload=record.summary or (record.errors[-1] if record.errors else record.status),
            )
            self._persist(record)
            # Identity-check: a retry may have installed a new task at this
            # key while the old task was finishing. Never pop the new one.
            if self.tasks.get(record.agent_id) is asyncio.current_task():
                self.tasks.pop(record.agent_id, None)

    async def wait(self, agent_ids: List[str], timeout: Optional[float] = None) -> List[dict]:
        tasks = [self.tasks[agent_id] for agent_id in agent_ids if agent_id in self.tasks]
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)
        return [self.records[agent_id].snapshot() for agent_id in agent_ids if agent_id in self.records]

    def cancel_all(self, reason: str = "stopped") -> int:
        """Cancel every non-terminal agent in this session (Stop button)."""
        cancelled = 0
        for record in self.records.values():
            if record.status in TERMINAL:
                continue
            record.cancel_requested = True
            task = self.tasks.get(record.agent_id)
            if task is not None and not task.done():
                task.cancel()
            record.finish(AgentStatus.CANCELLED.value, error=reason)
            event = self._done.get(record.agent_id)
            if event is not None:
                event.set()
            self._persist(record)
            cancelled += 1
        return cancelled

    def pause(self, agent_id: str) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None or record.status in TERMINAL:
            return None
        record.pause_requested = True
        record.status = AgentStatus.BLOCKED.value
        self._resume_events.setdefault(agent_id, asyncio.Event()).clear()
        self._persist(record)
        return record.snapshot()

    def resume(self, agent_id: str) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        record.pause_requested = False
        event = self._resume_events.get(agent_id)
        if event is not None:
            event.set()
        if record.status == AgentStatus.BLOCKED.value:
            record.status = AgentStatus.RUNNING.value
        self._persist(record)
        return record.snapshot()

    async def wait_for_resume(self, record: AgentRecord) -> None:
        event = self._resume_events.setdefault(record.agent_id, asyncio.Event())
        if not record.pause_requested:
            event.set()
            return
        while record.pause_requested:
            await asyncio.wait_for(event.wait(), timeout=record.remaining_seconds())

    async def cancel(self, agent_id: str, *, cancel_descendants: bool = True) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        if record.status in TERMINAL:
            return record.snapshot()
        record.cancel_requested = True
        task = self.tasks.get(agent_id)
        if task is not None and not task.done():
            task.cancel()
        record.finish(AgentStatus.CANCELLED.value, error="cancelled")
        # A task cancelled before its first step never enters _run's finally.
        event = self._done.get(agent_id)
        if event is not None:
            event.set()
        self._persist(record)
        if cancel_descendants:
            for child in list(self.records.values()):
                if agent_id in child.depends_on and child.status not in TERMINAL:
                    await self.cancel(child.agent_id, cancel_descendants=True)
        return record.snapshot()

    async def retry(self, agent_id: str, parent: Optional[ParentContext] = None) -> Optional[dict]:
        if self.closed:
            raise SubagentError("This session is shutting down; no new agents can start.")
        record = self.records.get(agent_id)
        if record is None:
            return None
        if record.status not in (
            AgentStatus.FAILED.value,
            AgentStatus.CANCELLED.value,
            AgentStatus.INTERRUPTED.value,
            AgentStatus.TIMED_OUT.value,
        ):
            return record.snapshot()
        if record.retries >= self.limits.max_retries:
            raise SubagentError("This agent has reached its retry limit.")
        parent = parent or self.parent
        if parent is None:
            raise SubagentError("No parent context is available for this retry.")
        if record.project_workspace and os.path.normcase(record.project_workspace) != os.path.normcase(parent.workspace):
            raise SubagentError("Switch back to the original workspace before retrying this task.")
        # A cancelled task may still be unwinding (e.g. a to_thread write).
        # Wait for it before installing the replacement so the old task cannot
        # finish the record or pop the new task.
        old_task = self.tasks.get(agent_id)
        if old_task is not None and not old_task.done():
            old_task.cancel()
            try:
                await old_task
            except (asyncio.CancelledError, Exception):
                pass
        if self.closed or record.status not in TERMINAL:
            return record.snapshot()
        if record.staging_workspace:
            raise SubagentError("Review or discard the staged changes before retrying this task.")
        recovering = record.status == AgentStatus.INTERRUPTED.value
        if recovering and record.owner and record.owner != str(parent.owner or ""):
            raise SubagentError("Only the original owner can resume interrupted work.")
        if recovering and record.pending_action:
            raise SubagentError(
                "An interrupted action has an unknown outcome. Check the workspace "
                "and start a new task instead of replaying it."
            )
        record.incognito = record.incognito or parent.incognito
        record.retries += 1
        record.status = AgentStatus.PENDING.value
        record.cancel_requested = False
        record.started_at = None
        record.finished_at = None
        record.duration_seconds = None
        record.output = ""
        record.summary = ""
        record.work_completed = ""
        record.findings.clear()
        record.recommendations.clear()
        record.errors.clear()
        record.blockers.clear()
        record.remaining_work.clear()
        # Preserve only read-only evidence on an explicit interrupted retry.
        # Failed or cancelled ordinary retries still start from scratch.
        if not (recovering and record.read_only and not record.incognito):
            record.tool_calls.clear()
        record.read_hashes.clear()
        record.waiting_on.clear()
        record.token_units = 0
        record.rounds_used = 0
        record.tool_calls_used = 0
        # Install a fresh completion event so dependents wait for this retry
        # instead of observing the previous run's already-set event.
        self._done[agent_id] = asyncio.Event()
        record.add_log("status", f"retry {record.retries}")
        self._persist(record)
        profile = resolve_profile(
            record.profile or record.role,
            instructions=record.instructions,
            tools=record.allowed_tools,
            read_only=record.read_only,
        )
        await self.emit(self.event("subagent_spawned", record))
        self.tasks[agent_id] = asyncio.create_task(self._run(record, profile, parent))
        return record.snapshot()

    def request_approval(self, agent_id: str, action: str, reason: str = "") -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        record.request_approval(action, reason)
        self._persist(record)
        return record.snapshot()

    def approve(self, agent_id: str) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        record.allow_destructive = True
        record.resolve_approvals("approved", "user approved")
        record.add_message(
            sender="user",
            recipient=agent_id,
            message_type="approval",
            payload="destructive actions approved",
        )
        self._persist(record)
        return record.snapshot()

    def reject_approval(self, agent_id: str) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        record.resolve_approvals("rejected", "user rejected")
        record.add_message(
            sender="user",
            recipient=agent_id,
            message_type="approval_rejected",
            payload="destructive actions rejected",
        )
        self._persist(record)
        return record.snapshot()

    def _expire_approvals(self, record: AgentRecord) -> None:
        try:
            timeout = float(get_setting("subagents_approval_timeout", 300) or 300)
        except (TypeError, ValueError):
            timeout = 300
        now = time.time()
        changed = False
        for approval in record.approvals:
            if (
                approval.get("status") == "pending"
                and now - float(approval.get("requested_at") or now) > timeout
            ):
                approval["status"] = "expired"
                approval["resolved_at"] = now
                changed = True
        if changed:
            self._persist(record)

    def integrate(self, agent_id: str) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        if record.integration_status not in ("pending", "conflict") or not record.staging_workspace:
            return record.snapshot()
        project = record.project_workspace
        if not project:
            raise SubagentError("No project workspace is available for integration.")
        result = self.sandbox_manager().integrate(
            agent_id, record.staging_workspace, project,
            expected_files=[*record.files_modified, *record.artifacts.get("conflicts", [])],
        )
        if result.error:
            record.artifacts["error"] = result.error
        else:
            record.artifacts = result.snapshot()
            record.files_modified = list(result.files)
        if result.error:
            # A failed transfer is neither approved nor discarded: keep the
            # staging workspace so the user can retry or reject it.
            record.integration_status = "pending"
            record.blockers.append("integration failed: " + result.error)
            message_type = "integration_failed"
            payload = result.error
        elif result.conflicts or result.skipped:
            record.integration_status = "conflict"
            if result.conflicts:
                record.blockers.append(
                    "integration conflicts: " + ", ".join(result.conflicts)
                )
            if result.skipped:
                record.blockers.append(
                    "integration skipped: " + ", ".join(result.skipped)
                )
            message_type = "integration_conflict"
            payload = ", ".join(result.conflicts or result.skipped)
        else:
            record.integration_status = "approved"
            record.staging_workspace = ""
            message_type = "integration_approved"
            payload = ", ".join(result.files) or "no files"
        record.add_message(
            sender="user",
            recipient=agent_id,
            message_type=message_type,
            payload=payload,
        )
        self._persist(record)
        return record.snapshot()

    def reject(self, agent_id: str) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        if not record.staging_workspace or record.integration_status not in ("pending", "conflict"):
            raise SubagentError("This task has no staged changes to discard.")
        self.sandbox_manager().discard(agent_id)
        record.integration_status = "rejected"
        record.staging_workspace = ""
        record.add_message(
            sender="user",
            recipient=agent_id,
            message_type="integration_rejected",
            payload="staged changes discarded",
        )
        self._persist(record)
        return record.snapshot()

    async def send_instruction(self, agent_id: str, text: str) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        if record.status in TERMINAL:
            return {"error": "This agent is no longer running."}
        instruction = str(text or "").strip()
        record.pending_instructions.append(instruction)
        record.add_message(
            sender="orchestrator",
            recipient=record.agent_id,
            message_type="instruction",
            payload=instruction,
        )
        self._persist(record)
        await self.emit(self.event("subagent_updated", record))
        return record.snapshot()

    # -- reads -------------------------------------------------------------

    def get(self, agent_id: str) -> Optional[dict]:
        record = self.records.get(agent_id)
        if record is None:
            return None
        self._expire_approvals(record)
        return record.snapshot()

    def list(self) -> List[dict]:
        records = sorted(self.records.values(), key=lambda r: r.created_at, reverse=True)
        for record in records:
            self._expire_approvals(record)
        return [record.snapshot() for record in records]

    def overview(self) -> dict:
        records = list(self.records.values())
        counts = {status.value: 0 for status in AgentStatus}
        for record in records:
            counts[record.status] = counts.get(record.status, 0) + 1
        return {
            "total": len(records),
            "running": counts[AgentStatus.RUNNING.value],
            "starting": counts[AgentStatus.INITIALIZING.value],
            "blocked": counts[AgentStatus.BLOCKED.value],
            "queued": sum(
                record.status == AgentStatus.PENDING.value and not record.waiting_on
                for record in records
            ),
            "waiting": sum(
                record.status not in TERMINAL and bool(record.waiting_on) for record in records
            ),
            "completed": counts.get(AgentStatus.COMPLETED.value, 0),
            "failed": counts.get(AgentStatus.FAILED.value, 0),
            "cancelled": counts.get(AgentStatus.CANCELLED.value, 0),
            "interrupted": counts.get(AgentStatus.INTERRUPTED.value, 0),
            "total_tokens": sum(
                sum(record.token_usage.values()) for record in records
            ),
            "estimated_tokens": sum(r.estimated_tokens for r in records),
            "model_calls": sum(r.model_calls for r in records),
            "model_failures": sum(r.model_failures for r in records),
            "model_wait_ms": round(sum(r.model_wait_ms for r in records), 3),
            "total_tool_calls": sum(record.tool_calls_used for record in records),
            "global_tokens": global_budget_snapshot(),
            "counts": counts,
        }

# ---------------------------------------------------------------------------
# Session registry
# ---------------------------------------------------------------------------

_MANAGERS: Dict[str, SubagentManager] = {}


def get_or_create_manager(
    session_id: Optional[str],
    parent: Optional[ParentContext] = None,
    limits: Optional[SubagentLimits] = None,
    *,
    persist: bool = False,
) -> SubagentManager:
    key = str(session_id or "")
    incognito = bool(parent is not None and getattr(parent, "incognito", False))
    manager = _MANAGERS.get(key)
    if manager is None:
        effective_persist = bool(persist) and not incognito
        manager = SubagentManager(
            key, limits=limits or configured_limits(), persist=effective_persist,
        )
        _MANAGERS[key] = manager
        if parent is not None:
            manager.set_parent(parent)
        if effective_persist:
            _restore_records(manager)
    else:
        if parent is not None:
            manager.set_parent(parent)
        if incognito:
            manager.persist = False
    return manager


def _restore_records(manager: SubagentManager) -> None:
    """Load persisted records; mark anything non-terminal as interrupted."""
    try:
        snapshots = store.load_session(manager.session_id)
    except Exception:
        logger.debug("subagent restore failed", exc_info=True)
        return
    highest = 0
    for snapshot in snapshots:
        try:
            record = AgentRecord.from_snapshot(snapshot)
        except Exception:
            continue
        if not record.agent_id:
            continue
        # Restart must not silently expand either the original task budget
        # or stricter limits applied by the administrator since the crash.
        for field in ("max_tokens", "max_rounds", "max_tool_calls", "max_seconds"):
            setattr(record, field, min(getattr(record, field), getattr(manager.limits, field)))
        if record.status not in TERMINAL:
            record.status = AgentStatus.INTERRUPTED.value
            record.errors.append("server restarted while running")
            record.finished_at = time.time()
        manager.records[record.agent_id] = record
        try:
            highest = max(highest, int(record.agent_id.lstrip("a") or 0))
        except ValueError:
            pass
    manager._next_id = max(manager._next_id, highest + 1)


def get_manager(session_id: Optional[str]) -> Optional[SubagentManager]:
    return _MANAGERS.get(str(session_id or ""))


def forget_session(session_id: Optional[str] = None) -> None:
    from src.subagents import plans as plans_mod

    if session_id is None:
        keys = set(_MANAGERS)
        try:
            keys.update(str(key) for key in store.load_all())
        except Exception:
            logger.debug("subagent store list failed", exc_info=True)
        try:
            keys.update(
                str(plan.get("session_id"))
                for plan in store.load_plans()
                if isinstance(plan, dict) and plan.get("session_id")
            )
        except Exception:
            logger.debug("subagent plan list failed", exc_info=True)
        keys.update(
            str(plan.session_id)
            for plan in list(plans_mod._PLANS.values())
            if plan.session_id
        )
    else:
        keys = {str(session_id)}

    for key in keys:
        manager = _MANAGERS.pop(key, None)
        if manager is not None:
            manager.closed = True
            manager.deleted = True
            for task in list(manager.tasks.values()):
                if not task.done():
                    task.cancel()
        from src.subagents.sandbox.manager import discard_session_storage
        discard_session_storage(key)
        try:
            store.delete_session(key)
        except Exception:
            logger.debug("subagent store delete failed", exc_info=True)
        try:
            plans_mod.forget_session(key)
        except Exception:
            logger.debug("subagent plan delete failed", exc_info=True)
    if session_id is None:
        try:
            plans_mod.forget_all()
        except Exception:
            logger.debug("subagent all plans delete failed", exc_info=True)


async def shutdown_all() -> None:
    """Cancel and drain every manager (process shutdown)."""
    managers = list(_MANAGERS.values())
    _MANAGERS.clear()
    tasks = []
    for manager in managers:
        manager.closed = True
        for task in list(manager.tasks.values()):
            if not task.done():
                task.cancel()
                tasks.append(task)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    for manager in managers:
        for record in manager.records.values():
            if record.incognito and record.staging_workspace:
                manager.sandbox_manager().discard(record.agent_id)


def reset_for_tests() -> None:
    for manager in list(_MANAGERS.values()):
        for task in list(manager.tasks.values()):
            if not task.done():
                task.cancel()
    _MANAGERS.clear()
    _GLOBAL_SEMS.clear()
    _GLOBAL_TOKENS.update(used=0, reserved=0)
