from unittest.mock import MagicMock
from types import SimpleNamespace
from src.chat_processor import ChatProcessor, DEFAULT_CHAT_PROMPT
from src.prompt_security import UNTRUSTED_CONTEXT_POLICY


def test_default_chat_voice_respects_presets_and_agent_mode():
    processor = ChatProcessor(memory_manager=None, personal_docs_manager=None)

    def instructions(**options):
        preface, _, _ = processor.build_context_preface(
            message="More details", session=SimpleNamespace(), use_memory=False,
            use_rag=False, use_skills=False, **options,
        )
        return [row["content"] for row in preface if row["role"] == "system"]

    assert instructions()[:2] == [DEFAULT_CHAT_PROMPT, UNTRUSTED_CONTEXT_POLICY]
    assert DEFAULT_CHAT_PROMPT not in instructions(agent_mode=True)
    for agent in (True, False):
        custom = instructions(agent_mode=agent, preset_system_prompt="Custom voice")
        assert custom[:2] == ["Custom voice", UNTRUSTED_CONTEXT_POLICY]
        assert DEFAULT_CHAT_PROMPT not in custom


def test_query_generation_and_fallback_exclude_attachments(monkeypatch):
    llm = MagicMock(return_value="")
    search = MagicMock(return_value=("evidence", []))
    monkeypatch.setattr("src.llm_core.llm_call", llm)
    monkeypatch.setattr("src.chat_processor.comprehensive_web_search", search)
    processor = ChatProcessor(memory_manager=None, personal_docs_manager=None)
    processor.build_context_preface(
        "private attachment text\nExplain the weather in Mumbai",
        SimpleNamespace(endpoint_url="local", model="test", headers={}),
        web_query_message="Explain the weather in Mumbai", use_web=True, use_rag=False, use_memory=False,
    )
    assert llm.call_args.args[2][-1]["content"] == "Explain the weather in Mumbai"
    search.assert_called_once_with("Explain the weather in Mumbai", time_filter=None, return_sources=True)

def test_build_context_preface_web_search_success(monkeypatch):
    """Test that LLM correctly extracts and uses a web search query."""
    mock_llm_call = MagicMock(return_value="extracted query")
    monkeypatch.setattr("src.llm_core.llm_call", mock_llm_call)

    mock_web_search = MagicMock(return_value=("Search Results", [{"url": "http://mock.com"}]))
    monkeypatch.setattr("src.chat_processor.comprehensive_web_search", mock_web_search)

    processor = ChatProcessor(memory_manager=MagicMock(), personal_docs_manager=MagicMock())
    session = SimpleNamespace(endpoint_url="http://local", model="test", headers={})

    preface, _, _ = processor.build_context_preface(
        message="Some text.\n\nSearch for LLMs.",
        session=session,
        use_web=True,
        use_rag=False,
        use_memory=False,
        use_skills=False
    )

    mock_web_search.assert_called_with("extracted query", time_filter=None, return_sources=True)
    assert any("original result number" in row["content"] for row in preface)

def test_build_context_preface_web_search_fallback_on_llm_failure(monkeypatch):
    """Test fallback to original query if LLM fails."""
    def failing_llm(*args, **kwargs):
        raise ValueError("LLM down")
    monkeypatch.setattr("src.llm_core.llm_call", failing_llm)

    mock_web_search = MagicMock(return_value=("Search Results", []))
    monkeypatch.setattr("src.chat_processor.comprehensive_web_search", mock_web_search)

    processor = ChatProcessor(memory_manager=MagicMock(), personal_docs_manager=MagicMock())
    session = SimpleNamespace(endpoint_url="http://local", model="test", headers={})

    processor.build_context_preface(
        message="First line\nSecond line",
        session=session,
        use_web=True,
        use_rag=False,
        use_memory=False,
        use_skills=False
    )

    mock_web_search.assert_called_with("First line", time_filter=None, return_sources=True)

def test_build_context_preface_web_search_fallback_on_empty_generation(monkeypatch):
    """Test fallback to original query if LLM returns empty string."""
    mock_llm_call = MagicMock(return_value="   \n  ")
    monkeypatch.setattr("src.llm_core.llm_call", mock_llm_call)

    mock_web_search = MagicMock(return_value=("Search Results", []))
    monkeypatch.setattr("src.chat_processor.comprehensive_web_search", mock_web_search)

    processor = ChatProcessor(memory_manager=MagicMock(), personal_docs_manager=MagicMock())
    session = SimpleNamespace(endpoint_url="http://local", model="test", headers={})

    processor.build_context_preface(
        message="\n\nFallback line\nNext",
        session=session,
        use_web=True,
        use_rag=False,
        use_memory=False,
        use_skills=False
    )

    mock_web_search.assert_called_with("Fallback line", time_filter=None, return_sources=True)

def test_build_context_preface_web_search_query_sanitization(monkeypatch):
    """Test that query is truncated and whitespace collapsed."""
    long_query = "word  " * 50
    mock_llm_call = MagicMock(return_value=long_query)
    monkeypatch.setattr("src.llm_core.llm_call", mock_llm_call)

    mock_web_search = MagicMock(return_value=("Search Results", []))
    monkeypatch.setattr("src.chat_processor.comprehensive_web_search", mock_web_search)

    processor = ChatProcessor(memory_manager=MagicMock(), personal_docs_manager=MagicMock())
    session = SimpleNamespace(endpoint_url="http://local", model="test", headers={})

    processor.build_context_preface(
        message="Message",
        session=session,
        use_web=True,
        use_rag=False,
        use_memory=False,
        use_skills=False
    )

    called_query = mock_web_search.call_args[0][0]
    assert len(called_query) <= 150
    assert "  " not in called_query


def test_short_lookup_skips_query_model_and_never_sends_attachment(monkeypatch):
    llm = MagicMock()
    search = MagicMock(return_value=("evidence", []))
    monkeypatch.setattr("src.llm_core.llm_call", llm)
    monkeypatch.setattr("src.chat_processor.comprehensive_web_search", search)
    ChatProcessor(memory_manager=None, personal_docs_manager=None).build_context_preface(
        "private attachment text\nWeather in Mumbai",
        SimpleNamespace(endpoint_url="local", model="test", headers={}),
        web_query_message="Weather in Mumbai", use_web=True, use_rag=False, use_memory=False,
    )
    llm.assert_not_called()
    search.assert_called_once_with("Weather in Mumbai", time_filter=None, return_sources=True)
