"""Regression tests for native tool I/O."""
import asyncio
import json

import pytest

from src.agent_tools.filesystem_tools import EditFileTool, WriteFileTool
from src.agent_tools.subprocess_tools import PythonTool
from src.constants import MAX_OUTPUT_CHARS
from src.tool_execution import format_tool_result


@pytest.mark.parametrize("code", [0, 7])
def test_model_receives_explicit_process_status(code):
    text = format_tool_result("python", {"output": "hello", "exit_code": code})
    assert f"**exit_code:** {code}" in text
    assert "exit_code" not in format_tool_result("other", {"output": "hello"})


@pytest.mark.parametrize("tool", [EditFileTool(), WriteFileTool()])
def test_failed_publication_preserves_file(tmp_path, monkeypatch, tool):
    target = tmp_path / "example.txt"
    target.write_bytes(b"original")

    def fail(*args):
        raise OSError("publication failed")

    monkeypatch.setattr("core.atomic_io._replace", fail)
    args = dict(path=str(target), content="changed", old_string="original", new_string="changed")
    result = asyncio.run(tool.execute(json.dumps(args), {}))
    assert target.read_bytes() == b"original"
    assert "publication failed" in result["error"]


def test_unicode_output_and_byte_count(tmp_path):
    sample = "\u30c6\u30b9\u30c8 \u03a9"
    result = asyncio.run(PythonTool().execute(f"print({sample!r})", {}))
    assert result == {"exit_code": 0, "output": sample}
    target = tmp_path / "out"
    result = asyncio.run(WriteFileTool().execute(f"{target}\n{sample}\n", {}))
    assert f"{target.stat().st_size} bytes" in result["output"]


def test_long_line_drains_and_counts_unicode():
    code = r"import sys; sys.stdout.write('x'*4095 + '\u03a9' + 'y'*195904)"
    result = asyncio.run(PythonTool().execute(code, {}))
    assert result["exit_code"] == 0
    assert result["output"].startswith("x"*4095 + "\u03a9")
    assert "200000 chars total" in result["output"]
    assert len(result["output"]) <= MAX_OUTPUT_CHARS


def test_flood_preserves_stderr_and_both_counts():
    code = "import sys; sys.stdout.write('a'*200000); sys.stderr.write('b'*120000)"
    result = asyncio.run(PythonTool().execute(code, {}))
    assert result["exit_code"] == 0
    assert "200000 chars total" in result["output"]
    assert "STDERR: b" in result["output"]
    assert "120000 chars total" in result["output"]
    assert len(result["output"]) <= MAX_OUTPUT_CHARS


def test_unicode_stderr_and_exit_code():
    code = r"import sys; sys.stderr.write('\u03a9'); sys.exit(7)"
    result = asyncio.run(PythonTool().execute(code, {}))
    assert result == {"exit_code": 7, "output": "STDERR: \u03a9"}


@pytest.mark.parametrize("fallback", [False, True])
def test_grep_skips_credentials_and_runtime_settings(tmp_path, monkeypatch, fallback):
    from src.agent_tools.filesystem_tools import GrepTool

    if fallback:
        monkeypatch.setattr("shutil.which", lambda name: None)
    runtime = tmp_path / "data[1]"
    runtime.mkdir()
    settings = runtime / "settings.json"
    monkeypatch.setattr("src.tool_execution._PRIVATE_TOOL_PATHS", {str(settings.resolve()).casefold()})
    settings.write_text("needle-private")
    (tmp_path / "demo").mkdir()
    (tmp_path / "demo" / "settings.json").write_text("needle-demo")
    (tmp_path / "api_keys.json").write_text("needle-secret")
    (tmp_path / "public.json").write_text("needle-public")
    args = json.dumps({"path": str(tmp_path), "pattern": "needle", "glob": "*.json"})
    output = asyncio.run(GrepTool().execute(args, {}))["output"]
    assert "needle-public" in output and "needle-demo" in output
    assert "needle-secret" not in output and "needle-private" not in output


def test_truncation_keeps_final_test_failure():
    code = "print('start' + 'x'*50000 + 'FAILED (errors=2)')"
    output = asyncio.run(PythonTool().execute(code, {}))["output"]
    assert len(output) <= MAX_OUTPUT_CHARS
    assert output.startswith("start") and output.endswith("FAILED (errors=2)")
