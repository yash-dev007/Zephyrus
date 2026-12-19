"""Detached agent-run manager.

Keeps an agent/chat stream running server-side after the SSE client disconnects
(tab close, navigate away, refresh). The streaming generator is drained by a
background asyncio task into a per-session replay buffer; SSE clients SUBSCRIBE
to that bounded buffer (replay from the start if retained, then live). Closing the SSE only drops
the subscriber — the drain task keeps going.

The wrapped generator already persists the assistant message to the session on
completion, so reopening the session shows the finished result even if nobody
was connected when it finished. Reconnecting mid-run replays the buffer + streams
live (pick up where it is).

Durability scope: in-memory, survives as long as the server process runs (tab
close / navigation / refresh). It does NOT survive a server restart.
"""
import asyncio
import json
import logging
import os
from collections import Counter
from typing import AsyncGenerator, Dict, Optional

from src.turn_budget import TurnBudget, current_budget

logger = logging.getLogger(__name__)


def _positive_limit(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
        if 0 < value <= 2**31 - 1:
            return value
    except ValueError:
        pass
    logger.warning("Invalid %s, using %d", name, default)
    return default


_MAX_BYTES = _positive_limit("ZEPHYRUS_REPLAY_BYTES", 8 * 1024 * 1024)
_MAX_EVENTS = _positive_limit("ZEPHYRUS_REPLAY_EVENTS", 32768)
_MAX_SECONDS = _positive_limit("ZEPHYRUS_RUN_TIMEOUT_SECONDS", 3600)
_MAX_TOKENS = _positive_limit("ZEPHYRUS_RUN_TOKEN_LIMIT", 2_000_000)
_COUNTS = Counter(started=0, done=0, stopped=0, error=0, timed_out=0,
                  events=0, evicted_events=0, replay_gaps=0)


class _Run:
    def __init__(self, lock: asyncio.Lock) -> None:
        self.lock = lock
        self.budget = TurnBudget(_MAX_TOKENS)
        self.buffer: dict[int, tuple[str, int]] = {}
        self.first_seq = self.next_seq = self.buffer_bytes = 0
        self.subscribers: set[asyncio.Event] = set()
        self.status: str = "running"    # running | done | error | stopped
        self.task: Optional[asyncio.Task] = None
        self.evict_task: Optional[asyncio.Task] = None


_RUNS: Dict[str, _Run] = {}

# How long a FINISHED run (and its retained replay window) is retained after the
# last subscriber disconnects, so a reconnect within the window can still
# replay the result. After this, the run is evicted to bound memory — without
# it, every session that ever streamed kept its entire event log forever.
_EVICT_GRACE_S = 180


def runtime_metrics() -> dict:
    """Aggregate on the event loop. Never expose session IDs or stream content."""
    runs = list(_RUNS.values())
    return {
        "counters": dict(_COUNTS),
        "active": sum(r.status == "running" for r in runs),
        "retained_runs": len(runs),
        "subscribers": sum(len(r.subscribers) for r in runs),
        "buffered_bytes": sum(r.buffer_bytes for r in runs),
        "buffered_events": sum(len(r.buffer) for r in runs),
        "retained_turn_budgets": {
            field: sum(getattr(r.budget, field) for r in runs)
            for field in ("attempts", "denied", "reported", "estimated", "reserved")
        },
        "limits": {"tokens_per_run": _MAX_TOKENS, "bytes_per_run": _MAX_BYTES, "events_per_run": _MAX_EVENTS,
                   "seconds_per_run": _MAX_SECONDS},
    }


def _publish(run: _Run, ev: str) -> None:
    """Keep one indexed copy. Each subscriber owns only a cursor and wakeup."""
    size = len(ev.encode("utf-8"))
    run.buffer[run.next_seq] = (ev, size)
    run.next_seq += 1
    run.buffer_bytes += size
    _COUNTS["events"] += 1
    while run.buffer_bytes > _MAX_BYTES or len(run.buffer) > _MAX_EVENTS:
        _, removed = run.buffer.pop(run.first_seq)
        run.first_seq += 1
        run.buffer_bytes -= removed
        _COUNTS["evicted_events"] += 1
    for wake in run.subscribers:
        wake.set()


def _schedule_evict(session_id: str) -> None:
    """(Re)arm a grace-period eviction for a terminal run with no subscribers.
    Identity-checked so a run that gets replaced/reused is never evicted by a
    stale timer."""
    run = _RUNS.get(session_id)
    if run is None:
        return
    if run.evict_task and not run.evict_task.done():
        run.evict_task.cancel()

    async def _evict(run_ref: _Run) -> None:
        try:
            await asyncio.sleep(_EVICT_GRACE_S)
        except asyncio.CancelledError:
            return
        cur = _RUNS.get(session_id)
        if cur is run_ref and cur.status != "running" and not cur.subscribers and not cur.lock.locked():
            _RUNS.pop(session_id, None)

    run.evict_task = asyncio.create_task(_evict(run))


def is_active(session_id: str) -> bool:
    r = _RUNS.get(session_id)
    return bool(r and r.status == "running")


def get_status(session_id: str) -> Optional[str]:
    r = _RUNS.get(session_id)
    return r.status if r else None


async def _drain(session_id: str, run: _Run, agen: AsyncGenerator[str, None]) -> None:
    # Every replacement shares the same session lock. Cancelling a queued
    # replacement must not let its successor overtake a still-closing stream.
    async with run.lock:
        token = current_budget.set(run.budget)
        try:
            await _consume(session_id, run, agen)
        finally:
            current_budget.reset(token)


async def _consume(session_id: str, run: _Run, agen: AsyncGenerator[str, None]) -> None:
    deadline = asyncio.timeout(_MAX_SECONDS)
    try:
        async with deadline:
            async for ev in agen:
                _publish(run, ev)
                # A buffered producer may yield without ever awaiting I/O.
                if run.next_seq % 64 == 0:
                    await asyncio.sleep(0)
        if run.status == "running":
            run.status = "done"
    except asyncio.CancelledError:
        run.status = "stopped"
        # Let the wrapped generator's own CancelledError handler run (it saves
        # the partial response to the session).
        try:
            await agen.aclose()
        except Exception as e:
            logger.warning("[agent-run] %s generator close failed during stop", session_id, exc_info=e)
    except Exception as e:
        if deadline.expired():
            _COUNTS["timed_out"] += 1
            status, message = 504, "Agent run exceeded its time limit."
            try:
                await agen.aclose()
            except Exception:
                logger.warning("Timed-out stream cleanup failed", exc_info=True)
        else:
            status, message = 500, "Agent run failed before completion."
            logger.error("[agent-run] %s failed: %s", session_id, e, exc_info=True)
        run.status = "error"
        _publish(
            run,
            "event: error\n"
            f"data: {json.dumps({'error': message, 'status': status})}\n\n",
        )
        _publish(run, "data: [DONE]\n\n")


def _finished(session_id: str, run: _Run) -> None:
    # A done callback also runs for cancellation before the coroutine starts
    # or while it waits for the session lock.
    if run.status == "running":
        run.status = "stopped"
    _COUNTS[run.status] += 1
    for wake in run.subscribers:
        wake.set()
    current = _RUNS.get(session_id)
    if current is not None and current.status != "running" and not current.lock.locked():
        _schedule_evict(session_id)


def start(session_id: str, agen: AsyncGenerator[str, None]) -> _Run:
    """Start a detached run draining `agen` for a session. If a run is already in
    flight for this session (e.g. a rapid double-send), it's cancelled first."""
    prev = _RUNS.get(session_id)
    if prev:
        if prev.task and not prev.task.done():
            if not prev.task.cancelling():
                prev.task.cancel()
        if prev.evict_task and not prev.evict_task.done():
            prev.evict_task.cancel()
    run = _Run(prev.lock if prev else asyncio.Lock())
    _COUNTS["started"] += 1
    _RUNS[session_id] = run
    run.task = asyncio.create_task(_drain(session_id, run, agen))
    run.task.add_done_callback(lambda _: _finished(session_id, run))
    return run


async def subscribe(session_id: str) -> AsyncGenerator[str, None]:
    """Stream a complete prefix or surface a gap, never silently splice output."""
    run = _RUNS.get(session_id)
    if run is None:
        return
    wake = asyncio.Event()
    run.subscribers.add(wake)
    if run.evict_task and not run.evict_task.done():
        run.evict_task.cancel()
    try:
        cursor = 0
        while True:
            if cursor < run.first_seq:
                _COUNTS["replay_gaps"] += 1
                detail = {"status": 409, "code": "replay_gap",
                          "error": "Stream history expired. Reload the conversation after the run finishes."}
                yield f"event: error\ndata: {json.dumps(detail)}\n\n"
                yield "data: [DONE]\n\n"
                return
            if cursor < run.next_seq:
                event, _ = run.buffer[cursor]
                cursor += 1
                yield event
                continue
            if run.status != "running":
                return
            # No await between checking the cursor and clearing the signal.
            wake.clear()
            try:
                await asyncio.wait_for(wake.wait(), timeout=10)
            except asyncio.TimeoutError:
                if run.status == "running":
                    yield ": heartbeat\n\n"
    finally:
        run.subscribers.discard(wake)
        # Last subscriber gone on a finished run — (re)arm eviction so the
        # buffer doesn't linger indefinitely.
        if _RUNS.get(session_id) is run and not run.subscribers and run.status != "running":
            _schedule_evict(session_id)


def stop(session_id: str) -> bool:
    """Cancel an in-flight run (the wrapped generator saves its partial)."""
    run = _RUNS.get(session_id)
    if run and run.task and not run.task.done():
        if not run.task.cancelling():
            run.task.cancel()
        return True
    return False
