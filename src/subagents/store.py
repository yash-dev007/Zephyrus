"""Durable subagent records.

A small JSON store beside the other data files. It is deliberately simple:
the orchestrator is single-process, writes are atomic, and a corrupt or
unwritable file degrades to in-memory behaviour instead of breaking a run.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Dict, List

from core.atomic_io import atomic_write_json
from src.constants import SUBAGENTS_PLANS_FILE, SUBAGENTS_STATE_FILE

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_MAX_RECORDS_PER_SESSION = 64


def _load_all() -> dict:
    try:
        with open(SUBAGENTS_STATE_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_all(data: dict) -> None:
    try:
        atomic_write_json(SUBAGENTS_STATE_FILE, data, indent=2)
    except Exception:
        logger.warning("subagent state persist failed", exc_info=True)


def load_session(session_id: str) -> List[dict]:
    with _LOCK:
        records = _load_all().get(str(session_id), [])
        return list(records) if isinstance(records, list) else []


def save_record(session_id: str, snapshot: dict) -> None:
    if not session_id or not snapshot or snapshot.get("incognito") or not snapshot.get("agent_id"):
        return
    with _LOCK:
        data = _load_all()
        records = [
            record for record in data.get(str(session_id), [])
            if isinstance(record, dict) and record.get("agent_id") != snapshot["agent_id"]
        ]
        records.append(snapshot)
        if len(records) > _MAX_RECORDS_PER_SESSION:
            # A pending review may be the only reference to staged work.
            for index, record in enumerate(records):
                if not record.get("staging_workspace"):
                    records.pop(index)
                    break
        data[str(session_id)] = records
        _save_all(data)


def delete_session(session_id: str) -> None:
    with _LOCK:
        data = _load_all()
        if data.pop(str(session_id), None) is not None:
            _save_all(data)


def load_all() -> dict:
    """Return every persisted session's records (for cross-session history)."""
    with _LOCK:
        return _load_all()


def _load_plans() -> list:
    try:
        with open(SUBAGENTS_PLANS_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def load_plans() -> list:
    with _LOCK:
        return _load_plans()


def save_plan(snapshot: dict) -> None:
    if not snapshot or not snapshot.get("plan_id"):
        return
    with _LOCK:
        plans = [
            plan for plan in _load_plans()
            if isinstance(plan, dict) and plan.get("plan_id") != snapshot["plan_id"]
        ]
        plans.append(snapshot)
        try:
            atomic_write_json(SUBAGENTS_PLANS_FILE, plans[-200:], indent=2)
        except Exception:
            logger.warning("subagent plan persist failed", exc_info=True)


def delete_session_plans(session_id: str) -> None:
    with _LOCK:
        plans = [
            plan for plan in _load_plans()
            if isinstance(plan, dict) and plan.get("session_id") != str(session_id)
        ]
        try:
            atomic_write_json(SUBAGENTS_PLANS_FILE, plans, indent=2)
        except Exception:
            logger.warning("subagent plan delete failed", exc_info=True)


def reset_for_tests(path: str | None = None) -> None:
    """Point the store at a test file (or clear the real one)."""
    global SUBAGENTS_STATE_FILE
    if path is not None:
        SUBAGENTS_STATE_FILE = path
    else:
        try:
            os.remove(SUBAGENTS_STATE_FILE)
        except OSError:
            pass
