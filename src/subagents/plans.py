"""Task plans proposed by the orchestrator before agents are spawned.

A plan is a real, session-scoped object: the orchestrator proposes it, the user
edits/approves/rejects it in the Agents panel, and approval spawns the agents.
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from src.subagents import store


@dataclass
class PlanTask:
    id: str
    title: str
    role: str = "research"
    task: str = ""
    depends_on: List[str] = field(default_factory=list)
    on_failure: str = "skip"
    read_only: Optional[bool] = None
    max_tokens: Optional[int] = None
    max_seconds: Optional[float] = None
    status: str = "pending"
    agent_id: str = ""

    def snapshot(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "role": self.role,
            "task": self.task,
            "depends_on": list(self.depends_on),
            "on_failure": self.on_failure,
            "read_only": self.read_only,
            "max_tokens": self.max_tokens,
            "max_seconds": self.max_seconds,
            "status": self.status,
            "agent_id": self.agent_id,
        }

    @classmethod
    def from_snapshot(cls, data: dict) -> "PlanTask":
        return cls(
            id=str(data.get("id") or ""),
            title=str(data.get("title") or ""),
            role=str(data.get("role") or "research"),
            task=str(data.get("task") or ""),
            depends_on=[str(dep) for dep in (data.get("depends_on") or [])],
            on_failure=str(data.get("on_failure") or "skip"),
            read_only=data.get("read_only") if isinstance(data.get("read_only"), bool) else None,
            max_tokens=data.get("max_tokens") if isinstance(data.get("max_tokens"), int) else None,
            max_seconds=data.get("max_seconds") if isinstance(data.get("max_seconds"), (int, float)) else None,
            status=str(data.get("status") or "pending"),
            agent_id=str(data.get("agent_id") or ""),
        )


@dataclass
class Plan:
    plan_id: str
    session_id: str
    owner: str
    title: str
    tasks: List[PlanTask]
    status: str = "proposed"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    persistent: bool = True

    def snapshot(self) -> dict:
        return {
            "plan_id": self.plan_id,
            "session_id": self.session_id,
            "owner": self.owner,
            "title": self.title,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "tasks": [task.snapshot() for task in self.tasks],
        }

    @classmethod
    def from_snapshot(cls, data: dict) -> "Plan":
        return cls(
            plan_id=str(data.get("plan_id") or ""),
            session_id=str(data.get("session_id") or ""),
            owner=str(data.get("owner") or ""),
            title=str(data.get("title") or ""),
            tasks=[PlanTask.from_snapshot(task) for task in (data.get("tasks") or [])],
            status=str(data.get("status") or "proposed"),
            created_at=float(data.get("created_at") or time.time()),
            updated_at=float(data.get("updated_at") or time.time()),
        )


_PLANS: Dict[str, Plan] = {}
_LOCK = threading.RLock()
_LOADED = False


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        for data in store.load_plans():
            plan = Plan.from_snapshot(data)
            if plan.plan_id:
                _PLANS.setdefault(plan.plan_id, plan)
    except Exception:
        pass


def _save_plan(plan: Plan) -> None:
    if not plan.persistent:
        return
    store.save_plan(plan.snapshot())


def create_plan(
    session_id: str,
    owner: str,
    title: str,
    tasks: List[PlanTask],
    *,
    persist: bool = True,
) -> Plan:
    _load()
    plan = Plan(
        plan_id=uuid.uuid4().hex,
        session_id=str(session_id or ""),
        owner=str(owner or ""),
        title=str(title or "Task plan"),
        tasks=tasks,
        persistent=bool(persist),
    )
    with _LOCK:
        _PLANS[plan.plan_id] = plan
        _save_plan(plan)
    return plan


def get_plan(plan_id: str) -> Optional[Plan]:
    _load()
    with _LOCK:
        return _PLANS.get(str(plan_id))


def latest_plan(session_id: str, owner: Optional[str] = None) -> Optional[Plan]:
    _load()
    with _LOCK:
        plans = [
            plan for plan in _PLANS.values()
            if plan.session_id == str(session_id)
            and (owner is None or plan.owner == owner)
        ]
    return max(plans, key=lambda plan: plan.created_at) if plans else None


def update_plan(plan_id: str, tasks: List[PlanTask], title: Optional[str] = None) -> Optional[Plan]:
    plan = get_plan(plan_id)
    if plan is None or plan.status != "proposed":
        return None
    plan.tasks = tasks
    if title:
        plan.title = title
    plan.updated_at = time.time()
    _save_plan(plan)
    return plan


def mark_approved(plan_id: str, task_agent_ids: Dict[str, str]) -> Optional[Plan]:
    plan = get_plan(plan_id)
    if plan is None:
        return None
    plan.status = "running"
    plan.updated_at = time.time()
    for task in plan.tasks:
        task.status = "running"
        task.agent_id = task_agent_ids.get(task.id, "")
    _save_plan(plan)
    return plan


def reject_plan(plan_id: str) -> Optional[Plan]:
    plan = get_plan(plan_id)
    if plan is None or plan.status != "proposed":
        return None
    plan.status = "rejected"
    plan.updated_at = time.time()
    _save_plan(plan)
    return plan


def forget_session(session_id: str) -> None:
    with _LOCK:
        for plan_id, plan in list(_PLANS.items()):
            if plan.session_id == str(session_id):
                _PLANS.pop(plan_id, None)
    store.delete_session_plans(session_id)


def forget_all() -> None:
    with _LOCK:
        session_ids = {
            plan.session_id for plan in _PLANS.values() if plan.session_id
        }
        _PLANS.clear()
    try:
        session_ids.update(
            str(plan.get("session_id"))
            for plan in store.load_plans()
            if isinstance(plan, dict) and plan.get("session_id")
        )
    except Exception:
        pass
    for session_id in session_ids:
        store.delete_session_plans(session_id)


def reset_for_tests() -> None:
    global _LOADED
    with _LOCK:
        _PLANS.clear()
        _LOADED = False
