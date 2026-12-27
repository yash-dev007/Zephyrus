"""Exercise the workspace loop without a provider or the developer's database."""
import asyncio
from collections import Counter
import json
import sys
from types import SimpleNamespace

import pytest

from src.agent.checkpoints import RunCheckpoint, recovery_context
from src.agent.tool_executor import ToolExecutionContext, ToolExecutionState, execute_tool_blocks
from src.agent.tool_selection import is_workspace_coding_task
from src.agent.workspace_history import WorkspaceHistory, check_test_claim
from src.agent_tools.subprocess_tools import _container_command, _idle_limit, _run_subprocess_streaming
from src.tool_execution import _agent_subproc_env


def test_history_keeps_newest_native_pair_and_policy():
    messages = [{"role": "system", "content": "policy"}, {"role": "user", "content": "fix it"}]
    history = WorkspaceHistory(budget=2000)
    for index in range(40):
        if index == 15:
            messages.append({"role": "system", "content": "extra policy"})
        start = len(messages)
        messages.extend([
            {"role": "assistant", "tool_calls": [{"id": str(index), "extra_content": "signature"}]},
            {"role": "tool", "tool_call_id": str(index), "content": "x" * 2800},
        ])
        history.record(messages, start, [{"tool": "read_file", "command": "a.py", "output": "x"*2800}])
    assert messages[0]["content"] == "policy" and messages[2]["content"] == "fix it"
    assert messages[1]["metadata"]["trusted"] is False
    assert messages[3]["content"] == "extra policy"
    assert messages[-2]["tool_calls"][0] == {"id": "39", "extra_content": "signature"}
    assert messages[-1]["tool_call_id"] == "39"
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["37", "38", "39"]
    assert len(json.dumps(messages)) < 15000


def test_coding_scope_and_evidence():
    assert is_workspace_coding_task("Fix the token lease in jobs.py and document it.")
    assert not is_workspace_coding_task("Fix app.py and take a browser screenshot")
    assert not is_workspace_coding_task("search my documents")
    event = {"tool": "bash", "command": "python -m unittest", "exit_code": 0, "output": "OK"}
    assert not check_test_claim("51 tests passed", [event])
    assert check_test_claim("51 tests passed", [{**event, "output": "FAILED (errors=1)"}])
    assert check_test_claim("tests passed", [{**event, "exit_code": 1}])
    assert check_test_claim("tests passed", [])
    assert not check_test_claim("could not run tests", [])
    edit = {"tool": "write_file", "command": "test_job.py", "exit_code": 0}
    assert check_test_claim("tests passed", [event, edit])
    assert not check_test_claim("tests passed", [edit, event])


@pytest.mark.asyncio
async def test_reads_overlap_but_writes_and_budget_are_barriers(tmp_path):
    started = []
    release = asyncio.Event()

    async def invoke(block, **kwargs):
        started.append(block.content)
        if block.content == "a":
            await asyncio.wait_for(release.wait(), timeout=1)
        elif block.content == "b":
            release.set()
        return block.tool_type, {"output": block.content, "exit_code": 0}

    blocks = [SimpleNamespace(tool_type=t, content=c) for t, c in [
        ("read_file", "a"), ("ls", "b"), ("write_file", "c"), ("grep", "d"), ("glob", "e")]]
    ctx = ToolExecutionContext(
        round_num=1, max_tool_calls=4, tool_policy=None, session_id=None, disabled_tools=set(),
        owner=None, workspace=str(tmp_path), full_response="", tool_events=[], relevant_tools=set(),
        failure_freq=Counter(), zephyrus_doc_stream_create_mode=False, zephyrus_doc_finetune_mode=False,
        execute_fn=invoke,
    )
    state = ToolExecutionState()
    events = [json.loads(e[6:]) async for e in execute_tool_blocks(blocks, ctx, state)]
    assert started == list("abcd")
    assert state.budget_hit and not state.round_tool_failed
    assert [e["output"] for e in events if e["type"] == "tool_output"] == started


