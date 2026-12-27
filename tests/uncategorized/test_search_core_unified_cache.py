"""Comprehensive path uses the shared disk cache; filtering precedes slicing."""
import importlib
import json
import time

import pytest


@pytest.fixture
def core(tmp_path, monkeypatch):
    mod = importlib.import_module("services.search.core")
    monkeypatch.setattr(mod, "SEARCH_CACHE_DIR", tmp_path)
    monkeypatch.setattr(mod, "_get_search_settings", lambda: {"search_provider": "searxng"})
    monkeypatch.setattr(mod, "_get_result_count", lambda: 5)
    monkeypatch.setattr(mod, "_get_safesearch_level", lambda: "strict")
    monkeypatch.setattr(mod, "_record_query", lambda *a, **k: None)
    monkeypatch.setattr(mod, "rank_search_results", lambda q, r: r)
    return mod


@pytest.mark.parametrize("kind", ["search", "content"])
def test_first_write_after_restart_counts_existing_files(core, tmp_path, monkeypatch, kind):
    from services.search import cache, content

    monkeypatch.setattr(cache, "CACHE_MAX_ENTRIES", 1)
    old = tmp_path / "old.cache"
    old.write_text(json.dumps({"timestamp": time.time() - 60}), encoding="utf-8")
    if kind == "search":
        monkeypatch.setattr(core, "search_cache_index", {})
        monkeypatch.setattr(core, "_run_provider_chain", lambda *a, **kw: ([{"title": "new"}], {}))
        core._search_cached("fresh query", 1)
    else:
        monkeypatch.setattr(content, "CONTENT_CACHE_DIR", tmp_path)
        monkeypatch.setattr(content, "content_cache_index", {})
        content._cache_result(tmp_path / "new.cache", "new", {}, "https://example.org")
    assert not old.exists()
    assert len(list(tmp_path.glob("*.cache"))) == 1


def test_filter_applies_before_max_pages_slice(core, monkeypatch):
    rows = [
        {"url": "https://bad.example/a", "title": "Bad", "snippet": "s", "age": ""},
        {"url": "https://good.example/b", "title": "Good", "snippet": "s", "age": ""},
    ]
    monkeypatch.setattr(core, "_call_provider", lambda *a, **k: [dict(r) for r in rows])
    fetched = []

    def fake_fetch(url, timeout=8, retry_attempt=0):
        fetched.append(url)
        return {"success": True, "url": url, "title": "T", "content": "filler " * 20}

    monkeypatch.setattr(core, "fetch_webpage_content", fake_fetch)

    out, sources = core.comprehensive_web_search(
        "slice query", max_pages=1, max_workers=1,
        domain_whitelist={"good.example"}, return_sources=True,
    )
    # The only whitelisted result sits beyond max_pages in the raw ranking;
    # slice-after-filter would have discarded it and fetched nothing.
    assert fetched == ["https://good.example/b"]
    assert "bad.example" not in out
    assert sources == [{"url": "https://good.example/b", "title": "Good"}]
    assert "[CONTENT 1] From: https://good.example/b" in out


def test_comprehensive_uses_disk_cache_on_second_call(core, monkeypatch):
    calls = {"provider": 0}

    def fake_provider(*a, **k):
        calls["provider"] += 1
        return [{"url": "https://a.example/x", "title": "A", "snippet": "s", "age": ""}]

    monkeypatch.setattr(core, "_call_provider", fake_provider)
    monkeypatch.setattr(
        core, "fetch_webpage_content",
        lambda url, timeout=8, retry_attempt=0: {
            "success": True, "url": url, "title": "T", "content": "filler " * 20,
        },
    )

    core.comprehensive_web_search("cache me", max_pages=1, max_workers=1)
    core.comprehensive_web_search("cache me", max_pages=1, max_workers=1)
    assert calls["provider"] == 1
