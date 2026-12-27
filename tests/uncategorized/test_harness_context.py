"""Tests for the 2026 harness context features.

- Project instruction ingestion (``/init`` writes AGENTS.md; the agent loop
  reads it back from the selected workspace).
- Shell ``cwd`` so ``/diff`` / ``!cmd`` / ``/review`` run inside the workspace
  instead of the server's home directory.
"""

import os
from unittest.mock import Mock

import pytest

from routes.shell_routes import _exec_shell
from src.agent_loop import (
    _PROJECT_INSTRUCTIONS_MAX_CHARS,
    load_project_instructions,
)


def test_reads_agents_md_from_workspace(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Run pytest. Never edit generated files.", encoding="utf-8")

    text = load_project_instructions(str(tmp_path))

    assert text is not None
    assert "PROJECT INSTRUCTIONS (AGENTS.md)" in text
    assert "Run pytest." in text


def test_zephyrus_md_is_a_fallback(tmp_path):
    (tmp_path / "ZEPHYRUS.md").write_text("Use /workspace pick first.", encoding="utf-8")

    text = load_project_instructions(str(tmp_path))

    assert text is not None
    assert "PROJECT INSTRUCTIONS (ZEPHYRUS.md)" in text


def test_agents_md_wins_over_zephyrus_md(tmp_path):
    (tmp_path / "AGENTS.md").write_text("agents", encoding="utf-8")
    (tmp_path / "ZEPHYRUS.md").write_text("zephyrus", encoding="utf-8")

    text = load_project_instructions(str(tmp_path))

    assert text is not None
    assert "agents" in text
    assert "zephyrus" not in text


def test_empty_and_missing_files_are_ignored(tmp_path):
    assert load_project_instructions(str(tmp_path)) is None

    (tmp_path / "AGENTS.md").write_text("   \n", encoding="utf-8")
    assert load_project_instructions(str(tmp_path)) is None


def test_missing_workspace_is_safe():
    assert load_project_instructions(None) is None
    assert load_project_instructions("") is None
    assert load_project_instructions("this-path-does-not-exist-xyz") is None


def test_large_file_is_capped(tmp_path):
    (tmp_path / "AGENTS.md").write_text("x" * (_PROJECT_INSTRUCTIONS_MAX_CHARS + 500), encoding="utf-8")

    text = load_project_instructions(str(tmp_path))

    assert text is not None
    assert "[truncated]" in text
    assert len(text) <= _PROJECT_INSTRUCTIONS_MAX_CHARS + 64


def test_symlink_escaping_workspace_is_ignored(tmp_path):
    workspace = tmp_path / "repo"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (outside / "AGENTS.md").write_text("secret instructions", encoding="utf-8")
    try:
        os.symlink(outside / "AGENTS.md", workspace / "AGENTS.md")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available in this environment")

    assert load_project_instructions(str(workspace)) is None


def test_sensitive_workspace_instruction_is_ignored(tmp_path):
    workspace = tmp_path / ".ssh"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("private fixture", encoding="utf-8")
    assert load_project_instructions(str(workspace)) is None


def test_prompt_skips_instruction_loader_when_file_reads_are_disabled(monkeypatch, tmp_path):
    import src.agent_loop as loop

    loader = Mock(return_value="fixture")
    monkeypatch.setattr(loop, "load_project_instructions", loader)
    loop._build_system_prompt(
        [{"role": "user", "content": "look up the weather"}], "test-model", None, None,
        disabled_tools={"read_file", "manage_skills"}, workspace=str(tmp_path),
    )
    loader.assert_not_called()


@pytest.mark.parametrize("without_bash", [False, True] if os.name == "nt" else [False])
async def test_exec_shell_honours_cwd(tmp_path, monkeypatch, without_bash):
    if without_bash:
        monkeypatch.setattr("routes.shell_routes.find_bash", lambda: None)
    # cd is a builtin in both cmd.exe and POSIX shells.
    (tmp_path / "cwd_probe").mkdir()
    result = await _exec_shell("cd cwd_probe", timeout=30, cwd=str(tmp_path))

    assert result["exit_code"] == 0
