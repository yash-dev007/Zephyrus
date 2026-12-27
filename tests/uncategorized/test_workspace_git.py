import json
import os
import subprocess
import uuid

import pytest
from fastapi import HTTPException
from starlette.requests import Request

import services.workspace_git as projects
from routes import workspace_routes


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args]).strip().decode()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv("ZEPHYRUS_AGENT_SOCKET", raising=False)
    monkeypatch.setattr(projects, "DATA_DIR", str(tmp_path))
    root = tmp_path / "Test project"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "notes.txt").write_bytes(b"first\n")
    git(root, "add", ".")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")
    return root


def read(root, **kwargs):
    return projects.workspace_git("admin", str(root), **kwargs)


def test_counts_and_stale_patch(repo):
    assert read(repo)["count"] == 0
    notes = repo / "notes.txt"
    notes.write_bytes(b"first\nsecond\n")
    git(repo, "add", ".")
    notes.write_bytes(b"first\nsecond\nthird\n")
    (repo / "unknown.txt").write_text("new")
    (repo / ".env").write_text("private")
    result = read(repo)
    assert (result["plus"], result["minus"], result["count"]) == (2, 0, 2)
    assert result["restricted"]
    assert ".env" not in json.dumps(result)
    args = dict(file_id=0, revision=result["revision"])
    assert "+third" in read(repo, **args)["patch"]
    notes.write_bytes(b"first\nsecond\nother edit\n")
    with pytest.raises(HTTPException, match="Refresh"):
        read(repo, **args)


def test_directory_replacement_cannot_preview_protected_child(repo):
    notes = repo / "notes.txt"
    notes.unlink()
    notes.mkdir()
    (notes / ".env").write_text("private")
    git(repo, "add", "-f", "notes.txt")
    summary = read(repo)
    assert [item["name"] for item in summary["files"]] == ["notes.txt"]
    with pytest.raises(HTTPException) as exc:
        read(repo, revision=summary["revision"], file_id=0)
    assert exc.value.status_code == 409


def test_incomplete_git_directory_cannot_select_parent(repo):
    nested = repo / "nested"
    (nested / ".git").mkdir(parents=True)
    (nested / ".git" / "config").touch()
    with pytest.raises(HTTPException) as exc:
        read(nested)
    assert exc.value.status_code == 409


def test_unstaged_rename_consumes_original_path(repo):
    (repo / "notes.txt").rename(repo / "moved.txt")
    git(repo, "add", "--intent-to-add", "moved.txt")
    item, = read(repo)["files"]
    assert (item["kind"], item["old"], item["name"]) == ("Renamed", "notes.txt", "moved.txt")
    assert not item["staged"]


def test_hidden_change_invalidates_clean_revision(repo):
    clean = read(repo)
    (repo / ".env").write_text("private")
    git(repo, "add", "-f", ".env")
    hidden = read(repo)
    assert hidden["restricted"] and not hidden["files"]
    assert hidden["revision"] != clean["revision"]


def test_branch_change_invalidates_revision_at_same_commit(repo):
    before = read(repo)
    git(repo, "switch", "-c", "other")
    after = read(repo)
    assert after["head"] == before["head"]
    assert after["revision"] != before["revision"]


def test_roundtrip(repo):
    (repo / "notes.txt").write_text("dirty")
    git(repo, "add", ".")
    args = dict(action="create", branch="fix/notes", ticket=str(uuid.uuid4()), base=read(repo)["head"])
    result = read(repo, **args)
    assert result == read(repo, **args)
    target = projects.Path(result["path"])
    assert (target / "notes.txt").read_text() == "first\n"
    (target / "notes.txt").write_text("separate")
    assert read(target)["original"] == str(repo)
    assert read(repo)["trees"][0]["path"] == str(target)
    assert git(repo, "show", ":notes.txt") == "dirty"
    assert git(repo, "branch", "--show-current") == "main"
    with pytest.raises(HTTPException):
        projects.workspace_git("other", str(target))
    with pytest.raises(HTTPException):
        read(repo, **dict(args, ticket=str(uuid.uuid4())))


def test_new_repo_and_no_parent(repo):
    folder = repo / "nested"
    folder.mkdir()
    with pytest.raises(HTTPException) as exc:
        read(folder)
    assert exc.value.status_code == 404
    git(folder, "init", "-q")
    (folder / "file").write_bytes(b"hi\n")
    git(folder, "add", ".")
    assert read(folder)["plus"] == 1


