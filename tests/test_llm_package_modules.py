"""Unit tests for the cohesive helpers extracted into ``src/llm/``.

These modules were split out of ``src/llm_core.py``; the tests here pin the
behaviour of each module directly so a regression is caught at the source
rather than only through the ``llm_core`` re-exports.
"""

import json

import pytest

from src.llm import errors, messages, payloads, providers, streaming


# ── messages ──────────────────────────────────────────────────────────────
def test_coerce_headers_parses_json_string():
    assert messages._coerce_headers('{"Authorization": "Bearer x"}') == {
        "Authorization": "Bearer x"
    }


def test_coerce_headers_invalid_string_returns_none():
    assert messages._coerce_headers("not json") is None


def test_coerce_headers_passes_dict_through():
    headers = {"a": "b"}
    assert messages._coerce_headers(headers) is headers


def test_consolidate_system_messages_merges_and_preserves_order():
    out = messages._consolidate_system_messages([
        {"role": "system", "content": "one"},
        {"role": "user", "content": "hi"},
        {"role": "system", "content": "two"},
    ])
    assert out[0] == {"role": "system", "content": "one\n\ntwo"}
    assert out[1] == {"role": "user", "content": "hi"}


def test_prepare_messages_sanitizes_and_consolidates():
    out = messages._prepare_messages([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi", "extra": "drop"},
        {"role": "system", "content": "sys2"},
    ])
    assert out[0] == {"role": "system", "content": "sys\n\nsys2"}
    assert out[1] == {"role": "user", "content": "hi"}


def test_as_content_blocks():
    assert messages._as_content_blocks("hi") == [{"type": "text", "text": "hi"}]
    assert messages._as_content_blocks(None) == []
    blocks = [{"type": "image_url", "image_url": {"url": "x"}}]
    assert messages._as_content_blocks(blocks) is blocks


def test_is_untrusted_context_content():
    assert messages._is_untrusted_context_content("UNTRUSTED SOURCE DATA\nx")
    assert messages._is_untrusted_context_content("<<<UNTRUSTED_SOURCE_DATA>>>")
    assert messages._is_untrusted_context_content(
        [{"type": "text", "text": "<<<UNTRUSTED_SOURCE_DATA>>>"}]
    )
    assert not messages._is_untrusted_context_content("hello")


# ── payloads ──────────────────────────────────────────────────────────────
def test_build_ollama_payload_normalizes_tool_arguments():
    msgs = [{
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "c1",
            "function": {"name": "f", "arguments": '{"x": 1}'},
        }],
    }]
    payload = payloads._build_ollama_payload("m", msgs, temperature=0.0, max_tokens=0)
    assert payload["messages"][0]["tool_calls"][0]["function"]["arguments"] == {"x": 1}


def test_build_ollama_payload_omits_default_num_ctx():
    from src.model_context import DEFAULT_CONTEXT

    payload = payloads._build_ollama_payload(
        "m", [], temperature=0.0, max_tokens=0, num_ctx=DEFAULT_CONTEXT
    )
    assert "num_ctx" not in payload.get("options", {})


def test_build_ollama_payload_includes_custom_num_ctx():
    payload = payloads._build_ollama_payload(
        "m", [], temperature=0.0, max_tokens=0, num_ctx=8192
    )
    assert payload["options"]["num_ctx"] == 8192


def test_build_anthropic_payload_clamps_temperature():
    payload = payloads._build_anthropic_payload(
        "claude-sonnet-4", [{"role": "user", "content": "hi"}], 1.5, 100
    )
    assert payload["temperature"] == 1.0


def test_build_anthropic_payload_omits_temperature_for_opus_47():
    payload = payloads._build_anthropic_payload(
        "claude-opus-4-7-20260201", [{"role": "user", "content": "hi"}], 0.5, 100
    )
    assert "temperature" not in payload


def test_parse_anthropic_response_concatenates_text_blocks():
    data = {
        "content": [
            {"type": "text", "text": "a"},
            {"type": "tool_use"},
            {"type": "text", "text": "b"},
        ]
    }
    assert payloads._parse_anthropic_response(data) == "ab"


def test_normalize_mistral_content_splits_thinking():
    content = [
        {"type": "thinking", "thinking": [{"type": "text", "text": "reason"}]},
        {"type": "text", "text": "answer"},
    ]
    text, thinking = payloads._normalize_mistral_content(content)
    assert text == "answer"
    assert thinking == "reason"


def test_build_anthropic_headers_converts_bearer():
    headers = payloads._build_anthropic_headers({"Authorization": "Bearer secret"})
    assert headers["x-api-key"] == "secret"
    assert "Authorization" not in headers


def test_uses_max_completion_tokens():
    assert payloads._uses_max_completion_tokens("o3-mini")
    assert not payloads._uses_max_completion_tokens("gpt-4o")


