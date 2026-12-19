"""Lifecycle records for subagents.

The record is the single source of truth the orchestrator, the UI, and the
tests read. It is deliberately plain data so it can be snapshotted without
touching the execution loop.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|authorization)\b\s*[:=]\s*\S+"
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_KEY_RE = re.compile(r"\b(?:sk|ghp|gho|ghs|ghu|AKIA)[A-Za-z0-9_-]{10,}\b")


def redact_secrets(text: str) -> str:
    """Best-effort redaction for values that must not reach logs or the UI."""
    value = str(text or "")
    value = _SECRET_RE.sub(r"\1=<redacted>", value)
    value = _BEARER_RE.sub("Bearer <redacted>", value)
    value = _KEY_RE.sub("<redacted>", value)
    return value


class SubagentError(RuntimeError):
    """Raised when a subagent cannot be admitted or controlled."""


class SubagentTimeout(SubagentError):
    """Raised when an agent or dependency deadline is reached."""


RECEIPT_FIELDS = (
    "agent_id", "name", "role", "task", "status", "integration_status",
    "waiting_on", "pause_requested", "created_at",
)


class AgentStatus(str, Enum):
    PENDING = "pending"
    INITIALIZING = "initializing"
    RUNNING = "running"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    TIMED_OUT = "timed_out"


TERMINAL = frozenset({
    AgentStatus.COMPLETED.value,
    AgentStatus.FAILED.value,
    AgentStatus.CANCELLED.value,
    AgentStatus.INTERRUPTED.value,
    AgentStatus.TIMED_OUT.value,
})

MAX_LOG_ENTRIES = 80
MAX_TOOL_ENTRIES = 60
MAX_TEXT_CHARS = 8_000


@dataclass
class AgentRecord:
    agent_id: str
    name: str
    role: str
    task: str
    task_id: str = ""
    parent_agent_id: str = "orchestrator"
    trace_id: str = ""
    owner: str = ""
    instructions: str = ""
    context: str = ""
    profile: str = ""
    allowed_tools: frozenset = frozenset()
    read_only: bool = True
    model: str = ""
    status: str = AgentStatus.PENDING.value
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    duration_seconds: Optional[float] = None
    output: str = ""
    summary: str = ""
    work_completed: str = ""
    findings: List[str] = field(default_factory=list)
    files_modified: List[str] = field(default_factory=list)
    claimed_files: List[str] = field(default_factory=list)
    recommendations: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    blockers: List[str] = field(default_factory=list)
    remaining_work: List[str] = field(default_factory=list)
    logs: List[dict] = field(default_factory=list)
    tool_calls: List[dict] = field(default_factory=list)
    token_usage: Dict[str, int] = field(default_factory=dict)
    model_used: str = ""
    retries: int = 0
    allow_destructive: bool = False
    depends_on: List[str] = field(default_factory=list)
    waiting_on: List[str] = field(default_factory=list)
    on_failure: str = "skip"
    sandbox_id: str = ""
    sandbox_provider: str = ""
    sandbox_status: str = ""
    sandbox_workspace: str = ""
    sandbox_limits: Dict = field(default_factory=dict)
    network: str = ""
    validation_command: str = ""
    artifacts: Dict = field(default_factory=dict)
    integration_status: str = "not_applicable"
    staging_workspace: str = ""
    project_workspace: str = ""
    incognito: bool = False
    approvals: List[dict] = field(default_factory=list)
    pause_requested: bool = False
    messages: List[dict] = field(default_factory=list)
    cost_usd: float = 0.0
    validation: Dict = field(default_factory=dict)
    cancel_requested: bool = False
    pending_instructions: List[str] = field(default_factory=list)
    read_hashes: Dict[str, str] = field(default_factory=dict, repr=False)
    max_rounds: int = 20
    max_tool_calls: int = 40
    max_tokens: int = 400_000
    max_seconds: float = 180.0
    rounds_used: int = 0
    tool_calls_used: int = 0
    token_units: int = 0
    # Cumulative across retries, like token_usage. Estimates never enter billing totals.
    estimated_tokens: int = 0
    model_calls: int = 0
    model_failures: int = 0
    model_wait_ms: float = 0.0
    pending_action: str = ""

    @classmethod
    def from_snapshot(cls, data: dict) -> "AgentRecord":
        """Rebuild a record from a persisted snapshot (restart recovery)."""
        return cls(
            agent_id=str(data.get("agent_id") or ""),
            task_id=str(data.get("task_id") or ""),
            parent_agent_id=str(data.get("parent_agent_id") or "orchestrator"),
            trace_id=str(data.get("trace_id") or ""),
            owner=str(data.get("owner") or ""),
            name=str(data.get("name") or ""),
            role=str(data.get("role") or ""),
            task=str(data.get("task") or ""),
            instructions=str(data.get("instructions") or ""),
            context=str(data.get("context") or ""),
            profile=str(data.get("profile") or ""),
            allowed_tools=frozenset(data.get("tools") or ()),
            read_only=bool(data.get("read_only", True)),
            model=str(data.get("model") or ""),
            status=str(data.get("status") or AgentStatus.PENDING.value),
            created_at=float(data.get("created_at") or time.time()),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            duration_seconds=data.get("duration_seconds"),
            output=str(data.get("output") or ""),
            summary=str(data.get("summary") or ""),
            work_completed=str(data.get("work_completed") or ""),
            findings=list(data.get("findings") or []),
            files_modified=list(data.get("files_modified") or []),
            claimed_files=list(data.get("claimed_files") or []),
            recommendations=list(data.get("recommendations") or []),
            errors=list(data.get("errors") or []),
            blockers=list(data.get("blockers") or []),
            remaining_work=list(data.get("remaining_work") or []),
            logs=list(data.get("logs") or []),
            tool_calls=list(data.get("tool_calls") or []),
            token_usage=dict(data.get("token_usage") or {}),
            model_used=str(data.get("model_used") or ""),
            retries=int(data.get("retries") or 0),
            allow_destructive=bool(data.get("allow_destructive", False)),
            depends_on=list(data.get("depends_on") or []),
            waiting_on=list(data.get("waiting_on") or []),
            on_failure=str(data.get("on_failure") or "skip"),
            sandbox_id=str(data.get("sandbox_id") or ""),
            sandbox_provider=str(data.get("sandbox_provider") or ""),
            sandbox_status=str(data.get("sandbox_status") or ""),
            sandbox_workspace=str(data.get("sandbox_workspace") or ""),
            sandbox_limits=dict(data.get("sandbox_limits") or {}),
            network=str(data.get("network") or ""),
            validation_command=str(data.get("validation_command") or ""),
            artifacts=dict(data.get("artifacts") or {}),
            integration_status=str(data.get("integration_status") or "not_applicable"),
            staging_workspace=str(data.get("staging_workspace") or ""),
            project_workspace=str(data.get("project_workspace") or ""),
            incognito=bool(data.get("incognito", False)),
            approvals=list(data.get("approvals") or []),
            pause_requested=bool(data.get("pause_requested", False)),
            messages=list(data.get("messages") or []),
            cost_usd=float(data.get("cost_usd") or 0.0),
            validation=dict(data.get("validation") or {}),
            max_tokens=int(data.get("max_tokens", cls.max_tokens)),
            max_seconds=float(data.get("max_seconds", cls.max_seconds)),
            max_tool_calls=int(data.get("max_tool_calls", cls.max_tool_calls)),
            max_rounds=int(data.get("max_rounds", cls.max_rounds)),
            pending_action=str(data.get("pending_action") or ""),
            rounds_used=int(data.get("rounds_used") or 0),
            tool_calls_used=int(data.get("tool_calls_used") or 0),
            token_units=int(data.get("token_units") or 0),
            estimated_tokens=int(data.get("estimated_tokens") or 0),
            model_calls=int(data.get("model_calls") or 0),
            model_failures=int(data.get("model_failures") or 0),
            model_wait_ms=float(data.get("model_wait_ms") or 0),
        )

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        self.status = AgentStatus.RUNNING.value
        self.started_at = time.time()

    def finish(self, status: str, *, error: str = "") -> None:
        if self.status in TERMINAL:
            return
        self.status = status
        self.finished_at = time.time()
        if self.started_at:
            self.duration_seconds = round(self.finished_at - self.started_at, 3)
        if error:
            self.errors.append(error[:1_000])

    def add_log(self, kind: str, text: str) -> None:
        self.logs.append({
            "at": round(time.time(), 3),
            "kind": kind,
            "text": redact_secrets(str(text))[:2_000],
        })
        if len(self.logs) > MAX_LOG_ENTRIES:
            del self.logs[: len(self.logs) - MAX_LOG_ENTRIES]

    def add_tool_call(self, tool: str, command: str, output: str, exit_code: Optional[int]) -> None:
        self.tool_calls.append({
            "tool": tool,
            "command": redact_secrets(str(command or ""))[:1_000],
            "output": redact_secrets(str(output or ""))[:2_000],
            "exit_code": exit_code,
        })
        if len(self.tool_calls) > MAX_TOOL_ENTRIES:
            del self.tool_calls[: len(self.tool_calls) - MAX_TOOL_ENTRIES]

    def add_message(
        self,
        *,
        sender: str,
        recipient: str,
        message_type: str,
        payload: str,
        correlation_id: str = "",
    ) -> None:
        self.messages.append({
            "sender": sender,
            "recipient": recipient,
            "task_id": self.task_id or self.agent_id,
            "type": message_type,
            "timestamp": time.time(),
            "payload": redact_secrets(str(payload))[:2_000],
            "correlation_id": correlation_id,
        })
        if len(self.messages) > 100:
            del self.messages[: len(self.messages) - 100]

    def request_approval(self, action: str, reason: str = "") -> None:
        self.approvals.append({
            "action": str(action)[:500],
            "status": "pending",
            "requested_at": time.time(),
            "resolved_at": None,
            "reason": str(reason)[:500],
        })
        self.add_message(
            sender=self.agent_id,
            recipient="orchestrator",
            message_type="approval_request",
            payload=action,
        )

    def resolve_approvals(self, status: str, reason: str = "") -> None:
        now = time.time()
        for approval in self.approvals:
            if approval.get("status") == "pending":
                approval["status"] = status
                approval["resolved_at"] = now
                approval["reason"] = str(reason)[:500]

    def add_usage(self, usage: Optional[dict]) -> None:
        usage = usage or {}
        inputs = usage.get("input_tokens", usage.get("prompt_tokens"))
        outputs = usage.get("output_tokens", usage.get("completion_tokens"))
        if isinstance(inputs, int) and inputs >= 0:
            self.token_usage["input_tokens"] = self.token_usage.get("input_tokens", 0) + inputs
        if isinstance(outputs, int) and outputs >= 0:
            self.token_usage["output_tokens"] = self.token_usage.get("output_tokens", 0) + outputs
        if usage.get("model"):
            self.model_used = str(usage["model"])

    def take_instructions(self) -> List[str]:
        pending = list(self.pending_instructions)
        self.pending_instructions.clear()
        return pending

    def remaining_seconds(self) -> float:
        if not self.started_at:
            return self.max_seconds
        return max(0.0, self.started_at + self.max_seconds - time.time())

    def card_snapshot(self) -> dict:
        """Compact snapshot for SSE events; the panel fetches the full record."""
        snap = self.snapshot()
        snap.pop("logs", None)
        snap.pop("tool_calls", None)
        snap.pop("output", None)
        return snap

    def snapshot(self) -> dict:
        return {
            "agent_id": self.agent_id,
            "task_id": self.task_id,
            "parent_agent_id": self.parent_agent_id,
            "trace_id": self.trace_id,
            "owner": self.owner,
            "name": self.name,
            "role": self.role,
            "task": self.task,
            "instructions": self.instructions,
            "context": self.context,
            "profile": self.profile,
            "tools": sorted(self.allowed_tools),
            "read_only": self.read_only,
            "model": self.model,
            "model_used": self.model_used,
            "status": self.status,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_seconds": self.duration_seconds,
            "output": self.output[:MAX_TEXT_CHARS],
            "summary": self.summary,
            "work_completed": self.work_completed,
            "findings": list(self.findings),
            "files_modified": list(self.files_modified),
            "claimed_files": list(self.claimed_files),
            "verification": {
                "files_modified_verified": list(self.files_modified),
                "files_claimed_unverified": list(self.claimed_files),
                "tool_calls_recorded": len(self.tool_calls),
            },
            "recommendations": list(self.recommendations),
            "errors": list(self.errors),
            "blockers": list(self.blockers),
            "remaining_work": list(self.remaining_work),
            "logs": list(self.logs),
            "tool_calls": list(self.tool_calls),
            "token_usage": dict(self.token_usage),
            "token_units": self.token_units,
            "estimated_tokens": self.estimated_tokens,
            "model_calls": self.model_calls,
            "model_failures": self.model_failures,
            "model_wait_ms": round(self.model_wait_ms, 3),
            "pending_action": self.pending_action,
            "rounds_used": self.rounds_used,
            "tool_calls_used": self.tool_calls_used,
            "max_rounds": self.max_rounds,
            "max_tool_calls": self.max_tool_calls,
            "max_tokens": self.max_tokens,
            "max_seconds": self.max_seconds,
            "retries": self.retries,
            "allow_destructive": self.allow_destructive,
            "depends_on": list(self.depends_on),
            "waiting_on": list(self.waiting_on),
            "on_failure": self.on_failure,
            "sandbox_id": self.sandbox_id,
            "sandbox_provider": self.sandbox_provider,
            "sandbox_status": self.sandbox_status,
            "sandbox_workspace": self.sandbox_workspace,
            "sandbox_limits": dict(self.sandbox_limits),
            "network": self.network,
            "validation_command": self.validation_command,
            "artifacts": dict(self.artifacts),
            "integration_status": self.integration_status,
            "staging_workspace": self.staging_workspace,
            "project_workspace": self.project_workspace,
            "incognito": self.incognito,
            "approvals": list(self.approvals),
            "pause_requested": self.pause_requested,
            "messages": list(self.messages),
            "cost_usd": self.cost_usd,
            "validation": dict(self.validation),
            "pending_instructions": list(self.pending_instructions),
        }
