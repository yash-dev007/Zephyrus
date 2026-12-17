"""Opt-in smoke tests for the configured live search path.

Run with ZEPHYRUS_LIVE_SEARCH_TESTS=1. Sends three public prompts to configured
providers and downloads result pages. Can consume provider quota. No LLM needed.
"""
import asyncio
import os
import re
import time
from urllib.parse import urlsplit

import pytest


@pytest.mark.skipif(os.getenv("ZEPHYRUS_LIVE_SEARCH_TESTS") != "1", reason="live search is opt-in")
@pytest.mark.parametrize(("query", "domain"), [
    ("Python pathlib official documentation", "docs.python.org"),
    ("latest Python stable release site:python.org", "python.org"),
    ("current NASA Artemis mission news", "nasa.gov"),
])
def test_live_web_search(query, domain, monkeypatch, tmp_path):
    from services.search import core
    from src.agent_tools.web_tools import WebSearchTool

    monkeypatch.setattr(core, "SEARCH_CACHE_DIR", tmp_path)
    monkeypatch.setattr(core, "_record_query", lambda *args, **kwargs: None)
    started = time.monotonic()
    result = asyncio.run(WebSearchTool().execute(query, {}))
    sources = result.get("web_sources", [])
    hosts = [urlsplit(row["url"]).hostname or "" for row in sources]
    pages = re.findall(r"^\[CONTENT (\d+)\] From:", result.get("output", ""), re.M)
    print(f"{query} | {time.monotonic() - started:.1f}s | hosts={hosts} | page labels={pages}")
    assert result["exit_code"] == 0, result.get("error")
    assert any(h == domain or h.endswith("." + domain) for h in hosts[:3]), hosts
    assert pages, "Only snippets returned"
    assert all(1 <= int(number) <= len(sources) for number in pages)
