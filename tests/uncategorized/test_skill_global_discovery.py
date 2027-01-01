"""Global user skills discovery, containment, toggle, and enablement (slice 1)."""

from __future__ import annotations

import json
import os
import stat
import time
from pathlib import Path

import pytest

from services.memory import skill_discovery as sd


def _skill(folder: Path, *, name: str | None = None, description: str | None = None,
           body: str = "## Procedure\n1. do the thing\n", extra_fm: str = "",
           filename: str = "SKILL.md", bom: bool = False) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["---"]
    if name is not None:
        lines.append(f"name: {name}")
    if description is not None:
        lines.append(f"description: {description}")
    if extra_fm:
        lines.append(extra_fm.rstrip("\n"))
    lines += ["---", "", body]
    text = "\n".join(lines)
    if bom:
        text = "\ufeff" + text
    path = folder / filename
    path.write_text(text, encoding="utf-8")
    return path


def _roots(tmp_path: Path) -> list[tuple[str, str]]:
    z = tmp_path / "home" / ".zephyrus" / "skills"
    a = tmp_path / "home" / ".agents" / "skills"
    z.mkdir(parents=True, exist_ok=True)
    a.mkdir(parents=True, exist_ok=True)
    return [("zephyrus", str(z)), ("agents", str(a))]


def _discover(roots, **kwargs):
    return sd.discover_global_skills(roots=roots, **kwargs)


def _names(result, *, active_only=False):
    return [c["name"] for c in result["candidates"]
            if not active_only or c.get("active")]


