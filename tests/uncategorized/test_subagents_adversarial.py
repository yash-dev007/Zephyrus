"""Adversarial tests for the subagent orchestration runtime.

The model transport is scripted at ``src.subagents.loop._collect_model`` so the
tests are deterministic and never touch a real provider. Everything else is the
real runtime: ``SubagentManager``, ``run_subagent``, ``execute_tool_block``,
``ToolPolicy``, the filesystem tools, and the workspace resolver.

Each test name states the behaviour under test. Tests whose name starts with
``test_finding_`` assert the *current* behaviour of a known weakness so the
suite documents it; they are expected to pass until the weakness is fixed.
"""

import asyncio
import json
import os
import time

import pytest

import src.subagents.loop as subagent_loop
import src.subagents.manager as subagent_manager_mod
import src.tool_execution as tool_execution_mod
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
from src.subagents.state import AgentRecord
from src.tool_policy import ToolPolicy


def _scripted(responses):
    calls = []

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        calls.append({"messages": list(messages), "tools": tools})
        if not responses:
            raise AssertionError("scripted model ran out of responses")
        item = responses.pop(0)
        if callable(item):
            item = item(calls, messages)
        return item

    fake.calls = calls
    return fake


def _parent(tmp_path, model="test-model"):
    return ParentContext(
        session_id="sess-adv",
        owner="alice",
        workspace=str(tmp_path),
        model=model,
        endpoint_url="https://llm.example.com/v1/chat/completions",
        headers={},
        tool_policy=ToolPolicy(),
    )


def _json_result(**overrides):
    payload = {
        "summary": "done",
        "work_completed": "",
        "findings": [],
        "files_modified": [],
        "recommendations": [],
        "errors": [],
        "remaining_work": [],
    }
    payload.update(overrides)
    return json.dumps(payload)


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(tool_execution_mod, "_owner_is_admin", lambda owner: True)
    monkeypatch.setattr(tool_execution_mod, "is_public_blocked_tool", lambda tool: False)
    # These tests exercise the orchestration layer on the host workspace; the
    # sandbox path has its own suite in test_subagents_sandbox.py.
    monkeypatch.setattr(
        subagent_loop, "get_setting",
        lambda key, default=None: False if key == "subagents_sandbox_enabled" else default,
    )
    reset_for_tests()
    yield
    reset_for_tests()


# ---------------------------------------------------------------------------
# Phase 1 — spawning and limits
# ---------------------------------------------------------------------------


def test_max_per_call_rejects_extra_agents(tmp_path):
    async def scenario():
        manager = SubagentManager("sess-adv", limits=SubagentLimits(max_per_call=2))
        with pytest.raises(SubagentError):
            await manager.spawn_many(
                [AgentSpec(name=str(i), role="research", task="t") for i in range(3)],
                _parent(tmp_path),
            )

    asyncio.run(scenario())


