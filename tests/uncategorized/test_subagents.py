"""Dynamic subagent orchestration tests.

The model transport is scripted at ``src.subagents.loop._collect_model``; the
workspace, tool dispatcher, policy, lifecycle, and registry are real.
"""

import asyncio
import json

import pytest

import src.subagents.loop as subagent_loop
from src.subagents import (
    AgentSpec,
    ParentContext,
    SubagentError,
    SubagentLimits,
    SubagentManager,
    forget_session,
    get_manager,
    get_or_create_manager,
    reset_for_tests,
)
from src.subagents.loop import _write_conflict
from src.subagents.profiles import get_profile, resolve_profile
from src.subagents.state import AgentRecord
from src.tool_policy import ToolPolicy


def _scripted(responses):
    calls = []

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        calls.append({"messages": list(messages), "tools": tools})
        if not responses:
            raise AssertionError("scripted model ran out of responses")
        return responses.pop(0)

    fake.calls = calls
    return fake


def _parent(tmp_path, model="test-model"):
    return ParentContext(
        session_id="sess-sub",
        owner="alice",
        workspace=str(tmp_path),
        model=model,
        endpoint_url="https://llm.example.com/v1/chat/completions",
        headers={},
        tool_policy=ToolPolicy(),
    )


def _json_result(**overrides):
    payload = {
        "summary": "Found the replay bug.",
        "work_completed": "Read the route and the consumer.",
        "findings": ["Replayed entries are appended without a sequence check."],
        "files_modified": [],
        "recommendations": ["Deduplicate by sequence id."],
        "errors": [],
        "remaining_work": [],
    }
    payload.update(overrides)
    return json.dumps(payload)


@pytest.fixture(autouse=True)
def _clean_registry(monkeypatch):
    import src.tool_execution as tool_execution_mod

    # The test owner is a normal user; single-user/admin gating is covered by
    # the existing tool-policy tests, not here.
    monkeypatch.setattr(tool_execution_mod, "_owner_is_admin", lambda owner: True)
    monkeypatch.setattr(tool_execution_mod, "is_public_blocked_tool", lambda tool: False)
    # The sandbox path has its own suite; keep these tests on the host workspace.
    monkeypatch.setattr(
        subagent_loop, "get_setting",
        lambda key, default=None: False if key == "subagents_sandbox_enabled" else default,
    )
    reset_for_tests()
    yield
    reset_for_tests()


def test_profile_resolution_and_custom_override():
    assert get_profile("security").role == "security"
    assert get_profile("security auditor").role == "security"
    custom = resolve_profile(
        "custom",
        instructions="Only inspect the API layer.",
        tools=["read_file", "grep"],
        read_only=True,
    )
    assert custom.role == "custom"
    assert custom.allowed_tools == frozenset({"read_file", "grep"})
    assert "Only inspect the API layer." in custom.system_prompt


