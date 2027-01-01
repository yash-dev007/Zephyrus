"""Global user skills registry, reader, and tool integration (slice 1)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from services.memory import skill_discovery as sd
from services.memory.skill_discovery import reset_discovery_cache
from services.memory.skills import SkillsManager


def _write_skill(folder: Path, name: str, *, description: str = "desc",
                 body: str = "## Procedure\n1. step\n", extra_fm: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {name}", f"description: {description}"]
    if extra_fm:
        lines.append(extra_fm)
    lines += ["---", "", body]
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
    yield {"home": home, "data_dir": data_dir, "zroot": zroot, "aroot": aroot}
    reset_discovery_cache()


def _enable(env, origin: str, name: str, enabled: bool = True):
    state = env["data_dir"] / "global_skill_state.json"
    sd.set_global_skill_enabled(origin, name, enabled, state_file=str(state))


def _write_managed(data_dir: Path, name: str, *, owner: str = "alice",
                   description: str = "managed desc") -> None:
    folder = data_dir / "skills" / "general" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        "category: general\n"
        "status: published\n"
        "confidence: 0.9\n"
        "source: learned\n"
        f"owner: {owner}\n"
        "---\n\n## Procedure\n1. managed step\n",
        encoding="utf-8",
    )


def test_registry_merges_enabled_external_precedence_and_hides_disabled(env):
    zroot, aroot = env["zroot"], env["aroot"]
    data_dir = env["data_dir"]
    _write_managed(data_dir, "shared")
    _write_skill(zroot / "shared", "shared", description="zephyrus shadowed")
    _write_skill(zroot / "global-one", "global-one", description="global skill")
    _write_skill(aroot / "agent-one", "agent-one", description="agent skill")
    _write_skill(aroot / "agent-two", "agent-two", description="agent enabled")
    _enable(env, "agents", "agent-two", True)

    sm = SkillsManager(str(data_dir))
    reg = sm.registry
    rows = reg.merged_load(owner="alice")
    by_name = {r["name"]: r for r in rows}
    assert set(by_name) == {"shared", "global-one", "agent-two"}
    assert by_name["shared"]["description"] == "managed desc"
    assert "read_only" not in by_name["shared"] or not by_name["shared"].get("read_only")
    ext = by_name["global-one"]
    assert ext["read_only"] is True
    assert ext["source"] == "external"
    assert ext["origin"] == "zephyrus"
    assert ext["origin_path"] == str((zroot / "global-one").resolve())
    assert ext["uses"] == 0 and ext["matched"] == 0
    assert "_raw_markdown" not in ext
    assert by_name["agent-two"]["origin"] == "agents"
    assert "agent-one" not in by_name
    assert reg.merged_find("global-one", owner="alice")["origin"] == "zephyrus"
    assert reg.merged_find("shared", owner="alice")["description"] == "managed desc"
    assert reg.merged_find("agent-one", owner="alice") is None

    # Discovery lists candidates (enabled and disabled) and skipped reasons.
    disc = reg.discovery(owner="alice")
    cands = {c["name"]: c for c in disc["candidates"]}
    assert "agent-one" in cands and cands["agent-one"]["enabled"] is False
    assert any("disabled" in s["reason"] and s.get("name") == "agent-one" for s in disc["skipped"])
    assert any("shadowed by managed" in s["reason"] and s.get("name") == "shared" for s in disc["skipped"])
    assert all("_raw_markdown" not in c for c in disc["candidates"])

    # Enabling the agents skill makes it visible.
    _enable(env, "agents", "agent-one", True)
    assert reg.merged_find("agent-one", owner="alice") is not None

    # Feature kill switch fails closed.
    import os
    os.environ["ZEPHYRUS_GLOBAL_SKILLS"] = "0"
    try:
        assert [r["name"] for r in reg.merged_load(owner="alice")] == ["shared"]
        assert reg.merged_find("global-one", owner="alice") is None
        off = reg.discovery(owner="alice")
        assert off["feature_enabled"] is False
        assert off["candidates"] == [] and off["skipped"] == []
    finally:
        del os.environ["ZEPHYRUS_GLOBAL_SKILLS"]


def test_reader_load_search_references_external_and_containment(env, monkeypatch):
    zroot = env["zroot"]
    data_dir = env["data_dir"]
    folder = zroot / "global-reader"
    _write_skill(folder, "global-reader", description="Global reader skill",
                 body="## Procedure\n1. external step\n\n## Pitfalls\n- careful\n")
    (folder / "references" / "nested").mkdir(parents=True)
    for i in range(25):
        (folder / "references" / f"note-{i:02d}.txt").write_text(f"note {i}", encoding="utf-8")
    (folder / "references" / "nested" / "deep.md").write_text("deep ref", encoding="utf-8")
    outside = env["home"] / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    (folder / "references" / "escape.txt").symlink_to(outside)

    sm = SkillsManager(str(data_dir))
    reg = sm.registry

    found = reg.search_for_reader("global reader", owner="alice")
    assert [r["name"] for r in found] == ["global-reader"]

    loaded = reg.load_for_reader("global-reader", owner="alice")
    assert loaded is not None
    assert "external step" in loaded["results"]
    assert loaded["folder"] == str(folder.resolve())
    refs = loaded["references"]
    assert refs and len(refs) <= 20
    assert "SKILL.md" not in refs
    assert "references/nested/deep.md" in refs
    assert "references/escape.txt" not in refs
    assert all(not r.startswith("/") for r in refs)

    ok = reg.read_reference_for_reader("global-reader", "references/nested/deep.md", owner="alice")
    assert ok is not None and ok["results"] == "deep ref"
    assert reg.read_reference_for_reader("global-reader", "references/escape.txt", owner="alice") is None
    assert reg.read_reference_for_reader("global-reader", "../outside", owner="alice") is None

    # Search/load respect toolset filters on external rows.
    _write_skill(zroot / "gated", "gated", description="Needs web search",
                 extra_fm="requires_toolsets: [web_search]")
    assert reg.search_for_reader("gated", owner="alice", active_toolsets={"browser"}) == []
    assert reg.load_for_reader("gated", owner="alice", active_toolsets={"browser"}) is None
    assert [r["name"] for r in reg.search_for_reader("gated", owner="alice", active_toolsets={"web_search"})] == ["gated"]
    assert reg.load_for_reader("gated", owner="alice", active_toolsets={"web_search"}) is not None


def test_do_skill_external_load_skips_usage_and_reports_folder(env, monkeypatch):
    zroot, data_dir = env["zroot"], env["data_dir"]
    folder = zroot / "tool-skill"
    _write_skill(folder, "tool-skill", description="Tool visible skill")
    (folder / "references").mkdir()
    (folder / "references" / "guide.md").write_text("guide", encoding="utf-8")
    _write_managed(data_dir, "managed-skill")
    monkeypatch.setenv("ZEPHYRUS_SKILL_READER", "1")

    from services.memory.skills import SkillsManager as SM
    import src.tools.system as system

    record_calls = []
    real_record_use = SM.record_use

    def tracking_record_use(self, skill_id, owner=None):
        record_calls.append(skill_id)
        return real_record_use(self, skill_id, owner=owner)

    monkeypatch.setattr(SM, "record_use", tracking_record_use)

    def call(payload, **kwargs):
        return asyncio.run(system.do_skill(json.dumps(payload), **kwargs))

    res = call({"action": "load", "name": "tool-skill"}, owner="alice")
    assert res["exit_code"] == 0
    assert "Tool visible skill" in res["results"]
    assert res["folder"] == str(folder.resolve())
    assert res["references"] == ["references/guide.md"]
    assert "tool-skill" not in record_calls

    ref = call({"action": "reference", "name": "tool-skill",
                "path": "references/guide.md"}, owner="alice")
    assert ref["exit_code"] == 0
    assert ref["results"] == "guide"
    assert ref.get("read_only") is True
    assert "tool-skill" not in record_calls

    # Managed load still records use.
    m = call({"action": "load", "name": "managed-skill"}, owner="alice")
    assert m["exit_code"] == 0
    assert "managed-skill" in record_calls

    # Toolset-gated external skill is hidden by disabled tools and never unlocks.
    _write_skill(zroot / "needs-web", "needs-web", description="Needs web",
                 extra_fm="requires_toolsets: [web_search]")
    denied = call({"action": "load", "name": "needs-web"}, owner="alice",
                  disabled_tools={"web_search"})
    assert "error" in denied
    allowed = call({"action": "load", "name": "needs-web"}, owner="alice")
    assert allowed["exit_code"] == 0


def test_manage_skills_reads_external_and_writes_reject_read_only(env, monkeypatch):
    zroot, data_dir = env["zroot"], env["data_dir"]
    folder = zroot / "managed-tool"
    _write_skill(folder, "managed-tool", description="Managed tool view")
    (folder / "references").mkdir()
    (folder / "references" / "extra.md").write_text("extra", encoding="utf-8")
    import src.tools.system as system

    def call(payload, **kwargs):
        return asyncio.run(system.do_manage_skills(json.dumps(payload), **kwargs))

    listed = call({"action": "list"}, owner="alice")
    assert "managed-tool" in listed["results"]

    viewed = call({"action": "view", "name": "managed-tool"}, owner="alice")
    assert viewed["results"].startswith("---")
    assert viewed["folder"] == str(folder.resolve())
    assert viewed["references"] == ["references/extra.md"]

    ref = call({"action": "view_ref", "name": "managed-tool", "path": "references/extra.md"}, owner="alice")
    assert ref["results"] == "extra"

    for action, payload in [
        ("edit", {"action": "edit", "name": "managed-tool", "content": "---\nname: managed-tool\ndescription: x\n---\nbody\n"}),
        ("patch", {"action": "patch", "name": "managed-tool", "old_string": "---", "new_string": "---"}),
        ("publish", {"action": "publish", "name": "managed-tool"}),
        ("delete", {"action": "delete", "name": "managed-tool"}),
    ]:
        res = call(payload, owner="alice")
        assert "error" in res, action
        assert "read-only" in res["error"].lower()
        assert str(folder.resolve()) in res["error"]

    # Add collision is refused with the external path.
    added = call({"action": "add", "name": "managed-tool", "description": "dup",
                  "procedure": ["step"]}, owner="alice")
    assert "error" in added
    assert str(folder.resolve()) in added["error"]
    assert not (data_dir / "skills" / "general" / "managed-tool").exists()
