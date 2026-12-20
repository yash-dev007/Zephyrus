"""Focused tests for the extracted agent modules."""
from src.agent.capabilities import _host_in_api_hosts
from src.agent.config import AgentRunConfig
from src.agent.guards import _empty_response_fallback
from src.agent.metrics import TurnMetrics, _compute_final_metrics, compute_turn_metrics
from src.agent.text import (
    _message_text,
    _normalize_truncated_document_tool_fences,
    _parse_json_args,
)
from src.agent.tool_schemas import build_tool_schemas
from src.agent.tool_selection import ToolSelection


def test_message_text_flattens_multimodal_content():
    assert _message_text({"content": [{"text": "a"}, {"text": "b"}]}) == "a b"
    assert _message_text({"content": None}) == ""
    assert _message_text({"content": "plain"}) == "plain"


def test_parse_json_args_only_accepts_objects():
    assert _parse_json_args('{"a": 1}') == {"a": 1}
    assert _parse_json_args("not json") == {}
    assert _parse_json_args("[1, 2]") == {}
    assert _parse_json_args(None) == {}


def test_host_matching_rejects_suffix_spoof():
    assert _host_in_api_hosts("https://api.openai.com/v1") is True
    assert _host_in_api_hosts("https://sub.api.openai.com/v1") is True
    assert _host_in_api_hosts("https://api.openai.com.evil.example/v1") is False
    assert _host_in_api_hosts("https://evilapi.openai.com/v1") is False


def test_document_marker_normalization_is_idempotent():
    once = _normalize_truncated_document_tool_fences("<<<END>>>")
    twice = _normalize_truncated_document_tool_fences(once)
    assert "<<<END>>>" in once
    assert "<<<<END>>>>>" not in once
    assert twice == once

    repaired = _normalize_truncated_document_tool_fences("<<END>")
    assert "<<<END>>>" in repaired
    assert "<<<<END>>>>>" not in repaired


def test_build_tool_schemas_force_answer_is_empty():
    assert build_tool_schemas(
        force_answer=True,
        is_api_model=True,
        relevant_tools={"read_file"},
        needs_admin=False,
        mcp_schemas=[],
        zephyrus_qwen_finetune_model=False,
        disabled_tools=set(),
        mcp_keywords=frozenset(),
        last_user="",
        owner=None,
    ) == []


def test_build_tool_schemas_filters_disabled_tools():
    schemas = build_tool_schemas(
        force_answer=False,
        is_api_model=True,
        relevant_tools={"read_file", "write_file"},
        needs_admin=False,
        mcp_schemas=[],
        zephyrus_qwen_finetune_model=False,
        disabled_tools={"read_file"},
        mcp_keywords=frozenset(),
        last_user="",
        owner=None,
    )
    names = {s.get("function", {}).get("name") for s in schemas}
    assert "read_file" not in names
    assert "write_file" in names


def test_tool_selection_dataclass_round_trips():
    selection = ToolSelection(
        relevant_tools={"read_file"},
        skill_selection=None,
        zephyrus_doc_finetune_mode=False,
        zephyrus_notes_finetune_mode=False,
        zephyrus_doc_stream_create_mode=False,
    )
    assert selection.relevant_tools == {"read_file"}
    assert selection.skill_selection is None


def test_empty_response_fallback_preserves_reasoning_contract():
    final, chunk = _empty_response_fallback("", "reasoning", [])
    assert final == "reasoning"
    assert chunk is None


def test_compute_final_metrics_estimated_tokens_keep_trailing_newline():
    metrics = _compute_final_metrics(
        messages=[{"role": "user", "content": "hello world"}],
        full_response="hi",
        total_duration=1.0,
        time_to_first_token=0.1,
        context_length=1000,
        real_input_tokens=0,
        real_output_tokens=0,
        has_real_usage=False,
        tool_events=[],
        round_texts=[],
    )
    assert metrics["input_tokens"] == 3
    assert metrics["usage_source"] == "estimated"


def test_agent_run_config_defaults():
    config = AgentRunConfig(
        endpoint_url="https://api.openai.com/v1",
        model="gpt-test",
        messages=[],
    )
    assert config.max_rounds == 0  # Unlimited unless the caller supplies a cap.
    assert config.disabled_tools == frozenset()
    assert config.forced_tools == frozenset()
    assert config.workload == "foreground"


def test_turn_metrics_wrapper_matches_legacy_helper():
    state = TurnMetrics(
        messages=[{"role": "user", "content": "hello world"}],
        full_response="hi",
        total_duration=1.0,
        time_to_first_token=0.1,
        context_length=1000,
        real_input_tokens=0,
        real_output_tokens=0,
        has_real_usage=False,
        tool_events=[],
        round_texts=[],
    )
    assert compute_turn_metrics(state) == _compute_final_metrics(
        state.messages,
        state.full_response,
        state.total_duration,
        state.time_to_first_token,
        state.context_length,
        state.real_input_tokens,
        state.real_output_tokens,
        state.has_real_usage,
        state.tool_events,
        state.round_texts,
    )