def test_spawn_reads_file_and_returns_structured_result(tmp_path, monkeypatch):
    (tmp_path / "routes").mkdir()
    (tmp_path / "routes" / "replay.py").write_text(
        "def replay(events):\n    return list(events) + list(events)\n",
        encoding="utf-8",
    )
    fake = _scripted([
        ("", [{"name": "read_file", "arguments": json.dumps({"path": "routes/replay.py"})}], {}),
        (_json_result(), [], {"input_tokens": 120, "output_tokens": 40}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-sub", limits=SubagentLimits(max_concurrent=2))
        record = await manager.spawn(
            AgentSpec(name="Explorer", role="research", task="Find the replay bug"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "completed"
    assert record.summary == "Found the replay bug."
    assert record.findings == ["Replayed entries are appended without a sequence check."]
    assert record.tool_calls and record.tool_calls[0]["tool"] == "read_file"
    assert record.token_usage["input_tokens"] == 120
    # The tool result was fed back into the next model call.
    assert "list(events) + list(events)" in fake.calls[1]["messages"][-1]["content"]


def test_parallel_agents_run_concurrently(tmp_path, monkeypatch):
    started = asyncio.Event()
    release = asyncio.Event()
    count = {"n": 0}

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        count["n"] += 1
        if count["n"] >= 2:
            started.set()
        await asyncio.wait_for(release.wait(), timeout=2)
        return (_json_result(summary="done"), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-sub", limits=SubagentLimits(max_concurrent=2))
        records = await manager.spawn_many([
            AgentSpec(name="A", role="research", task="one"),
            AgentSpec(name="B", role="reviewer", task="two"),
        ], _parent(tmp_path))
        await asyncio.wait_for(started.wait(), timeout=2)
        release.set()
        await manager.wait([record.agent_id for record in records])
        return records

    records = asyncio.run(scenario())
    assert [record.status for record in records] == ["completed", "completed"]


def test_cancel_marks_agent_cancelled(tmp_path, monkeypatch):
    async def slow(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(10)
        return ("", [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", slow)

    async def scenario():
        manager = SubagentManager("sess-sub")
        record = await manager.spawn(
            AgentSpec(name="Slow", role="research", task="wait"),
            _parent(tmp_path),
        )
        await asyncio.sleep(0.05)
        snapshot = await manager.cancel(record.agent_id)
        return snapshot

    snapshot = asyncio.run(scenario())
    assert snapshot["status"] == "cancelled"


def test_failed_agent_can_retry(tmp_path, monkeypatch):
    calls = {"n": 0}

    async def flaky(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("provider timeout")
        return (_json_result(summary="recovered"), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", flaky)

    async def scenario():
        manager = SubagentManager("sess-sub", limits=SubagentLimits(max_retries=1))
        record = await manager.spawn(
            AgentSpec(name="Flaky", role="research", task="try"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        failed = record.status
        snapshot = await manager.retry(record.agent_id)
        await manager.wait([record.agent_id])
        return failed, snapshot, record

    failed, snapshot, record = asyncio.run(scenario())
    assert failed == "failed"
    assert snapshot["status"] == "pending"
    assert record.status == "completed"
    assert record.summary == "recovered"


def test_read_only_profile_denies_write(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "write_file", "arguments": json.dumps({"path": "pwned.txt", "content": "x"})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-sub")
        record = await manager.spawn(
            AgentSpec(name="Reviewer", role="reviewer", task="review"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert not (tmp_path / "pwned.txt").exists()
    assert record.status == "completed"
    assert any("not allowed" in (call.get("output") or "") for call in record.tool_calls)


def test_write_conflict_detects_external_change(tmp_path):
    target = tmp_path / "app.py"
    target.write_text("old\n", encoding="utf-8")
    record = AgentRecord(
        agent_id="a1", name="Writer", role="coding", task="edit",
        allowed_tools=frozenset({"read_file", "write_file"}),
    )
    record.read_hashes[str(target)] = "stale-hash"
    block = type("Block", (), {"tool_type": "write_file", "content": json.dumps({"path": "app.py", "content": "new\n"})})()
    conflict = _write_conflict(record, block, str(tmp_path))
    assert conflict and "changed since you read it" in conflict


def test_limits_reject_too_many_agents(tmp_path):
    async def scenario():
        manager = SubagentManager("sess-sub", limits=SubagentLimits(max_per_call=2))
        with pytest.raises(SubagentError):
            await manager.spawn_many([
                AgentSpec(name=str(i), role="research", task="t") for i in range(3)
            ], _parent(tmp_path))

    asyncio.run(scenario())


def test_session_registry_forget_cancels(tmp_path, monkeypatch):
    async def slow(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(10)
        return ("", [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", slow)

    async def scenario():
        manager = get_or_create_manager("sess-sub", _parent(tmp_path))
        record = await manager.spawn(AgentSpec(name="Slow", role="research", task="wait"))
        await asyncio.sleep(0.05)
        forget_session("sess-sub")
        assert get_manager("sess-sub") is None
        await asyncio.sleep(0.05)
        return record

    record = asyncio.run(scenario())
    assert record.status == "cancelled"


def test_spawn_agent_tool_parses_multiple_agents(tmp_path, monkeypatch):
    from src.subagents import tools as subagent_tools

    fake = _scripted([
        (_json_result(summary="one"), [], {}),
        (_json_result(summary="two"), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)
    monkeypatch.setattr(subagent_tools, "is_feature_enabled", lambda *a, **k: True)

    ctx = {
        "session_id": "sess-sub",
        "owner": "alice",
        "workspace": str(tmp_path),
        "model": "test-model",
        "endpoint_url": "https://llm.example.com/v1/chat/completions",
        "headers": {},
        "tool_policy": ToolPolicy(),
        "progress_cb": None,
    }
    payload = json.dumps({"agents": [
        {"name": "A", "role": "research", "task": "one"},
        {"name": "B", "role": "reviewer", "task": "two"},
    ]})
    result = asyncio.run(subagent_tools.handle_spawn_agent(payload, ctx))
    assert result["exit_code"] == 0
    assert len(result["agents"]) == 2
    assert all(agent["status"] == "completed" for agent in result["agents"])
    assert "one" in result["output"] and "two" in result["output"]


def test_spec_can_raise_round_cap_above_profile_default(tmp_path, monkeypatch):
    """An explicit max_rounds must not be clamped back to the profile default."""
    result = json.dumps({
        "summary": "done", "work_completed": "", "findings": [],
        "files_modified": [], "recommendations": [], "errors": [],
        "remaining_work": [],
    })

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        return (result, [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-caps")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t", max_rounds=30, max_tool_calls=50),
            ParentContext(
                session_id="sess-caps", owner="alice", workspace=str(tmp_path),
                model="m", endpoint_url="u", headers={}, tool_policy=ToolPolicy(),
            ),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.max_rounds == 30
    assert record.max_tool_calls == 50


def test_collect_model_returns_provider_usage(monkeypatch):
    async def fake_stream(*args, **kwargs):
        yield 'data: {"type":"usage","data":{"input_tokens":17}}'

    monkeypatch.setattr(subagent_loop, "stream_llm_with_fallback", fake_stream)
    parent = ParentContext(session_id="s", owner="o", workspace="/tmp", model="m",
                           endpoint_url="u", headers={})
    _, _, usage = asyncio.run(subagent_loop._collect_model(
        parent, [], tools=None, max_tokens=100, timeout=5,
    ))
    assert usage == {"input_tokens": 17}


def test_collect_model_surfaces_stream_error_detail(monkeypatch):
    """A provider stream error must carry its reason, not a bare "failed"."""
    async def fake_stream(*args, **kwargs):
        yield 'event: error\ndata: {"error": "Model generation stopped: length", "status": 502}\n\n'

    monkeypatch.setattr(subagent_loop, "stream_llm_with_fallback", fake_stream)

    async def run():
        return await subagent_loop._collect_model(
            ParentContext(
                session_id="s", owner="o", workspace="/tmp", model="m",
                endpoint_url="u", headers={},
            ),
            [{"role": "user", "content": "hi"}],
            tools=None, max_tokens=100, timeout=5,
        )

    with pytest.raises(SubagentError) as exc:
        asyncio.run(run())
    assert "length" in str(exc.value)


def test_subagent_openai_request_omits_provider_specific_thinking():
    from src.llm_core import _build_stream_request
    _, _, _, payload = _build_stream_request(
        "https://api.openai.com/v1/chat/completions", "gpt-4o",
        [{"role": "user", "content": "Hello"}], 0.2, 256, {}, None, None,
        False, disable_thinking=True,
    )
    assert "thinking" not in payload


def _provider_parent(tmp_path, fallbacks=()):
    return ParentContext(
        session_id="sess-sub", owner="alice", workspace=str(tmp_path),
        model="primary", endpoint_url="https://primary.example/v1/chat/completions",
        headers={}, fallbacks=tuple(fallbacks), tool_policy=ToolPolicy(),
    )


def _fake_provider_stream(monkeypatch, script):
    from src import llm_core
    monkeypatch.setattr(llm_core.LLMConfig, "RETRY_DELAY", 0)
    calls = []

    async def fake_stream(url, model, messages, **kwargs):
        calls.append((url, model))
        for chunk in script(len(calls), url, model):
            yield chunk

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream)
    return calls


def test_subagent_retries_rate_limited_primary_then_succeeds(tmp_path, monkeypatch):
    error = 'event: error\ndata: {"status": 429, "text": "rate limited"}\n\n'
    success = ['data: ' + json.dumps({"delta": _json_result()}) + "\n\n", "data: [DONE]\n\n"]

    calls = _fake_provider_stream(
        monkeypatch, lambda n, url, model: [error] if n == 1 else success,
    )

    async def scenario():
        manager = SubagentManager("sess-sub")
        record = await manager.spawn(
            AgentSpec(name="R", role="research", task="work"),
            _provider_parent(
                tmp_path,
                fallbacks=(("https://backup.example/v1/chat/completions", "backup", {}),),
            ),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "completed"
    assert calls == [("https://primary.example/v1/chat/completions", "primary")] * 2


def test_subagent_moves_to_fallback_on_permanent_provider_error(tmp_path, monkeypatch):
    error = 'event: error\ndata: {"status": 400, "text": "bad request"}\n\n'
    success = ['data: ' + json.dumps({"delta": _json_result()}) + "\n\n", "data: [DONE]\n\n"]

    calls = _fake_provider_stream(
        monkeypatch,
        lambda n, url, model: [error] if model == "primary" else success,
    )

    async def scenario():
        manager = SubagentManager("sess-sub")
        record = await manager.spawn(
            AgentSpec(name="R", role="research", task="work"),
            _provider_parent(
                tmp_path,
                fallbacks=(("https://backup.example/v1/chat/completions", "backup", {}),),
            ),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "completed"
    assert calls == [
        ("https://primary.example/v1/chat/completions", "primary"),
        ("https://backup.example/v1/chat/completions", "backup"),
    ]


def test_subagent_retries_transient_server_error_then_falls_back(tmp_path, monkeypatch):
    error = 'event: error\ndata: {"status": 503, "text": "unavailable"}\n\n'
    success = ['data: ' + json.dumps({"delta": _json_result()}) + "\n\n", "data: [DONE]\n\n"]

    calls = _fake_provider_stream(
        monkeypatch,
        lambda n, url, model: [error] if model == "primary" else success,
    )

    async def scenario():
        manager = SubagentManager("sess-sub")
        record = await manager.spawn(
            AgentSpec(name="R", role="research", task="work"),
            _provider_parent(
                tmp_path,
                fallbacks=(("https://backup.example/v1/chat/completions", "backup", {}),),
            ),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "completed"
    assert calls == [
        ("https://primary.example/v1/chat/completions", "primary"),
        ("https://primary.example/v1/chat/completions", "primary"),
        ("https://primary.example/v1/chat/completions", "primary"),
        ("https://backup.example/v1/chat/completions", "backup"),
    ]
