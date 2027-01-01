"""Global user skills API routes (slice 1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from services.memory import skill_discovery as sd
from services.memory.skill_discovery import reset_discovery_cache
from services.memory.skills import SkillsManager
from routes.skills_routes import setup_skills_routes


def _write_skill(folder: Path, name: str, *, description: str = "desc",
                 body: str = "## Procedure\n1. step\n") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "SKILL.md"
    path.write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}",
        encoding="utf-8",
    )
    return path


def _write_managed(data_dir: Path, name: str, owner: str = "alice") -> None:
    folder = data_dir / "skills" / "general" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        "description: managed skill\n"
        "category: general\n"
        "status: published\n"
        "confidence: 0.9\n"
        "source: learned\n"
        f"owner: {owner}\n"
        "---\n\n## Procedure\n1. managed step\n",
        encoding="utf-8",
    )


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    data_dir = tmp_path / "data"
    zroot = home / ".zephyrus" / "skills"
    aroot = home / ".agents" / "skills"
    for d in (home, data_dir, zroot, aroot):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("ZEPHYRUS_GLOBAL_SKILLS", raising=False)
    monkeypatch.delenv("AUTH_ENABLED", raising=False)
    import src.constants as constants
    monkeypatch.setattr(constants, "DATA_DIR", str(data_dir), raising=False)
    monkeypatch.setattr(sd, "get_global_skill_roots",
                        lambda: [("zephyrus", str(zroot)), ("agents", str(aroot))])
    reset_discovery_cache()
    sm = SkillsManager(str(data_dir))
    app = FastAPI()

    @app.middleware("http")
    async def as_alice(request: Request, call_next):
        request.state.current_user = "alice"
        return await call_next(request)

    app.include_router(setup_skills_routes(sm))
    yield {"sm": sm, "client": TestClient(app), "app": app,
           "home": home, "data_dir": data_dir, "zroot": zroot, "aroot": aroot}
    reset_discovery_cache()


def _enable(env, origin, name, enabled=True):
    state = env["data_dir"] / "global_skill_state.json"
    sd.set_global_skill_enabled(origin, name, enabled, state_file=str(state))


def test_routes_merge_external_fields_markdown_preview_and_discovery(env):
    zroot, aroot, data_dir = env["zroot"], env["aroot"], env["data_dir"]
    _write_managed(data_dir, "managed-one")
    _write_skill(zroot / "global-one", "global-one", description="global skill")
    _write_skill(aroot / "agent-one", "agent-one", description="agent skill")
    _enable(env, "agents", "agent-one", True)
    client = env["client"]

    resp = client.get("/api/skills")
    assert resp.status_code == 200
    rows = {r["name"]: r for r in resp.json()["skills"]}
    assert set(rows) == {"managed-one", "global-one", "agent-one"}
    ext = rows["global-one"]
    assert ext["read_only"] is True and ext["source"] == "external"
    assert ext["origin"] == "zephyrus"
    assert ext["origin_path"] == str((zroot / "global-one").resolve())

    one = client.get("/api/skills/global-one")
    assert one.status_code == 200
    assert one.json()["read_only"] is True
    assert one.json()["origin_path"] == str((zroot / "global-one").resolve())

    md = client.get("/api/skills/global-one/markdown")
    assert md.status_code == 200
    assert "global-one" in md.json()["markdown"]

    # Disabled external skill can still be previewed read-only.
    _enable(env, "agents", "agent-one", False)
    prev = client.get("/api/skills/agent-one/markdown?origin=agents")
    assert prev.status_code == 200
    assert "agent-one" in prev.json()["markdown"]
    assert client.get("/api/skills/agent-one").status_code == 404

    disc = client.get("/api/skills/discovered")
    assert disc.status_code == 200
    data = disc.json()
    assert data["feature_enabled"] is True
    assert {r["origin"] for r in data["roots"]} == {"zephyrus", "agents"}
    cands = {c["name"]: c for c in data["candidates"]}
    assert cands["agent-one"]["enabled"] is False
    assert all("_raw_markdown" not in c for c in data["candidates"])
    assert any("disabled" in s["reason"] and s.get("name") == "agent-one" for s in data["skipped"])

    # Toggle persists and makes it appear in GET /api/skills.
    tog = client.post("/api/skills/discovered/toggle",
                      json={"origin": "agents", "name": "agent-one", "enabled": True})
    assert tog.status_code == 200
    assert tog.json()["enabled"] is True
    assert "agent-one" in {r["name"] for r in client.get("/api/skills").json()["skills"]}
    saved = json.loads((data_dir / "global_skill_state.json").read_text(encoding="utf-8"))
    assert saved["agents:agent-one"] is True
    bad = client.post("/api/skills/discovered/toggle",
                      json={"origin": "nope", "name": "agent-one", "enabled": True})
    assert bad.status_code in (400, 422)


def test_routes_reject_external_writes_read_only_and_add_collision(env):
    zroot, data_dir = env["zroot"], env["data_dir"]
    path = _write_skill(zroot / "global-one", "global-one", description="global skill")
    original = path.read_text(encoding="utf-8")
    client = env["client"]
    folder = str((zroot / "global-one").resolve())

    for method, url, body in [
        ("PUT", "/api/skills/global-one", {"description": "hacked"}),
        ("DELETE", "/api/skills/global-one", None),
        ("POST", "/api/skills/global-one/markdown", {"markdown": "---\nname: x\ndescription: y\n---\nbody\n"}),
        ("POST", "/api/skills/global-one/test", {"task": "do it"}),
    ]:
        res = client.request(method, url, json=body)
        assert res.status_code in (400, 403, 409), (method, url, res.status_code, res.text)
        detail = str(res.json().get("detail", ""))
        assert "read-only" in detail.lower() and folder in detail

    assert path.read_text(encoding="utf-8") == original

    add = client.post("/api/skills/add", json={
        "name": "global-one", "description": "copy", "procedure": ["step"],
        "status": "published",
    })
    assert add.status_code in (400, 409)
    assert folder in str(add.json().get("detail", ""))
    assert not (data_dir / "skills" / "general" / "global-one").exists()

    audit = client.post("/api/skills/audit-all", json={"scope": "selected", "names": ["global-one"]})
    assert audit.status_code in (400, 403, 409)
    assert folder in str(audit.json().get("detail", ""))


def test_slash_catalog_invoke_and_search_include_external_without_usage(env, monkeypatch):
    zroot, data_dir = env["zroot"], env["data_dir"]
    _write_managed(data_dir, "managed-one")
    _write_skill(zroot / "global-one", "global-one", description="global slash skill")
    sm = env["sm"]
    client = env["client"]

    calls = []
    real_record_use = sm.record_use

    def tracking(name, owner=None):
        calls.append(name)
        return real_record_use(name, owner=owner)

    monkeypatch.setattr(sm, "record_use", tracking)

    cat = client.get("/api/skills/slash-catalog")
    assert cat.status_code == 200
    entries = {e["name"]: e for e in cat.json()["skills"]}
    assert {"managed-one", "global-one"} <= set(entries)
    assert entries["global-one"]["uses"] == 0
    assert entries["global-one"].get("read_only") is True

    inv = client.post("/api/skills/global-one/invoke", json={"request": "do it"})
    assert inv.status_code == 200
    assert "global-one" in inv.json()["message"]
    assert "global-one" not in calls

    inv_m = client.post("/api/skills/managed-one/invoke", json={"request": "do it"})
    assert inv_m.status_code == 200
    assert "managed-one" in calls

    search = client.post("/api/skills/search", json={"query": "global slash skill"})
    assert search.status_code == 200
    assert "global-one" in {s["name"] for s in search.json()["skills"]}

    # /index remains the managed prompt index — no external injection in slice 1.
    idx = client.get("/api/skills/index")
    assert idx.status_code == 200
    assert "global-one" not in {s["name"] for s in idx.json()["index"]}


def test_toggle_authorization_single_vs_multi_account(env):
    class AuthMgr:
        is_configured = True

        def __init__(self, users, admins):
            self.users = {u: {} for u in users}
            self.admins = set(admins)

        def is_admin(self, user):
            return user in self.admins

    client = env["client"]
    app = env["app"]
    app.state.auth_manager = AuthMgr(["alice", "bob"], ["bob"])
    # Two accounts + non-admin -> forbidden.
    res = client.post("/api/skills/discovered/toggle",
                      json={"origin": "agents", "name": "x", "enabled": True})
    assert res.status_code == 403
    app.state.auth_manager = AuthMgr(["alice", "bob"], ["alice"])
    res = client.post("/api/skills/discovered/toggle",
                      json={"origin": "agents", "name": "x", "enabled": True})
    assert res.status_code == 200
    # Single account owner is allowed.
    app.state.auth_manager = AuthMgr(["alice"], [])
    res = client.post("/api/skills/discovered/toggle",
                      json={"origin": "agents", "name": "x", "enabled": False})
    assert res.status_code == 200
