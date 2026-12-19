"""Regression checks for detached stream ordering and durable compaction."""
import asyncio
from types import SimpleNamespace

import pytest

from core.models import ChatMessage
from src import agent_runs as runs
from src import context_compactor as cc


@pytest.mark.asyncio
async def test_third_run_waits_for_first_cleanup_and_closes_middle_subscriber():
    started, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    order = []

    async def stream(number):
        order.append(number)
        if number == 1:
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                closing.set()
                await release.wait()
                order.append("saved")
        yield str(number)

    session = "rapid-replacement"
    first = runs.start(session, stream(1))
    await asyncio.wait_for(started.wait(), 1)
    middle = runs.start(session, stream(2))
    await asyncio.wait_for(closing.wait(), 1)
    listener = asyncio.create_task(anext(runs.subscribe(session), None))
    await asyncio.sleep(0)
    last = runs.start(session, stream(3))
    try:
        await asyncio.wait_for(asyncio.gather(middle.task, return_exceptions=True), 1)
        assert middle.status == "stopped"
        assert await asyncio.wait_for(listener, 1) is None
        assert order == [1]
    finally:
        release.set()
        listener.cancel()
        await asyncio.wait_for(asyncio.gather(first.task, last.task), 1)
    assert order == [1, "saved", 3]
    assert [chunk async for chunk in runs.subscribe(session)] == ["3"]


@pytest.mark.asyncio
async def test_stop_before_first_tick_clears_running_status():
    async def stream():
        yield "unexpected"

    run = runs.start("cancel-early", stream())
    assert runs.stop("cancel-early")
    await asyncio.gather(run.task, return_exceptions=True)
    assert runs.get_status("cancel-early") == "stopped"
    assert not run.buffer


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", ["interleaved", "preface", "slash", "changed"])
async def test_compaction_replaces_only_matching_conversation(monkeypatch, extra):
    history = [ChatMessage("user", str(i)) for i in range(8)]
    if extra == "interleaved":
        history.insert(5, ChatMessage("system", "instruction"))
    if extra == "slash":
        history.insert(1, ChatMessage("assistant", "setup", {"source": "slash"}))
    session = SimpleNamespace(history=history)
    prompt = [m.to_dict() for m in history if not (m.metadata or {}).get("source")]
    if extra == "preface":
        prompt.insert(0, {"role": "system", "content": "transient"})

    async def summarize(*args, **kwargs):
        if extra == "changed":
            history[0].content = "edited"
        return "summary"

    monkeypatch.setattr(cc, "get_context_length", lambda *a: 1)
    monkeypatch.setattr(cc, "resolve_endpoint", lambda *a, **kw: (None, None, None))
    monkeypatch.setattr(cc, "llm_call_async", summarize)
    await cc.maybe_compact(session, "fixture", "fixture", prompt)
    if extra == "changed":
        assert session.history is history
        assert history[0].content == "edited"
        return
    assert [m.content for m in session.history if m.role == "user"] == list("4567")
    assert sum(bool((m.metadata or {}).get("compacted")) for m in session.history) == 1
    assert any(m.content == "setup" for m in session.history) == (extra == "slash")
    assert any(m.content == "instruction" for m in session.history) == (extra == "interleaved")


@pytest.mark.asyncio
async def test_rejected_history_transaction_preserves_memory(monkeypatch):
    history = [ChatMessage("user", str(i)) for i in range(8)]
    session = SimpleNamespace(id="rollback", history=history)
    writes = []

    def reject(session_id, messages):
        writes.append(session_id)
        return False

    async def summarize(*args, **kwargs):
        return "summary"

    manager = SimpleNamespace(replace_messages=reject)
    monkeypatch.setattr("core.models.get_session_manager_instance", lambda: manager)
    monkeypatch.setattr(cc, "get_context_length", lambda *a: 1)
    monkeypatch.setattr(cc, "resolve_endpoint", lambda *a, **kw: (None, None, None))
    monkeypatch.setattr(cc, "llm_call_async", summarize)
    await cc.maybe_compact(session, "fixture", "fixture", [m.to_dict() for m in history])
    assert writes == ["rollback"]
    assert session.history is history
