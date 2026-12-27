"""Owner-scope fail-closed behavior for authenticated deployments."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from services.memory.skill_catalog import reset_catalogs
from services.memory.skills import SkillsManager


def _write_skill(data_dir: Path, name: str, owner: str = "alice") -> None:
    skill_dir = data_dir / "skills" / "general" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {name} procedure\n"
        f"owner: {owner}\n"
        "status: published\n"
        "---\n\n## Procedure\n1. step\n",
        encoding="utf-8",
    )


def _write_auth(data_dir: Path) -> None:
    (data_dir / "auth.json").write_text(
        json.dumps({"users": {"alice": {"password_hash": "x", "is_admin": True}}}),
        encoding="utf-8",
    )


@pytest.fixture(autouse=True)
def _clean_registry():
    reset_catalogs()
    yield
    reset_catalogs()


def test_absent_owner_fails_closed_when_auth_is_configured(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha")
    _write_auth(tmp_path)
    monkeypatch.setenv("AUTH_ENABLED", "true")

    sm = SkillsManager(str(tmp_path))
    assert sm.index_for(owner=None) == []
    assert sm.load(owner=None) == []
    assert sm.get_relevant_skills("alpha") == []
    assert sm.load_for_reader("alpha", owner=None) is None
    assert [s["name"] for s in sm.index_for(owner="alice")] == ["alpha"]


def test_absent_owner_is_local_context_when_auth_is_disabled(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha")
    _write_auth(tmp_path)
    monkeypatch.setenv("AUTH_ENABLED", "false")

    sm = SkillsManager(str(tmp_path))
    assert [s["name"] for s in sm.index_for(owner=None)] == ["alpha"]
    assert sm.load_for_reader("alpha", owner=None)["results"].startswith("---")


def test_absent_owner_is_local_context_without_auth_file(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha")
    monkeypatch.setenv("AUTH_ENABLED", "true")

    sm = SkillsManager(str(tmp_path))
    assert [s["name"] for s in sm.index_for(owner=None)] == ["alpha"]


def test_owner_scoped_add_and_load_work_when_auth_is_configured(tmp_path, monkeypatch):
    _write_auth(tmp_path)
    monkeypatch.setenv("AUTH_ENABLED", "true")

    sm = SkillsManager(str(tmp_path))
    entry = sm.add_skill(
        name="beta",
        description="Beta procedure",
        procedure=["step one"],
        status="published",
        owner="alice",
    )
    assert entry["name"] == "beta"
    assert [s["name"] for s in sm.load(owner="alice")] == ["beta"]
    assert [s["name"] for s in sm.index_for(owner="alice")] == ["beta"]

    duplicate = sm.add_skill(
        name="beta",
        description="Beta procedure",
        procedure=["step one"],
        status="published",
        owner="alice",
    )
    assert duplicate.get("_deduped") is True


def test_manage_skills_write_requires_owner_when_auth_is_configured(tmp_path, monkeypatch):
    import asyncio
    import json

    import src.constants as constants

    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path), raising=False)
    _write_auth(tmp_path)
    monkeypatch.setenv("AUTH_ENABLED", "true")

    from src.tools.system import do_manage_skills

    result = asyncio.run(
        do_manage_skills(
            json.dumps({"action": "add", "name": "gamma", "procedure": ["step"]})
        )
    )
    assert "error" in result
    assert not (tmp_path / "skills" / "general" / "gamma").exists()
