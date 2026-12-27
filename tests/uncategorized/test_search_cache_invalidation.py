"""Regression test for invalidate_search_cache key construction.

The write path (`searxng_search_results`) stores a cache entry under
``generate_cache_key(f"{query}|{count}|{time_filter}")`` where ``count`` is the
admin-configured result count (``_get_result_count()``, default **5**) — it
replaces the caller's default of 10 with the configured value before building
the key.

The original ``invalidate_search_cache`` hardcoded ``f"{query}|10|None"``, so it
never matched the key the write path actually produced (``|5|None`` by default)
and silently failed to invalidate anything — a contract violation of its own
docstring ("invalidate ... just the given query"). The fix derives the count
from ``_get_result_count()`` so invalidation matches the stored default entry.
"""
import json
import time

import pytest

from services.search.analytics import RateLimitError
from src.search import core
from src.search.cache import generate_cache_key


def test_invalidate_uses_configured_count_not_hardcoded_10(tmp_path, monkeypatch):
    query = "python tutorial"
    result_count = 5  # documented default of _get_result_count()

    # Pin the configured count and redirect the cache dir to keep the test hermetic.
    monkeypatch.setattr(core, "_get_result_count", lambda: result_count)
    monkeypatch.setattr(core, "SEARCH_CACHE_DIR", tmp_path)

    # Reproduce exactly what searxng_search_results writes for a default search:
    # the caller's default count of 10 is replaced by result_count, time_filter=None.
    write_key = generate_cache_key(f"{query}|{result_count}|None")
    cache_file = tmp_path / f"{write_key}.cache"
    cache_file.write_text("{}", encoding="utf-8")
    core.search_cache_index[write_key] = None

    try:
        core.invalidate_search_cache(query)

        assert not cache_file.exists(), (
            "invalidate_search_cache failed to remove the entry the write path "
            "stored under the configured result count — it used a mismatched key."
        )
        assert write_key not in core.search_cache_index
    finally:
        core.search_cache_index.pop(write_key, None)


def test_cleanup_cache_evicts_stale_orphans_but_keeps_fresh(tmp_path):
    # Files left on disk by a previous process have no entry in the
    # fresh in-memory index; cleanup_cache must still evict them once
    # older than max_age, while leaving fresh orphans (possibly owned
    # by another live worker) alone.
    import os
    from datetime import datetime, timedelta

    from services.search.cache import cache_metrics, cleanup_cache

    now = datetime.now()
    old_ts = (now - timedelta(hours=3)).timestamp()

    stale_orphan = tmp_path / "staleorphan.cache"
    stale_orphan.write_text("{}", encoding="utf-8")
    os.utime(stale_orphan, (old_ts, old_ts))

    fresh_orphan = tmp_path / "freshorphan.cache"
    fresh_orphan.write_text("{}", encoding="utf-8")

    indexed_fresh = tmp_path / "indexedfresh.cache"
    indexed_fresh.write_text("{}", encoding="utf-8")

    indexed_stale = tmp_path / "indexedstale.cache"
    indexed_stale.write_text("{}", encoding="utf-8")
    os.utime(indexed_stale, (old_ts, old_ts))

    index = {
        "indexedfresh": now,
        "indexedstale": now - timedelta(hours=3),
        "missing": now,
    }
    evictions_before = cache_metrics["evictions"]

    cleanup_cache(tmp_path, index, timedelta(hours=2))

    assert not stale_orphan.exists()
    assert fresh_orphan.exists()
    assert indexed_fresh.exists()
    assert not indexed_stale.exists()
    assert index == {"indexedfresh": now}
    assert cache_metrics["evictions"] > evictions_before


def test_cache_result_writes_atomically(tmp_path, monkeypatch):
    import json

    from services.search import content as content_mod

    monkeypatch.setattr(content_mod, "CONTENT_CACHE_DIR", tmp_path)
    cache_file = tmp_path / "abc.cache"
    result = {"url": "https://example.com", "success": True, "content": "hi"}
    try:
        content_mod._cache_result(cache_file, "abc", result, "https://example.com")
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        assert data["data"] == result
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        content_mod.content_cache_index.pop("abc", None)


def _write_cache(tmp_path, key, payload):
    path = tmp_path / f"{key}.cache"
    path.write_text(json.dumps(payload), encoding="utf-8")
    core.search_cache_index[key] = None
    return path