def test_no_configured_programs(repo):
    git(repo, "config", "filter.fake.clean", "touch marker")
    with pytest.raises(HTTPException):
        read(repo)
    assert not (repo / "marker").exists()


def test_api_guards(repo, monkeypatch):
    endpoint = next(r.endpoint for r in workspace_routes.setup_workspace_routes().routes
                    if r.path.endswith("/git"))
    def request(origin):
        return Request({"type": "http", "scheme": "http", "path": "/api/workspace/git",
                        "client": ("127.0.0.1", 123), "headers": [(b"host", b"localhost"), (b"origin", origin)]})
    for allowed, origin in [(True, b"http://other"), (False, b"http://localhost")]:
        monkeypatch.setattr(workspace_routes, "owner_is_admin_or_single_user", lambda _: allowed)
        with pytest.raises(HTTPException) as exc:
            endpoint(request(origin), {"path": str(repo)})
        assert exc.value.status_code == 403
    monkeypatch.setattr(workspace_routes, "owner_is_admin_or_single_user", lambda _: True)
    response = endpoint(request(b"http://localhost"), {"path": str(repo)})
    assert response.headers["cache-control"] == "no-store"
    assert json.loads(response.body)["branch"] == "main"


@pytest.mark.asyncio
async def test_tool_refuses_replaced_checkout(repo):
    from src.tool_execution import BoundWorkspace, execute_tool_block
    bound = BoundWorkspace(str(repo))
    assert bound.current()
    repo.rename(repo.with_name("saved"))
    repo.mkdir()
    _, result = await execute_tool_block(None, workspace=bound)
    assert result["exit_code"] == 1
    assert "checkout changed" in result["error"]


def test_binary_rename_and_conflicting_request(repo):
    git(repo, "mv", "notes.txt", "renamed.txt")
    (repo / "bin").write_bytes(b"\0bin")
    git(repo, "add", ".")
    changes = read(repo)
    assert {f["kind"] for f in changes["files"]} == {"Renamed", "Binary"}
    args = dict(action="create", ticket=str(uuid.uuid4()), branch="new", base=changes["head"])
    read(repo, **args)
    with pytest.raises(HTTPException):
        read(repo, **dict(args, branch="second"))


def test_docker_creation_disabled(repo, monkeypatch):
    monkeypatch.setenv("ZEPHYRUS_AGENT_SOCKET", "fixture")
    monkeypatch.setattr(projects, "vet_workspace", lambda path: str(repo))
    assert not read(repo)["can_create"]
    with pytest.raises(HTTPException):
        read(repo, action="create", ticket=str(uuid.uuid4()), branch="test")


def test_managed_run_stops_on_switch(repo):
    from src.tool_execution import BoundWorkspace
    result = read(repo, action="create", branch="work", ticket=str(uuid.uuid4()), base=read(repo)["head"])
    path = result["path"]
    bound = BoundWorkspace(path, projects.managed_head(path, "admin"))
    assert bound.current()
    with pytest.raises(HTTPException):
        projects.managed_head(path, "other")
    git(path, "switch", "-c", "external")
    assert not bound.current()
    with pytest.raises(HTTPException):
        projects.managed_head(path, "admin")


def test_limits_and_new_files(repo):
    for index in range(101):
        (repo / f"f{index}.txt").touch()
    first = read(repo)
    second = read(repo, page=1, revision=first["revision"])
    assert len(first["files"]) == 100 and len(second["files"]) == 1
    with pytest.raises(HTTPException):
        read(repo, file_id=0, revision=first["revision"])
    (repo / "notes.txt").write_bytes(b"x" * 300000)
    current = read(repo)
    index = next(i for i, f in enumerate(current["files"]) if f["name"] == "notes.txt")
    with pytest.raises(HTTPException) as error:
        read(repo, file_id=index, revision=current["revision"])
    assert error.value.status_code == 413


def test_creation_skips_hooks_and_refuses_stale_commit(repo):
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\ntouch unexpected-hook\n")
    hook.chmod(0o755)
    args = dict(action="create", branch="test", ticket=str(uuid.uuid4()), base="0" * 40)
    with pytest.raises(HTTPException):
        read(repo, **args)
    created = read(repo, **dict(args, base=read(repo)["head"]))
    assert not (projects.Path(created["path"]) / "unexpected-hook").exists()
