"""Tests for the request/response helpers and stream dispatcher in llm_core.

The pure helpers were introduced during the modularisation pass; these tests
pin their behaviour so the refactor cannot silently change provider payloads.
"""

import src.llm_core as llm_core


# ── non-stream request building ───────────────────────────────────────────
def test_build_nonstream_request_openai():
    provider, target, headers, payload = llm_core._build_nonstream_request(
        "https://api.openai.com/v1",
        "gpt-4o",
        [{"role": "user", "content": "hi"}],
        0.5,
        100,
        None,
    )
    assert provider == "openai"
    assert target.endswith("/chat/completions")
    assert payload["model"] == "gpt-4o"
    assert payload["temperature"] == 0.5
    assert payload["max_tokens"] == 100


def test_build_nonstream_request_anthropic():
    provider, target, headers, payload = llm_core._build_nonstream_request(
        "https://api.anthropic.com",
        "claude-sonnet-4",
        [{"role": "user", "content": "hi"}],
        0.5,
        100,
        {"Authorization": "Bearer k"},
    )
    assert provider == "anthropic"
    assert target.endswith("/v1/messages")
    assert headers["x-api-key"] == "k"
    assert payload["model"] == "claude-sonnet-4"


def test_build_nonstream_request_ollama():
    provider, target, headers, payload = llm_core._build_nonstream_request(
        "http://localhost:11434",
        "llama3",
        [{"role": "user", "content": "hi"}],
        0.0,
        0,
        None,
    )
    assert provider == "ollama"
    assert target.endswith("/api/chat")
    assert payload["stream"] is False


def test_build_nonstream_request_coerces_json_string_headers():
    _, _, headers, _ = llm_core._build_nonstream_request(
        "https://api.openai.com/v1",
        "gpt-4o",
        [{"role": "user", "content": "hi"}],
        0.5,
        100,
        '{"X-Test": "yes"}',
    )
    assert headers["X-Test"] == "yes"


# ── stream request building ───────────────────────────────────────────────
def test_build_stream_request_openai():
    provider, target, headers, payload = llm_core._build_stream_request(
        "https://api.openai.com/v1",
        "gpt-4o",
        [{"role": "user", "content": "hi"}],
        0.5,
        100,
        None,
        None,
        None,
        False,
    )
    assert provider == "openai"
    assert payload["stream"] is True
    assert payload["stream_options"] == {"include_usage": True}


def test_build_stream_request_anthropic():
    provider, target, headers, payload = llm_core._build_stream_request(
        "https://api.anthropic.com",
        "claude-sonnet-4",
        [{"role": "user", "content": "hi"}],
        0.5,
        100,
        None,
        None,
        None,
        False,
    )
    assert provider == "anthropic"
    assert payload["stream"] is True


def test_build_stream_request_ollama():
    provider, target, headers, payload = llm_core._build_stream_request(
        "http://localhost:11434",
        "llama3",
        [{"role": "user", "content": "hi"}],
        0.0,
        0,
        None,
        None,
        None,
        False,
    )
    assert provider == "ollama"
    assert payload["stream"] is True


# ── response parsing ──────────────────────────────────────────────────────
def test_parse_provider_response_anthropic():
    data = {"content": [{"type": "text", "text": "hi"}]}
    assert llm_core._parse_provider_response("anthropic", data) == "hi"


def test_parse_provider_response_ollama():
    assert llm_core._parse_provider_response("ollama", {"message": {"content": "hi"}}) == "hi"


def test_parse_provider_response_openai():
    data = {"choices": [{"message": {"content": "hi"}}]}
    assert llm_core._parse_provider_response("openai", data) == "hi"


def test_parse_provider_response_mistral_list():
    data = {
        "choices": [{
            "message": {
                "content": [
                    {"type": "thinking", "thinking": [{"type": "text", "text": "r"}]},
                    {"type": "text", "text": "a"},
                ]
            }
        }]
    }
    assert llm_core._parse_provider_response("openai", data) == "r\n\na"


def test_extract_usage():
    assert llm_core._extract_usage(
        "anthropic", {"usage": {"input_tokens": 1, "output_tokens": 2}}
    ) == {"prompt_tokens": 1, "completion_tokens": 2}
    assert llm_core._extract_usage(
        "ollama", {"prompt_eval_count": 3, "eval_count": 4}
    ) == {"prompt_tokens": 3, "completion_tokens": 4}
    assert llm_core._extract_usage(
        "openai", {"usage": {"prompt_tokens": 5, "completion_tokens": 6}}
    ) == {"prompt_tokens": 5, "completion_tokens": 6}


# ── stream dispatcher ─────────────────────────────────────────────────────
def test_stream_handlers_registry():
    assert llm_core._STREAM_HANDLERS["anthropic"] is llm_core._stream_anthropic
    assert llm_core._STREAM_HANDLERS["ollama"] is llm_core._stream_ollama
    assert (
        llm_core._STREAM_HANDLERS["chatgpt-subscription"]
        is llm_core._stream_chatgpt_subscription
    )


def test_prepare_messages_reexported():
    out = llm_core._prepare_messages([
        {"role": "system", "content": "a"},
        {"role": "system", "content": "b"},
        {"role": "user", "content": "hi"},
    ])
    assert out[0] == {"role": "system", "content": "a\n\nb"}
    assert out[1] == {"role": "user", "content": "hi"}
