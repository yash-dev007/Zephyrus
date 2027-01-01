"""Global skill collisions, extractor/backup skips, tool schema availability."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from services.memory import skill_discovery as sd
from services.memory import skill_extractor as se
from services.memory.skill_discovery import ExternalSkillCollisionError, reset_discovery_cache
from services.memory.skill_importer import SkillImportError
from services.memory.skills import SkillsManager


def _write_skill(folder: Path, name: str, *, description: str = "desc",
                 extra_fm: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", f"description: {description}"]
    if extra_fm:
        lines.append(extra_fm)
    lines += ["---", "", "## Procedure", "1. step", ""]
    path = folder / "SKILL.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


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
    yield {"home": home, "data_dir": data_dir, "zroot": zroot, "aroot": aroot,
           "sm": SkillsManager(str(data_dir))}
    reset_discovery_cache()


def test_add_and_import_bundle_refuse_external_collision(env):
    zroot, data_dir = env["zroot"], env["data_dir"]
    folder = zroot / "taken"
    _write_skill(folder, "taken")
    sm = env["sm"]

    with pytest.raises(ExternalSkillCollisionError) as exc:
        sm.add_skill(name="taken", description="copy", procedure=["x"], owner="alice")
    assert str(folder.resolve()) in str(exc.value)

    bundle = {
        "SKILL.md": "---\nname: taken\ndescription: copy\n---\n\n## Procedure\n1. x\n",
    }
    with pytest.raises(SkillImportError) as imp:
        sm.import_bundle_from_files(bundle, owner="alice")
    assert str(folder.resolve()) in str(imp.value)
    assert not (data_dir / "skills").exists() or not list((data_dir / "skills").rglob("SKILL.md"))


def test_update_rename_into_external_collision_is_refused(env):
    data_dir, zroot = env["data_dir"], env["zroot"]
    sm = env["sm"]
    sm.add_skill(name="mine", description="mine", procedure=["x"], owner="alice", source="user")
    _write_skill(zroot / "taken", "taken")

    with pytest.raises(ExternalSkillCollisionError) as exc:
        sm.update_skill("mine", {"name": "taken"}, owner="alice")
    assert str((zroot / "taken").resolve()) in str(exc.value)
    names = {r["name"] for r in sm.load(owner="alice")}
    assert "mine" in names and "taken" not in names


def test_extractor_skips_when_llm_skill_collides_with_external(env, monkeypatch):
    zroot = env["zroot"]
    _write_skill(zroot / "taken-skill", "taken-skill")
    sm = env["sm"]

    class Session:
        session_id = "s1"
        def get_context_messages(self):
            return [{"role": "user", "content": "do the thing"}]

    async def fake_llm(*args, **kwargs):
        return json.dumps({
            "title": "Taken Skill",
            "problem": "p",
            "solution": "s",
            "steps": ["a", "b", "c"],
            "tags": ["t"],
            "confidence": 0.9,
        })

    monkeypatch.setattr("src.llm_core.llm_call_async", fake_llm)
    result = asyncio.run(se.maybe_extract_skill(
        Session(), sm, "http://x", "m", {}, round_count=2, tool_count=2, owner="alice",
    ))
    assert result is None
    assert not list((env["data_dir"] / "skills").rglob("SKILL.md"))


def test_backup_import_skips_external_collision(env, monkeypatch):
    import routes.backup_routes as br

    zroot, data_dir = env["zroot"], env["data_dir"]
    _write_skill(zroot / "taken", "taken")
    sm = env["sm"]
    monkeypatch.setattr(br, "require_admin", lambda request: None)
    monkeypatch.setattr(br, "get_current_user", lambda request: "alice")
    monkeypatch.setattr(br, "load_settings", lambda: {})
    monkeypatch.setattr(br, "save_settings", lambda s: None)
    monkeypatch.setattr(br, "load_features", lambda: {})
    monkeypatch.setattr(br, "save_features", lambda f: None)
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda user: {})
    monkeypatch.setattr("routes.prefs_routes._save_for_user", lambda user, p: None)

    class Mem:
        def load_all(self): return []
        def save(self, rows): pass
    class Presets:
        def get_all(self): return {}
        def save(self, d): pass

    router = br.setup_backup_routes(Mem(), Presets(), sm)
    endpoint = next(r.endpoint for r in router.routes
                    if r.path == "/api/import" and "POST" in getattr(r, "methods", set()))

    class Req:
        async def json(self):
            return {"skills": [{"name": "taken", "title": "Taken", "description": "copy"}]}

    res = asyncio.run(endpoint(Req()))
    assert res["ok"] is True
    assert res.get("skipped_skills")
    assert not list((data_dir / "skills").rglob("SKILL.md")) if (data_dir / "skills").exists() else True


def test_ensure_user_skills_dir_best_effort(monkeypatch, tmp_path):
    from src import runtime_paths
    target = tmp_path / "home" / ".zephyrus" / "skills"
    monkeypatch.setattr(runtime_paths, "get_user_skills_dir", lambda: str(target))
    assert runtime_paths.ensure_user_skills_dir() == str(target)
    assert target.is_dir()

    monkeypatch.setattr(runtime_paths.os, "makedirs", lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
    assert runtime_paths.ensure_user_skills_dir() is None


def test_tool_selection_exposes_skill_tools_for_enabled_external_without_unlocking(env, monkeypatch):
    from src.agent.tool_selection import select_tools

    zroot, data_dir = env["zroot"], env["data_dir"]
    _write_skill(zroot / "only-global", "only-global", description="Only global",
                 extra_fm="requires_toolsets: [web_search]")
    monkeypatch.setenv("ZEPHYRUS_SKILL_READER", "1")
    monkeypatch.setattr("src.skill_rollout.skill_reader_enabled", lambda: True)

    # Only external skills exist; no managed skills.
    assert env["sm"].load(owner="alice") == []
    assert env["sm"].index_for(owner="alice") == []

    selection = asyncio.run(select_tools(
        intent={}, low_signal_turn=False, retrieval_query="only global",
        workspace=None, guide_only=False, uploaded_files=[], forced_tools=None,
        disabled_tools=set(), mcp_mgr=None, mcp_disabled_map={}, owner="alice",
        active_document_relevant=False, prompt_active_document=None,
        zephyrus_qwen_finetune_model=False, last_user="only global",
        relevant_tools={"read_file"},
    ))
    assert "manage_skills" in selection.relevant_tools
    assert "skill" in selection.relevant_tools
    # External requires_toolsets is filter-only and never unlocks tools.
    assert "web_search" not in selection.relevant_tools
    assert selection.skill_selection in (None, [])