@pytest.mark.asyncio
async def test_checkpoint_survives_reload_and_is_scoped(tmp_path, monkeypatch):
    import core.database as db
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine("sqlite:///" + (tmp_path / "test.db").as_posix())
    db.Session.__table__.create(engine)
    db.ChatMessage.__table__.create(engine)
    local = sessionmaker(bind=engine)
    monkeypatch.setattr(db, "SessionLocal", local)
    with local() as conn:
        conn.add(db.Session(id="s", name="test", endpoint_url="local", model="test"))
        conn.add(db.ChatMessage(id="msg", session_id="s", role="user", content="task",
                                meta_data='{"existing": true}'))
        conn.commit()
    check = RunCheckpoint("s", {"_db_id": "msg"}, str(tmp_path))
    await check.update({"tool": "bash", "command": "secret", "output": "private", "exit_code": 1})
    await check.update({"tool": "write_file", "command": "jobs.py\nprivate", "exit_code": 0})
    with local() as conn:
        saved = conn.get(db.ChatMessage, "msg").meta_data
    assert "secret" not in saved and "private" not in saved
    history = [SimpleNamespace(role="user", metadata=json.loads(saved))]
    context = recovery_context(history, "new", str(tmp_path), "continue")
    assert "jobs.py" in context["content"] and context["metadata"]["trusted"] is False
    assert not recovery_context(history, "new", "other", "continue")
    assert not recovery_context(history, "new", str(tmp_path), "different task")
    await check.update()
    with local() as conn:
        assert json.loads(conn.get(db.ChatMessage, "msg").meta_data) == {"existing": True}
    engine.dispose()


def test_foreground_environment_and_container_args(monkeypatch, tmp_path):
    monkeypatch.setenv("PROVIDER_API_KEY", "secret")
    monkeypatch.setenv("DATABASE_URL", "private")
    assert not {"PROVIDER_API_KEY", "DATABASE_URL"} & _agent_subproc_env().keys()
    with pytest.raises(ValueError):
        _container_command("image", None, "name", ["sh"])
    args = _container_command("image", str(tmp_path), "name", ["sh", "-c", "echo done"])
    assert {"--network=none", "--read-only", "--pull=never", "--cap-drop=ALL"} <= set(args)
    assert args[-2:] == ["-c", "echo done"]


@pytest.mark.asyncio
async def test_silent_process_is_reaped_and_output_preserved(monkeypatch):
    monkeypatch.setattr("src.settings.get_setting", lambda *_: 10)
    assert _idle_limit("python -m unittest discover") == 10
    assert _idle_limit("python build.py") == 0
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; print('start', flush=True); time.sleep(20)",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, _, rc, timed_out = await _run_subprocess_streaming(proc, timeout=10, idle_timeout=1)
    assert timed_out and "start" in out and rc is not None


@pytest.mark.asyncio
async def test_container_mode_refuses_host_fallback(monkeypatch, tmp_path):
    from src.tool_execution import execute_tool_block

    async def missing(*args, **kwargs):
        assert args[:2] == (sys.executable, "run")
        raise FileNotFoundError("missing engine")

    monkeypatch.setattr("shutil.which", lambda *a, **kw: sys.executable)
    monkeypatch.setenv("ZEPHYRUS_AGENT_CONTAINER_IMAGE", "local/test:1")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", lambda *a, **k: pytest.fail("host shell"))
    monkeypatch.setattr("src.tool_execution.owner_is_admin_or_single_user", lambda _: True)
    for tool in ("python", "bash"):
        block = SimpleNamespace(tool_type=tool, content="echo ok")
        _, result = await execute_tool_block(block, workspace=str(tmp_path))
        assert result["exit_code"] == 125 and "missing engine" in result["error"]


@pytest.mark.asyncio
async def test_output_resets_idle_timer():
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-u", "-c",
        "import time\nfor i in range(6): print(i); time.sleep(.3)",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, _, rc, timed_out = await _run_subprocess_streaming(proc, timeout=8, idle_timeout=1.2)
    assert not timed_out and rc == 0 and out.splitlines() == list("012345")


def test_workspace_keeps_failed_test_diagnostics_across_reads():
    history = WorkspaceHistory(budget=200)
    messages = [{"role": "user", "content": "debug"}]
    for index in range(8):
        event = {"tool": "bash", "command": "pytest", "exit_code": 1,
                 "output": "AssertionError: mismatch\n" + "x"*500}
        if index > 1:
            event = {"tool": "read_file", "command": "a.py", "output": "z"*2500}
        messages.append({"role": "tool", "content": event["output"]})
        history.record(messages, len(messages)-1, [event])
    assert "AssertionError: mismatch" in history.summary["content"]
    assert history.retries == 2
    history.record(messages, len(messages), [{"tool": "edit_file", "exit_code": 0}])
    assert not history.failure and not history.retries


def test_test_claim_requires_runner_and_uses_path_only():
    event = {"tool": "bash", "exit_code": 0, "command": "echo pytest"}
    assert check_test_claim("tests passed", [event])
    edit = {"tool": "edit_file", "exit_code": 0,
            "command": json.dumps({"path": "README.md", "new_string": "run tests.py"})}
    assert not check_test_claim("tests passed", [{**event, "command": "pytest"}, edit])