def test_generic_skill_with_only_name_description_and_free_form_body(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    _skill(zroot / "plain", name="plain-skill", description="Does plain things",
           body="Just some free form notes.\nSecond line.\n")

    result = _discover(roots)
    cand = next(c for c in result["candidates"] if c["name"] == "plain-skill")
    assert cand["description"] == "Does plain things"
    assert cand["category"] == "global"
    assert cand["source"] == "external"
    assert cand["read_only"] is True
    assert cand["origin"] == "zephyrus"
    assert cand["origin_path"] == str((zroot / "plain").resolve())
    assert cand["scope"] == "global"
    assert cand["enabled"] is True
    assert cand["active"] is True
    assert "free form notes" in cand["body_extra"]
    assert "free form notes" in cand["_raw_markdown"]


def test_missing_frontmatter_falls_back_to_folder_name_and_first_body_line(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    folder = zroot / "My Cool Skill"
    folder.mkdir()
    (folder / "SKILL.md").write_text("\n\n# Title line\n\nMore text\n", encoding="utf-8")

    result = _discover(roots)
    cand = next(c for c in result["candidates"] if c["origin_path"] == str(folder.resolve()))
    assert cand["name"] == "my-cool-skill"
    assert cand["description"] == "# Title line"
    assert cand["active"] is True


def test_uppercase_skill_filename_and_windows_bom(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    _skill(zroot / "upper", name="upper-skill", description="Upper", filename="SKILL.MD", bom=True)

    result = _discover(roots)
    assert "upper-skill" in _names(result, active_only=True)


def test_missing_empty_malformed_and_unreadable_entries_are_skipped(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    (zroot / "no-md").mkdir(parents=True)
    (zroot / "empty-md").mkdir()
    (zroot / "empty-md" / "SKILL.md").write_text("   \n", encoding="utf-8")
    (zroot / "bad-fm").mkdir()
    (zroot / "bad-fm" / "SKILL.md").write_text("---\nnot a key line\n---\n\nbody\n", encoding="utf-8")
    (zroot / "unclosed-fm").mkdir()
    (zroot / "unclosed-fm" / "SKILL.md").write_text("---\nname: x\ndescription: y\n\nbody\n", encoding="utf-8")
    (zroot / "no-desc").mkdir()
    (zroot / "no-desc" / "SKILL.md").write_text("---\nname: only-name\n---\n\n", encoding="utf-8")

    result = _discover(roots)
    assert result["candidates"] == []
    reasons = {Path(s["origin_path"]).name: s["reason"] for s in result["skipped"]}
    assert "SKILL.md" in reasons["no-md"]
    assert "SKILL.md" in reasons["empty-md"]
    assert "frontmatter" in reasons["bad-fm"]
    assert "frontmatter" in reasons["unclosed-fm"]
    assert "description" in reasons["no-desc"] or "name" in reasons["no-desc"]


def test_hyphenated_and_block_scalar_frontmatter_are_accepted(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    folder = zroot / "agent-skill"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\n"
        "name: agent-skill\n"
        "description: >\n"
        "  folded description\n"
        "allowed-tools: Read, Grep\n"
        "---\n\nbody\n",
        encoding="utf-8",
    )

    result = _discover(roots)
    cand = next(c for c in result["candidates"] if c["name"] == "agent-skill")
    assert cand["active"] is True
    assert cand["description"] == "folded description"


def test_hidden_entries_and_non_skill_files_are_ignored(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    (zroot / "README.md").write_text("not a skill", encoding="utf-8")
    hidden = zroot / ".hidden-skill"
    hidden.mkdir()
    (hidden / "SKILL.md").write_text("---\nname: hidden\ndescription: x\n---\nbody\n", encoding="utf-8")

    result = _discover(roots)
    assert result["candidates"] == []
    assert result["skipped"] == []


def test_file_size_and_folder_count_caps_are_enforced(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    big = zroot / "big"
    big.mkdir()
    (big / "SKILL.md").write_text("---\nname: big\ndescription: big\n---\n" + "x" * (400 * 1024), encoding="utf-8")

    for i in range(202):
        _skill(zroot / f"s{i:03d}", name=f"s{i:03d}", description=f"skill {i}")

    result = _discover(roots)
    active = [c for c in result["candidates"] if c["active"]]
    assert len(active) <= 200
    reasons = [s["reason"] for s in result["skipped"]]
    assert any("file" in r and "cap" in r for r in reasons)
    assert any("folder" in r and "cap" in r for r in reasons)
    assert all(s.get("origin_path") for s in result["skipped"])


def test_new_skill_md_in_existing_folder_is_seen_without_restart(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    folder = zroot / "late"
    folder.mkdir()
    assert _discover(roots)["candidates"] == []

    _skill(folder, name="late-skill", description="Appeared late")
    result = _discover(roots)
    assert "late-skill" in _names(result, active_only=True)


def test_removed_and_changed_files_are_reflected_and_parse_cache_is_stat_keyed(tmp_path, monkeypatch):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    path = _skill(zroot / "changing", name="changing", description="old")

    calls = []
    real_from_markdown = sd.Skill.from_markdown

    def counting(cls, text, **kwargs):
        calls.append(text[:30])
        return real_from_markdown(text, **kwargs)

    monkeypatch.setattr(sd.Skill, "from_markdown", classmethod(counting))
    first = _discover(roots)
    assert first["candidates"][0]["description"] == "old"
    assert len(calls) == 1

    second = _discover(roots)
    assert second["candidates"][0]["description"] == "old"
    assert len(calls) == 1, "unchanged file was reparsed"

    time.sleep(0.02)
    _skill(zroot / "changing", name="changing", description="new and longer")
    third = _discover(roots)
    assert third["candidates"][0]["description"] == "new and longer"
    assert len(calls) == 2

    path.unlink()
    assert _discover(roots)["candidates"] == []


def test_precedence_managed_then_zephyrus_then_agents_with_skipped_paths(tmp_path):
    roots = _roots(tmp_path)
    zroot, aroot = Path(roots[0][1]), Path(roots[1][1])
    managed_dir = tmp_path / "managed" / "code-review"
    z_dir = zroot / "code-review"
    a_dir = aroot / "code-review"
    _skill(z_dir, name="code-review", description="zephyrus")
    _skill(a_dir, name="code-review", description="agents")
    managed = {"code-review": {"name": "code-review", "path": str(managed_dir / "SKILL.md")}}

    result = _discover(roots, managed=managed, toggles={"agents:code-review": True})
    candidates = {Path(c["origin_path"]).parent.name + ":" + c["origin"]: c for c in result["candidates"]}
    # managed wins over both external roots; zephyrus wins over agents
    z_cand = next(c for c in result["candidates"] if c["origin"] == "zephyrus")
    a_cand = next(c for c in result["candidates"] if c["origin"] == "agents")
    assert z_cand["active"] is False
    assert "shadowed by managed" in z_cand["skip_reason"]
    assert managed["code-review"]["path"] in z_cand["skip_reason"]
    assert a_cand["active"] is False
    assert "shadowed by" in a_cand["skip_reason"]
    shadowed = [s for s in result["skipped"] if "shadowed" in s["reason"]]
    assert any(managed["code-review"]["path"] in s["reason"] for s in shadowed)
    assert all(s.get("winning_path") == managed["code-review"]["path"] for s in shadowed)


def test_zephyrus_shadows_agents_when_managed_absent(tmp_path):
    roots = _roots(tmp_path)
    zroot, aroot = Path(roots[0][1]), Path(roots[1][1])
    _skill(zroot / "dup", name="dup", description="z")
    _skill(aroot / "dup", name="dup", description="a")

    result = _discover(roots, toggles={"agents:dup": True})
    z = next(c for c in result["candidates"] if c["origin"] == "zephyrus")
    a = next(c for c in result["candidates"] if c["origin"] == "agents")
    assert z["active"] is True
    assert a["active"] is False
    assert "higher-priority" in a["skip_reason"]
    assert str((zroot / "dup").resolve()) in a["skip_reason"]


def test_symlink_folder_rules_and_file_containment(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    home = tmp_path / "home"
    outside = tmp_path / "outside"
    _skill(outside / "skill", name="outside", description="outside")
    os.symlink(outside / "skill", zroot / "escaped-folder", target_is_directory=True)

    inside_home = home / "elsewhere" / "linked-skill"
    _skill(inside_home, name="home-linked", description="inside home")
    os.symlink(inside_home, zroot / "home-folder-link", target_is_directory=True)

    _skill(zroot / "good", name="good", description="good")
    os.symlink(outside / "secret.txt", zroot / "good" / "references" / "secret.txt", target_is_directory=False) if False else None
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    refs = zroot / "good" / "references"
    refs.mkdir()
    os.symlink(outside / "secret.txt", refs / "secret.txt")

    # Root itself lives outside home (mapped mount); a real child folder is allowed.
    mount = tmp_path / "mnt" / "skills"
    _skill(mount / "mounted", name="mounted", description="mounted root")
    result = _discover(roots + [("zephyrus", str(mount))], home=str(home))
    names = _names(result)
    assert "outside" not in names
    assert "home-linked" in names
    assert "good" in names
    assert "mounted" in names
    escaped = [s for s in result["skipped"] if "escaped-folder" in s["origin_path"] or "escaped-folder" in str(s.get("path"))]
    assert escaped and any("escapes" in s["reason"] for s in escaped)


def test_symlink_skill_md_outside_folder_is_rejected(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    outside = tmp_path / "outside.md"
    outside.write_text("---\nname: leak\ndescription: leak\n---\nsecret\n", encoding="utf-8")
    folder = zroot / "leak"
    folder.mkdir()
    os.symlink(outside, folder / "SKILL.md")

    result = _discover(roots)
    assert result["candidates"] == []
    assert any("escapes" in s["reason"] for s in result["skipped"])


def test_toggle_defaults_and_persistence(tmp_path):
    roots = _roots(tmp_path)
    zroot, aroot = Path(roots[0][1]), Path(roots[1][1])
    _skill(zroot / "z-one", name="z-one", description="z")
    _skill(aroot / "a-one", name="a-one", description="a")
    state = tmp_path / "data" / "global_skill_state.json"
    state.parent.mkdir()

    result = _discover(roots, state_file=str(state))
    z = next(c for c in result["candidates"] if c["name"] == "z-one")
    a = next(c for c in result["candidates"] if c["name"] == "a-one")
    assert z["enabled"] is True and z["active"] is True
    assert a["enabled"] is False and a["active"] is False
    assert "disabled" in a["skip_reason"]
    assert "default" in a["skip_reason"]

    sd.set_global_skill_enabled("agents", "a-one", True, state_file=str(state))
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert saved["agents:a-one"] is True
    result2 = _discover(roots, state_file=str(state))
    a2 = next(c for c in result2["candidates"] if c["name"] == "a-one")
    assert a2["enabled"] is True and a2["active"] is True

    sd.set_global_skill_enabled("zephyrus", "z-one", False, state_file=str(state))
    result3 = _discover(roots, state_file=str(state))
    z3 = next(c for c in result3["candidates"] if c["name"] == "z-one")
    assert z3["enabled"] is False and z3["active"] is False
    assert "user toggle" in z3["skip_reason"]


def test_stale_toggle_for_missing_skill_is_ignored(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"agents:gone": True, "zephyrus:gone": False}), encoding="utf-8")
    _skill(zroot / "fresh", name="fresh", description="fresh")

    result = _discover(roots, state_file=str(state))
    assert _names(result, active_only=True) == ["fresh"]
    assert all(c["name"] != "gone" for c in result["candidates"])


def test_platform_and_toolset_ineligible_entries_are_skipped(tmp_path):
    roots = _roots(tmp_path)
    zroot = Path(roots[0][1])
    _skill(zroot / "winonly", name="winonly", description="win",
           extra_fm="platforms: [windows]")
    _skill(zroot / "needs", name="needs", description="needs",
           extra_fm="requires_toolsets: [web_search]")
    _skill(zroot / "fallback", name="fallback", description="fallback",
           extra_fm="fallback_for_toolsets: [browser]")

    result = _discover(roots, platform="linux", active_toolsets={"browser"})
    assert _names(result, active_only=True) == []
    reasons = {s.get("name"): s["reason"] for s in result["skipped"] if s.get("name")}
    assert "platform" in reasons["winonly"]
    assert "toolset" in reasons["needs"]
    assert "toolset" in reasons["fallback"]


def _write_auth(tmp_path: Path, users):
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "auth.json").write_text(json.dumps({"users": users}), encoding="utf-8")
    return data_dir


def test_enablement_rule_env_overrides(monkeypatch, tmp_path):
    data_dir = _write_auth(tmp_path, {"a": {}, "b": {}})
    monkeypatch.delenv("ZEPHYRUS_GLOBAL_SKILLS", raising=False)
    assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is False
    for value in ("1", "true", "on"):
        monkeypatch.setenv("ZEPHYRUS_GLOBAL_SKILLS", value)
        assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is True
    for value in ("0", "false", "off"):
        monkeypatch.setenv("ZEPHYRUS_GLOBAL_SKILLS", value)
        assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is False


def test_enablement_rule_auth_shapes(monkeypatch, tmp_path):
    monkeypatch.delenv("ZEPHYRUS_GLOBAL_SKILLS", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    # Missing auth file -> on
    assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is True

    # AUTH_ENABLED=false -> on even with multiple accounts
    _write_auth(tmp_path, {"a": {}, "b": {}})
    monkeypatch.setenv("AUTH_ENABLED", "false")
    assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is True
    monkeypatch.delenv("AUTH_ENABLED", raising=False)

    # One account -> on
    _write_auth(tmp_path, {"a": {}})
    assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is True

    # Zero accounts -> on
    _write_auth(tmp_path, {})
    assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is True

    # More than one account -> off
    _write_auth(tmp_path, {"a": {}, "b": {}})
    assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is False

    # Malformed JSON -> off
    (data_dir / "auth.json").write_text("{not json", encoding="utf-8")
    assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is False

    # Unreadable auth file -> off
    (data_dir / "auth.json").write_text(json.dumps({"users": {"a": {}}}), encoding="utf-8")
    auth = data_dir / "auth.json"
    auth.chmod(0)
    try:
        if os.geteuid() == 0:
            pytest.skip("root can read chmod 0 files")
        assert sd.global_skills_feature_enabled(data_dir=str(data_dir)) is False
    finally:
        auth.chmod(stat.S_IRUSR | stat.S_IWUSR)
