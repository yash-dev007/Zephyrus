"""Search analytics, metrics tracking, and exception hierarchy."""

import atexit
import copy
import json
import logging
import math
import os
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Dict, Any

from core.constants import DATA_DIR

from .cache import cache_metrics

logger = logging.getLogger(__name__)

# Dedicated error logger — write to the data logs directory (writable on both
# native runs and Docker, where DATA_DIR resolves to the bind-mounted volume).
_log_dir = Path(DATA_DIR) / "logs"
_error_log_path = _log_dir / "search_engine_error.log"
error_logger = logging.getLogger("search_engine_error")
error_logger.propagate = False
try:
    _log_dir.mkdir(parents=True, exist_ok=True)
    _error_handler = logging.FileHandler(_error_log_path, encoding="utf-8")
    _error_handler.setLevel(logging.WARNING)
    _error_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    error_logger.addHandler(_error_handler)
except Exception as _e:
    logging.getLogger(__name__).warning("search_engine_error log handler unavailable: %s", _e)

# Analytics file — also in the writable logs volume.
ANALYTICS_FILE = _log_dir / "search_analytics.json"

# In-memory analytics state. The dict is loaded once (merged over defaults),
# mutated under _STATE_LOCK by _record_query/record_provider_attempt, and
# persisted atomically but throttled (see _maybe_persist_locked). External
# writers (or tests writing fixture JSON directly) are adopted when the
# file's mtime is newer than the stamp taken at our last load/persist.
_MAX_QUERY_PATTERNS = 1000
_FLUSH_INTERVAL_S = 2.0
_FLUSH_EVERY_N = 20
_STATE_LOCK = threading.Lock()
_STATE: Dict[str, Any] | None = None
_STATE_LOADED = False
_STATE_FILE_MTIME: float | None = None
_STATE_FILE_PATH: str | None = None
_LAST_FLUSH = time.monotonic()
_RECORDS_SINCE_FLUSH = 0
_PROVIDER_OUTCOME_FIELDS = {
    "success": "successes",
    "empty": "empty",
    "rate_limited": "rate_limited",
    "error": "errors",
}


# ----------------------------------------------------------------------
# Custom exception hierarchy
# ----------------------------------------------------------------------
class SearchEngineError(Exception):
    """Base class for all search-engine related errors."""


class NetworkError(SearchEngineError):
    """Raised when a network request fails (e.g., timeout, DNS error)."""


class ParseError(SearchEngineError):
    """Raised when HTML or other content cannot be parsed."""


class RateLimitError(SearchEngineError):
    """Raised when the remote service returns a rate-limit (HTTP 429)."""


# ----------------------------------------------------------------------
# Analytics helpers
# ----------------------------------------------------------------------
def _default_analytics() -> Dict[str, Any]:
    return {
        "total_queries": 0,
        "successful_queries": 0,
        "failed_queries": 0,
        "cache_hits": 0,
        "cache_misses": 0,
        "query_patterns": {},
        "providers": {},
    }


def _file_mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def _merged_analytics(data: Any) -> Dict[str, Any]:
    """Merge *data* over defaults so older/partial schemas keep every key."""
    merged = _default_analytics()
    if isinstance(data, dict):
        merged.update(copy.deepcopy(data))
    if not isinstance(merged.get("query_patterns"), dict):
        merged["query_patterns"] = {}
    if not isinstance(merged.get("providers"), dict):
        merged["providers"] = {}
    for key in ("total_queries", "successful_queries", "failed_queries",
                "cache_hits", "cache_misses"):
        if merged.get(key) is None:
            merged[key] = 0
    return merged


def _read_state_from_disk_locked() -> None:
    """Adopt the on-disk file (or defaults) as _STATE. Caller holds the lock."""
    global _STATE, _STATE_LOADED, _STATE_FILE_MTIME, _STATE_FILE_PATH
    global _LAST_FLUSH, _RECORDS_SINCE_FLUSH
    path = ANALYTICS_FILE
    mtime = _file_mtime(path)
    if mtime is None:
        merged = _default_analytics()
    else:
        try:
            with open(path, "r", encoding="utf-8") as f:
                merged = _merged_analytics(json.load(f))
        except Exception as e:
            logger.warning(f"Failed to load analytics file: {e}")
            merged = _default_analytics()
    _STATE = merged
    _STATE_LOADED = True
    _STATE_FILE_MTIME = mtime
    _STATE_FILE_PATH = str(path)
    _LAST_FLUSH = time.monotonic()
    _RECORDS_SINCE_FLUSH = 0