def test_invalidate_removes_metadata_entries_any_count_or_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "SEARCH_CACHE_DIR", tmp_path)
    monkeypatch.setattr(core, "_get_result_count", lambda: 5)
    keys = []
    try:
        # New-format entries: varied count/provider/time_filter keys, but the
        # stored "query" metadata must match regardless of the key material.
        for i, provider in enumerate(("searxng", "brave")):
            key = generate_cache_key(f"{provider}|strict|python tutorial|{7 + i}|week")
            keys.append(key)
            _write_cache(tmp_path, key, {
                "timestamp": "2026-01-01T00:00:00",
                "expiry": "2999-01-01T00:00:00",
                "data": [],
                "query": "python tutorial",
                "provider": provider,
            })
        other_key = generate_cache_key("searxng|strict|other query|5|None")
        keys.append(other_key)
        other = _write_cache(tmp_path, other_key, {
            "query": "other query", "provider": "searxng", "data": [],
        })

        core.invalidate_search_cache("python tutorial")

        assert not list(tmp_path.glob("*.cache")) or [p.name for p in tmp_path.glob("*.cache")] == [other.name]
        assert other.exists()
        assert other_key in core.search_cache_index
        for key in keys[:-1]:
            assert key not in core.search_cache_index
    finally:
        for key in keys:
            core.search_cache_index.pop(key, None)


@pytest.fixture
def cached_core(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "SEARCH_CACHE_DIR", tmp_path)
    monkeypatch.setattr(core, "_get_result_count", lambda: 5)
    monkeypatch.setattr(core, "_get_search_settings", lambda: {
        "search_provider": "searxng",
        "search_fallback_chain": ["duckduckgo"],
    })
    monkeypatch.setattr(core, "_get_safesearch_level", lambda: "strict")
    monkeypatch.setattr(core, "_record_query", lambda *a, **k: None)
    monkeypatch.setattr(core, "rank_search_results", lambda q, r: list(reversed(r)))
    return core


def test_search_cached_key_includes_provider_and_safesearch(cached_core, tmp_path, monkeypatch):
    rows = [{"url": "https://a.example", "title": "A", "snippet": "s", "age": ""}]
    monkeypatch.setattr(
        cached_core, "_call_provider", lambda *a, **k: [dict(r) for r in rows]
    )
    out = cached_core._search_cached("some query", 7, "week")
    assert out == rows
    expected_key = generate_cache_key("searxng|strict|some query|7|week")
    cache_file = tmp_path / f"{expected_key}.cache"
    assert cache_file.exists()
    payload = json.loads(cache_file.read_text(encoding="utf-8"))
    assert payload["query"] == "some query"
    assert payload["provider"] == "searxng"
    assert payload["data"] == rows
    # Atomic write: no leftover tmp file.
    assert not list(tmp_path.glob("*.tmp"))
    cached_core.search_cache_index.pop(expected_key, None)


def test_searxng_search_results_explicit_10_not_overridden(cached_core, monkeypatch):
    seen = {}

    def fake_provider(name, query, count, time_filter=None):
        seen["count"] = count
        return [{"url": "https://a.example", "title": "A", "snippet": "s", "age": ""}]

    monkeypatch.setattr(cached_core, "_call_provider", fake_provider)
    cached_core.searxng_search_results("q10", count=10)
    assert seen["count"] == 10


def test_searxng_search_results_default_count_uses_configured(cached_core, monkeypatch):
    seen = {}

    def fake_provider(name, query, count, time_filter=None):
        seen["count"] = count
        return [{"url": "https://a.example", "title": "A", "snippet": "s", "age": ""}]

    monkeypatch.setattr(cached_core, "_call_provider", fake_provider)
    cached_core.searxng_search_results("qdefault")
    assert seen["count"] == 5


def test_rate_limited_provider_not_retried(cached_core, monkeypatch):
    calls = []

    def fake_provider(name, query, count, time_filter=None):
        calls.append(name)
        if name == "searxng":
            raise RateLimitError("429")
        return [{"url": "https://a.example", "title": "A", "snippet": "s", "age": ""}]

    monkeypatch.setattr(cached_core, "_call_provider", fake_provider)
    results, attempts = cached_core._run_provider_chain("q", 5)
    assert calls == ["searxng", "duckduckgo"]
    assert attempts["searxng"] == "rate_limited"
    assert attempts["duckduckgo"].startswith("ok")
    assert results


