"""Release 1: the skill catalog cache.

These tests pin the observable contract from the plan:

* warm reads inside the refresh window perform zero directory walks and zero
  Markdown parses;
* a direct one-file edit refreshes only that entry after the refresh window;
* an app-managed write publishes a revision so another worker sees it
  immediately;
* ownership filtering happens before anything is rendered;
* the cached catalogue is content-compatible with the old disk scan.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from services.memory import skill_catalog
from services.memory.skill_catalog import get_catalog, reset_catalogs
from services.memory.skills import SkillsManager


def _write_skill(
    data_dir: Path,
    name: str,
    *,
    owner: str | None = "alice",
    description: str = "A test procedure",
    category: str = "general",
    status: str = "published",
    body: str = "1. do the thing",
) -> Path:
    skill_dir = data_dir / "skills" / category / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"name: {name}",
        f"description: {description}",
        f"category: {category}",
        f"status: {status}",
        "confidence: 0.9",
        "source: learned",
    ]
    if owner:
        lines.append(f"owner: {owner}")
    lines += [
        "---",
        "",
        "## When to Use",
        "- when testing",
        "",
        "## Procedure",
        body,
        "",
    ]
    path = skill_dir / "SKILL.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _clean_registry(tmp_path):
    reset_catalogs()
    yield
    reset_catalogs()


def test_warm_index_performs_zero_walks_and_zero_parses(tmp_path):
    for i in range(120):
        _write_skill(tmp_path, f"skill-{i:03d}", description=f"procedure {i}")

    sm = SkillsManager(str(tmp_path))
    assert len(sm.index_for(owner="alice")) == 120  # cold build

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
    assert walks == 0, f"warm reads walked the tree {walks} times"
    assert parses == 0, f"warm reads parsed {parses} Markdown files"


def test_direct_edit_refreshes_only_that_entry_after_window(tmp_path, monkeypatch):
    clock = [1_000_000.0]
    monkeypatch.setattr(skill_catalog, "_monotonic", lambda: clock[0])

    _write_skill(tmp_path, "one", description="old one")
    _write_skill(tmp_path, "two", description="old two")

    sm = SkillsManager(str(tmp_path))
    assert {s["description"] for s in sm.index_for(owner="alice")} == {"old one", "old two"}

    _write_skill(tmp_path, "two", description="new two")

    parses = 0
    real_from_markdown = skill_catalog.Skill.from_markdown

    def counting_from_markdown(*args, **kwargs):
        nonlocal parses
        parses += 1
        return real_from_markdown(*args, **kwargs)

    import unittest.mock as mock

    # Inside the window the old snapshot is served (the documented stale-read
    # window for direct disk edits).
    with mock.patch.object(
        skill_catalog.Skill, "from_markdown", staticmethod(counting_from_markdown)
    ):
        assert {s["description"] for s in sm.index_for(owner="alice")} == {
            "old one", "old two",
        }
        assert parses == 0

        # Advance past the 30s refresh interval: exactly the edited file is
        # reparsed, not the whole library.
        clock[0] += skill_catalog.REFRESH_INTERVAL_SECONDS + 1
        index = sm.index_for(owner="alice")

    assert {s["description"] for s in index} == {"old one", "new two"}
    assert parses == 1, f"expected one reparse, got {parses}"


def test_app_managed_write_invalidates_another_worker_immediately(tmp_path):
    reset_catalogs()
    _write_skill(tmp_path, "existing", owner="alice")

    worker_a = SkillsManager(str(tmp_path))
    worker_b = SkillsManager(str(tmp_path))
    assert [s["name"] for s in worker_a.index_for(owner="alice")] == ["existing"]
    assert [s["name"] for s in worker_b.index_for(owner="alice")] == ["existing"]

    worker_a.add_skill(
        name="fresh",
        description="created by worker A",
        procedure=["step one"],
        status="published",
        owner="alice",
    )

    # Worker B must see the new revision without waiting for the 30s window.
    assert "fresh" in [s["name"] for s in worker_b.index_for(owner="alice")]


def test_owner_filter_runs_before_rendering(tmp_path):
    _write_skill(tmp_path, "shared-name", owner="alice", description="alice only")
    # Two owners may use the same external name in different categories.
    _write_skill(
        tmp_path,
        "shared-name",
        owner="bob",
        category="bob-cat",
        description="bob only",
    )

    sm = SkillsManager(str(tmp_path))
    alice = sm.index_for(owner="alice")
    bob = sm.index_for(owner="bob")
    local = sm.index_for(owner=None)

    assert [(s["name"], s["description"]) for s in alice] == [("shared-name", "alice only")]
    assert [(s["name"], s["description"]) for s in bob] == [("shared-name", "bob only")]
    assert {s["description"] for s in local} == {"alice only", "bob only"}


def test_catalog_matches_disk_scan_contents_and_order(tmp_path):
    _write_skill(tmp_path, "zeta", owner="alice", category="dev")
    _write_skill(tmp_path, "alpha", owner="alice", category="dev")
    _write_skill(tmp_path, "middle", owner="bob", category="ops")

    sm = SkillsManager(str(tmp_path))
    catalog_rows = sm.index_for(owner="alice")

    # Mirror the pre-cache implementation's public contract: published or
    # pre-status entries only, sorted by (category, name).
    expected = []
    for path in sm._iter_skill_files():
        sk = sm._read_skill(path)
        if not sk or (sk.owner or None) != "alice":
            continue
        if sk.status not in ("published", None):
            continue
        expected.append({
            "name": sk.name,
            "description": sk.description,
            "category": sk.category,
            "status": sk.status or "published",
        })
    expected.sort(key=lambda x: (x["category"], x["name"]))

    assert catalog_rows == expected


def test_legacy_json_entries_are_cached_and_owner_filtered(tmp_path):
    import json

    (tmp_path / "skills").mkdir()
    (tmp_path / "skills.json").write_text(
        json.dumps([
            {"id": "old-one", "title": "Old One", "owner": "alice", "uses": 4},
            {"id": "old-two", "title": "Old Two", "owner": "bob"},
        ]),
        encoding="utf-8",
    )

    sm = SkillsManager(str(tmp_path))
    assert [s["name"] for s in sm.load(owner="alice")] == ["old-one"]
    assert [s["name"] for s in sm.load(owner="bob")] == ["old-two"]
    assert sm.load(owner="alice")[0]["uses"] == 4


def test_catalog_serves_body_fields_from_cached_snapshot(tmp_path):
    _write_skill(tmp_path, "cached-body", owner="alice", body="CACHED PROCEDURE BODY")
    sm = SkillsManager(str(tmp_path))
    sm.index_for(owner="alice")  # build
    rows = sm.load(owner="alice")
    assert rows[0]["procedure"] == ["CACHED PROCEDURE BODY"]


def test_body_read_checks_live_owner_before_refresh(tmp_path):
    path = _write_skill(tmp_path, "alpha", owner="alice")
    sm = SkillsManager(str(tmp_path))
    assert sm.load(owner="alice")[0]["procedure"]
    path.write_text(path.read_text().replace("owner: alice", "owner: bob"))
    assert sm.load(owner="alice") == []


@pytest.mark.parametrize("importing", [True, False])
def test_new_bundle_reserves_live_destination(tmp_path, importing):
    sm = SkillsManager(str(tmp_path))
    assert sm.index_for(owner="alice") == []
    occupied = _write_skill(tmp_path, "alpha", owner="bob")
    original = occupied.read_bytes()
    if importing:
        added = sm.import_bundle_from_files({"SKILL.md": original.decode()}, owner="alice", category="general")
    else:
        added = sm.add_skill(name="alpha", owner="alice", source="user")
    assert added["name"] == "alpha-2"
    assert occupied.read_bytes() == original


def test_catalog_publication_failure_reaches_writer(tmp_path, monkeypatch):
    sm = SkillsManager(str(tmp_path))
    replace = os.replace

    def fail_revision(src, dst):
        if dst == sm.catalog.revision_file:
            raise OSError("revision unavailable")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_revision)
    with pytest.raises(OSError, match="revision unavailable"):
        sm.add_skill(name="alpha", source="user", owner="alice")
