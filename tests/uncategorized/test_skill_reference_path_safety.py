"""Reference reads must never escape the skill bundle.

`read_skill_reference` resolves the target with realpath and checks it against
the bundle root. On Windows, `os.path.commonpath` raises ValueError when the
target is on another drive; that used to surface as a 500 instead of a clean
denial. Absolute paths outside the bundle must return None on every platform.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from services.memory.skill_catalog import reset_catalogs
from services.memory.skills import SkillsManager


def _write_skill(data_dir: Path, name: str, owner: str = "alice") -> Path:
    skill_dir = data_dir / "skills" / "general" / name
    refs = skill_dir / "references"
    refs.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        "description: test\n"
        f"owner: {owner}\n"
        "status: published\n"
        "---\n\n## Procedure\n1. step\n",
        encoding="utf-8",
    )
    (refs / "notes.txt").write_text("bundle notes", encoding="utf-8")
    return skill_dir


@pytest.fixture(autouse=True)
def _clean_registry():
    reset_catalogs()
    yield
    reset_catalogs()


def test_reference_outside_bundle_returns_none(tmp_path):
    _write_skill(tmp_path, "alpha")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")

    sm = SkillsManager(str(tmp_path))
    assert sm.read_skill_reference("alpha", str(outside), owner="alice") is None


def test_reference_inside_bundle_still_reads(tmp_path):
    _write_skill(tmp_path, "alpha")
    sm = SkillsManager(str(tmp_path))
    assert sm.read_skill_reference(
        "alpha", "references/notes.txt", owner="alice"
    ) == "bundle notes"


@pytest.mark.skipif(os.name != "nt", reason="drive letters are Windows-only")
def test_reference_on_another_drive_returns_none(tmp_path):
    _write_skill(tmp_path, "alpha")
    drive = (tmp_path.drive or "C:").rstrip(":").upper()
    other = "D:" if drive != "D" else "C:"
    sm = SkillsManager(str(tmp_path))
    # Must deny cleanly instead of raising ValueError from commonpath.
    assert sm.read_skill_reference(
        "alpha", f"{other}\\Windows\\win.ini", owner="alice"
    ) is None