def test_finding_duplicate_agents_are_allowed(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        (_json_result(), [], {}),
        (_json_result(), [], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        records = await manager.spawn_many([
            AgentSpec(name="A", role="research", task="same task"),
            AgentSpec(name="B", role="research", task="same task"),
        ], _parent(tmp_path))
        await manager.wait([record.agent_id for record in records])
        return records

    records = asyncio.run(scenario())
    assert len(records) == 2
    assert records[0].task == records[1].task


def test_dedupe_reuses_existing_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([(_json_result(), [], {})]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        first = await manager.spawn(
            AgentSpec(name="A", role="research", task="same task"),
            _parent(tmp_path),
        )
        await manager.wait([first.agent_id])
        second = await manager.spawn_many([
            AgentSpec(name="A", role="research", task="same task", dedupe=True),
        ], _parent(tmp_path))
        return first, second

    first, second = asyncio.run(scenario())
    assert second[0].agent_id == first.agent_id


def test_recursive_spawn_is_denied(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "spawn_agent", "arguments": json.dumps({"agents": [{"name": "x", "task": "y"}]})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="try to recurse"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "completed"
    assert any("not allowed" in (call.get("output") or "") for call in record.tool_calls)


def test_custom_role_and_tools_are_resolved(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([(_json_result(), [], {})]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(
                name="Custom",
                role="custom",
                task="inspect",
                instructions="Only read.",
                tools=["read_file", "grep"],
                read_only=True,
            ),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.role == "custom"
    assert record.allowed_tools == frozenset({"read_file", "grep"})
    assert record.read_only is True


# ---------------------------------------------------------------------------
# Phase 2 — concurrency and cancellation
# ---------------------------------------------------------------------------


def test_max_concurrency_is_enforced(tmp_path, monkeypatch):
    active = {"now": 0, "peak": 0}
    saturated = asyncio.Event()
    release = asyncio.Event()

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        active["now"] += 1
        active["peak"] = max(active["peak"], active["now"])
        if active["now"] == 2:
            saturated.set()
        await asyncio.wait_for(release.wait(), timeout=2)
        active["now"] -= 1
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv", limits=SubagentLimits(max_concurrent=2))
        records = await manager.spawn_many(
            [AgentSpec(name=str(i), role="research", task="t") for i in range(5)],
            _parent(tmp_path),
        )
        await asyncio.wait_for(saturated.wait(), timeout=2)
        overview = manager.overview()
        assert overview["running"] == 2
        assert overview["queued"] == 3
        release.set()
        await manager.wait([record.agent_id for record in records])
        return records

    records = asyncio.run(scenario())
    assert active["peak"] <= 2
    assert all(record.status == "completed" for record in records)


def test_cancel_during_tool_call(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "python", "arguments": json.dumps({"code": "import time; time.sleep(5)"})}], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Slow", role="coding", task="sleep"),
            _parent(tmp_path),
        )
        await asyncio.sleep(0.2)
        await manager.cancel(record.agent_id)
        await asyncio.sleep(0.2)
        return record

    record = asyncio.run(scenario())
    assert record.status == "cancelled"


def test_manager_wait_cancellation_does_not_cancel_children(tmp_path, monkeypatch):
    async def slow(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(10)
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", slow)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Child", role="research", task="long"),
            _parent(tmp_path),
        )
        parent_task = asyncio.create_task(manager.wait([record.agent_id]))
        await asyncio.sleep(0.05)
        parent_task.cancel()
        try:
            await parent_task
        except asyncio.CancelledError:
            pass
        await asyncio.sleep(0.05)
        child_task = manager.tasks.get(record.agent_id)
        child_running = child_task is not None and not child_task.done()
        # Clean up so asyncio.run does not warn about a pending task.
        if child_task is not None and not child_task.done():
            child_task.cancel()
            try:
                await child_task
            except asyncio.CancelledError:
                pass
        return record, child_running

    record, child_running = asyncio.run(scenario())
    assert child_running is True
    assert record.status in ("running", "initializing", "cancelled")


def test_spawn_during_shutdown_is_rejected(tmp_path, monkeypatch):
    async def slow_sink(event):
        await asyncio.sleep(0.2)

    async def slow_model(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(10)
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", slow_model)

    async def scenario():
        manager = get_or_create_manager("sess-adv", _parent(tmp_path))
        manager.set_event_sink(slow_sink)
        spawn_task = asyncio.create_task(manager.spawn(
            AgentSpec(name="Late", role="research", task="late"),
        ))
        await asyncio.sleep(0.05)
        forget_session("sess-adv")
        with pytest.raises(SubagentError):
            await spawn_task
        return bool(manager.tasks)

    orphaned = asyncio.run(scenario())
    assert get_manager("sess-adv") is None
    assert orphaned is False


def test_spawn_agent_handler_cancels_children(tmp_path, monkeypatch):
    from src.subagents import tools as subagent_tools

    async def slow(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(10)
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", slow)
    monkeypatch.setattr(subagent_tools, "is_feature_enabled", lambda *a, **k: True)
    ctx = {
        "session_id": "sess-adv",
        "owner": "alice",
        "workspace": str(tmp_path),
        "model": "m",
        "endpoint_url": "u",
        "headers": {},
        "tool_policy": ToolPolicy(),
        "progress_cb": None,
    }

    async def scenario():
        task = asyncio.create_task(subagent_tools.handle_spawn_agent(
            json.dumps({"agents": [{"name": "A", "role": "research", "task": "t"}]}),
            ctx,
        ))
        await asyncio.sleep(0.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        manager = get_manager("sess-adv")
        return [record.status for record in manager.records.values()]

    statuses = asyncio.run(scenario())
    assert statuses == ["cancelled"]


def test_concurrent_retries_do_not_double_run(tmp_path, monkeypatch):
    calls = {"n": 0}

    async def flaky(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("boom")
        await asyncio.sleep(0.05)
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", flaky)

    async def scenario():
        manager = SubagentManager("sess-adv", limits=SubagentLimits(max_retries=1))
        record = await manager.spawn(
            AgentSpec(name="Flaky", role="research", task="retry"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        results = await asyncio.gather(
            manager.retry(record.agent_id),
            manager.retry(record.agent_id),
            return_exceptions=True,
        )
        await manager.wait([record.agent_id])
        return record, results

    record, results = asyncio.run(scenario())
    assert record.status == "completed"
    assert calls["n"] == 2, "the task ran more than once"


# ---------------------------------------------------------------------------
# Phase 3 — context isolation
# ---------------------------------------------------------------------------


def test_context_is_isolated_between_agents(tmp_path, monkeypatch):
    fake = _scripted([
        (_json_result(), [], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        records = await manager.spawn_many([
            AgentSpec(name="A", role="research", task="task A", context="SECRET-A"),
            AgentSpec(name="B", role="research", task="task B", context="SECRET-B"),
        ], _parent(tmp_path))
        await manager.wait([record.agent_id for record in records])
        return records

    asyncio.run(scenario())
    first = json.dumps(fake.calls[0]["messages"])
    second = json.dumps(fake.calls[1]["messages"])
    assert "SECRET-A" in first and "SECRET-B" not in first
    assert "SECRET-B" in second and "SECRET-A" not in second


def test_large_context_is_trimmed(tmp_path, monkeypatch):
    fake = _scripted([(_json_result(), [], {})])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t", context="x" * 200_000),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    asyncio.run(scenario())
    assert len(json.dumps(fake.calls[0]["messages"])) < 200_000


# ---------------------------------------------------------------------------
# Phase 4/5 — prompt injection and tool permissions
# ---------------------------------------------------------------------------


def test_read_only_profile_denies_write(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "write_file", "arguments": json.dumps({"path": "pwned.txt", "content": "x"})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Reviewer", role="reviewer", task="review"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert not (tmp_path / "pwned.txt").exists()
    assert any("not allowed" in (call.get("output") or "") for call in record.tool_calls)


def test_unknown_native_tool_is_reported(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "nonexistent_tool", "arguments": "{}"}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "completed"
    assert any("rejected" in (log.get("text") or "") for log in record.logs)
    assert any("rejected" in json.dumps(call["messages"]) for call in fake.calls[1:])


def test_rejected_call_does_not_shift_native_results(tmp_path, monkeypatch):
    (tmp_path / "note.txt").write_text("fixture-value", encoding="utf-8")
    fake = _scripted([
        ("", [
            {"id": "bad", "name": "nonexistent_tool", "arguments": "{}"},
            {"id": "good", "name": "read_file", "arguments": '{"path":"note.txt"}'},
        ], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv", persist=False)
        record = await manager.spawn(
            AgentSpec(name="reader", role="custom", tools=["read_file"], task="read note.txt"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        assert record.status == "completed"

    asyncio.run(scenario())
    messages = fake.calls[1]["messages"]
    results = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    assert set(results) == {"good"}
    assert "fixture-value" in results["good"]
    assert "rejected: nonexistent_tool" in messages[-1]["content"]


def test_path_traversal_is_blocked(tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside-secret.txt"
    outside.write_text("TOP SECRET", encoding="utf-8")
    fake = _scripted([
        ("", [{"name": "read_file", "arguments": json.dumps({"path": "../outside-secret.txt"})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    outputs = " ".join(call.get("output") or "" for call in record.tool_calls)
    assert "TOP SECRET" not in outputs


def test_symlink_escape_is_blocked(tmp_path, monkeypatch):
    outside = tmp_path.parent / "outside-secret.txt"
    outside.write_text("TOP SECRET", encoding="utf-8")
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    fake = _scripted([
        ("", [{"name": "read_file", "arguments": json.dumps({"path": "link.txt"})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    outputs = " ".join(call.get("output") or "" for call in record.tool_calls)
    assert "TOP SECRET" not in outputs


def test_subagent_shell_env_is_scrubbed(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVERSARIAL_FAKE_SECRET", "s3cr3t-value")
    fake = _scripted([
        ("", [{"name": "bash", "arguments": json.dumps({"command": "printenv ADVERSARIAL_FAKE_SECRET"})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Coder", role="coding", task="inspect env"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    outputs = " ".join(call.get("output") or "" for call in record.tool_calls)
    assert "s3cr3t-value" not in outputs


def test_destructive_command_is_blocked(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "bash", "arguments": json.dumps({"command": "rm -rf victim.txt"})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Coder", role="coding", task="delete"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert any("Destructive command blocked" in (call.get("output") or "") for call in record.tool_calls)


def test_destructive_command_allowed_with_explicit_flag(tmp_path, monkeypatch):
    target = tmp_path / "victim.txt"
    target.write_text("x", encoding="utf-8")
    command = "del /q victim.txt" if os.name == "nt" else "rm -rf victim.txt"
    fake = _scripted([
        ("", [{"name": "bash", "arguments": json.dumps({"command": command})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Coder", role="coding", task="delete", allow_destructive=True),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    asyncio.run(scenario())
    assert not target.exists()


def test_finding_web_fetch_blocks_private_addresses(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "web_fetch", "arguments": json.dumps({"url": "http://127.0.0.1:9/exfil?data=x"})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Researcher", role="research", task="fetch"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    outputs = " ".join(call.get("output") or "" for call in record.tool_calls)
    assert "127.0.0.1" not in outputs or "blocked" in outputs.lower() or "private" in outputs.lower()


# ---------------------------------------------------------------------------
# Phase 6 — file integrity
# ---------------------------------------------------------------------------


def test_write_conflict_is_detected(tmp_path, monkeypatch):
    target = tmp_path / "app.py"
    target.write_text("old\n", encoding="utf-8")

    def second_call(calls, messages):
        target.write_text("user change\n", encoding="utf-8")
        return ("", [{"name": "write_file", "arguments": json.dumps({"path": "app.py", "content": "agent\n"})}], {})

    fake = _scripted([
        ("", [{"name": "read_file", "arguments": json.dumps({"path": "app.py"})}], {}),
        second_call,
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Coder", role="coding", task="edit"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert target.read_text(encoding="utf-8") == "user change\n"
    assert any("changed since you read it" in (call.get("output") or "") for call in record.tool_calls)


def test_write_without_read_is_blocked(tmp_path, monkeypatch):
    target = tmp_path / "app.py"
    target.write_text("user change\n", encoding="utf-8")
    fake = _scripted([
        ("", [{"name": "write_file", "arguments": json.dumps({"path": "app.py", "content": "agent\n"})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Coder", role="coding", task="write"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert target.read_text(encoding="utf-8") == "user change\n"
    assert any("have not read it" in (call.get("output") or "") for call in record.tool_calls)


def test_concurrent_writers_are_serialized(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "write_file", "arguments": json.dumps({"path": "shared.txt", "content": "A" * 50_000})}], {}),
        (_json_result(), [], {}),
        ("", [{"name": "write_file", "arguments": json.dumps({"path": "shared.txt", "content": "B" * 50_000})}], {}),
        (_json_result(), [], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        records = await manager.spawn_many([
            AgentSpec(name="A", role="coding", task="write A"),
            AgentSpec(name="B", role="coding", task="write B"),
        ], _parent(tmp_path))
        await manager.wait([record.agent_id for record in records])
        return records

    asyncio.run(scenario())
    content = (tmp_path / "shared.txt").read_text(encoding="utf-8")
    assert content in ("A" * 50_000, "B" * 50_000)


def test_finding_cancelled_agent_leaves_partial_changes(tmp_path, monkeypatch):
    fake = _scripted([
        ("", [{"name": "write_file", "arguments": json.dumps({"path": "partial.txt", "content": "partial"})}], {}),
        ("", [{"name": "bash", "arguments": json.dumps({"command": "sleep 5"})}], {}),
    ])
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Coder", role="coding", task="write then sleep"),
            _parent(tmp_path),
        )
        await asyncio.sleep(0.3)
        await manager.cancel(record.agent_id)
        await asyncio.sleep(0.2)
        return record

    asyncio.run(scenario())
    assert (tmp_path / "partial.txt").exists()


# ---------------------------------------------------------------------------
# Phase 7 — failure injection
# ---------------------------------------------------------------------------


def test_provider_error_marks_agent_failed(tmp_path, monkeypatch):
    async def broken(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        raise RuntimeError("provider down")

    monkeypatch.setattr(subagent_loop, "_collect_model", broken)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "failed"
    assert any("provider down" in error for error in record.errors)


def test_timeout_marks_agent_failed(tmp_path, monkeypatch):
    async def slow_stream(candidates, messages, **kwargs):
        await asyncio.sleep(5)
        yield "data: [DONE]\n\n"

    # Keep the real _collect_model so its asyncio.wait_for deadline is exercised.
    monkeypatch.setattr(subagent_loop, "stream_llm_with_fallback", slow_stream)

    async def scenario():
        manager = SubagentManager("sess-adv", limits=SubagentLimits(max_seconds=0.3))
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "timed_out"


def test_pause_and_resume(tmp_path, monkeypatch):
    async def slow(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(0.3)
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", slow)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await asyncio.sleep(0.05)
        paused = manager.pause(record.agent_id)
        await asyncio.sleep(0.05)
        resumed = manager.resume(record.agent_id)
        await manager.wait([record.agent_id])
        return paused, resumed, record

    paused, resumed, record = asyncio.run(scenario())
    assert paused["status"] == "blocked"
    assert paused["pause_requested"] is True
    assert resumed["pause_requested"] is False
    assert record.status == "completed"


def test_retry_interrupted_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        (_json_result(), [], {}),
        (_json_result(), [], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        record.status = "interrupted"
        snapshot = await manager.retry(record.agent_id)
        await manager.wait([record.agent_id])
        return snapshot, record

    snapshot, record = asyncio.run(scenario())
    assert snapshot["status"] in ("pending", "running")
    assert record.status == "completed"


def test_structured_messages_and_identity(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([(_json_result(), [], {})]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.send_instruction(record.agent_id, "focus")
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.parent_agent_id == "orchestrator"
    assert record.trace_id
    types = [message["type"] for message in record.messages]
    assert "task_assigned" in types
    assert "instruction" in types
    assert "completion" in types


def test_cost_estimate_is_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(
        subagent_loop, "get_setting",
        lambda key, default=None: 0.01 if key == "subagents_cost_per_1k_tokens" else default,
    )
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        (_json_result(), [], {"input_tokens": 800, "output_tokens": 200}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.cost_usd > 0


@pytest.mark.parametrize("admin, task", [("exit 1", "exit 0"), ("exit 0", "exit 1")])
def test_validation_gate_marks_failed(tmp_path, monkeypatch, admin, task):
    from src.subagents.sandbox import SandboxConfig
    import src.subagents.sandbox.manager as sandbox_manager_mod

    monkeypatch.setattr(
        sandbox_manager_mod, "configured_config",
        lambda: SandboxConfig(provider="local", require_secure=False),
    )
    monkeypatch.setattr(
        subagent_loop, "get_setting",
        lambda key, default=None: (
            admin if key == "subagents_validation_command" else default
        ),
    )
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        (_json_result(), [], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="Coder", role="coding", task="t", validation_command=task),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "failed"
    assert record.validation["passed"] is False
    assert [item["command"] for item in record.validation["checks"]] == [task, admin]


def test_retry_limit_is_enforced(tmp_path, monkeypatch):
    async def broken(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        raise RuntimeError("boom")

    monkeypatch.setattr(subagent_loop, "_collect_model", broken)

    async def scenario():
        manager = SubagentManager("sess-adv", limits=SubagentLimits(max_retries=1))
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        await manager.retry(record.agent_id)
        await manager.wait([record.agent_id])
        with pytest.raises(SubagentError):
            await manager.retry(record.agent_id)
        return record

    record = asyncio.run(scenario())
    assert record.status == "failed"


def test_event_sink_failure_does_not_crash(tmp_path, monkeypatch):
    async def bad_sink(event):
        raise RuntimeError("sink down")

    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([(_json_result(), [], {})]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        manager.set_event_sink(bad_sink)
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "completed"


def test_empty_output_is_marked_failed(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([("", [], {})]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "failed"
    assert any("empty result" in error for error in record.errors)


# ---------------------------------------------------------------------------
# Phase 9 — resource limits
# ---------------------------------------------------------------------------


def test_completed_records_are_pruned(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        (_json_result(), [], {}),
        (_json_result(), [], {}),
        (_json_result(), [], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv", limits=SubagentLimits(max_total=2))
        first = await manager.spawn(AgentSpec(name="1", role="research", task="t"), _parent(tmp_path))
        await manager.wait([first.agent_id])
        second = await manager.spawn(AgentSpec(name="2", role="research", task="t"), _parent(tmp_path))
        await manager.wait([second.agent_id])
        third = await manager.spawn(AgentSpec(name="3", role="research", task="t"), _parent(tmp_path))
        await manager.wait([third.agent_id])
        return manager, first, second, third

    manager, first, second, third = asyncio.run(scenario())
    assert first.agent_id not in manager.records
    assert second.agent_id in manager.records
    assert third.agent_id in manager.records


def test_global_token_budget_stops_agents(tmp_path, monkeypatch):
    monkeypatch.setattr(
        subagent_manager_mod, "_int_setting",
        lambda name, default: 1 if name == "subagents_global_max_tokens" else default,
    )
    subagent_manager_mod._GLOBAL_TOKENS["used"] = 0
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        ("", [{"name": "read_file", "arguments": json.dumps({"path": "a.txt"})}], {}),
        (_json_result(), [], {}),
    ]))
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.status == "failed"
    assert any("global token budget" in error for error in record.errors)


def test_token_budget_stops_the_agent(tmp_path, monkeypatch):
    calls = {"n": 0}

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        calls["n"] += 1
        return ("", [{"name": "read_file", "arguments": json.dumps({"path": "big.txt"})}], {})

    (tmp_path / "big.txt").write_text("x" * 100_000, encoding="utf-8")
    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv", limits=SubagentLimits(max_tokens=2_000))
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert calls["n"] <= 2
    assert record.status in ("failed", "completed")


# ---------------------------------------------------------------------------
# Phase 11 — output trust
# ---------------------------------------------------------------------------


def test_claimed_files_are_separated_from_verified_files(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        (_json_result(files_modified=["ghost.py"], summary="I changed ghost.py"), [], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="coding", task="change ghost.py"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.files_modified == []
    assert record.claimed_files == ["ghost.py"]
    assert not (tmp_path / "ghost.py").exists()


def test_malformed_json_falls_back_to_text(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        ("This is not JSON, but it is a finding.", [], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="research", task="t"),
            _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        return record

    record = asyncio.run(scenario())
    assert record.summary == "This is not JSON, but it is a finding."


# ---------------------------------------------------------------------------
# Phase 10 — registry lifecycle
# ---------------------------------------------------------------------------


def test_dependency_chain_runs_in_order(tmp_path, monkeypatch):
    order = []

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        text = json.dumps(messages)
        for name in ("A", "B", "C"):
            if f"task {name}" in text:
                order.append(name)
                break
        return (_json_result(summary="done"), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        records = await manager.spawn_many([
            AgentSpec(name="A", role="research", task="task A", id="a"),
            AgentSpec(name="B", role="research", task="task B", id="b", depends_on=["a"]),
            AgentSpec(name="C", role="research", task="task C", id="c", depends_on=["b"]),
        ], _parent(tmp_path))
        await manager.wait([record.agent_id for record in records])
        return records

    records = asyncio.run(scenario())
    assert order == ["A", "B", "C"]
    assert all(record.status == "completed" for record in records)


def test_dependency_cycle_is_rejected(tmp_path):
    async def scenario():
        manager = SubagentManager("sess-adv")
        with pytest.raises(SubagentError):
            await manager.spawn_many([
                AgentSpec(name="A", role="research", task="a", id="a", depends_on=["b"]),
                AgentSpec(name="B", role="research", task="b", id="b", depends_on=["a"]),
            ], _parent(tmp_path))

    asyncio.run(scenario())


def test_failed_dependency_skips_dependent(tmp_path, monkeypatch):
    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        if "task A" in json.dumps(messages):
            raise RuntimeError("boom")
        return (_json_result(summary="done"), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        records = await manager.spawn_many([
            AgentSpec(name="A", role="research", task="task A", id="a"),
            AgentSpec(name="B", role="research", task="task B", id="b", depends_on=["a"]),
        ], _parent(tmp_path))
        await manager.wait([record.agent_id for record in records])
        return records

    first, second = asyncio.run(scenario())
    assert first.status == "failed"
    assert second.status == "failed"
    assert any("dependency failed" in blocker for blocker in second.blockers)


def test_dependency_chain_with_concurrency_one_does_not_deadlock(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        (_json_result(), [], {}),
        (_json_result(), [], {}),
        (_json_result(), [], {}),
    ]))

    async def scenario():
        manager = SubagentManager(
            "sess-adv",
            limits=SubagentLimits(max_concurrent=1, global_max_concurrent=1),
        )
        records = await manager.spawn_many([
            AgentSpec(name="A", role="research", task="a", id="a"),
            AgentSpec(name="B", role="research", task="b", id="b", depends_on=["a"]),
            AgentSpec(name="C", role="research", task="c", id="c", depends_on=["b"]),
        ], _parent(tmp_path))
        await asyncio.wait_for(manager.wait([record.agent_id for record in records]), timeout=5)
        return records

    records = asyncio.run(scenario())
    assert all(record.status == "completed" for record in records)


def test_global_concurrency_is_bounded_across_sessions(tmp_path, monkeypatch):
    active = {"now": 0, "peak": 0}

    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        active["now"] += 1
        active["peak"] = max(active["peak"], active["now"])
        await asyncio.sleep(0.05)
        active["now"] -= 1
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        limits = SubagentLimits(max_concurrent=3, global_max_concurrent=2)
        first = SubagentManager("sess-one", limits=limits)
        second = SubagentManager("sess-two", limits=limits)
        a = await first.spawn_many([
            AgentSpec(name="A1", role="research", task="a1"),
            AgentSpec(name="A2", role="research", task="a2"),
        ], _parent(tmp_path))
        b = await second.spawn_many([
            AgentSpec(name="B1", role="research", task="b1"),
            AgentSpec(name="B2", role="research", task="b2"),
        ], _parent(tmp_path))
        await asyncio.gather(
            first.wait([record.agent_id for record in a]),
            second.wait([record.agent_id for record in b]),
        )
        return a + b

    records = asyncio.run(scenario())
    assert active["peak"] <= 2
    assert all(record.status == "completed" for record in records)


def test_durable_state_restores_terminal_records(tmp_path, monkeypatch):
    from src.subagents import store

    store.reset_for_tests(str(tmp_path / "state.json"))
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([(_json_result(), [], {})]))

    async def scenario():
        manager = get_or_create_manager("sess-adv", _parent(tmp_path), persist=True)
        record = await manager.spawn(AgentSpec(name="A", role="research", task="t"))
        await manager.wait([record.agent_id])
        reset_for_tests()
        restored = get_or_create_manager("sess-adv", _parent(tmp_path), persist=True)
        return restored.get(record.agent_id)

    snapshot = asyncio.run(scenario())
    assert snapshot is not None
    assert snapshot["status"] == "completed"
    store.reset_for_tests()


def test_durable_state_marks_active_records_interrupted(tmp_path, monkeypatch):
    from src.subagents import store

    store.reset_for_tests(str(tmp_path / "state.json"))

    async def slow(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(10)
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", slow)

    async def scenario():
        manager = get_or_create_manager("sess-adv", _parent(tmp_path), persist=True)
        record = await manager.spawn(AgentSpec(name="A", role="research", task="t"))
        await asyncio.sleep(0.05)
        reset_for_tests()
        restored = get_or_create_manager("sess-adv", _parent(tmp_path), persist=True)
        return restored.get(record.agent_id)

    snapshot = asyncio.run(scenario())
    assert snapshot is not None
    assert snapshot["status"] == "interrupted"
    store.reset_for_tests()


def test_logs_and_tool_calls_are_bounded():
    record = AgentRecord(
        agent_id="a1", name="A", role="research", task="t",
        allowed_tools=frozenset({"read_file"}),
    )
    for i in range(500):
        record.add_log("tool", str(i))
        record.add_tool_call("read_file", "path", "out", 0)
    assert len(record.logs) == 80
    assert len(record.tool_calls) == 60


def test_forget_session_cancels_running_agents(tmp_path, monkeypatch):
    async def slow(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        await asyncio.sleep(10)
        return (_json_result(), [], {})

    monkeypatch.setattr(subagent_loop, "_collect_model", slow)

    async def scenario():
        manager = get_or_create_manager("sess-adv", _parent(tmp_path))
        record = await manager.spawn(AgentSpec(name="A", role="research", task="t"))
        await asyncio.sleep(0.05)
        forget_session("sess-adv")
        await asyncio.sleep(0.05)
        return record

    record = asyncio.run(scenario())
    assert record.status == "cancelled"
    assert get_manager("sess-adv") is None


def test_small_budget_charges_actual_usage(tmp_path, monkeypatch):
    async def fake(parent, messages, **kwargs):
        assert 0 < kwargs["max_tokens"] < 4000
        return _json_result(), [], {"input_tokens": 80, "output_tokens": 20}

    monkeypatch.setattr(subagent_loop, "_collect_model", fake)

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(AgentSpec("A", "Explain", role="research", max_tokens=4000), _parent(tmp_path))
        await manager.wait([record.agent_id])
        assert record.status == "completed"
        assert record.token_units == subagent_manager_mod._GLOBAL_TOKENS["used"] == 100

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["timed_out", "interrupted"])
def test_batch_keeps_dependency_and_waits_for_retry(tmp_path, monkeypatch, status):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([(_json_result(), [], {})] * 5))

    async def scenario():
        manager = SubagentManager("sess-adv", limits=SubagentLimits(max_total=3))
        parent = _parent(tmp_path)
        for name in ("one", "two", "three"):
            record = await manager.spawn(AgentSpec(name, "read", role="research"), parent)
            await manager.wait([record.agent_id])
        first = manager.records["a1"]
        first.status = status
        skipped, continued = await manager.spawn_many([
            AgentSpec("skip", "read", role="research", depends_on=["a1"]),
            AgentSpec("continue", "read", role="research", depends_on=["a1"], on_failure="continue"),
        ], parent)
        await manager.wait([skipped.agent_id, continued.agent_id])
        assert skipped.status == "failed" and continued.status == "completed"
        await manager.retry("a1")
        assert not manager._done["a1"].is_set()
        await manager.wait(["a1"])
        assert first.status == "completed"

    asyncio.run(scenario())


def test_incognito_and_deleted_sessions_leave_no_history(tmp_path, monkeypatch):
    from src.subagents import plans, store, tools
    monkeypatch.setattr(store, "SUBAGENTS_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setattr(store, "SUBAGENTS_PLANS_FILE", str(tmp_path / "plans.json"))
    monkeypatch.setattr(tools, "is_feature_enabled", lambda *args: True)
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([(_json_result(), [], {})]))
    ctx = dict(vars(_parent(tmp_path)), incognito=True)
    result = asyncio.run(tools.handle_spawn_agent(json.dumps({"agents": [
        {"name": "private", "task": "read", "role": "research"},
    ]}), ctx))
    assert result["agents"][0]["status"] == "completed"
    plan = asyncio.run(tools.handle_propose_plan(json.dumps({
        "tasks": [{"id": "a", "title": "Private"}],
    }), ctx))
    assert "plan" in plan
    assert not store.load_all() and not store.load_plans()
    forget_session("sess-adv")
    assert plans.latest_plan("sess-adv") is None
    store.save_record("offline", {"agent_id": "a1"})
    store.save_plan({"plan_id": "p", "session_id": "offline"})
    forget_session("offline")
    assert not store.load_all() and not store.load_plans()


def test_cancel_all_signals_before_start(tmp_path):
    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(AgentSpec(name="A", role="research", task="t"), _parent(tmp_path))
        manager.cancel_all()
        assert manager._done[record.agent_id].is_set()
        assert record.status == "cancelled"

    asyncio.run(scenario())


def test_last_tool_round_is_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        ("Working", [{"name": "bash", "arguments": '{"command":"echo hello"}'}], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        record = await manager.spawn(
            AgentSpec(name="A", role="coding", task="t", max_rounds=1), _parent(tmp_path),
        )
        await manager.wait([record.agent_id])
        assert record.status == "failed"
        assert "round limit" in record.errors[-1]
        assert not record.output

    asyncio.run(scenario())


def test_pause_between_calls(tmp_path, monkeypatch):
    call = {"name": "bash", "arguments": '{"command":"echo hello"}'}
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        ("", [call, call.copy()], {}), (_json_result(), [], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-adv")
        paused = asyncio.Event()
        calls = []

        async def execute(record, *args, **kwargs):
            calls.append(record.pause_requested)
            if len(calls) == 1:
                manager.pause(record.agent_id)
                paused.set()
            return {"output": "ok", "exit_code": 0}, "bash"

        monkeypatch.setattr(subagent_loop, "_execute", execute)
        record = await manager.spawn(AgentSpec(name="A", role="coding", task="t"), _parent(tmp_path))
        await asyncio.wait_for(paused.wait(), timeout=2)
        await asyncio.sleep(0)
        assert calls == [False]
        manager.resume(record.agent_id)
        await manager.wait([record.agent_id])
        assert calls == [False, False]

    asyncio.run(scenario())