def _ensure_loaded_locked() -> None:
    """Load state if needed; adopt external writes. Caller holds the lock."""
    global _STATE, _STATE_FILE_MTIME, _LAST_FLUSH, _RECORDS_SINCE_FLUSH
    path = ANALYTICS_FILE
    path_str = str(path)
    mtime = _file_mtime(path)
    if _STATE_LOADED and _STATE is not None and _STATE_FILE_PATH == path_str:
        if mtime is None:
            if _STATE_FILE_MTIME is not None:
                # File we previously loaded/persisted vanished externally:
                # treat as a reset to defaults.
                _STATE = _default_analytics()
                _STATE_FILE_MTIME = None
                _LAST_FLUSH = time.monotonic()
                _RECORDS_SINCE_FLUSH = 0
            # Never existed on disk: keep throttled in-memory state.
            return
        if _STATE_FILE_MTIME is not None and mtime <= _STATE_FILE_MTIME:
            return
        # File appeared, or its mtime is newer than our stamp (external
        # writer / test fixture): fall through and reload from disk.
    _read_state_from_disk_locked()


def _persist_locked(data: Any = None) -> None:
    """Atomically persist *data* (default: _STATE). Caller holds lock; never raises."""
    global _STATE, _STATE_LOADED, _STATE_FILE_MTIME, _STATE_FILE_PATH
    global _LAST_FLUSH, _RECORDS_SINCE_FLUSH
    if _STATE is None:
        _STATE = _default_analytics()
    path = ANALYTICS_FILE
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.tmp"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(_STATE if data is None else data, f, indent=2)
        os.replace(tmp_path, path)
        _STATE_LOADED = True
        _STATE_FILE_MTIME = _file_mtime(path)
        _STATE_FILE_PATH = str(path)
    except Exception as e:
        logger.warning(f"Failed to write analytics file: {e}")
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    # Throttle the next retry even on failure so a broken disk is not
    # hammered by every recorded query.
    _LAST_FLUSH = time.monotonic()
    _RECORDS_SINCE_FLUSH = 0


def _maybe_persist_locked(force: bool = False) -> None:
    """Persist if forced, >=_FLUSH_INTERVAL_S elapsed, or every Nth record."""
    if force or _RECORDS_SINCE_FLUSH >= _FLUSH_EVERY_N or (
        time.monotonic() - _LAST_FLUSH
    ) >= _FLUSH_INTERVAL_S:
        _persist_locked()


def _load_analytics() -> Dict[str, Any]:
    """Return the shared in-memory analytics state.

    Deliberately returns _STATE itself (not a copy, not a fresh disk read):
    callers such as _record_query mutate it in place and aggregation is
    in-memory. The file is (re)loaded only when ANALYTICS_FILE changes,
    appears, disappears after having existed, or its mtime is newer than
    the stamp from our last load/persist (external writer/test fixture).
    """
    with _STATE_LOCK:
        _ensure_loaded_locked()
        return _STATE


def _save_analytics(data: Dict[str, Any]) -> None:
    """Write *data* verbatim atomically; adopt it (merged over defaults) as state."""
    global _STATE, _STATE_LOADED, _STATE_FILE_PATH, _STATE_FILE_MTIME
    with _STATE_LOCK:
        _STATE = _merged_analytics(data)
        _STATE_LOADED = True
        _STATE_FILE_PATH = str(ANALYTICS_FILE)
        _STATE_FILE_MTIME = _file_mtime(ANALYTICS_FILE)
        _persist_locked(copy.deepcopy(data))


def flush_search_analytics() -> None:
    """Force an atomic persist of the in-memory analytics state."""
    with _STATE_LOCK:
        _ensure_loaded_locked()
        _maybe_persist_locked(force=True)


try:
    atexit.register(flush_search_analytics)
except Exception as _e:  # pragma: no cover - atexit unavailable in odd envs
    logger.warning("Could not register analytics atexit flush: %s", _e)


def _record_query(query: str, success: bool, cache_hit: bool) -> None:
    """Update analytics for a single query execution (in-memory, throttled IO)."""
    global _RECORDS_SINCE_FLUSH
    with _STATE_LOCK:
        _ensure_loaded_locked()
        analytics = _STATE
        analytics["total_queries"] = (analytics.get("total_queries") or 0) + 1
        if success:
            analytics["successful_queries"] = (analytics.get("successful_queries") or 0) + 1
        else:
            analytics["failed_queries"] = (analytics.get("failed_queries") or 0) + 1

        if cache_hit:
            analytics["cache_hits"] = (analytics.get("cache_hits") or 0) + 1
            cache_metrics["hits"] += 1
        else:
            analytics["cache_misses"] = (analytics.get("cache_misses") or 0) + 1
            cache_metrics["misses"] += 1

        patterns = analytics.get("query_patterns")
        if not isinstance(patterns, dict):
            patterns = {}
            analytics["query_patterns"] = patterns
        entry = patterns.get(query)
        if not isinstance(entry, dict):
            entry = {"count": 0, "successes": 0}
        entry["count"] = (entry.get("count") or 0) + 1
        if success:
            entry["successes"] = (entry.get("successes") or 0) + 1
        patterns[query] = entry
        # Bound growth: evict oldest by insertion order.
        while patterns and len(patterns) > _MAX_QUERY_PATTERNS:
            patterns.pop(next(iter(patterns)), None)

        _RECORDS_SINCE_FLUSH += 1
        _maybe_persist_locked()