def test_provider_chain_empty_result_gets_second_attempt(cached_core, monkeypatch):
    calls = []

    def fake_provider(name, query, count, time_filter=None):
        calls.append(name)
        if len(calls) == 2:
            return [{"url": "https://a.example", "title": "A", "snippet": "s", "age": ""}]
        return []

    monkeypatch.setattr(cached_core, "_call_provider", fake_provider)
    results, attempts = cached_core._run_provider_chain("q", 5)
    assert calls == ["searxng", "searxng"]
    assert attempts["searxng"].startswith("ok")
    assert results


def test_provider_chain_deadline_stops_before_any_call(cached_core, monkeypatch):
    def fail_provider(*a, **k):
        raise AssertionError("provider must not be called past deadline")

    monkeypatch.setattr(cached_core, "_call_provider", fail_provider)
    results, attempts = cached_core._run_provider_chain(
        "q", 5, deadline=time.monotonic() - 1,
    )
    assert results == []
    assert attempts == {}


def test_rebuild_cache_index_uses_json_timestamp(tmp_path):
    from datetime import datetime

    from services.search.cache import rebuild_cache_index

    (tmp_path / "aaa.cache").write_text(
        json.dumps({"timestamp": "2026-01-02T03:04:05", "data": []}), encoding="utf-8"
    )
    index = {}
    assert rebuild_cache_index(tmp_path, index) == 1
    assert index == {"aaa": datetime(2026, 1, 2, 3, 4, 5)}


def test_rebuild_cache_index_corrupt_file_falls_back_to_mtime(tmp_path):
    import os
    from datetime import datetime

    from services.search.cache import rebuild_cache_index

    cache_file = tmp_path / "bbb.cache"
    cache_file.write_text("not json {{{", encoding="utf-8")
    mtime = datetime(2026, 2, 3, 4, 5, 6).timestamp()
    os.utime(cache_file, (mtime, mtime))

    index = {}
    assert rebuild_cache_index(tmp_path, index) == 1
    assert index["bbb"] == datetime.fromtimestamp(mtime)


def test_rebuild_cache_index_enforces_cap(tmp_path, monkeypatch):
    from datetime import datetime, timedelta

    import services.search.cache as cache_mod

    monkeypatch.setattr(cache_mod, "CACHE_MAX_ENTRIES", 3)
    base = datetime(2026, 1, 1)
    for i in range(5):
        (tmp_path / f"k{i}.cache").write_text(
            json.dumps({"timestamp": (base + timedelta(days=i)).isoformat()}),
            encoding="utf-8",
        )
    index = {}
    assert cache_mod.rebuild_cache_index(tmp_path, index) == 3
    assert set(index) == {"k2", "k3", "k4"}
    assert not (tmp_path / "k0.cache").exists()
    assert not (tmp_path / "k1.cache").exists()
    assert (tmp_path / "k4.cache").exists()


def test_cleanup_cache_rebuilds_when_index_empty(tmp_path):
    import os
    from datetime import datetime, timedelta

    from services.search.cache import cleanup_cache

    now = datetime.now()
    fresh = tmp_path / "fresh.cache"
    fresh.write_text(json.dumps({"timestamp": now.isoformat()}), encoding="utf-8")
    stale = tmp_path / "stale.cache"
    stale.write_text(json.dumps({"timestamp": (now - timedelta(hours=5)).isoformat()}), encoding="utf-8")

    index = {}
    cleanup_cache(tmp_path, index, timedelta(hours=2))

    assert fresh.exists() and "fresh" in index
    assert not stale.exists() and "stale" not in index


def test_cleanup_cache_concurrent_calls_thread_safe(tmp_path):
    import threading
    from datetime import datetime, timedelta

    from services.search.cache import cleanup_cache

    now = datetime.now()
    for i in range(20):
        (tmp_path / f"t{i}.cache").write_text(
            json.dumps({"timestamp": now.isoformat()}), encoding="utf-8"
        )
    index = {}
    errors = []

    def worker():
        try:
            for _ in range(10):
                cleanup_cache(tmp_path, index, timedelta(hours=2))
        except Exception as e:  # pragma: no cover - failure path
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    assert set(index) == {p.name.split(".")[0] for p in tmp_path.glob("*.cache")}
