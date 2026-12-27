"""Release 2 acceptance through the normal agent entry point.

A fake model drives ``stream_agent_loop``. The real dispatcher must allow the
read-only reader in plan mode, deny authoring before its handler runs, and
unlock a loaded skill's permitted tools for the next round.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import src.agent_loop as al


def _write_skill(
    data_dir: Path,
    name: str,
    *,
    owner: str = "alice",
    description: str = "A procedure",
    status: str = "published",
    body: str = "1. step one",
    requires: str = "",
    references: dict[str, str] | None = None,
) -> Path:
    skill_dir = data_dir / "skills" / "general" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"name: {name}",
        f"description: {description}",
        f"owner: {owner}",
        f"status: {status}",
        "source: learned",
    ]
    if requires:
        lines.append(f"requires_toolsets: [{requires}]")
    lines += ["---", "", "## Procedure", body, ""]
    path = skill_dir / "SKILL.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    for rel, text in (references or {}).items():
        target = skill_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return path


def _collect(gen):
    async def _run():
        return [chunk async for chunk in gen]

    return asyncio.run(_run())


def _events(chunks):
    out = []
    for chunk in chunks:
        if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
            try:
                out.append(json.loads(chunk[6:]))
            except Exception:
                pass
    return out


def _delta_chunk(text):
    return "data: " + json.dumps({"delta": text}) + "\n\n"


@pytest.fixture(autouse=True)
def _patch_loop(tmp_path, monkeypatch):
    import src.constants as constants

    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path), raising=False)
    monkeypatch.setenv("ZEPHYRUS_SKILL_READER", "1")
    monkeypatch.setattr("src.skill_rollout.skill_reader_enabled", lambda: True, raising=False)
    monkeypatch.setattr(al, "get_setting", lambda key, default=None: default, raising=False)
    monkeypatch.setattr(al, "get_mcp_manager", lambda: None, raising=False)
    monkeypatch.setattr(al, "estimate_tokens", lambda *a, **k: 10, raising=False)
    monkeypatch.setattr(al, "blocked_tools_for_owner", lambda owner: set(), raising=False)
    monkeypatch.setattr(al, "_endpoint_lookup_keys", lambda url: [], raising=False)
    monkeypatch.setattr(al, "_is_ollama_native_url", lambda url: False, raising=False)
    monkeypatch.setattr(al, "_is_ollama_openai_compat_url", lambda url: False, raising=False)
    monkeypatch.setattr(al, "_API_HOSTS", frozenset({"api.openai.com"}), raising=False)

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
    al._cached_base_prompt = None
    al._cached_base_prompt_key = None
    yield
    reset_catalogs()
    reset_usage_stores()


def _run(monkeypatch, fake_stream, **kwargs):
    monkeypatch.setattr(al, "stream_llm_with_fallback", fake_stream, raising=False)
    return _collect(
        al.stream_agent_loop(
            "https://api.openai.com/v1",
            "gpt-4o",
            [{"role": "user", "content": kwargs.pop("message", "do the thing")}],
            **kwargs,
        )
    )


def test_plan_turn_can_load_skill_and_read_reference(tmp_path, monkeypatch):
    _write_skill(
        tmp_path,
        "alpha",
        body="1. step one",
        references={"references/notes.txt": "bundle notes"},
    )
    calls = {"n": 0}

    async def _fake_stream(_candidates, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield "data: " + json.dumps({
                "type": "tool_calls",
                "calls": [
                    {"id": "c1", "name": "skill", "arguments": json.dumps({"action": "load", "name": "alpha"})},
                    {"id": "c2", "name": "skill", "arguments": json.dumps({"action": "reference", "name": "alpha", "path": "references/notes.txt"})},
                ],
            }) + "\n\n"
        else:
            yield _delta_chunk("done")
        yield "data: [DONE]\n\n"

    chunks = _run(
        monkeypatch,
        _fake_stream,
        max_rounds=2,
        plan_mode=True,
        relevant_tools={"skill"},
        owner="alice",
        message="open alpha",
    )
    outputs = [
        e for e in _events(chunks)
        if e.get("type") == "tool_output" and e.get("tool") == "skill"
    ]
    assert outputs
    joined = "\n".join(str(e.get("output") or "") for e in outputs)
    assert "step one" in joined
    assert "bundle notes" in joined


def test_plan_turn_denies_publish_before_handler(tmp_path, monkeypatch):
    path = _write_skill(tmp_path, "alpha", status="draft")
    calls = {"n": 0}

    async def _fake_stream(_candidates, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield "data: " + json.dumps({
                "type": "tool_calls",
                "calls": [
                    {"id": "c1", "name": "manage_skills", "arguments": json.dumps({"action": "publish", "name": "alpha"})},
                    {"id": "c2", "name": "manage_skills", "arguments": json.dumps({"action": "edit", "name": "alpha", "content": "---\nname: alpha\nstatus: published\n---\n"})},
                ],
            }) + "\n\n"
        else:
            yield _delta_chunk("done")
        yield "data: [DONE]\n\n"

    chunks = _run(
        monkeypatch,
        _fake_stream,
        max_rounds=2,
        plan_mode=True,
        relevant_tools={"skill"},
        owner="alice",
        message="publish alpha",
    )
    outputs = [
        e for e in _events(chunks)
        if e.get("type") == "tool_output" and e.get("tool") == "manage_skills"
    ]
    assert outputs
    assert all(e.get("exit_code") == 1 for e in outputs)
    assert "status: draft" in path.read_text(encoding="utf-8")


def test_disabled_reader_returns_no_content(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha", body="SECRET_STEP")
    calls = {"n": 0}

    async def _fake_stream(_candidates, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield "data: " + json.dumps({
                "type": "tool_calls",
                "calls": [
                    {"id": "c1", "name": "skill", "arguments": json.dumps({"action": "load", "name": "alpha"})},
                ],
            }) + "\n\n"
        else:
            yield _delta_chunk("done")
        yield "data: [DONE]\n\n"

    chunks = _run(
        monkeypatch,
        _fake_stream,
        max_rounds=2,
        relevant_tools={"skill"},
        disabled_tools={"skill"},
        owner="alice",
        message="open alpha",
    )
    outputs = [
        e for e in _events(chunks)
        if e.get("type") == "tool_output" and e.get("tool") == "skill"
    ]
    assert outputs
    assert outputs[0].get("exit_code") == 1
    assert "SECRET_STEP" not in str(outputs[0].get("output") or "")


def test_foreign_owner_skill_returns_no_content(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha", owner="bob", body="BOB_SECRET")
    calls = {"n": 0}

    async def _fake_stream(_candidates, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield "data: " + json.dumps({
                "type": "tool_calls",
                "calls": [
                    {"id": "c1", "name": "skill", "arguments": json.dumps({"action": "load", "name": "alpha"})},
                ],
            }) + "\n\n"
        else:
            yield _delta_chunk("done")
        yield "data: [DONE]\n\n"

    chunks = _run(
        monkeypatch,
        _fake_stream,
        max_rounds=2,
        relevant_tools={"skill"},
        owner="alice",
        message="open alpha",
    )
    outputs = [
        e for e in _events(chunks)
        if e.get("type") == "tool_output" and e.get("tool") == "skill"
    ]
    assert outputs
    assert outputs[0].get("exit_code") == 1
    assert "BOB_SECRET" not in str(outputs[0].get("output") or "")


def test_reference_outside_bundle_returns_no_content(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha", references={"references/notes.txt": "inside"})
    (tmp_path / "skills" / "general" / "secret.txt").write_text(
        "outside the bundle", encoding="utf-8"
    )
    calls = {"n": 0}

    async def _fake_stream(_candidates, messages, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            yield "data: " + json.dumps({
                "type": "tool_calls",
                "calls": [
                    {"id": "c1", "name": "skill", "arguments": json.dumps({"action": "reference", "name": "alpha", "path": "../secret.txt"})},
                ],
            }) + "\n\n"
        else:
            yield _delta_chunk("done")
        yield "data: [DONE]\n\n"

    chunks = _run(
        monkeypatch,
        _fake_stream,
        max_rounds=2,
        relevant_tools={"skill"},
        owner="alice",
        message="open alpha",
    )
    outputs = [
        e for e in _events(chunks)
        if e.get("type") == "tool_output" and e.get("tool") == "skill"
    ]
    assert outputs
    assert outputs[0].get("exit_code") == 1
    assert "outside the bundle" not in str(outputs[0].get("output") or "")


def test_loaded_skill_unlocks_required_tools_next_round(tmp_path, monkeypatch):
    _write_skill(tmp_path, "alpha", description="unrelated words", requires="glob")
    sent_tools = []

    async def _fake_stream(_candidates, messages, **kwargs):
        sent_tools.append(kwargs.get("tools"))
        if len(sent_tools) == 1:
            yield "data: " + json.dumps({
                "type": "tool_calls",
                "calls": [
                    {"id": "c1", "name": "skill", "arguments": json.dumps({"action": "load", "name": "alpha"})},
                ],
            }) + "\n\n"
        else:
            yield _delta_chunk("done")
        yield "data: [DONE]\n\n"

    _run(
        monkeypatch,
        _fake_stream,
        max_rounds=2,
        relevant_tools={"skill"},
        owner="alice",
        message="do the thing",
    )
    assert len(sent_tools) >= 2
    second_round = {
        (tool.get("function") or {}).get("name")
        for tool in (sent_tools[1] or [])
    }
    assert "glob" in second_round, sent_tools


def test_partial_proposal_from_failed_generation_is_not_approvable(monkeypatch):
    async def failed(*args, **kwargs):
        yield _delta_chunk("- [ ] Partial plan")
        yield 'data: {"error":"interrupted"}\n\n'
        yield "data: [DONE]\n\n"

    events = _events(_run(monkeypatch, failed, message="plan this change", plan_mode=True))
    assert any("Partial plan" in e.get("delta", "") for e in events)
    assert not any(e.get("type") == "plan_generated" for e in events)
