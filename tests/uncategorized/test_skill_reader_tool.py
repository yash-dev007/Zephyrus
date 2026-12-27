"""Release 2: bounded suggestions and the read-only ``skill`` tool.

Explicit selection keeps the slash route. Automatic discovery gets a bounded
catalogue and one read-only tool (search / load / reference). The mixed
``manage_skills`` tool stays the authoring path and remains blocked in plan mode.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from services.memory.skill_catalog import (
    MAX_SUGGESTION_BYTES,
    MAX_SUGGESTIONS,
    render_bounded_suggestions,
)
from services.memory.skills import SkillsManager
from src.skill_rollout import skill_reader_enabled
from src.tool_security import (
    PLAN_MODE_READONLY_TOOLS,
    plan_mode_disabled_tools,
)


def _write_skill(
    data_dir: Path,
    name: str,
    *,
    owner: str = "alice",
    description: str = "A procedure",
    status: str = "published",
    body: str = "1. step one",
    references: dict[str, str] | None = None,
) -> None:
    skill_dir = data_dir / "skills" / "general" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        f"owner: {owner}\n"
        f"status: {status}\n"
        "source: learned\n"
        "---\n\n## Procedure\n"
        f"{body}\n",
        encoding="utf-8",
    )
    for rel, text in (references or {}).items():
        target = skill_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


@pytest.fixture(autouse=True)
def _patch_data_dir(tmp_path, monkeypatch):
    import src.constants as constants

    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path), raising=False)
    monkeypatch.setenv("ZEPHYRUS_SKILL_READER", "1")
    # Fresh catalog/usage state per test.
    from services.memory.skill_catalog import reset_catalogs
    from services.memory.skill_usage import reset_usage_stores

    reset_catalogs()
    reset_usage_stores()
    yield
    reset_catalogs()
    reset_usage_stores()


def _call(payload: dict, **kwargs) -> dict:
    from src.tools.system import do_skill

    return asyncio.run(do_skill(json.dumps(payload), **kwargs))


def test_search_returns_at_most_six_and_finds_named_skill(tmp_path):
    for i in range(10):
        _write_skill(tmp_path, f"skill-{i}", description=f"procedure {i}")
    _write_skill(tmp_path, "deploy-release", description="Deploy the release safely")

    all_results = _call({"action": "search"})
    assert len(all_results["skills"]) <= MAX_SUGGESTIONS

    hit = _call({"action": "search", "query": "deploy release"})
    assert [s["name"] for s in hit["skills"]][0] == "deploy-release"
    assert len(hit["skills"]) <= MAX_SUGGESTIONS


def test_search_and_load_respect_owner_isolation(tmp_path):
    _write_skill(tmp_path, "alice-skill", owner="alice", description="Alice only")
    _write_skill(tmp_path, "bob-skill", owner="bob", description="Bob only")

    alice = _call({"action": "search", "query": "skill"}, owner="alice")
    names = [s["name"] for s in alice["skills"]]
    assert "alice-skill" in names
    assert "bob-skill" not in names

    denied = _call({"action": "load", "name": "bob-skill"}, owner="alice")
    assert "error" in denied
    assert "results" not in denied or not denied.get("results")


def test_ineligible_draft_and_foreign_owner_return_no_content(tmp_path):
    _write_skill(tmp_path, "user-draft", owner="alice", status="draft")
    _write_skill(tmp_path, "teacher-draft", owner="alice", status="draft")
    # Mark the teacher draft the way the teacher loop does.
    path = tmp_path / "skills" / "general" / "teacher-draft" / "SKILL.md"
    path.write_text(
        path.read_text(encoding="utf-8").replace("source: learned", "source: teacher-escalation"),
        encoding="utf-8",
    )

    draft = _call({"action": "load", "name": "user-draft"}, owner="alice")
    assert "error" in draft
    teacher = _call({"action": "load", "name": "teacher-draft"}, owner="alice")
    assert teacher.get("results", "").startswith("---")


def test_load_reports_truncation_and_allows_continuation(tmp_path):
    body = "A" * 25_000
    _write_skill(tmp_path, "long-skill", body=body)

    first = _call({"action": "load", "name": "long-skill"}, owner="alice")
    assert first["truncated"] is True
    assert first["next_offset"] > 0
    assert len(first["results"]) <= first["limit"]

    rest = _call(
        {"action": "load", "name": "long-skill", "offset": first["next_offset"]},
        owner="alice",
    )
    assert rest["results"]
    assert rest["truncated"] is False


def test_load_returns_bounded_relative_reference_names(tmp_path):
    refs = {f"references/note-{i:02d}.txt": f"note {i}" for i in range(25)}
    _write_skill(tmp_path, "with-refs", references=refs)

    result = _call({"action": "load", "name": "with-refs"}, owner="alice")
    assert result["references"]
    assert len(result["references"]) <= 20
    assert "SKILL.md" not in result["references"]
    assert all(not ref.startswith("/") for ref in result["references"])


def test_reference_reports_truncation_and_continuation(tmp_path):
    _write_skill(
        tmp_path,
        "with-long-ref",
        references={"references/long.txt": "A" * 25_000},
    )

    first = _call(
        {"action": "reference", "name": "with-long-ref", "path": "references/long.txt"},
        owner="alice",
    )
    assert first["truncated"] is True
    assert first["next_offset"] > 0

    rest = _call(
        {
            "action": "reference",
            "name": "with-long-ref",
            "path": "references/long.txt",
            "offset": first["next_offset"],
        },
        owner="alice",
    )
    assert rest["results"]
    assert rest["truncated"] is False


def test_reference_reader_confines_to_bundle(tmp_path):
    _write_skill(
        tmp_path, "with-ref", references={"references/notes.txt": "bundle notes"}
    )
    (tmp_path / "skills" / "general" / "secret.txt").write_text(
        "outside the bundle", encoding="utf-8"
    )

    ok = _call(
        {"action": "reference", "name": "with-ref", "path": "references/notes.txt"},
        owner="alice",
    )
    assert ok["results"] == "bundle notes"

    denied = _call(
        {"action": "reference", "name": "with-ref", "path": "../secret.txt"},
        owner="alice",
    )
    assert "error" in denied


def test_reader_is_disabled_when_manage_skills_is_disabled(tmp_path):
    _write_skill(tmp_path, "alpha")
    blocked = _call(
        {"action": "load", "name": "alpha"},
        owner="alice",
        disabled_tools={"manage_skills"},
    )
    assert "error" in blocked
    assert "results" not in blocked or not blocked.get("results")


def test_reader_load_records_one_use(tmp_path):
    _write_skill(tmp_path, "alpha")
    _call({"action": "load", "name": "alpha"}, owner="alice")

    sm = SkillsManager(str(tmp_path))
    row = sm.load(owner="alice")[0]
    assert row["uses"] == 1
    assert row["matched"] == 0


def test_plan_mode_allows_skill_reader_but_not_authoring():
    assert "skill" in PLAN_MODE_READONLY_TOOLS
    assert "manage_skills" not in PLAN_MODE_READONLY_TOOLS
    disabled = plan_mode_disabled_tools()
    assert "skill" not in disabled
    assert "manage_skills" in disabled


def test_bounded_suggestions_obey_count_and_byte_limits():
    entries = [
        {
            "name": f"skill-{i}",
            "description": " très-long-description-" * 40,
            "status": "published",
            "category": "general",
        }
        for i in range(20)
    ]
    block = render_bounded_suggestions(entries)
    assert block
    assert len(block.encode("utf-8")) <= MAX_SUGGESTION_BYTES
    assert block.count("\n- ") <= MAX_SUGGESTIONS


def test_bounded_suggestions_omit_block_on_empty_catalogue():
    assert render_bounded_suggestions([]) == ""


def test_rollout_switch_defaults_off(monkeypatch):
    """Existing prompt tests keep the legacy rendering until evaluation passes."""
    monkeypatch.delenv("ZEPHYRUS_SKILL_READER")
    assert skill_reader_enabled() is False


def test_execution_checks_rollout_and_owner_preference(tmp_path, monkeypatch):
    _write_skill(tmp_path, "demo", owner="alice")
    request = {"action": "load", "name": "demo"}
    monkeypatch.setenv("ZEPHYRUS_SKILL_READER", "0")
    assert _call(request, owner="alice")["exit_code"] == 1
    monkeypatch.setenv("ZEPHYRUS_SKILL_READER", "1")
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: {"skills_enabled": False})
    assert _call(request, owner="alice")["exit_code"] == 1


def test_runtime_platform_applies_to_every_reader_operation(tmp_path, monkeypatch):
    _write_skill(tmp_path, "demo", references={"guide.txt": "read me"})
    path = tmp_path / "skills/general/demo/SKILL.md"
    path.write_text(path.read_text().replace("owner: alice", "owner: alice\nplatforms: [windows]"))
    monkeypatch.setattr("services.memory.skills.RUNTIME_PLATFORM", "linux")
    sm = SkillsManager(str(tmp_path))
    assert sm.select_for_turn("demo", owner="alice") == []
    assert _call({"action": "search", "query": "demo"}, owner="alice")["count"] == 0
    for action in ("load", "reference"):
        assert _call({"action": action, "name": "demo", "path": "guide.txt"}, owner="alice")["exit_code"] == 1


def test_empty_description_leaves_room_for_next_match():
    text = render_bounded_suggestions([
        {"name": "empty", "description": ""},
        {"name": "next", "description": "Has a description"},
    ], max_items=1)
    assert "Has a description" in text
