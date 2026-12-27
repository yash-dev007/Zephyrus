"""Bounded detached runs, model policy, compaction and cross-session admission."""
import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from routes.harness_routes import setup_harness_routes
from src import agent_runs as runs, context_compactor as cc
from src.subagents import manager as sm
from src.tool_policy import ToolPolicy


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    monkeypatch.setattr(runs, "_RUNS", {})
    monkeypatch.setattr(runs, "_COUNTS", runs._COUNTS.copy())
    monkeypatch.setattr(sm, "_GLOBAL_SEMS", {})


@pytest.mark.asyncio
async def test_slow_client_gets_explicit_gap_while_fast_client_finishes(monkeypatch):
    monkeypatch.setattr(runs, "_MAX_EVENTS", 3)
    publish = asyncio.Queue()

    async def stream():
        for _ in range(50):
            yield await publish.get()

    run = runs.start("private", stream())
    fast = runs.subscribe("private")
    slow = runs.subscribe("private")
    for i in range(50):
        publish.put_nowait(str(i))
        assert await asyncio.wait_for(anext(fast), 1) == str(i)
        if i == 0:
            assert await anext(slow) == "0"
    await run.task
    assert await anext(fast, None) is None
    assert len(run.buffer) == 3
    for sub in (slow, runs.subscribe("private")):
        parts = [chunk async for chunk in sub]
        assert len(parts) == 2 and "replay_gap" in parts[0] and "[DONE]" in parts[1]
    assert not run.subscribers


@pytest.mark.asyncio
async def test_utf8_and_oversized_event(monkeypatch):
    monkeypatch.setattr(runs, "_MAX_BYTES", 7)

    async def stream():
        yield "\u20ac" * 2
        yield "\u20ac"
        yield "x" * 8

    run = runs.start("large", stream())
    await run.task
    assert run.buffer_bytes == 0 and not run.buffer
    assert run.first_seq == 3
    assert "replay_gap" in (await anext(runs.subscribe("large")))


@pytest.mark.asyncio
async def test_wall_deadline_closes_and_signals(monkeypatch):
    monkeypatch.setattr(runs, "_MAX_SECONDS", 0.02)
    closed = asyncio.Event()

    async def stalled():
        try:
            yield "partial"
            await asyncio.Event().wait()
        finally:
            closed.set()

    run = runs.start("deadline", stalled())
    await asyncio.wait_for(run.task, 1)
    assert closed.is_set() and run.status == "error"
    chunks = [part async for part in runs.subscribe("deadline")]
    assert chunks[0] == "partial" and "504" in chunks[1] and "[DONE]" in chunks[2]


@pytest.mark.asyncio
async def test_provider_timeout_is_not_run_deadline():
    async def upstream():
        yield "text"
        raise TimeoutError("private provider details")

    run = runs.start("upstream", upstream())
    await run.task
    data = "".join([part async for part in runs.subscribe("upstream")])
    assert "500" in data and "private" not in data


def test_metrics_admin_only(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = FastAPI()
    app.include_router(setup_harness_routes(MagicMock()))
    with TestClient(app) as client:
        url = "/api/harness/metrics"
        assert client.get(url).status_code == 403
        result = client.get(url, headers={INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN})
        assert result.status_code == 200
        assert result.json()["limits"]["bytes_per_run"] > 0
        assert result.json()["buffered_bytes"] == 0


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "999999999999999"])
def test_invalid_limit_uses_finite_default(monkeypatch, value):
    monkeypatch.setenv("TEST_LIMIT", value)
    assert runs._positive_limit("TEST_LIMIT", 77) == 77


def test_summary_excerpt_preserves_both_ends():
    assert cc._summary_excerpt("a" * 2000) == "a" * 2000
    result = cc._summary_excerpt("start" + "a" * 3000 + "final")
    assert len(result) == 2000 and result.startswith("start") and result.endswith("final")
    assert "middle omitted" in result


@pytest.mark.asyncio
async def test_empty_summary_does_not_destroy_history(monkeypatch):
    async def empty(*args, **kwargs):
        return "  "

    monkeypatch.setattr(cc, "get_context_length", lambda *a: 1)
    monkeypatch.setattr(cc, "resolve_endpoint", lambda *a, **kw: (None, None, None))
    monkeypatch.setattr(cc, "llm_call_async", empty)
    messages = [{"role": "user", "content": str(i)} for i in range(6)]
    session = SimpleNamespace(history=[])
    result, _, changed = await cc.maybe_compact(session, "fixture", "fixture", messages)
    assert result is messages and not changed and not session.history


