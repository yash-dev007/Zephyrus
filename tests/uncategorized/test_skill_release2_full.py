"""Release 2 completion tests: ranked bounded suggestions and chat preface."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from services.memory.skill_catalog import MAX_SUGGESTION_BYTES, MAX_SUGGESTIONS
from services.memory.skills import SkillsManager


def _write_skill(
    data_dir: Path,
    name: str,
    *,
    owner: str = "alice",
    description: str = "A procedure",
    status: str = "published",
    source: str = "learned",
    body: str = "1. step one",
) -> None:
    skill_dir = data_dir / "skills" / "general" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        f"owner: {owner}\n"
        f"status: {status}\n"
        f"source: {source}\n"
        "---\n\n## Procedure\n"
        f"{body}\n",
        encoding="utf-8",
    )


@pytest.fixture(autouse=True)
def _patch_env(tmp_path, monkeypatch):
    import src.constants as constants
    import src.agent_loop as agent_loop

    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path), raising=False)
    monkeypatch.setenv("ZEPHYRUS_SKILL_READER", "1")
    monkeypatch.setattr(agent_loop, "get_setting", lambda key, default=None: default, raising=False)
    monkeypatch.setattr(agent_loop, "get_mcp_manager", lambda: None, raising=False)

    try:
        import routes.prefs_routes as prefs

        monkeypatch.setattr(
            prefs,
            "_load_for_user",
            lambda user=None: {"skills_enabled": True, "auto_approve_skills": True},
            raising=False,
        )
    except Exception:
        pass

    from services.memory.skill_catalog import reset_catalogs
    from services.memory.skill_usage import reset_usage_stores

    reset_catalogs()
    reset_usage_stores()
    agent_loop._cached_base_prompt = None
    agent_loop._cached_base_prompt_key = None
    yield
    reset_catalogs()
    reset_usage_stores()


def _prompt_text(messages) -> str:
    return "\n".join(m.get("content", "") or "" for m in messages)


def _skills_message(messages) -> str:
    for message in messages:
        content = message.get("content", "") or ""
        if "Suggested skills" in content or "Available skills" in content:
            return content
    return ""


def test_reader_suggestions_are_ranked_not_just_first_six(tmp_path):
    for i in range(10):
        _write_skill(tmp_path, f"skill-{i}", description=f"procedure {i}")
    _write_skill(tmp_path, "deploy-release", description="Deploy the release safely")

    from src.agent_loop import _build_system_prompt

    out, _ = _build_system_prompt(
        messages=[{"role": "user", "content": "deploy release"}],
        model="test-model",
        active_document=None,
        mcp_mgr=None,
        owner="alice",
    )
    text = _prompt_text(out)
    assert "## Suggested skills" in text
    assert "deploy-release" in text
    assert "## Available skills" not in text
    # The unrelated skills must not crowd out the lexical match.
    assert "skill-0" not in text


def test_reader_prompt_does_not_paste_full_procedure(tmp_path):
    _write_skill(
        tmp_path,
        "alpha",
        description="Alpha procedure",
        body="SECRET_STEP_DO_NOT_PASTE",
    )

    from src.agent_loop import _build_system_prompt

    out, _ = _build_system_prompt(
        messages=[{"role": "user", "content": "alpha"}],
        model="test-model",
        active_document=None,
        mcp_mgr=None,
        owner="alice",
    )
    text = _prompt_text(out)
    assert "alpha" in text
    assert "SECRET_STEP_DO_NOT_PASTE" not in text


def test_reader_bounded_block_obeys_count_and_byte_limits(tmp_path):
    for i in range(20):
        _write_skill(
            tmp_path,
            f"skill-{i}",
            description=" très-long-description-" * 40,
        )

    from src.agent_loop import _build_base_prompt

    _, block = _build_base_prompt(
        disabled_tools=set(),
        mcp_mgr=None,
        needs_admin=False,
        relevant_tools=None,
        owner="alice",
        skill_query="",
    )
    assert block
    assert len(block.encode("utf-8")) <= MAX_SUGGESTION_BYTES
    assert block.count("\n- ") <= MAX_SUGGESTIONS


def test_chat_preface_leaves_skill_selection_to_the_agent_loop(tmp_path):
    for i in range(10):
        _write_skill(tmp_path, f"skill-{i}", description=f"procedure {i}")
    _write_skill(tmp_path, "deploy-release", description="Deploy the release safely")

    from src.chat_processor import ChatProcessor

    class _Memory:
        def load(self, owner=None):
            return []

    processor = ChatProcessor(
        _Memory(),
        SimpleNamespace(rag_manager=None),
        skills_manager=SkillsManager(str(tmp_path)),
    )
    preface, _, _ = processor.build_context_preface(
        "deploy release",
        session=None,
        use_web=False,
        use_rag=False,
        use_memory=False,
        agent_mode=True,
        use_skills=True,
        owner="alice",
    )
    text = _prompt_text(preface)
    assert "deploy-release" not in text
    assert not any(row["matched"] for row in processor.skills_manager.load(owner="alice"))


def test_reader_respects_skills_disabled_preference(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha", description="Alpha procedure")

    import routes.prefs_routes as prefs

    monkeypatch.setattr(
        prefs,
        "_load_for_user",
        lambda user=None: {"skills_enabled": False},
        raising=False,
    )

    from src.agent_loop import _build_system_prompt

    out, _ = _build_system_prompt(
        messages=[{"role": "user", "content": "alpha"}],
        model="test-model",
        active_document=None,
        mcp_mgr=None,
        owner="alice",
    )
    text = _prompt_text(out)
    assert "Suggested skills" not in text
    assert "Alpha procedure" not in text
    row = SkillsManager(str(tmp_path)).load(owner="alice")[0]
    assert row["matched"] == 0


def test_reader_respects_zero_max_injected_preference(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha", description="Alpha procedure")

    import routes.prefs_routes as prefs

    monkeypatch.setattr(
        prefs,
        "_load_for_user",
        lambda user=None: {"skills_enabled": True, "skill_max_injected": 0},
        raising=False,
    )

    from src.agent_loop import _build_system_prompt

    out, _ = _build_system_prompt(
        messages=[{"role": "user", "content": "alpha"}],
        model="test-model",
        active_document=None,
        mcp_mgr=None,
        owner="alice",
    )
    text = _prompt_text(out)
    assert "Suggested skills" not in text
    assert "Alpha procedure" not in text
    row = SkillsManager(str(tmp_path)).load(owner="alice")[0]
    assert row["matched"] == 0


def test_reader_respects_positive_max_injected_preference(tmp_path, monkeypatch):
    for i in range(10):
        _write_skill(tmp_path, f"skill-{i}", description=f"procedure {i}")

    import routes.prefs_routes as prefs

    monkeypatch.setattr(
        prefs,
        "_load_for_user",
        lambda user=None: {"skills_enabled": True, "skill_max_injected": 3},
        raising=False,
    )

    from src.agent_loop import _build_system_prompt

    out, _ = _build_system_prompt(
        messages=[{"role": "user", "content": "procedure"}],
        model="test-model",
        active_document=None,
        mcp_mgr=None,
        owner="alice",
    )
    block = _skills_message(out)
    assert block
    assert block.count("\n- ") == 3


def test_fenced_skill_tag_maps_to_reader_not_manage_skills():
    from src.tool_parsing import parse_tool_blocks

    blocks = parse_tool_blocks(
        '```skill\n{"action":"load","name":"alpha"}\n```'
    )
    assert blocks
    assert blocks[0].tool_type == "skill"


def test_legacy_teacher_draft_wording_is_not_authoritative(tmp_path, monkeypatch):
    monkeypatch.setenv("ZEPHYRUS_SKILL_READER", "0")
    _write_skill(
        tmp_path,
        "teacher-draft",
        description="Teacher draft",
        status="draft",
        source="teacher-escalation",
    )

    from src.agent_loop import _build_system_prompt

    out, _ = _build_system_prompt(
        messages=[{"role": "user", "content": "teacher draft"}],
        model="test-model",
        active_document=None,
        mcp_mgr=None,
        owner="alice",
    )
    text = _prompt_text(out).lower()
    assert "authoritative" not in text
    assert "proven" not in text