def test_restricts_temperature():
    assert payloads._restricts_temperature("o1")
    assert not payloads._restricts_temperature("gpt-4o")


def test_anthropic_rejects_temperature():
    assert payloads._anthropic_rejects_temperature("claude-opus-4-7-20260201")
    assert not payloads._anthropic_rejects_temperature("claude-sonnet-4")


def test_supports_thinking():
    assert payloads._supports_thinking("qwen3-32b")
    assert not payloads._supports_thinking("gpt-4o")


# ── providers ─────────────────────────────────────────────────────────────
def test_host_match_exact_and_subdomain():
    assert providers._host_match("https://api.anthropic.com/v1", "anthropic.com")
    assert providers._host_match("https://anthropic.com", "anthropic.com")
    assert not providers._host_match("https://anthropic.com.evil.com", "anthropic.com")
    assert not providers._host_match("https://proxy/anthropic.com", "anthropic.com")


def test_normalize_openai_chat_url():
    assert (
        providers._normalize_openai_chat_url("https://api.openai.com/v1")
        == "https://api.openai.com/v1/chat/completions"
    )
    assert (
        providers._normalize_openai_chat_url(
            "https://api.openai.com/v1/chat/completions"
        )
        == "https://api.openai.com/v1/chat/completions"
    )


def test_normalize_anthropic_url():
    assert (
        providers._normalize_anthropic_url("https://api.anthropic.com")
        == "https://api.anthropic.com/v1/messages"
    )
    assert (
        providers._normalize_anthropic_url("https://api.anthropic.com/v1")
        == "https://api.anthropic.com/v1/messages"
    )


def test_normalize_ollama_url():
    assert (
        providers._normalize_ollama_url("http://localhost:11434")
        == "http://localhost:11434/api/chat"
    )


def test_is_ollama_native_url():
    assert providers._is_ollama_native_url("http://localhost:11434")
    assert not providers._is_ollama_native_url("http://localhost:11434/v1")


def test_is_ollama_openai_compat_url():
    assert providers._is_ollama_openai_compat_url("http://localhost:11434/v1")
    assert not providers._is_ollama_openai_compat_url("http://localhost:11434/api")


def test_provider_headers_openrouter():
    headers = providers._provider_headers("openrouter")
    assert headers["HTTP-Referer"]
    assert headers["X-OpenRouter-Title"] == "Zephyrus"


def test_kimi_helpers():
    url = "https://api.kimi.com/coding/v1/chat/completions"
    assert providers._is_kimi_code_url(url)
    assert providers._kimi_code_base_key(url) == "https://api.kimi.com/coding/v1"
    assert providers._is_kimi_code_access_denied(
        403, '{"error":{"type":"access_terminated_error"}}'
    )
    assert not providers._is_kimi_code_access_denied(200, "")


# ── errors ────────────────────────────────────────────────────────────────
def test_provider_label():
    assert errors._provider_label("https://api.anthropic.com/v1") == "Anthropic"
    assert errors._provider_label("https://api.openai.com/v1") == "OpenAI"
    assert errors._provider_label("") == "provider"


def test_format_upstream_error_auth():
    msg = errors._format_upstream_error(
        401, '{"error":{"message":"bad key"}}', "https://api.x.ai/v1"
    )
    assert "xAI" in msg
    assert "bad key" in msg


def test_format_upstream_error_404():
    msg = errors._format_upstream_error(404, "", "https://api.openai.com/v1")
    assert "404" in msg


def test_format_upstream_error_429():
    msg = errors._format_upstream_error(429, "", "https://api.openai.com/v1")
    assert "rate-limited" in msg


def test_format_upstream_error_500():
    msg = errors._format_upstream_error(503, "", "https://api.openai.com/v1")
    assert "outage" in msg


# ── streaming ─────────────────────────────────────────────────────────────
def test_stream_delta_event():
    assert streaming._stream_delta_event("hi") == 'data: {"delta": "hi"}\n\n'
    assert (
        streaming._stream_delta_event("hi", thinking=True)
        == 'data: {"delta": "hi", "thinking": true}\n\n'
    )


def test_strip_visible_chat_template_artifacts():
    assert streaming._strip_visible_chat_template_artifacts("hello<|im_end|>") == "hello"


def test_harmony_router_routes_analysis_to_thinking():
    router = streaming._HarmonyStreamRouter()
    out = router.feed("<|channel|>analysis<|message|>secret")
    assert ("secret", True) in out
    out = router.feed("<|end|><|channel|>final<|message|>answer")
    assert ("answer", False) in out


def test_degenerate_guard_detects_repeated_token():
    guard = streaming._DegenerateStreamGuard("m")
    result = None
    for _ in range(30):
        result = guard.check("Var ")
    assert result is not None
    assert "event: error" in result