@pytest.mark.asyncio
async def test_busy_session_does_not_hoard_global_permits(monkeypatch):
    release = asyncio.Event()
    admitted = asyncio.Event()

    async def child(record, profile, parent, manager, emit):
        if manager.session_id == "other":
            admitted.set()
        await release.wait()
        record.finish("completed")

    monkeypatch.setattr(sm, "run_subagent", child)
    limits = sm.SubagentLimits(max_concurrent=1, global_max_concurrent=2)
    busy = sm.SubagentManager("busy", limits)
    other = sm.SubagentManager("other", limits)
    parent = sm.ParentContext(session_id="fixture", workspace=".", owner=None,
                              model="fixture", endpoint_url="fixture", headers={},
                              tool_policy=ToolPolicy())
    for manager, name in [(busy, "first"), (busy, "queued"), (other, "independent")]:
        await manager.spawn(sm.AgentSpec(name=name, role="research", task=name), parent)
    try:
        await asyncio.wait_for(admitted.wait(), 1)
    finally:
        release.set()
        await asyncio.gather(*busy.tasks.values(), *other.tasks.values())


@pytest.mark.asyncio
async def test_direct_no_tools_policy_hides_schemas(monkeypatch):
    from src import agent_loop
    from tests.uncategorized.test_tool_policy import _patch_loop_basics
    _patch_loop_basics(monkeypatch)
    sent = []

    async def stream(candidates, messages, **kwargs):
        sent.append(kwargs.get("tools"))
        yield 'data: {"delta":"ok"}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", stream)
    policy = ToolPolicy(mode="guide_only", block_all_tool_calls=True)
    gen = agent_loop.stream_agent_loop("https://api.openai.com/v1", "gpt-test",
        [{"role": "user", "content": "Explain file reads."}], max_rounds=1,
        relevant_tools={"read_file", "web_search"}, tool_policy=policy)
    _ = [chunk async for chunk in gen]
    assert sent == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize("usage", [
    {},
    {"prompt_tokens": 80, "completion_tokens": 12},
    {"output_tokens": 7},
    {"input_tokens": "invalid", "output_tokens": -1},
])
async def test_model_accounting_distinguishes_estimates(monkeypatch, usage):
    from src.subagents import loop
    monkeypatch.setattr(sm, "_GLOBAL_TOKENS", {"used": 0})

    async def respond(*args, **kwargs):
        return "A final answer.", [], usage

    monkeypatch.setattr(loop, "_collect_model", respond)
    manager = sm.SubagentManager("accounting")
    parent = sm.ParentContext(workspace=".", model="fixture", endpoint_url="fixture",
                              tool_policy=ToolPolicy())
    record = await manager.spawn(sm.AgentSpec("A", "Explain", role="research"), parent)
    await manager.wait([record.agent_id])
    summary = manager.overview()
    assert record.status == "completed"
    assert record.model_calls == summary["model_calls"] == 1
    assert record.model_failures == 0
    assert record.token_units == summary["total_tokens"] + summary["estimated_tokens"]
    assert record.token_units == sm._GLOBAL_TOKENS["used"]
    if "prompt_tokens" in usage:
        assert record.token_units == 92 and not record.estimated_tokens
    else:
        assert record.estimated_tokens > 0
        assert summary["total_tokens"] == (7 if usage == {"output_tokens": 7} else 0)
    restored = sm.AgentRecord.from_snapshot(record.snapshot())
    assert restored.estimated_tokens == record.estimated_tokens and restored.model_calls == 1


@pytest.mark.asyncio
async def test_model_failure_remains_visible_after_retry(monkeypatch):
    from src.subagents import loop
    monkeypatch.setattr(sm, "_GLOBAL_TOKENS", {"used": 0})

    async def fail(*args, **kwargs):
        raise RuntimeError("injected")

    async def recover(*args, **kwargs):
        return "Complete.", [], {"input_tokens": 10, "output_tokens": 5}

    manager = sm.SubagentManager("retry")
    parent = sm.ParentContext(workspace=".", model="fixture", endpoint_url="fixture",
                              tool_policy=ToolPolicy())
    monkeypatch.setattr(loop, "_collect_model", fail)
    record = await manager.spawn(sm.AgentSpec("A", "Explain", role="research"), parent)
    await manager.wait([record.agent_id])
    assert record.status == "failed"
    monkeypatch.setattr(loop, "_collect_model", recover)
    await manager.retry(record.agent_id, parent)
    await manager.wait([record.agent_id])
    assert record.status == "completed"
    assert record.model_calls == 2 and record.model_failures == 1
    assert record.estimated_tokens > 0 and record.token_units == 15
    assert manager.overview()["total_tokens"] == 15
