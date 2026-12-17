"""Search and content caching with LRU eviction."""

import hashlib
import json
import logging
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict

from core.constants import DATA_DIR

logger = logging.getLogger(__name__)

# Cache directories
CACHE_DIR = Path(DATA_DIR) / "cache"
SEARCH_CACHE_DIR = CACHE_DIR / "search"
CONTENT_CACHE_DIR = CACHE_DIR / "content"
CACHE_MAX_ENTRIES = 1000

# Create cache directories. Guarded so an unwritable path (e.g. a read-only
# mount) degrades to no-disk-cache instead of crashing module import.
try:
    SEARCH_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    CONTENT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
except OSError as _e:
    logger.warning("Search cache directory unavailable (%s); disk cache disabled", _e)

# Track cache size for LRU eviction
search_cache_index: Dict[str, datetime] = {}
content_cache_index: Dict[str, datetime] = {}

# Serializes index mutations performed by cleanup_cache/rebuild_cache_index.
_INDEX_LOCK = threading.Lock()

# Cache metrics (shared across modules)
cache_metrics = {"hits": 0, "misses": 0, "evictions": 0}


def generate_cache_key(data: str) -> str:
    """Generate a unique cache key using SHA-256 hash."""
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _entry_timestamp(cache_file: Path) -> datetime | None:
    """Timestamp from the file's JSON "timestamp" field, else its mtime."""
    try:
        with open(cache_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw = data.get("timestamp") if isinstance(data, dict) else None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return datetime.fromtimestamp(float(raw))
        if isinstance(raw, str) and raw:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return parsed
    except Exception:
        pass  # fall back to mtime below
    try:
        return datetime.fromtimestamp(cache_file.stat().st_mtime)
    except OSError:
        return None


def _rebuild_cache_index_locked(cache_dir: Path, cache_index: Dict[str, datetime]) -> int:
    """Populate *cache_index* from *.cache files not already indexed.

    Caller must hold _INDEX_LOCK. Enforces CACHE_MAX_ENTRIES by unlinking
    the oldest excess entries. Returns the number of newly added entries
    still present in the index after cap enforcement.
    """
    added: list[str] = []
    try:
        cache_files = sorted(cache_dir.glob("*.cache"))
    except OSError:
        return 0
    for cache_file in cache_files:
        key = cache_file.name.split(".")[0]
        if key in cache_index:
            continue
        timestamp = _entry_timestamp(cache_file)
        if timestamp is None:
            continue
        cache_index[key] = timestamp
        added.append(key)

    if len(cache_index) > CACHE_MAX_ENTRIES:
        excess_count = len(cache_index) - CACHE_MAX_ENTRIES
        for key, _ in sorted(cache_index.items(), key=lambda x: x[1])[:excess_count]:
            cache_index.pop(key, None)
            try:
                (cache_dir / f"{key}.cache").unlink(missing_ok=True)
            except OSError:
                continue

    return sum(1 for key in added if key in cache_index)


def rebuild_cache_index(cache_dir: Path, cache_index: Dict[str, datetime]) -> int:
    """Rebuild an in-memory cache index from files on disk; return count rebuilt."""
    with _INDEX_LOCK:
        return _rebuild_cache_index_locked(cache_dir, cache_index)


def cleanup_cache(
    cache_dir: Path, cache_index: Dict[str, datetime], max_age: timedelta, *, written_key: str | None = None,
):
    """Remove expired cache entries and enforce LRU policy."""
    with _INDEX_LOCK:
        # Process restarted (or index cleared) but files remain: rebuild
        # the index from disk first so LRU/expiry see those entries. When
        # the index is non-empty this is skipped; when the dir is empty the
        # glob is cheap, so retrying on later calls is fine.
        if not cache_index:
            _rebuild_cache_index_locked(cache_dir, cache_index)

        current_time = datetime.now()
        if written_key is not None:
            cache_index[written_key] = current_time
        files_in_dir = {f.name.split(".")[0]: f for f in cache_dir.glob("*.cache")}

        to_remove = []
        for key, timestamp in list(cache_index.items()):
            if current_time - timestamp > max_age or key not in files_in_dir:
                to_remove.append(key)
                if key in files_in_dir:
                    files_in_dir.pop(key).unlink(missing_ok=True)

        for key in to_remove:
            cache_index.pop(key, None)
            cache_metrics["evictions"] += 1

        # Orphan sweep: files on disk with no in-memory index entry (e.g.
        # written by a previous process) are never evicted by the loop above.
        # Remove them once older than max_age; fresh orphans are left alone --
        # they may belong to another live worker process.
        cutoff = current_time - max_age
        for key, cache_file in list(files_in_dir.items()):
            if key in cache_index:
                continue
            try:
                mtime = datetime.fromtimestamp(cache_file.stat().st_mtime)
            except OSError:
                continue
            if mtime < cutoff:
                try:
                    cache_file.unlink(missing_ok=True)
                except OSError:
                    continue
                cache_metrics["evictions"] += 1

        if len(cache_index) > CACHE_MAX_ENTRIES:
            sorted_items = sorted(cache_index.items(), key=lambda x: x[1])
            excess_count = len(cache_index) - CACHE_MAX_ENTRIES
            for key, _ in sorted_items[:excess_count]:
                cache_index.pop(key, None)
                cache_file = cache_dir / f"{key}.cache"
                cache_file.unlink(missing_ok=True)
                cache_metrics["evictions"] += 1
