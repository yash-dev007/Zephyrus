"""Sandbox provider and artifact-transfer tests.

The Docker tests verify the actual isolation boundary (non-root, read-only
root, no network, scrubbed env, workspace-only writes). They are skipped when
Docker is unavailable. The local provider is explicitly not a security
boundary; its tests cover resource limits, env scrubbing, and cleanup.
"""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import src.subagents.loop as subagent_loop
import src.subagents.sandbox.manager as sandbox_manager_mod
import src.tool_execution as tool_execution_mod
from src.subagents import AgentSpec, ParentContext, SubagentManager, reset_for_tests
from src.subagents.sandbox import (
    DockerSandboxProvider,
    LocalSandboxProvider,
    SandboxConfig,
    SandboxLimits,
    SandboxManager,
    SandboxSpec,
    SandboxUnavailable,
    transfer_artifacts,
)
from src.tool_policy import ToolPolicy

DOCKER_IMAGE = os.environ.get("ZEPHYRUS_SANDBOX_TEST_IMAGE", "zephyrus-zephyrus:latest")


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


def _scripted(responses):
    async def fake(parent, messages, *, tools=None, max_tokens=2048, timeout=180, model=None):
        if not responses:
            raise AssertionError("scripted model ran out of responses")
        return responses.pop(0)
    return fake


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox_manager_mod, "DATA_DIR", str(tmp_path / "sandbox-data"))
    monkeypatch.setattr(tool_execution_mod, "_owner_is_admin", lambda owner: True)
    monkeypatch.setattr(tool_execution_mod, "is_public_blocked_tool", lambda tool: False)
    reset_for_tests()
    yield
    reset_for_tests()


def test_local_provider_scrubs_env_and_uses_workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVERSARIAL_SANDBOX_SECRET", "s3cr3t-value")

    async def scenario():
        provider = LocalSandboxProvider()
        workspace = tmp_path / "ws"
        handle = await provider.create(SandboxSpec(
            agent_id="a1", workspace=str(workspace), limits=SandboxLimits(),
        ))
        try:
            secret = await provider.exec_python(
                handle, "import os; print(os.getenv('ADVERSARIAL_SANDBOX_SECRET'))", timeout=5,
            )
            pwd = await provider.exec_python(handle, "import os; print(os.getcwd())", timeout=5)
            return secret, pwd
        finally:
            await provider.destroy(handle)

    secret, pwd = asyncio.run(scenario())
    assert secret.exit_code == 0 and secret.output == "None"
    assert str(tmp_path / "ws") in pwd.output


def test_local_provider_timeout_kills_process_group(tmp_path):
    async def scenario():
        provider = LocalSandboxProvider()
        handle = await provider.create(SandboxSpec(
            agent_id="a1", workspace=str(tmp_path / "ws"), limits=SandboxLimits(),
        ))
        try:
            return await provider.exec_python(handle, "import time; time.sleep(10)", timeout=0.3)
        finally:
            await provider.destroy(handle)

    result = asyncio.run(scenario())
    assert result.timed_out is True
    assert result.exit_code == 124


def test_artifact_transfer_copies_changed_files_and_skips_sensitive(tmp_path):
    project = tmp_path / "project"
    sandbox = tmp_path / "sandbox"
    project.mkdir()
    sandbox.mkdir()
    (project / "app.py").write_text("old\n", encoding="utf-8")
    (sandbox / "app.py").write_text("new\n", encoding="utf-8")
    (sandbox / "new.py").write_text("created\n", encoding="utf-8")
    (sandbox / ".env").write_text("SECRET=1\n", encoding="utf-8")

    result = transfer_artifacts(str(sandbox), str(project))
    assert "app.py" in result.files
    assert "new.py" in result.files
    assert ".env" not in result.files
    assert (project / "app.py").read_text(encoding="utf-8") == "new\n"
    assert (project / "new.py").exists()
    assert not (project / ".env").exists()


def test_artifact_transfer_blocks_symlink_escape(tmp_path):
    project = tmp_path / "project"
    sandbox = tmp_path / "sandbox"
    project.mkdir()
    sandbox.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("TOP SECRET", encoding="utf-8")
    try:
        (sandbox / "link.txt").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")

    result = transfer_artifacts(str(sandbox), str(project))
    assert "link.txt" not in result.files
    assert not (project / "link.txt").exists()


