"""Prompt assembly must keep execution guidance and actual tool availability aligned."""

import asyncio

import pytest

from src.agent.tool_selection import select_tools
from src.agent.tool_schemas import build_tool_schemas
from src.mcp_manager import McpManager

from src.agent import prompt_builder as agent, prompts


@pytest.fixture(autouse=True)
def no_user_tool_overrides(monkeypatch):
    monkeypatch.setattr(agent, "get_builtin_overrides", lambda: {})


@pytest.mark.parametrize("compact", [False, True])
def test_exact_outputs_and_known_paths_take_precedence(compact):
    prompt = agent._assemble_prompt({"read_file", "ls"}, compact=compact)
    assert "entire visible response" in prompt
    assert "one valid JSON value" in prompt
    assert "read those paths directly" in prompt
    assert "authorized fallback" in prompt


@pytest.mark.parametrize("compact", [False, True])
def test_web_guidance_tracks_available_tools(compact):
    for tool in ("web_search", "mcp__builtin_browser__browser_navigate"):
        prompt = agent._assemble_prompt({tool}, compact=compact)
        assert prompt.count("## Web rules") == 1
        assert "recent public topic" in prompt and "HTTP 429" in prompt
        assert "list of psychologists" not in prompt
        disabled = agent._assemble_prompt({tool}, disabled_tools={tool}, compact=compact)
        assert "## Web rules" not in disabled


@pytest.mark.parametrize("compact", [False, True])
def test_execution_contract_is_shared_once_and_disabled_domains_are_omitted(compact):
    prompt = agent._assemble_prompt(
        {"python", "read_file", "manage_notes"},
        disabled_tools={"python", "read_file"},
        compact=compact,
    )
    assert prompt.count(prompts._EXECUTION_RULES) == 1
    assert prompts._DOMAIN_RULES["notes_calendar_tasks"] in prompt
    assert prompts._DOMAIN_RULES["files"] not in prompt
    assert "```python" not in prompt
    assert "- `python`" not in prompt
    assert "manage_notes" in prompt


@pytest.mark.parametrize("compact", [False, True])
def test_workspace_prompt_includes_file_guidance_without_unrelated_domains(compact):
    prompt = agent._assemble_prompt({"read_file", "edit_file", "bash"}, compact=compact)
    assert prompts._DOMAIN_RULES["files"] in prompt
    assert prompt.count(prompts._EXECUTION_RULES) == 1
    if compact:
        assert "```bash" not in prompt
        assert "- `bash`" in prompt
    else:
        assert "```bash" in prompt
        assert "non-tool language tag" in prompt


@pytest.mark.parametrize("compact", [False, True])
def test_full_admin_fallback_does_not_advertise_disabled_tools(monkeypatch, compact):
    monkeypatch.setattr(agent, "get_setting", lambda _key, default=None: default)
    prompt, skill_index = agent._build_base_prompt(
        disabled_tools={"python"}, mcp_mgr=None, needs_admin=True,
        relevant_tools=None, compact=compact, suppress_skills=True,
    )
    assert skill_index == ""
    assert "```python" not in prompt
    assert "- `python`" not in prompt
    assert prompt.count(prompts._EXECUTION_RULES) == 1



@pytest.mark.parametrize("api", [True, False])
@pytest.mark.parametrize("query,blocked,expected", [
    ("search about psycology on wikipedia", False, True),
    ("retry on wikipedia", False, True),
    ("search for psychology", False, False),
    ("go to wiki pedia website and search about psycoslogy", False, True),
    ("go to wikipedia page and search about agents", False, True),
    ("GO TO WIKIPEDIA AND SEARCH ABOUT PSYCO PEOPLE", False, True),
    ("do you have browser acess", False, True),
    ("open https://example.org", True, False),
    ("open main.py", False, False),
])
def test_browser_selection_without_vector_search(monkeypatch, api, query, blocked, expected):
    def offline():
        raise asyncio.TimeoutError

    monkeypatch.setattr("src.tool_index.get_tool_index", offline)
    manager = McpManager()
    manager._tools["builtin_browser"] = [
        {"name": name, "input_schema": {}, "description": ""}
        for name in ("browser_navigate", "browser_snapshot", "browser_click", "browser_run_code_unsafe")
    ]
    disabled = {"manage_skills"}
    if blocked:
        disabled.add("builtin_browser")
    disabled_map = {"builtin_browser": {"browser_click"}}
    selection = asyncio.run(select_tools(
        intent={}, low_signal_turn=False, retrieval_query=query, workspace=None,
        guide_only=False, uploaded_files=[], forced_tools=None, disabled_tools=disabled,
        mcp_mgr=manager, mcp_disabled_map=disabled_map, owner=None,
        active_document_relevant=False, prompt_active_document=None,
        zephyrus_qwen_finetune_model=False, last_user=query, relevant_tools=None,
    ))
    schemas = build_tool_schemas(
        force_answer=False, is_api_model=api, relevant_tools=selection.relevant_tools,
        needs_admin=False, mcp_schemas=manager.get_all_openai_schemas(disabled_map),
        zephyrus_qwen_finetune_model=False, disabled_tools=disabled, mcp_keywords=frozenset(),
        last_user=query, owner=None,
    )
    prefix = "mcp__builtin_browser__"
    actions = {s["function"]["name"][len(prefix):] for s in schemas
               if s["function"]["name"].startswith(prefix)}
    assert actions == ({"browser_navigate", "browser_snapshot"} if expected else set())
    prompt = agent._assemble_prompt(selection.relevant_tools, disabled, compact=api)
    assert ("snapshot link" in prompt) == expected


def test_full_prompt_retains_plain_descriptions(monkeypatch):
    prompt = agent._assemble_prompt({"ui_control", "manage_settings"})
    assert prompts.TOOL_SECTIONS["ui_control"] in prompt
    assert "current chat toggles" in prompt and "persistent tool defaults" in prompt
    monkeypatch.setattr(agent, "get_builtin_overrides", lambda: {"ui_control": "Open a panel."})
    assert "`ui_control` Open a panel." in agent._assemble_prompt({"ui_control"})


def test_site_retry_uses_browser_first_and_preserves_fallback():
    from src.agent.intent import _classify_agent_request

    query = "retry on wikipedia"
    intent = _classify_agent_request([{"role": "user", "content": query}], query)
    assert "web" in intent["domains"] and not intent["low_signal"]
    browser = {"mcp__builtin_browser__browser_navigate", "mcp__builtin_browser__browser_snapshot"}
    web = {"web_fetch", "web_search"}

    def offered(first_round, disabled):
        schemas = build_tool_schemas(
            force_answer=False, is_api_model=True, relevant_tools=browser | web,
            needs_admin=False, mcp_schemas=[{"function": {"name": name}} for name in browser],
            zephyrus_qwen_finetune_model=False, disabled_tools=disabled, mcp_keywords=frozenset(),
            last_user=query, owner=None, first_round=first_round,
        )
        return {s["function"]["name"] for s in schemas}

    assert offered(True, set()) == browser
    assert offered(False, set()) == browser | web
    assert offered(True, {"builtin_browser"}) == web
    assert offered(True, {"mcp__builtin_browser__browser_snapshot"}) >= web
