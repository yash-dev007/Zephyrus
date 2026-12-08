"""In-process cache for parsed skill catalog metadata.

The agent reads the skill catalogue from several places on every turn (tool
selection, the base prompt, relevance injection, slash routes). Re-walking the
tree and re-parsing every ``SKILL.md`` on each of those paths is the expensive
part; the procedure bodies themselves are already loaded on demand.

This module keeps one immutable snapshot per process and data root. The
snapshot is rebuilt when:

* an app-managed write publishes a new revision (immediate across workers), or
* 30 seconds have elapsed since the last check and files changed on disk
  (direct edits), in which case only the changed entries are reparsed.

Inside the refresh window a catalog request performs no directory walk and no
Markdown parse. Body and reference reads still verify live ownership through
:class:`services.memory.skills.SkillsManager`.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .skill_format import Skill, slugify

logger = logging.getLogger(__name__)

#: Direct disk edits are picked up on the first request after this many
#: seconds. App-managed writes are immediate through the revision file.
REFRESH_INTERVAL_SECONDS = 30.0

#: Overridable for tests that use a controlled clock.
_monotonic = time.monotonic

REVISION_FILENAME = "_catalog_revision"
_FileFingerprint = Tuple[int, int, int, int]


@dataclass(frozen=True)
class CatalogEntry:
    """One parsed skill, reduced to the fields callers consume."""

    payload: Mapping[str, Any]

    def __post_init__(self):
        object.__setattr__(self, "payload", _freeze(self.payload))

    @property
    def name(self) -> str:
        return str(self.payload.get("name") or "")

    @property
    def owner(self) -> Optional[str]:
        value = self.payload.get("owner")
        return str(value) if value else None

    def to_dict(self) -> Dict[str, Any]:
        return _thaw(self.payload)


@dataclass(frozen=True)
class CatalogSnapshot:
    entries: Tuple[CatalogEntry, ...]
    revision: str
    built_at: float
    by_owner: Mapping[str, Tuple[CatalogEntry, ...]] = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        by_owner: Dict[str, List[CatalogEntry]] = {}
        for entry in self.entries:
            owner = entry.payload.get("owner")
            if isinstance(owner, str) and owner:
                by_owner.setdefault(owner, []).append(entry)
        index = {owner: tuple(entries) for owner, entries in by_owner.items()}
        object.__setattr__(self, "by_owner", MappingProxyType(index))


def _freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_thaw(v) for v in value]
    return value


class SkillCatalog:
    """Immutable snapshot of a skills directory."""

    def __init__(self, data_dir: str):
        self.data_dir = os.path.realpath(os.path.abspath(str(data_dir)))
        self.skills_root = os.path.join(self.data_dir, "skills")
        self.legacy_file = os.path.join(self.data_dir, "skills.json")
        self.auth_file = os.path.join(self.data_dir, "auth.json")
        self.revision_file = os.path.join(self.skills_root, REVISION_FILENAME)
        self._lock = threading.RLock()
        self._snapshot: Optional[CatalogSnapshot] = None
        self._last_check = 0.0
        self._fingerprints: Dict[str, _FileFingerprint] = {}
        self._entry_by_path: Dict[str, CatalogEntry] = {}
        self._legacy_fingerprint: Optional[_FileFingerprint] = None
        self._legacy_rows: Tuple[CatalogEntry, ...] = ()

    # ------------------------------------------------------------------
    # Revision publication
    # ------------------------------------------------------------------

    def _read_revision(self) -> str:
        try:
            with open(self.revision_file, encoding="utf-8") as f:
                return (f.read() or "").strip() or "0"
        except OSError:
            return "0"

    def bump_revision(self) -> str:
        """Publish a new catalog revision for every worker in the process and
        on the shared data directory. Call *after* the disk write completes so
        an acknowledgement always means the new state is observable."""
        token = f"{time.time_ns()}-{uuid.uuid4().hex}"
        os.makedirs(self.skills_root, exist_ok=True)
        tmp = f"{self.revision_file}.{token}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(token)
            os.replace(tmp, self.revision_file)
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
        return token

    # ------------------------------------------------------------------
    # Disk scanning
    # ------------------------------------------------------------------

    def _iter_skill_files(self) -> Iterable[str]:
        if not os.path.isdir(self.skills_root):
            return
        for root, _dirs, files in os.walk(self.skills_root, followlinks=False):
            if "SKILL.md" in files:
                path = os.path.join(root, "SKILL.md")
                if not os.path.islink(path):
                    yield path

    def _read_skill(self, path: str) -> Optional[Skill]:
        try:
            # A live lookup may reuse a path from an older snapshot.
            root = os.path.realpath(self.skills_root)
            if os.path.islink(path) or os.path.commonpath((root, os.path.realpath(path))) != root:
                return None
            with open(path, encoding="utf-8") as f:
                text = f.read()
            return Skill.from_markdown(text, path=path)
        except Exception as exc:
            logger.warning("Failed to parse %s: %s", path, exc)
            return None

    def _fingerprint(self, path: str) -> Optional[_FileFingerprint]:
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino, st.st_ctime_ns)

    def _legacy_stat(self) -> Optional[_FileFingerprint]:
        return self._fingerprint(self.legacy_file)

    def _legacy_entries(self) -> Optional[List[CatalogEntry]]:
        out: List[CatalogEntry] = []
        try:
            with open(self.legacy_file, encoding="utf-8") as f:
                legacy = json.load(f)
            if not isinstance(legacy, list):
                return []
            for row in legacy:
                if not isinstance(row, dict):
                    continue
                name = slugify(str(row.get("title") or row.get("id") or "skill"))
                payload = {
                    "id": row.get("id") or name,
                    "name": name,
                    "description": row.get("title", ""),
                    "version": "0.0.1",
                    "category": "legacy",
                    "tags": row.get("tags") or [],
                    "status": row.get("status") or "draft",
                    "confidence": row.get("confidence", 0.5),
                    "source": row.get("source", "imported"),
                    "owner": row.get("owner"),
                    "when_to_use": row.get("problem", ""),
                    "procedure": row.get("steps") or [],
                    "pitfalls": [],
                    "verification": [],
                    "body_extra": row.get("solution", ""),
                    "title": row.get("title", ""),
                    "problem": row.get("problem", ""),
                    "solution": row.get("solution", ""),
                    "steps": row.get("steps") or [],
                    "uses": row.get("uses", 0),
                    "last_used": row.get("last_used"),
                    "matched": row.get("matched", 0),
                    "last_matched": row.get("last_matched"),
                    "_legacy": True,
                }
                out.append(CatalogEntry(payload))
        except FileNotFoundError:
            return []
        except (OSError, ValueError, RecursionError) as exc:
            logger.warning("Failed to read legacy skills file %s: %s", self.legacy_file, exc)
            return None
        return out

    def _refresh(self, revision: str, *, force: bool) -> CatalogSnapshot:
        fingerprints = {}
        by_path = {}
        reparsed = 0
        for path in self._iter_skill_files():
            fp = self._fingerprint(path)
            if fp is None:
                continue
            entry = self._entry_by_path.get(path)
            if force or entry is None or self._fingerprints.get(path) != fp:
                skill = self._read_skill(path)
                if skill is None:
                    continue
                entry = CatalogEntry(skill.to_dict())
                reparsed += 1
            by_path[path] = entry
            fingerprints[path] = fp

        legacy_fp = self._legacy_stat()
        legacy_rows = self._legacy_rows
        if force or legacy_fp != self._legacy_fingerprint:
            loaded = self._legacy_entries()
            legacy_rows = tuple(loaded or ())
            if loaded is None:
                # Hide unreadable data and retry even if its stat is unchanged.
                legacy_fp = None

        # Cache legacy rows before applying precedence. Removing a manifest
        # must reveal its legacy counterpart even if skills.json never changed.
        entries = list(by_path.values())
        on_disk = {(entry.owner, entry.name) for entry in entries}
        entries.extend(row for row in legacy_rows if (row.owner, row.name) not in on_disk)
        now = _monotonic()
        snapshot = CatalogSnapshot(tuple(entries), revision, now)
        self._fingerprints = fingerprints
        self._entry_by_path = by_path
        self._legacy_fingerprint = legacy_fp
        self._legacy_rows = legacy_rows
        self._last_check = now
        logger.debug("Skill catalog refreshed (%d entries, %d reparsed)", len(entries), reparsed)
        return snapshot

    # ------------------------------------------------------------------
    # Public snapshot access
    # ------------------------------------------------------------------

    def snapshot(self) -> CatalogSnapshot:
        with self._lock:
            revision = self._read_revision()
            force = self._snapshot is None or revision != self._snapshot.revision
            if force or _monotonic() - self._last_check >= REFRESH_INTERVAL_SECONDS:
                self._snapshot = self._refresh(revision, force=force)
            return self._snapshot

    def requires_owner(self) -> bool:
        """True when this data root is an authenticated deployment.

        An absent identity must fail closed there. Single-user mode
        (``AUTH_ENABLED=false``) and data roots without an auth file keep the
        explicit local-context behavior.
        """
        try:
            from src.auth_helpers import _auth_disabled

            if _auth_disabled():
                return False
        except Exception:
            pass
        try:
            with open(self.auth_file, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return os.path.lexists(self.auth_file)
        except (OSError, ValueError, RecursionError):
            return True
        users = data.get("users") if isinstance(data, dict) else None
        if not isinstance(users, (dict, list)):
            return True
        return bool(users)

    def entries_for(self, owner: Optional[str] = None) -> Tuple[CatalogEntry, ...]:
        if not owner:
            return () if self.requires_owner() else self.snapshot().entries
        return self.snapshot().by_owner.get(owner, ())

    def load_metadata(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self.entries_for(owner)]

    def live_rows_for(self, owner: str) -> List[Dict[str, Any]]:
        """Only return bodies parsed from files that still belong to this owner."""
        rows = []
        legacy = None
        for entry in self.entries_for(owner):
            if entry.payload.get("_legacy"):
                if legacy is None:
                    legacy = {
                        (e.name, str(e.payload["id"])): e for e in (self._legacy_entries() or ())
                        if e.payload.get("owner") == owner
                    }
                current = legacy.get((entry.name, str(entry.payload["id"])))
                if current:
                    rows.append(current.to_dict())
                continue
            skill = self._read_skill(entry.payload["path"])
            if skill and skill.owner == owner:
                rows.append(skill.to_dict())
        return rows

    def all_metadata(self) -> List[Dict[str, Any]]:
        """Every parsed entry, bypassing owner fail-closed for internal writes."""
        return [e.to_dict() for e in self.snapshot().entries]

    def invalidate(self) -> None:
        with self._lock:
            self._snapshot = None
            self._last_check = 0.0
            self._fingerprints = {}
            self._entry_by_path = {}
            self._legacy_fingerprint = None
            self._legacy_rows = ()


# ---------------------------------------------------------------------------
# Per-process registry
# ---------------------------------------------------------------------------

_CATALOGS: Dict[str, SkillCatalog] = {}
_REGISTRY_LOCK = threading.Lock()


def get_catalog(data_dir: str) -> SkillCatalog:
    key = os.path.realpath(os.path.abspath(str(data_dir)))
    with _REGISTRY_LOCK:
        catalog = _CATALOGS.get(key)
        if catalog is None:
            catalog = SkillCatalog(key)
            _CATALOGS[key] = catalog
        return catalog


def reset_catalogs(data_dir: Optional[str] = None) -> None:
    """Drop cached catalogs. Used by tests and by ownership migrations."""
    with _REGISTRY_LOCK:
        if data_dir is None:
            _CATALOGS.clear()
        else:
            _CATALOGS.pop(os.path.realpath(os.path.abspath(str(data_dir))), None)


# ---------------------------------------------------------------------------
# Bounded prompt rendering
# ---------------------------------------------------------------------------

MAX_SUGGESTIONS = 6
MAX_SUGGESTION_BYTES = 2048

_SUGGESTION_HEADER = (
    "## Suggested skills\n"
    "Open one with `skill` (action='load', name=<name>) when it fits."
)


def _fit_utf8(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    # A code point always takes at least one UTF-8 byte. Avoid encoding the
    # entire description when the remaining prompt budget is small.
    prefix = text[:max_bytes]
    encoded = prefix.encode("utf-8", errors="replace")
    if len(prefix) == len(text) and len(encoded) <= max_bytes:
        return encoded.decode("utf-8")
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip()


def render_bounded_suggestions_with_entries(
    entries: Iterable[Mapping[str, Any]],
    *,
    max_items: int = MAX_SUGGESTIONS,
    max_bytes: int = MAX_SUGGESTION_BYTES,
) -> Tuple[str, List[Mapping[str, Any]]]:
    """Render a ranked prefix and return exactly the entries represented."""
    remaining = max_bytes - len(_SUGGESTION_HEADER.encode("utf-8"))
    if max_items <= 0 or remaining <= 0:
        return "", []

    lines = [_SUGGESTION_HEADER]
    included = []
    for entry in entries or ():
        name = str(entry.get("name") or "").strip()
        description = str(entry.get("description") or "").strip()
        if not name or not description:
            continue
        if len(name) >= remaining:
            break
        if not name.isprintable() or "`" in name:
            continue
        prefix = f"\n- `{name}` — "
        badge = " *(draft)*" if entry.get("status") == "draft" else ""
        budget = remaining - len(prefix.encode("utf-8")) - len(badge)
        if budget <= 0:
            break
        # Suggestions occupy one line each, even for multiline frontmatter.
        # Bound the normalization work as well as the encoded output.
        single_line = " ".join(description[:budget + 1].splitlines())
        fitted = _fit_utf8(single_line, budget)
        if not fitted.strip():
            break
        lines.append(prefix + fitted + badge)
        included.append(entry)
        remaining = budget - len(fitted.encode("utf-8"))
        if len(included) == max_items or remaining == 0:
            break

    return ("".join(lines) if included else ""), included


def render_bounded_suggestions(
    entries: Iterable[Mapping[str, Any]],
    *,
    max_items: int = MAX_SUGGESTIONS,
    max_bytes: int = MAX_SUGGESTION_BYTES,
) -> str:
    """Render at most ``max_items`` descriptions inside ``max_bytes`` UTF-8.

    Returns an empty string on a miss so the caller can omit the block entirely.
    """
    block, _included = render_bounded_suggestions_with_entries(
        entries, max_items=max_items, max_bytes=max_bytes
    )
    return block