def record_provider_attempt(provider: str, outcome: str, latency_s: float) -> None:
    """Aggregate one provider attempt into state["providers"] (throttled IO).

    outcome is one of {"success", "empty", "rate_limited", "error"}; any
    other value is bucketed as "error".
    """
    global _RECORDS_SINCE_FLUSH
    provider_name = str(provider) if provider else "unknown"
    try:
        field = _PROVIDER_OUTCOME_FIELDS.get(outcome, "errors")  # type: ignore[arg-type]
    except TypeError:  # unhashable outcome
        field = "errors"
    try:
        latency = float(latency_s)
        if not math.isfinite(latency) or latency < 0:
            latency = 0.0
    except (TypeError, ValueError):
        latency = 0.0
    with _STATE_LOCK:
        _ensure_loaded_locked()
        providers = _STATE.get("providers")
        if not isinstance(providers, dict):
            providers = {}
            _STATE["providers"] = providers
        entry = providers.get(provider_name)
        if not isinstance(entry, dict):
            entry = {
                "attempts": 0, "successes": 0, "empty": 0,
                "rate_limited": 0, "errors": 0, "total_latency_s": 0.0,
            }
        entry["attempts"] = (entry.get("attempts") or 0) + 1
        entry[field] = (entry.get(field) or 0) + 1
        entry["total_latency_s"] = float(entry.get("total_latency_s") or 0) + latency
        providers[provider_name] = entry
        _RECORDS_SINCE_FLUSH += 1
        _maybe_persist_locked()


def _provider_stats(providers: Any) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if not isinstance(providers, dict):
        return out
    for name, raw in providers.items():
        entry = raw if isinstance(raw, dict) else {}
        def _int(key: str) -> int:
            try:
                return int(entry.get(key) or 0)
            except (TypeError, ValueError):
                return 0
        try:
            total_latency = float(entry.get("total_latency_s") or 0)
        except (TypeError, ValueError):
            total_latency = 0.0
        attempts = _int("attempts")
        out[str(name)] = {
            "attempts": attempts,
            "successes": _int("successes"),
            "empty": _int("empty"),
            "rate_limited": _int("rate_limited"),
            "errors": _int("errors"),
            "total_latency_s": total_latency,
            "avg_latency_s": round(total_latency / max(attempts, 1), 4) or 0,
        }
    return out


def get_search_stats() -> Dict[str, Any]:
    """Return aggregated search analytics (reads a snapshot under the lock)."""
    with _STATE_LOCK:
        _ensure_loaded_locked()
        analytics = _STATE
        total = analytics.get("total_queries", 0) or 1
        success_rate = analytics.get("successful_queries", 0) / total
        cache_total = analytics.get("cache_hits", 0) + analytics.get("cache_misses", 0) or 1
        cache_hit_rate = analytics.get("cache_hits", 0) / cache_total

        raw_patterns = analytics.get("query_patterns", {})
        if not isinstance(raw_patterns, dict):
            raw_patterns = {}
        pattern_counter = Counter({
            q: (data.get("count", 0) if isinstance(data, dict) else 0)
            for q, data in raw_patterns.items()
        })
        most_common = [q for q, _ in pattern_counter.most_common(5)]
        providers = _provider_stats(analytics.get("providers", {}))

        return {
            "most_common_queries": most_common,
            "success_rate": success_rate,
            "cache_hit_rate": cache_hit_rate,
            "total_queries": analytics.get("total_queries", 0),
            "successful_queries": analytics.get("successful_queries", 0),
            "failed_queries": analytics.get("failed_queries", 0),
            "cache_hits": analytics.get("cache_hits", 0),
            "cache_misses": analytics.get("cache_misses", 0),
            "cache_evictions": cache_metrics["evictions"],
            "runtime_cache_hits": cache_metrics["hits"],
            "runtime_cache_misses": cache_metrics["misses"],
            "providers": providers,
        }
