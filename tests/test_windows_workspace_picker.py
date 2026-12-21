"""Docker Desktop folder picker protocol and rollback."""
import json
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from routes import workspace_routes as routes
from scripts import windows_workspace_picker as helper


@pytest.mark.parametrize("host,configured", [("remote.example", True), ("localhost", False)])
def test_unsupported_docker_picker_falls_back_to_browser(tmp_path, monkeypatch, host, configured):
    monkeypatch.setenv("ZEPHYRUS_AGENT_SOCKET", "/run/agent/exec.sock")
    monkeypatch.delenv("ZEPHYRUS_PICKER_DIR", raising=False)
    if configured:
        monkeypatch.setenv("ZEPHYRUS_PICKER_DIR", str(tmp_path))
        (tmp_path / "ready").touch()
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda _: True)
    pick = next(r.endpoint for r in routes.setup_workspace_routes().routes if r.name == "pick")
    request = Request({"type": "http", "scheme": "http", "path": "/api/workspace/pick",
                       "headers": [(b"host", host.encode()), (b"origin", f"http://{host}".encode())]})
    assert pick(request, {}) == {"native": False}
    assert not (tmp_path / "request.json").exists()


def test_picker_reports_unwritable_control_directory(tmp_path, monkeypatch):
    (tmp_path / "ready").touch()

    def denied(path, data):
        raise PermissionError(path)

    monkeypatch.setattr(routes, "atomic_write_json", denied)
    with pytest.raises(HTTPException) as error:
        routes._request_windows_pick(tmp_path)
    assert error.value.status_code == 503
    assert "permissions" in error.value.detail


def test_picker_only_passes_ticket_to_host(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEPHYRUS_AGENT_SOCKET", "/run/agent/exec.sock")
    monkeypatch.setenv("ZEPHYRUS_PICKER_DIR", str(tmp_path))
    monkeypatch.setenv("ZEPHYRUS_PROJECT_SOURCE", "D:/Projects/Example")
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda _: True)
    monkeypatch.setattr("src.tool_execution.vet_workspace", lambda path: path)
    endpoints = {r.endpoint.__name__: r.endpoint for r in routes.setup_workspace_routes().routes}
    request = Request({"type": "http", "scheme": "http", "path": "/api/workspace/pick",
                       "client": ("172.18.0.1", 1000), "headers": [
                           (b"host", b"localhost:7000"), (b"origin", b"http://localhost:7000")]})
    pick = endpoints["pick"]
    assert pick(request, {}) == {"native": False, "picker_offline": True}
    (tmp_path / "ready").touch()
    ticket = pick(request, {"path": "D:/untrusted"})["ticket"]
    assert json.loads((tmp_path / "request.json").read_text()) == {"ticket": ticket}
    with pytest.raises(HTTPException) as busy:
        pick(request, {})
    assert busy.value.status_code == 409
    status = endpoints["pick_status"]
    for state in ("cancelled", "switching", "selected"):
        (tmp_path / "result.json").write_text(json.dumps({"ticket": ticket, "state": state}))
        assert status(request, uuid.uuid4())["state"] == "waiting"
        reply = status(request, uuid.UUID(ticket))
        assert reply["state"] == state
        if state == "selected":
            assert reply["path"] == "/workspace" and reply["label"] == "Example"
    request.scope["headers"] = [(b"host", b"localhost:7000"), (b"origin", b"http://elsewhere")]
    with pytest.raises(HTTPException) as denied:
        pick(Request(request.scope), {})
    assert denied.value.status_code == 403
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda _: False)
    with pytest.raises(HTTPException):
        status(request, uuid.UUID(ticket))


def test_switch_preserves_settings_and_rolls_back(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    monkeypatch.setattr(helper, "ROOT", tmp_path)
    monkeypatch.setattr(helper, "ENV", env)
    old, new = tmp_path / "old", tmp_path / "new folder"
    original = "OTHER=preserve\r\nAGENT_WORKSPACE=" + old.as_posix() + "\r\n"
    env.write_bytes(original.encode())
    calls = []

    def apply(path):
        calls.append(path)
        if path == new:
            assert env.read_bytes() == original.replace(old.as_posix(), new.as_posix()).encode()
            raise OSError("service unavailable")

    monkeypatch.setattr(helper, "_apply", apply)
    with pytest.raises(RuntimeError, match="restored"):
        helper._switch(original, old, new)
    assert calls == [new, old] and env.read_bytes() == original.encode()
    env.write_bytes(b"CHANGED=1")
    with pytest.raises(ValueError, match="configuration changed"):
        helper._switch(original, old, new)
    assert env.read_bytes() == b"CHANGED=1"


def test_forbidden_workspace_paths():
    for folder in [helper.ROOT, helper.ROOT.parent, Path.home(), Path.cwd().parents[-1]]:
        with pytest.raises(ValueError):
            helper._validate(folder)
