"""Provider metrics, in-memory/throttled analytics, and external-write adoption."""
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

import services.search.analytics as analytics


@pytest.fixture
def env(tmp_path, monkeypatch):
    f = tmp_path / "search_analytics.json"
    monkeypatch.setattr(analytics, "ANALYTICS_FILE", f)
    with analytics._STATE_LOCK:
        analytics._STATE = None
        analytics._STATE_LOADED = False
        analytics._STATE_FILE_MTIME = None
        analytics._STATE_FILE_PATH = None
        analytics._LAST_FLUSH = time.monotonic()
        analytics._RECORDS_SINCE_FLUSH = 0
    yield f
    with analytics._STATE_LOCK:
        analytics._STATE = None
        analytics._STATE_LOADED = False
        analytics._STATE_FILE_MTIME = None
        analytics._STATE_FILE_PATH = None


OLD_KEYS = {
    "most_common_queries", "success_rate", "cache_hit_rate", "total_queries",
    "successful_queries", "failed_queries", "cache_hits", "cache_misses",
    "cache_evictions", "runtime_cache_hits", "runtime_cache_misses",
}


def test_provider_attempt_aggregation_and_avg_latency(env):
    analytics.record_provider_attempt("searxng", "success", 0.1)
    analytics.record_provider_attempt("searxng", "success", 0.3)
    analytics.record_provider_attempt("searxng", "empty", 0.2)
    analytics.record_provider_attempt("searxng", "rate_limited", 0.05)
    analytics.record_provider_attempt("searxng", "bogus-outcome", 0.15)  # -> errors
    analytics.record_provider_attempt("brave", "error", "bad-latency")  # -> 0.0

    providers = analytics.get_search_stats()["providers"]
    searxng = providers["searxng"]
    assert searxng["attempts"] == 5
    assert searxng["successes"] == 2
    assert searxng["empty"] == 1
    assert searxng["rate_limited"] == 1
    assert searxng["errors"] == 1
    assert searxng["total_latency_s"] == pytest.approx(0.8)
    assert searxng["avg_latency_s"] == pytest.approx(0.16)
    assert providers["brave"] == {
        "attempts": 1, "successes": 0, "empty": 0, "rate_limited": 0,
        "errors": 1, "total_latency_s": 0.0, "avg_latency_s": 0,
    }

    analytics.flush_search_analytics()
    on_disk = json.loads(env.read_text(encoding="utf-8"))
    assert on_disk["providers"]["searxng"]["attempts"] == 5
    assert on_disk["providers"]["searxng"]["errors"] == 1


def test_stats_shape_back_compat(env):
    analytics._record_query("hello", success=True, cache_hit=True)
    stats = analytics.get_search_stats()
    assert OLD_KEYS <= set(stats)
    assert stats["providers"] == {}
    assert stats["total_queries"] == 1
    assert stats["most_common_queries"] == ["hello"]
    # Defaults include the new providers key.
    assert analytics._default_analytics()["providers"] == {}


def test_query_patterns_capped_oldest_evicted(env, monkeypatch):
    monkeypatch.setattr(analytics, "_MAX_QUERY_PATTERNS", 3)
    for q in ("q1", "q2", "q3", "q4", "q5"):
        analytics._record_query(q, success=True, cache_hit=False)
    analytics._record_query("q5", success=True, cache_hit=False)  # existing: no eviction
    patterns = analytics._load_analytics()["query_patterns"]
    assert list(patterns) == ["q3", "q4", "q5"]
    assert patterns["q5"]["count"] == 2


def test_throttled_persist_visible_before_flush(env):
    analytics._record_query("q", success=True, cache_hit=False)
    analytics.record_provider_attempt("searxng", "success", 0.1)
    # Throttled: nothing written yet (within interval, <20 records)...
    assert not env.exists()
    # ...but in-memory state already reflects the records.
    stats = analytics.get_search_stats()
    assert stats["total_queries"] == 1
    assert stats["providers"]["searxng"]["attempts"] == 1

    analytics.flush_search_analytics()
    on_disk = json.loads(env.read_text(encoding="utf-8"))
    assert on_disk["total_queries"] == 1
    assert on_disk["providers"]["searxng"]["successes"] == 1


def test_persist_on_every_20th_record(env):
    for _ in range(20):
        analytics._record_query("q", success=True, cache_hit=False)
    assert env.exists()
    assert json.loads(env.read_text(encoding="utf-8"))["total_queries"] == 20


def test_external_file_write_adopted(env):
    analytics._record_query("q", success=True, cache_hit=False)
    analytics.flush_search_analytics()
    # External writer replaces the file (bump mtime so it is unambiguously newer).
    env.write_text(json.dumps({
        "total_queries": 99, "successful_queries": 99,
        "providers": {"brave": {"attempts": 2, "successes": 2, "total_latency_s": 1.0}},
    }), encoding="utf-8")
    future = time.time() + 10
    os.utime(env, (future, future))

    stats = analytics.get_search_stats()
    assert stats["total_queries"] == 99
    assert stats["providers"]["brave"]["avg_latency_s"] == 0.5


def test_external_file_deletion_resets_to_defaults(env):
    analytics._record_query("q", success=True, cache_hit=False)
    analytics.flush_search_analytics()
    assert env.exists()
    env.unlink()
    stats = analytics.get_search_stats()
    assert stats["total_queries"] == 0
    assert stats["providers"] == {}


def test_save_analytics_adopts_and_persists(env):
    analytics._save_analytics({"total_queries": 7})
    assert analytics.get_search_stats()["total_queries"] == 7
    assert json.loads(env.read_text(encoding="utf-8"))["total_queries"] == 7
    # No leftover tmp files from the atomic write.
    assert [p.name for p in env.parent.iterdir() if p.name.endswith(".tmp")] == []


def test_load_returns_shared_state(env):
    assert analytics._load_analytics() is analytics._load_analytics()


def test_concurrent_record_query_exact_counts(env):
    def worker(_):
        for _i in range(50):
            analytics._record_query("hot", success=True, cache_hit=False)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(worker, range(8)))

    stats = analytics.get_search_stats()
    assert stats["total_queries"] == 400
    assert stats["successful_queries"] == 400
    assert analytics._load_analytics()["query_patterns"]["hot"]["count"] == 400


def test_concurrent_record_provider_attempt_exact_counts(env):
    def worker(_):
        for _i in range(50):
            analytics.record_provider_attempt("searxng", "success", 0.01)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    entry = analytics.get_search_stats()["providers"]["searxng"]
    assert entry["attempts"] == 400
    assert entry["successes"] == 400
    assert entry["total_latency_s"] == pytest.approx(4.0)