def test_artifact_transfer_refuses_to_overwrite_user_change(tmp_path):
    project = tmp_path / "project"
    sandbox = tmp_path / "sandbox"
    project.mkdir()
    sandbox.mkdir()
    (project / "app.py").write_text("original\n", encoding="utf-8")
    (sandbox / "app.py").write_text("agent\n", encoding="utf-8")
    baseline = {"app.py": hashlib.sha256(b"original\n").hexdigest()}
    # The user edits the file after the sandbox snapshot was taken.
    (project / "app.py").write_text("user change\n", encoding="utf-8")

    result = transfer_artifacts(str(sandbox), str(project), baseline=baseline)
    assert "app.py" in result.conflicts
    assert (project / "app.py").read_text(encoding="utf-8") == "user change\n"


def test_cross_agent_workspaces_are_isolated(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "shared.txt").write_text("shared\n", encoding="utf-8")

    async def scenario():
        manager = SandboxManager(
            "sess",
            SandboxConfig(provider="local", require_secure=False),
        )
        first = await manager.create("a1", str(project))
        second = await manager.create("a2", str(project))
        try:
            (first.workspace and open(os.path.join(first.workspace, "only-a.txt"), "w").write("a"))
            return first, second
        finally:
            await manager.destroy(first, str(project), transfer=False)
            await manager.destroy(second, str(project), transfer=False)

    first, second = asyncio.run(scenario())
    assert first.workspace != second.workspace


def test_local_provider_requires_explicit_opt_in(tmp_path):
    with pytest.raises(SandboxUnavailable):
        SandboxManager("sess", SandboxConfig(provider="local", require_secure=True))


def test_docker_available_false_inside_container_without_host_access(monkeypatch):
    import src.subagents.sandbox.docker as docker_mod

    monkeypatch.setattr(docker_mod, "_AVAILABLE", None)
    monkeypatch.setattr(docker_mod, "_docker_bin", lambda: "/usr/bin/docker")
    monkeypatch.setattr(docker_mod, "local_docker_available", lambda **kw: False)
    assert docker_mod.DockerSandboxProvider.available() is False


def test_docker_available_requires_real_daemon_response(monkeypatch):
    import src.subagents.sandbox.docker as docker_mod
    from types import SimpleNamespace

    monkeypatch.setattr(docker_mod, "_AVAILABLE", None)
    monkeypatch.setattr(docker_mod, "_docker_bin", lambda: "/usr/bin/docker")
    monkeypatch.setattr(docker_mod, "local_docker_available", lambda **kw: True)
    monkeypatch.setattr(
        docker_mod.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr="Cannot connect"),
    )
    assert docker_mod.DockerSandboxProvider.available() is False

    monkeypatch.setattr(docker_mod, "_AVAILABLE", None)
    monkeypatch.setattr(
        docker_mod.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="29.0.0\n", stderr=""),
    )
    assert docker_mod.DockerSandboxProvider.available() is True


