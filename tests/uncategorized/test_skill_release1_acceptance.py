"""Release 1 acceptance: cache scale, revocation, and owner visibility."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from services.memory import skill_catalog
from services.memory.skill_catalog import reset_catalogs
from services.memory.skills import SkillsManager


def _write_skill(
    data_dir: Path,
    name: str,
    *,
    owner: str = "alice",
    category: str = "general",
    description: str = "A procedure",
    body: str = "1. step one",
    references: dict[str, str] | None = None,
) -> Path:
    skill_dir = data_dir / "skills" / category / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    path = skill_dir / "SKILL.md"
    path.write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        f"owner: {owner}\n"
        "status: published\n"
        "source: learned\n"
        "---\n\n## Procedure\n"
        f"{body}\n",
        encoding="utf-8",
    )
    for rel, text in (references or {}).items():
        target = skill_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _clean_registry():
    reset_catalogs()
    yield
    reset_catalogs()


def test_500_bundle_warm_reads_do_zero_walks_and_zero_parses(tmp_path):
    for i in range(500):
        _write_skill(tmp_path, f"skill-{i:03d}", description=f"procedure {i}")

    sm = SkillsManager(str(tmp_path))
    assert len(sm.index_for(owner="alice")) == 500

    walks = 0
    parses = 0
    real_walk = os.walk
    real_from_markdown = skill_catalog.Skill.from_markdown

    def counting_walk(*args, **kwargs):
        nonlocal walks
        walks += 1
        return real_walk(*args, **kwargs)

    def counting_from_markdown(*args, **kwargs):
        nonlocal parses
        parses += 1
        return real_from_markdown(*args, **kwargs)

    import unittest.mock as mock

    with mock.patch.object(skill_catalog.os, "walk", counting_walk), \
         mock.patch.object(
             skill_catalog.Skill,
             "from_markdown",
             staticmethod(counting_from_markdown),
         ):
        first = SkillsManager(str(tmp_path)).index_for(owner="alice")
        second = SkillsManager(str(tmp_path)).index_for(owner="alice")

    assert first == second
    assert walks == 0
    assert parses == 0


def test_manual_reassignment_before_and_after_refresh(tmp_path, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(skill_catalog, "_monotonic", lambda: clock[0])

    path = _write_skill(
        tmp_path,
        "handoff",
        owner="alice",
        body="alice body",
        references={"references/notes.txt": "alice notes"},
    )
    sm = SkillsManager(str(tmp_path))
    assert [s["name"] for s in sm.index_for(owner="alice")] == ["handoff"]

    path.write_text(
        path.read_text(encoding="utf-8").replace("owner: alice", "owner: bob"),
        encoding="utf-8",
    )

    # Before the refresh window: stale name/description, but live ownership
    # still denies the body and reference.
    assert [s["name"] for s in sm.index_for(owner="alice")] == ["handoff"]
    assert sm.load_for_reader("handoff", owner="alice") is None
    assert sm.read_reference_for_reader(
        "handoff", "references/notes.txt", owner="alice"
    ) is None
    assert [s["name"] for s in sm.index_for(owner="bob")] == []

    clock[0] += skill_catalog.REFRESH_INTERVAL_SECONDS + 1
    assert [s["name"] for s in sm.index_for(owner="alice")] == []
    assert [s["name"] for s in sm.index_for(owner="bob")] == ["handoff"]
    assert sm.load_for_reader("handoff", owner="bob")["results"].startswith("---")
    assert sm.read_reference_for_reader(
        "handoff", "references/notes.txt", owner="bob"
    )["results"] == "alice notes"


def test_app_managed_revision_revokes_former_owner_immediately(tmp_path):
    path = _write_skill(tmp_path, "handoff", owner="alice", body="alice body")
    worker_a = SkillsManager(str(tmp_path))
    worker_b = SkillsManager(str(tmp_path))
    assert [s["name"] for s in worker_a.index_for(owner="alice")] == ["handoff"]
    assert [s["name"] for s in worker_b.index_for(owner="alice")] == ["handoff"]

    path.write_text(
        path.read_text(encoding="utf-8").replace("owner: alice", "owner: bob"),
        encoding="utf-8",
    )
    worker_a.catalog.bump_revision()

    assert [s["name"] for s in worker_b.index_for(owner="alice")] == []
    assert [s["name"] for s in worker_b.index_for(owner="bob")] == ["handoff"]
    assert worker_b.load_for_reader("handoff", owner="alice") is None
    assert worker_b.load_for_reader("handoff", owner="bob")["results"].startswith("---")


def test_create_rename_delete_and_same_name_under_two_owners(tmp_path):
    _write_skill(
        tmp_path,
        "same-name",
        owner="alice",
        category="alice-cat",
        description="alice only",
        body="alice body",
        references={"references/a.txt": "alice ref"},
    )
    _write_skill(
        tmp_path,
        "same-name",
        owner="bob",
        category="bob-cat",
        description="bob only",
        body="bob body",
        references={"references/b.txt": "bob ref"},
    )
    sm = SkillsManager(str(tmp_path))

    assert [s["description"] for s in sm.index_for(owner="alice")] == ["alice only"]
    assert [s["description"] for s in sm.index_for(owner="bob")] == ["bob only"]
    assert "alice body" in sm.load_for_reader("same-name", owner="alice")["results"]
    assert "bob body" in sm.load_for_reader("same-name", owner="bob")["results"]
    assert sm.read_reference_for_reader(
        "same-name", "references/a.txt", owner="alice"
    )["results"] == "alice ref"
    assert sm.read_reference_for_reader(
        "same-name", "references/b.txt", owner="bob"
    )["results"] == "bob ref"

    sm.record_use("same-name", owner="alice")
    assert sm.update_skill("same-name", {"name": "alice-renamed"}, owner="alice")
    assert [s["name"] for s in sm.index_for(owner="alice")] == ["alice-renamed"]
    assert [s["name"] for s in sm.index_for(owner="bob")] == ["same-name"]
    assert sm.load(owner="alice")[0]["uses"] == 1

    assert sm.delete_skill("same-name", owner="bob")
    assert sm.index_for(owner="bob") == []
