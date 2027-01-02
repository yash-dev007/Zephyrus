"""Concurrency, interruption and usage contracts for an agent turn."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from src import agent_runs, llm_core
from src.agent.checkpoints import RunCheckpoint
from src.turn_budget import TurnBudget, current_budget
from src.subagents import manager as sm, store


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(sm, "_GLOBAL_TOKENS", {"used": 0})
    monkeypatch.setattr(sm, "_GLOBAL_SEMS", {})
    monkeypatch.setattr(agent_runs, "_RUNS", {})


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, None])
async def test_uncapped_stream_keeps_provider_default(monkeypatch, limit):
    budget = TurnBudget(2_000_000)
    seen = []

    async def provider(*args, **kwargs):
        seen.append((kwargs["max_tokens"], budget.reserved))
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(llm_core, "_stream_llm_inner", provider)
    token = current_budget.set(budget)
    try:
        chunks = [c async for c in llm_core.stream_llm(
            "https://api.openai.com/v1", "one", [{"role": "user", "content": "hi"}],
            max_tokens=limit)]
    finally:
        current_budget.reset(token)
    assert chunks == ["data: [DONE]\n\n"]
    assert seen == [(limit, budget.limit)]
    assert budget.reserved == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("limit", [0, 200])
async def test_failed_stream_closes_before_fallback(monkeypatch, limit):
    budget = TurnBudget(100)
    events = []

    async def provider(url, model, messages, **kwargs):
        events.append(model)
        if model == "primary":
            try:
                yield 'event: error\ndata: {"status":400}\n\n'
            finally:
                events.append("closed")
        else:
            yield 'data: {"delta":"ok"}\n\n'
            yield "data: [DONE]\n\n"

    monkeypatch.setattr(llm_core, "_stream_llm_inner", provider)
    candidates = [("https://api.openai.com/v1", model, {}) for model in ("primary", "backup")]
    token = current_budget.set(budget)
    try:
        chunks = [c async for c in llm_core.stream_llm_with_fallback(
            candidates, [{"role": "user", "content": "hi"}], max_tokens=limit)]
    finally:
        current_budget.reset(token)
    assert events == ["primary", "closed", "backup"]
    assert any('"delta":"ok"' in chunk for chunk in chunks)
    assert budget.reserved == budget.denied == 0
    assert budget.attempts == 2


@pytest.mark.asyncio
async def test_turn_inherited_across_competing_calls(monkeypatch):
    monkeypatch.setattr(agent_runs, "_MAX_TOKENS", 100)
    entered, release = asyncio.Event(), asyncio.Event()
    outputs = []

    async def provider(*args, **kwargs):
        outputs.append(kwargs["max_tokens"])
        entered.set()
        await release.wait()
        yield 'data: {"type":"usage","data":{"input_tokens":11,"output_tokens":9}}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(llm_core, "_stream_llm_inner", provider)

    async def call():
        candidates = [("https://api.openai.com/v1", "one", {}),
                      ("https://api.openai.com/v1", "two", {})]
        return [x async for x in llm_core.stream_llm_with_fallback(
            candidates, [{"role": "user", "content": "hi"}], max_tokens=200)]

    async def parent():
        child = asyncio.create_task(call())
        await asyncio.wait_for(entered.wait(), 2)
        try:
            yield (await call())[0]
        finally:
            release.set()
        await child
        await call()

    run = agent_runs.start("one", parent())
    await asyncio.wait_for(run.task, 4)
    assert run.status == "done"
    assert "turn_budget" in (await anext(agent_runs.subscribe("one")))
    assert outputs == [96, 76]
    assert run.budget.reserved == 0 and run.budget.reported == 40
    assert run.budget.denied == 1 and current_budget.get() is None


@pytest.mark.asyncio
async def test_stream_cancellation_releases_reserved_output(monkeypatch):
    async def upstream(*args, **kwargs):
        yield 'data: {"delta":"hello"}\n\n'
        await asyncio.Event().wait()

    monkeypatch.setattr(llm_core, "_stream_llm_inner", upstream)
    budget = TurnBudget(90)
    token = current_budget.set(budget)
    try:
        stream = llm_core.stream_llm("https://api.openai.com/v1", "test",
                                     [{"role": "user", "content": "hi"}])
        await anext(stream)
        assert budget.reserved == 90
        await stream.aclose()
        assert budget.reserved == 0 and budget.estimated == 6
    finally:
        current_budget.reset(token)


@pytest.mark.asyncio
async def test_nonstream_charges_and_denies_before_transport(monkeypatch):
    budget = TurnBudget(75)
    token = current_budget.set(budget)
    monkeypatch.setattr(llm_core, "_get_cached_response", lambda *a: None)
    monkeypatch.setattr(llm_core, "_set_cached_response", lambda *a: None)
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda *a: False)
    monkeypatch.setattr(llm_core, "_get_http_client", lambda: None)
    calls = []

    def send(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(is_success=True, json=lambda: {
            "choices": [{"message": {"content": "answer"}}],
            "usage": {"prompt_tokens": 19, "completion_tokens": 10}})

    async def async_send(*a, **kw):
        return send()

    monkeypatch.setattr(llm_core, "httpx_post_kimi_aware", send)
    monkeypatch.setattr(llm_core, "httpx_post_kimi_aware_async", async_send)
    args = ("https://api.openai.com/v1", "test", [{"role": "user", "content": "hi"}])
    try:
        assert llm_core.llm_call(*args, max_tokens=30) == "answer"
        assert await llm_core.llm_call_async(*args, max_tokens=30) == "answer"
        with pytest.raises(llm_core.HTTPException) as exc:
            await llm_core.llm_call_async(*args, max_tokens=30)
        assert exc.value.status_code == 429
        assert budget.reported == 58 and not budget.reserved and len(calls) == 2
    finally:
        current_budget.reset(token)


@pytest.mark.asyncio
async def test_nonstream_retry_releases_reservation_before_backoff(monkeypatch):
    budget = TurnBudget(100)
    token = current_budget.set(budget)
    monkeypatch.setattr(llm_core, "_get_cached_response", lambda *a: None)
    monkeypatch.setattr(llm_core, "_set_cached_response", lambda *a: None)
    monkeypatch.setattr(llm_core, "_is_host_dead", lambda *a: False)
    monkeypatch.setattr(llm_core, "_get_http_client", lambda: None)
    monkeypatch.setattr(llm_core.LLMConfig, "RETRY_DELAY", 10)
    responses = [
        SimpleNamespace(is_success=False, status_code=429, text='{"error":"slow down"}'),
        SimpleNamespace(
            is_success=True,
            json=lambda: {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 19, "completion_tokens": 10},
            },
        ),
    ]

    async def async_send(*args, **kwargs):
        return responses.pop(0)

    monkeypatch.setattr(llm_core, "httpx_post_kimi_aware_async", async_send)
    reserved_during_sleep = []

    async def fake_sleep(seconds):
        reserved_during_sleep.append((seconds, budget.reserved))

    monkeypatch.setattr(llm_core.asyncio, "sleep", fake_sleep)
    try:
        result = await llm_core.llm_call_async(
            "https://api.openai.com/v1",
            "test",
            [{"role": "user", "content": "hi"}],
            max_tokens=30,
        )
        assert result == "ok"
        assert reserved_during_sleep == [(10, 0)]
        assert budget.reserved == 0 and budget.reported == 29
    finally:
        current_budget.reset(token)


def test_child_budget_reserves_before_a_sibling_starts(monkeypatch):
    monkeypatch.setattr(sm, "_global_token_limit", lambda: 100)
    a, b = sm.SubagentManager("a"), sm.SubagentManager("b")
    assert a.reserve_global_tokens(25, 55) == 55
    assert b.reserve_global_tokens(12, 100) == 8
    with pytest.raises(sm.SubagentError):
        a.reserve_global_tokens(1, 5)
    b.release_global_output(8)
    a.release_global_output(55)
    assert sm.global_budget_snapshot() == {"used": 37, "reserved": 0, "limit": 100}


@pytest.mark.asyncio
async def test_pending_mutation_and_owner_guard(monkeypatch):
    record = sm.AgentRecord(agent_id="a1", name="worker", task="write", role="coding",
                            owner="alice", pending_action="write_file", max_tokens=1500)
    monkeypatch.setattr(store, "load_session", lambda _: [record.snapshot()])
    manager = sm.SubagentManager("guard", sm.SubagentLimits(max_tokens=1000))
    sm._restore_records(manager)
    assert manager.records["a1"].max_tokens == 1000
    with pytest.raises(sm.SubagentError, match="original owner"):
        await manager.retry("a1", sm.ParentContext(owner="different", workspace="."))
    with pytest.raises(sm.SubagentError, match="unknown outcome"):
        await manager.retry("a1", sm.ParentContext(owner="alice", workspace="."))
    assert not manager.tasks


@pytest.mark.asyncio
async def test_checkpoint_before_dispatch_and_after_result(monkeypatch):
    written = []
    checkpoint = RunCheckpoint("one", {"_db_id": "x"}, ".")
    monkeypatch.setattr(checkpoint, "_persist", lambda row: written.append(json.dumps(row)))
    await checkpoint.update({"type": "tool_start", "tool": "bash", "command": "private"})
    assert "unknown" in written[0] and "private" not in written[0]
    await checkpoint.update({"type": "tool_output", "tool": "bash", "exit_code": 0})
    assert json.loads(written[-1])["actions"] == [{"tool": "bash", "exit_code": 0}]


@pytest.mark.asyncio
@pytest.mark.parametrize("has_evidence, cap, disabled", [
    (False, 4096, True), (True, 512, True), (True, 2048, False),
])
async def test_reasoning_requires_evidence_and_output_room(monkeypatch, has_evidence, cap, disabled):
    from src.subagents import loop

    seen = []

    async def stream(*args, **kwargs):
        seen.append(kwargs["disable_thinking"])
        yield 'data: {"delta":"visible"}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(loop, "stream_llm_with_fallback", stream)
    messages = [{"role": "user", "content": "test"}]
    if has_evidence:
        messages.append({"role": "tool", "content": "result"})
    text, _, _ = await loop._collect_model(sm.ParentContext(model="fixture"),
                                           messages, tools=None, max_tokens=cap, timeout=2)
    assert seen == [disabled] and text == "visible"