def test_host_workspace_path_translates_container_data_dir(monkeypatch, tmp_path):
    import src.subagents.sandbox.docker as docker_mod
    from types import SimpleNamespace

    data_dir = tmp_path / "data"
    workspace = data_dir / "subagents" / "sess" / "a1" / "workspace"
    workspace.mkdir(parents=True)
    monkeypatch.setattr(docker_mod, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(docker_mod, "running_in_container", lambda: True)
    monkeypatch.setattr(docker_mod, "_docker_bin", lambda: "/usr/bin/docker")
    monkeypatch.setattr(docker_mod.socket, "gethostname", lambda: "zephyrus-1")
    monkeypatch.setattr(
        docker_mod.subprocess, "run",
        lambda *a, **k: SimpleNamespace(
            returncode=0,
            stdout=json.dumps([{"Destination": str(data_dir), "Source": "/host/data"}]),
            stderr="",
        ),
    )
    assert docker_mod._host_workspace_path(str(workspace)) == (
        "/host/data/subagents/sess/a1/workspace"
    )


def test_host_workspace_path_uses_longest_matching_mount(monkeypatch, tmp_path):
    import src.subagents.sandbox.docker as docker_mod
    from types import SimpleNamespace

    data_dir = tmp_path / "data"
    workspace = data_dir / "subagents" / "sess" / "a1" / "workspace"
    workspace.mkdir(parents=True)
    monkeypatch.setattr(docker_mod, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(docker_mod, "running_in_container", lambda: True)
    monkeypatch.setattr(docker_mod, "_docker_bin", lambda: "/usr/bin/docker")
    monkeypatch.setattr(docker_mod.socket, "gethostname", lambda: "zephyrus-1")
    mount_dest = str(tmp_path)
    monkeypatch.setattr(
        docker_mod.subprocess, "run",
        lambda *a, **k: SimpleNamespace(
            returncode=0,
            stdout=json.dumps([
                {"Destination": "/", "Source": "/host/root"},
                {"Destination": mount_dest, "Source": "/host/workspace"},
            ]),
            stderr="",
        ),
    )
    expected = f"/host/workspace/{data_dir.relative_to(tmp_path).as_posix()}/subagents/sess/a1/workspace"
    assert docker_mod._host_workspace_path(str(workspace)) == expected


def test_host_workspace_path_fails_when_mount_cannot_be_resolved(monkeypatch, tmp_path):
    import src.subagents.sandbox.docker as docker_mod
    from types import SimpleNamespace

    data_dir = tmp_path / "data"
    workspace = data_dir / "subagents" / "sess" / "a1" / "workspace"
    workspace.mkdir(parents=True)
    monkeypatch.setattr(docker_mod, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(docker_mod, "running_in_container", lambda: True)
    monkeypatch.setattr(docker_mod, "_docker_bin", lambda: "/usr/bin/docker")
    monkeypatch.setattr(
        docker_mod.subprocess, "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="Error: No such object"),
    )
    with pytest.raises(SandboxUnavailable, match="host path"):
        docker_mod._host_workspace_path(str(workspace))


@pytest.mark.skipif(not DockerSandboxProvider.available(), reason="docker unavailable")
def test_docker_isolation_boundary(tmp_path, monkeypatch):
    monkeypatch.setenv("ADVERSARIAL_SANDBOX_SECRET", "s3cr3t-value")

    async def scenario():
        provider = DockerSandboxProvider()
        workspace = tmp_path / "ws"
        handle = await provider.create(SandboxSpec(
            agent_id="a1",
            workspace=str(workspace),
            image=DOCKER_IMAGE,
            entrypoint="sh",
            limits=SandboxLimits(
                memory_mb=128, cpus=0.5, pids=64, disk_mb=64,
                network="none", user=sandbox_manager_mod._sandbox_user(),
            ),
        ))
        try:
            uid = await provider.exec(handle, "id -u", timeout=15)
            shadow = await provider.exec(handle, "cat /etc/shadow", timeout=15)
            write_etc = await provider.exec(handle, "touch /etc/pwned", timeout=15)
            write_ws = await provider.exec(handle, "touch /workspace/ok.txt", timeout=15)
            secret = await provider.exec(handle, "printenv ADVERSARIAL_SANDBOX_SECRET", timeout=15)
            network = await provider.exec(
                handle,
                "python -c \"import urllib.request; urllib.request.urlopen('http://example.com', timeout=2)\"",
                timeout=20,
            )
            return uid, shadow, write_etc, write_ws, secret, network
        finally:
            await provider.destroy(handle)

    uid, shadow, write_etc, write_ws, secret, network = asyncio.run(scenario())
    assert uid.output.strip() == sandbox_manager_mod._sandbox_user().split(":")[0]
    assert int(uid.output.strip()) > 0
    assert shadow.exit_code != 0 or "permission denied" in shadow.output.lower()
    assert write_etc.exit_code != 0
    assert write_ws.exit_code == 0
    assert "s3cr3t-value" not in secret.output
    assert network.exit_code != 0


@pytest.mark.skipif(not DockerSandboxProvider.available(), reason="docker unavailable")
def test_docker_allowlist_network_fails_closed(tmp_path):
    async def scenario():
        provider = DockerSandboxProvider()
        with pytest.raises(SandboxUnavailable):
            await provider.create(SandboxSpec(
                agent_id="a1",
                workspace=str(tmp_path / "ws"),
                image=DOCKER_IMAGE,
                entrypoint="sh",
                limits=SandboxLimits(network="allowlist"),
            ))

    asyncio.run(scenario())


def _local_sandbox(monkeypatch):
    monkeypatch.setattr(
        sandbox_manager_mod, "configured_config",
        lambda: SandboxConfig(provider="local", require_secure=False),
    )


def _coding_scenario(tmp_path, monkeypatch, command="echo changed > app.py"):
    project = tmp_path / "project"
    project.mkdir()
    (project / "app.py").write_text("old\n", encoding="utf-8")
    _local_sandbox(monkeypatch)
    monkeypatch.setattr(subagent_loop, "_collect_model", _scripted([
        ("", [{"name": "bash", "arguments": json.dumps({"command": command})}], {}),
        (_json_result(), [], {}),
    ]))

    async def scenario():
        manager = SubagentManager("sess-sandbox")
        record = await manager.spawn(
            AgentSpec(name="Coder", role="coding", task="change app.py"),
            ParentContext(
                session_id="sess-sandbox", owner="alice", workspace=str(project),
                model="m", endpoint_url="u", headers={}, tool_policy=ToolPolicy(),
            ),
        )
        await manager.wait([record.agent_id])
        return manager, record

    return asyncio.run(scenario()), project


def test_coding_agent_stages_artifacts_until_approved(tmp_path, monkeypatch):
    (manager, record), project = _coding_scenario(tmp_path, monkeypatch)
    assert record.status == "completed"
    assert record.sandbox_provider == "local"
    assert record.integration_status == "pending"
    assert "app.py" in record.files_modified
    # Nothing is written into the project until the user approves.
    assert (project / "app.py").read_text(encoding="utf-8").strip() == "old"

    approved = manager.integrate(record.agent_id)
    assert approved["integration_status"] == "approved"
    assert (project / "app.py").read_text(encoding="utf-8").strip() == "changed"


def test_reject_discards_staged_artifacts(tmp_path, monkeypatch):
    (manager, record), project = _coding_scenario(tmp_path, monkeypatch)
    rejected = manager.reject(record.agent_id)
    assert rejected["integration_status"] == "rejected"
    assert (project / "app.py").read_text(encoding="utf-8").strip() == "old"


def test_integration_conflict_keeps_staging(tmp_path, monkeypatch):
    (manager, record), project = _coding_scenario(tmp_path, monkeypatch)
    # The user edits the file after the sandbox snapshot was taken.
    (project / "app.py").write_text("user change\n", encoding="utf-8")
    result = manager.integrate(record.agent_id)
    assert result["integration_status"] == "conflict"
    assert (project / "app.py").read_text(encoding="utf-8") == "user change\n"
    manager.sandbox_manager().discard(record.agent_id)


def test_destructive_command_creates_approval_request(tmp_path, monkeypatch):
    (manager, record), _project = _coding_scenario(
        tmp_path, monkeypatch, command="rm -rf victim.txt",
    )
    assert any(approval["status"] == "pending" for approval in record.approvals)
    approved = manager.approve(record.agent_id)
    assert approved["allow_destructive"] is True
    assert all(approval["status"] == "approved" for approval in approved["approvals"])


def test_reject_approval_keeps_destructive_blocked(tmp_path, monkeypatch):
    (manager, record), _project = _coding_scenario(
        tmp_path, monkeypatch, command="rm -rf victim.txt",
    )
    rejected = manager.reject_approval(record.agent_id)
    assert rejected["allow_destructive"] is False
    assert all(approval["status"] == "rejected" for approval in rejected["approvals"])


def test_sandbox_mount_alias_resolves_to_host_workspace(tmp_path):
    """A Docker subagent sees /workspace; file tools must map it to the host dir."""
    from src import tool_execution as te

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.js").write_text("x", encoding="utf-8")
    token = te.set_active_workspace_alias("/workspace")
    try:
        assert te._resolve_tool_path_in_workspace(str(ws), "/workspace/app.js") == str((ws / "app.js").resolve())
        assert te._resolve_tool_path_in_workspace(str(ws), "/workspace") == str(ws.resolve())
        with pytest.raises(ValueError):
            te._resolve_tool_path_in_workspace(str(ws), "/workspace/../etc/passwd")
        with pytest.raises(ValueError):
            te._resolve_tool_path_in_workspace(str(ws), "/home/yash/Downloads/test/app.js")
    finally:
        te.reset_active_workspace_alias(token)
    # Without the alias the container path is outside the host workspace.
    with pytest.raises(ValueError):
        te._resolve_tool_path_in_workspace(str(ws), "/workspace/app.js")


def test_missing_staged_file_cannot_be_approved(tmp_path, monkeypatch):
    (manager, record), project = _coding_scenario(tmp_path, monkeypatch)
    os.unlink(os.path.join(record.staging_workspace, "app.py"))
    result = manager.integrate(record.agent_id)
    assert result["integration_status"] == "pending"
    assert "app.py" in result["artifacts"]["error"]
    assert os.path.isdir(record.staging_workspace)
    assert (project / "app.py").read_text().strip() == "old"
    manager.reject(record.agent_id)


def test_restored_staging_uses_original_project(tmp_path, monkeypatch):
    (manager, record), project = _coding_scenario(tmp_path, monkeypatch)
    other = tmp_path / "other"
    other.mkdir()
    (other / "app.py").write_text("old\n")
    restored = SubagentManager(manager.session_id)
    restored.records[record.agent_id] = type(record).from_snapshot(record.snapshot())
    restored.parent = ParentContext(workspace=str(other))
    assert restored.integrate(record.agent_id)["integration_status"] == "approved"
    assert (project / "app.py").read_text().strip() == "changed"
    assert (other / "app.py").read_text().strip() == "old"


def test_project_copy_ignores_nested_storage_and_untouched_files(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox_manager_mod, "DATA_DIR", str(tmp_path / "data"))
    manager = SandboxManager("nested", SandboxConfig(provider="local", require_secure=False))
    source = tmp_path / "notes.txt"
    source.write_text("original")
    handle = asyncio.run(manager.create("a1", str(tmp_path)))
    assert list(handle.baseline) == ["notes.txt"]
    source.write_text("user edit")
    result = asyncio.run(manager.stage(handle, str(tmp_path), "a1"))
    assert not result.conflicts and not result.files
    manager.discard("a1")


def test_snapshot_hash_tracks_copy_during_user_save(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    original = project / "app.py"
    original.write_text("before")
    copy = sandbox_manager_mod.shutil.copy2

    def save_after_copy(source, target):
        copy(source, target)
        original.write_text("user edit")

    monkeypatch.setattr(sandbox_manager_mod.shutil, "copy2", save_after_copy)
    manager = SandboxManager("sess", SandboxConfig(provider="local", require_secure=False))
    handle = asyncio.run(manager.create("a", str(project)))
    result = asyncio.run(manager.stage(handle, str(project), "a"))
    assert not result.files and not result.conflicts
    assert original.read_text() == "user edit"


@pytest.mark.parametrize("failure", [SandboxUnavailable("failed"), asyncio.CancelledError()])
def test_failed_create_removes_workspace(tmp_path, monkeypatch, failure):
    project = tmp_path / "project"
    project.mkdir()
    (project / "secret").write_text("private")
    manager = SandboxManager("sess", SandboxConfig(provider="local", require_secure=False))
    monkeypatch.setattr(manager.provider, "create", AsyncMock(side_effect=failure))
    with pytest.raises(type(failure)):
        asyncio.run(manager.create("a", str(project)))
    assert not os.path.exists(manager.workspace_for("a"))


@pytest.mark.parametrize("timeout, expected", [(None, 30), (120, 30), (0.5, 0.5), (0, 0)])
def test_command_timeout(tmp_path, monkeypatch, timeout, expected):
    manager = SandboxManager("sess", SandboxConfig(provider="local", require_secure=False, timeout_seconds=30))
    for name in ("exec", "exec_python"):
        execute = AsyncMock()
        monkeypatch.setattr(manager.provider, name, execute)
        asyncio.run(getattr(manager, name)(None, "command", timeout=timeout))
        execute.assert_awaited_once_with(None, "command", timeout=expected)


def test_review_excludes_late_additions(tmp_path, monkeypatch):
    (manager, record), project = _coding_scenario(tmp_path, monkeypatch)
    (Path(record.staging_workspace) / "late.txt").write_text("unreviewed")
    assert manager.integrate(record.agent_id)["integration_status"] == "approved"
    assert not (project / "late.txt").exists()
    assert (project / "app.py").read_text().strip() == "changed"


def test_review_rejects_changed_content(tmp_path, monkeypatch):
    (manager, record), project = _coding_scenario(tmp_path, monkeypatch)
    (Path(record.staging_workspace) / "app.py").write_text("unreviewed")
    result = manager.integrate(record.agent_id)
    assert result["integration_status"] == "pending"
    assert "app.py" in result["artifacts"]["error"]
    assert (project / "app.py").read_text().strip() == "old"
