"""Explicit team instructions should not turn into a long solo investigation."""
import asyncio
import json

import pytest

import src.agent_loop as loop
from src.agent.intent import requests_agent_team


@pytest.mark.parametrize("request_text", [
    "run a specilised persectives teams, event manager, jury, students and read the project and rate this event",
    "use specilised agent teams",
    "Please use a team of agents for this review",
    "Can you run three tests and use subagents for the audit?",
])
def test_direct_request(request_text):
    assert requests_agent_team(request_text)


@pytest.mark.parametrize("text", [
    "How do I use agent teams?", "Don't use agent teams", "Use AGENTS.md",
    "Use agent teams only if needed", "Review this file", "Explain how to run subagents",
    "Use agent teams after I approve", "Use the docs and don't use agents",
])
def test_no_forced_delegation(text):
    assert not requests_agent_team(text)


@pytest.mark.parametrize("enabled", [True, False])
def test_team_first_even_when_model_tries_solo_work(monkeypatch, enabled, tmp_path):
    import src.settings as settings
    monkeypatch.setattr(settings, "is_feature_enabled", lambda name, default=True: enabled if name == "subagents" else default)
    # Give the test owner file-read access independent of local account settings.
    monkeypatch.setattr(loop, "blocked_tools_for_owner", lambda owner: {"bash"})
    monkeypatch.setattr(loop, "get_mcp_manager", lambda: None)
    monkeypatch.setattr(loop, "estimate_tokens", lambda *a, **kw: 10)
    monkeypatch.setattr(loop, "get_setting", lambda key, default=None: default)
    sent, executed = [], []

    async def stream(candidates, messages, **kw):
        sent.append([t["function"]["name"] for t in kw["tools"] or []])
        if len(sent) < 3:
            name = "bash" if len(sent) == 1 else "spawn_agent"
            args = {"command": "echo test"} if name == "bash" else {"agents": [
                {"name": "Jury", "task": "Review event"}, {"name": "Student", "task": "Rate event"}]}
            yield "data: " + json.dumps({"type": "tool_calls", "calls": [
                {"name": name, "arguments": json.dumps(args)}]}) + "\n\n"
        else:
            yield 'data: {"delta":"Review complete."}\n\n'
        yield "data: [DONE]\n\n"

    async def execute(block, **kw):
        executed.append(block.tool_type)
        return block.tool_type, {"output": "x" * 12000, "exit_code": 0, "agents": [
            {"name": name, "agent_id": aid, "status": "completed"} for name, aid in
            [("Jury", "a1"), ("Student", "a2")]]}

    monkeypatch.setattr(loop, "stream_llm_with_fallback", stream)
    monkeypatch.setattr(loop, "execute_tool_block", execute)

    async def run():
        return [event async for event in loop.stream_agent_loop(
            "https://api.openai.com/v1", "m", [{"role": "user", "content": "use specilised agent teams"}],
            max_rounds=3, workspace=str(tmp_path), relevant_tools={"bash", "read_file"})]

    events = asyncio.run(run())
    if not enabled:
        assert not sent and not executed
        assert any("unavailable" in event for event in events)
        return
    assert sent[:2] == [["spawn_agent"], ["spawn_agent"]]
    assert "read_file" in sent[2] and "manage_agents" in sent[2]
    assert "bash" not in sent[2]
    assert executed == ["spawn_agent"]
    assert any("agent_receipts" in event and "Student" in event for event in events)