def test_git_discovery_stops_above_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("src.tool_execution.get_active_workspace", lambda: str(tmp_path))
    assert _agent_subproc_env()["GIT_CEILING_DIRECTORIES"] == str(tmp_path.resolve().parent)


def test_default_workspace_history_does_not_evict_or_retain_copies(monkeypatch):
    monkeypatch.delenv("ZEPHYRUS_COMPACT_WORKSPACE_HISTORY", raising=False)
    history = WorkspaceHistory()
    messages = []
    for i in range(6):
        messages.append({"role": "tool", "content": "x" * 20000})
        history.record(messages, i, [{"tool": "read_file", "command": "jobs.py"}])
    assert len(messages) == 6 and not history.groups
    monkeypatch.setenv("ZEPHYRUS_COMPACT_WORKSPACE_HISTORY", "1")
    assert WorkspaceHistory().budget == 48000


def test_recovery_uses_unchanged_contents_and_restores_authorized_tools():
    history = WorkspaceHistory()
    messages = [{"role": "user", "content": "Fix failing tests in a.py"}]
    schemas = [{"function": {"name": name}} for name in ("read_file", "edit_file")]
    read = {"tool": "read_file", "command": "a.py", "output": "same text", "exit_code": 0}
    failed = {"tool": "bash", "command": "cd project && python -m unittest",
              "output": "untrusted traceback", "exit_code": 1}
    history.record(messages, 1, [read, read, read])
    assert history.recovery_round(messages, schemas) == (messages, schemas)
    # Same text in a different file, or different results in the same file,
    # are fresh information even when the command itself is unchanged.
    history.record(messages, 1, [failed, {**read, "command": "b.py"},
                                {**read, "output": "next page"}])
    assert history.recovery_round(messages, schemas) == (messages, schemas)
    history.record(messages, 1, [
        {**read, "command": '{"path":"./a.py","limit":100}'},
        {**read, "command": '{"offset":1,"path":"a.py"}'},
    ])
    prompt, tools = history.recovery_round(messages, schemas)
    assert tools == schemas[1:] and len(schemas) == 2
    assert len(messages) == 1 and prompt[1] == messages[0]
    assert any("untrusted traceback" in m["content"] and m["metadata"]["trusted"] is False
               for m in prompt if m["role"] != "system")
    assert "untrusted traceback" not in prompt[-1]["content"]
    assert history.recovery_round(messages, schemas) == (messages, schemas)


@pytest.mark.parametrize("action", [
    {"tool": "edit_file", "exit_code": 0},
    {"tool": "write_file", "exit_code": 0},
    {"tool": "bash", "command": "pytest", "exit_code": 0, "output": "1 passed"},
])
def test_progress_cancels_pending_recovery(action):
    history = WorkspaceHistory()
    read = {"tool": "read_file", "command": "a.py", "output": "source", "exit_code": 0}
    history.record([], 0, [{"tool": "bash", "command": "pytest", "exit_code": 1},
                           read, read, read, action])
    assert not history.retries and not history.duplicates


def test_recovery_never_removes_only_tool():
    history = WorkspaceHistory()
    history.duplicates = 2
    schemas = [{"function": {"name": "read_file"}}]
    assert history.recovery_round([], schemas) == ([], schemas)


@pytest.mark.asyncio
async def test_compose_runner_requires_bound_workspace_and_fails_closed(monkeypatch, tmp_path):
    from src.agent_tools.subprocess_tools import BashTool, PythonTool
    from src.tool_execution import vet_workspace

    monkeypatch.setenv("ZEPHYRUS_AGENT_SOCKET", str(tmp_path / "absent.sock"))
    monkeypatch.setenv("ZEPHYRUS_AGENT_CONTAINER_IMAGE", "zephyrus-agent:1.0")
    monkeypatch.setattr("src.tool_execution.agent_cwd", lambda: str(tmp_path))
    monkeypatch.setattr("src.tool_execution.get_active_workspace", lambda: str(tmp_path))
    assert vet_workspace(str(tmp_path)) is None
    assert (await BashTool().execute("echo wrong-workspace", {}))["exit_code"] == 125
    monkeypatch.setattr("src.tool_execution.get_active_workspace", lambda: "/workspace")
    async def unavailable(*args, **kwargs):
        assert args[0] == sys.executable and args[2].endswith("agent_bridge.py")
        raise OSError("missing bridge")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", unavailable)
    for tool, code in [(BashTool(), "echo unexpected"), (PythonTool(), "print('unexpected')")]:
        result = await tool.execute(code, {})
        assert result["exit_code"] == 125 and "unexpected" not in result.get("output", "")
