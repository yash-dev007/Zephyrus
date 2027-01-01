"""Read-only discovery of user-global skills (slice 1).

Scans the two user-global roots in precedence order:

1. ``~/.zephyrus/skills`` (origin ``zephyrus``, enabled by default)
2. ``~/.agents/skills`` (origin ``agents``, disabled by default)

The managed ``<data_dir>/skills`` library is never scanned here; callers pass
managed rows so duplicates can be reported as skipped with the winning path.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import stat
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .skill_format import Skill, parse_body, parse_frontmatter, slugify

logger = logging.getLogger(__name__)

ORIGIN_ZEPHYRUS = "zephyrus"
ORIGIN_AGENTS = "agents"
GLOBAL_ORIGINS = (ORIGIN_ZEPHYRUS, ORIGIN_AGENTS)
DEFAULT_ENABLED = {ORIGIN_ZEPHYRUS: True, ORIGIN_AGENTS: False}

MAX_FOLDERS_PER_ROOT = 200
MAX_SKILL_MD_BYTES = 400 * 1024

_PARSE_CACHE: Dict[Tuple[str, int, int], Dict[str, Any]] = {}
_PARSE_CACHE_LOCK = threading.RLock()
_STATE_LOCK = threading.RLock()

_FM_OPEN_RE = re.compile(r"\A\ufeff?---[ \t]*\r?\n")
_FM_CLOSE_RE = re.compile(r"^---[ \t]*(?:\r?\n|\Z)", re.MULTILINE)
_FM_KEY_RE = re.compile(r"^([a-z_][a-z0-9_-]*):\s*(.*)$", re.IGNORECASE)
_FM_LIST_RE = re.compile(r"^\s*-\s*(.*)$")


class ExternalSkillCollisionError(ValueError):
    """Raised when a managed write would collide with a global skill slug."""

    def __init__(self, name: str, origin_path: str, origin: str = "external"):
        self.name = name
        self.origin_path = origin_path
        self.origin = origin
        super().__init__(
            f"Skill '{name}' is a read-only global skill at {origin_path}. "
            "Remove or rename the global folder before creating a managed copy."
        )


# ---------------------------------------------------------------------------
# Paths and enablement
# ---------------------------------------------------------------------------

def get_global_skill_roots() -> List[Tuple[str, str]]:
    """Return the ordered global roots. Resolved at call time for HOME patches."""
    from src.runtime_paths import get_agents_skills_dir, get_user_skills_dir

    return [
        (ORIGIN_ZEPHYRUS, get_user_skills_dir()),
        (ORIGIN_AGENTS, get_agents_skills_dir()),
    ]


def _default_state_file() -> str:
    from src import constants

    return os.path.join(constants.DATA_DIR, constants.GLOBAL_SKILL_STATE_FILENAME)


def global_skills_feature_enabled(data_dir: Optional[str] = None) -> bool:
    """Evaluate the global-skills enablement rule at request time."""
    override = os.environ.get("ZEPHYRUS_GLOBAL_SKILLS")
    if override is not None:
        value = override.strip().lower()
        if value in {"0", "false", "off"}:
            return False
        if value in {"1", "true", "on"}:
            return True

    if os.getenv("AUTH_ENABLED", "true").strip().lower() == "false":
        return True

    if data_dir is None:
        from src import constants

        data_dir = constants.DATA_DIR
    auth_file = os.path.join(str(data_dir), "auth.json")
    try:
        with open(auth_file, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return True
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(data, dict):
        return False
    if "users" in data:
        users = data["users"]
        if not isinstance(users, (dict, list)):
            return False
        return len(users) <= 1
    # Legacy single-user auth.json (password_hash) or a fresh config with no
    # accounts yet both mean zero or one account.
    return True


def load_global_skill_toggles(state_file: Optional[str] = None) -> Dict[str, bool]:
    path = state_file or _default_state_file()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        logger.debug("Could not read global skill state %s: %s", path, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): v for k, v in data.items() if isinstance(v, bool)}


def save_global_skill_toggles(toggles: Mapping[str, bool],
                              state_file: Optional[str] = None) -> None:
    path = state_file or _default_state_file()
    clean = {str(k): bool(v) for k, v in (toggles or {}).items()}
    from core.atomic_io import atomic_write_json

    atomic_write_json(path, clean, indent=2)


def set_global_skill_enabled(origin: str, name: str, enabled: bool,
                             state_file: Optional[str] = None) -> Dict[str, bool]:
    origin = str(origin or "").strip().lower()
    if origin not in GLOBAL_ORIGINS:
        raise ValueError(f"Unknown global skill origin: {origin!r}")
    slug = slugify(str(name or ""), fallback="")
    if not slug:
        raise ValueError("name is required")
    with _STATE_LOCK:
        toggles = load_global_skill_toggles(state_file)
        toggles[f"{origin}:{slug}"] = bool(enabled)
        save_global_skill_toggles(toggles, state_file)
        return toggles


def reset_discovery_cache() -> None:
    """Test helper: drop the in-process SKILL.md parse cache."""
    with _PARSE_CACHE_LOCK:
        _PARSE_CACHE.clear()


# ---------------------------------------------------------------------------
# Containment and parsing helpers
# ---------------------------------------------------------------------------

def _is_within(path: str, parent: str) -> bool:
    try:
        p = os.path.normcase(os.path.realpath(os.path.abspath(str(path))))
        base = os.path.normcase(os.path.realpath(os.path.abspath(str(parent))))
        return os.path.commonpath([p, base]) == base
    except (ValueError, OSError):
        return False


def _frontmatter_malformed(text: str) -> bool:
    opening = _FM_OPEN_RE.match(text or "")
    if opening is None:
        return False
    closing = _FM_CLOSE_RE.search(text, opening.end())
    if closing is None:
        return True
    fm_text = text[opening.end():closing.start()]
    pending_key: Optional[str] = None
    for line in fm_text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1] in (" ", "\t"):
            continue
        m = _FM_KEY_RE.match(line)
        if m:
            pending_key = m.group(1).lower()
            continue
        if _FM_LIST_RE.match(line) and pending_key:
            continue
        return True
    return False


def _parse_skill_text(text: str, folder_name: str) -> Dict[str, Any]:
    if _frontmatter_malformed(text):
        return {"ok": False, "reason": "malformed frontmatter"}
    fm, body = parse_frontmatter(text)
    raw_name = fm.get("name")
    name_source = str(raw_name).strip() if raw_name not in (None, "") else str(folder_name or "")
    name = slugify(name_source, fallback="")
    if not name:
        return {"ok": False, "reason": "missing usable name or description"}

    description = str(fm.get("description") or "").strip()
    if not description:
        description = next(
            (line.strip() for line in (body or "").splitlines() if line.strip()),
            "",
        )
    if not description:
        return {"ok": False, "reason": "missing usable name or description"}

    try:
        sk = Skill.from_markdown(text, path=None)
    except Exception as exc:
        logger.debug("Could not parse external skill: %s", exc)
        return {"ok": False, "reason": "malformed SKILL.md"}

    sk.name = name
    sk.description = description
    sk.category = str(fm.get("category") or "").strip() or "global"
    sk.status = "published"
    sk.confidence = 0.0
    sk.source = "external"
    sk.teacher_model = None
    sk.owner = None
    sk.created = ""
    sk.path = None
    sk.uses = 0
    sk.last_used = None

    payload = sk.to_dict()
    payload.update({
        "read_only": True,
        "source": "external",
        "scope": "global",
        "owner": None,
        "confidence": 0.0,
        "status": "published",
        "uses": 0,
        "last_used": None,
        "matched": 0,
        "last_matched": None,
        "audit_verdict": None,
        "audit_by_teacher": False,
        "audit_worker_model": None,
        "audit_teacher_model": None,
        "audited_at": None,
        "necessity": None,
    })
    return {"ok": True, "payload": payload, "_raw_markdown": text}


def _read_cached_skill(md_path: str, folder_name: str) -> Dict[str, Any]:
    try:
        st = os.stat(md_path)
    except OSError:
        return {"ok": False, "reason": "unreadable SKILL.md"}
    if not stat.S_ISREG(st.st_mode):
        return {"ok": False, "reason": "SKILL.md is not a regular file"}
    if st.st_size > MAX_SKILL_MD_BYTES:
        return {"ok": False, "reason": f"over file cap ({MAX_SKILL_MD_BYTES // 1024} KB per SKILL.md)"}

    cache_key = (os.path.realpath(md_path), int(st.st_mtime_ns), int(st.st_size))
    with _PARSE_CACHE_LOCK:
        cached = _PARSE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        with open(md_path, "rb") as f:
            raw = f.read()
    except OSError:
        # Do not cache transient I/O failures: restoring permissions must be
        # noticed on the next resolution even if mtime/size are unchanged.
        return {"ok": False, "reason": "unreadable SKILL.md"}
    try:
        text = raw.decode("utf-8-sig", errors="replace")
    except Exception:
        text = ""
    if not text.strip():
        parsed = {"ok": False, "reason": "empty SKILL.md"}
    else:
        parsed = _parse_skill_text(text, folder_name)

    with _PARSE_CACHE_LOCK:
        _PARSE_CACHE[cache_key] = parsed
    return parsed


def _find_skill_md(folder_real: str) -> Tuple[Optional[str], Optional[str]]:
    """Return (markdown_path, error_reason). Only direct child SKILL.md."""
    try:
        names = sorted(os.listdir(folder_real))
    except OSError:
        return None, "unreadable SKILL.md"
    matches = [n for n in names if n.lower() == "skill.md"]
    if not matches:
        return None, "missing SKILL.md"
    pick = "SKILL.md" if "SKILL.md" in matches else matches[0]
    md_path = os.path.join(folder_real, pick)
    if not _is_within(md_path, folder_real):
        return None, "path escapes allowed folder (symlink/junction)"
    try:
        st = os.stat(md_path)
    except OSError:
        return None, "unreadable SKILL.md"
    if not stat.S_ISREG(st.st_mode):
        return None, "SKILL.md is not a regular file"
    return md_path, None


def _eligibility_reason(candidate: Mapping[str, Any], *,
                        active_toolsets: Optional[Iterable[str]],
                        platform: Optional[str]) -> Optional[str]:
    if platform:
        platforms = candidate.get("platforms") or []
        if platforms and platform not in platforms:
            return "platform ineligible"
    if active_toolsets is not None:
        active = set(active_toolsets)
        requires = set(candidate.get("requires_toolsets") or [])
        fallback = set(candidate.get("fallback_for_toolsets") or [])
        if not active.issuperset(requires) or not active.isdisjoint(fallback):
            return "toolset ineligible"
    return None


def _skipped_entry(*, origin: str, path: str, reason: str,
                   name: Optional[str] = None,
                   enabled: Optional[bool] = None,
                   winning_path: Optional[str] = None,
                   winning_origin: Optional[str] = None) -> Dict[str, Any]:
    entry: Dict[str, Any] = {
        "origin": origin,
        "origin_path": path,
        "path": path,
        "name": name,
        "reason": reason,
    }
    if enabled is not None:
        entry["enabled"] = bool(enabled)
    if winning_path:
        entry["winning_path"] = winning_path
    if winning_origin:
        entry["winning_origin"] = winning_origin
    return entry


# ---------------------------------------------------------------------------
# Main discovery
# ---------------------------------------------------------------------------

def discover_global_skills(
    roots: Optional[Iterable[Tuple[str, str]]] = None,
    *,
    state_file: Optional[str] = None,
    toggles: Optional[Mapping[str, bool]] = None,
    managed: Optional[Mapping[str, Mapping[str, Any]]] = None,
    active_toolsets: Optional[Iterable[str]] = None,
    platform: Optional[str] = None,
    home: Optional[str] = None,
) -> Dict[str, Any]:
    """Scan the global roots live and return candidates, skips, and roots.

    Root listings are never cached. Only parsed SKILL.md content is cached,
    keyed by ``(realpath, st_mtime_ns, st_size)``.
    """
    if roots is None:
        roots = get_global_skill_roots()
    if toggles is None:
        toggles = load_global_skill_toggles(state_file)
    managed_map = managed or {}
    home_real = os.path.realpath(os.path.abspath(str(home or Path.home())))

    root_entries: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    seen_external: Dict[str, Dict[str, Any]] = {}

    for origin, root_path in roots:
        root_str = str(root_path)
        exists = os.path.isdir(root_str)
        root_entries.append({"origin": origin, "path": root_str, "exists": exists})
        if not exists:
            continue
        root_real = os.path.realpath(root_str)
        try:
            names = sorted(os.listdir(root_str))
        except OSError:
            root_entries[-1]["exists"] = False
            continue

        folder_count = 0
        for folder_name in names:
            if folder_name.startswith("."):
                continue
            entry_path = os.path.join(root_str, folder_name)
            if not os.path.isdir(entry_path):
                continue
            folder_count += 1
            abs_entry = os.path.abspath(entry_path)
            if folder_count > MAX_FOLDERS_PER_ROOT:
                skipped.append(_skipped_entry(
                    origin=origin, path=abs_entry,
                    reason=f"over folder cap ({MAX_FOLDERS_PER_ROOT} per root)",
                ))
                continue

            resolved_folder = os.path.realpath(entry_path)
            if not (_is_within(resolved_folder, root_real)
                    or _is_within(resolved_folder, home_real)):
                skipped.append(_skipped_entry(
                    origin=origin, path=abs_entry,
                    reason="path escapes allowed folder (symlink/junction)",
                ))
                continue

            md_path, md_err = _find_skill_md(resolved_folder)
            if md_err:
                skipped.append(_skipped_entry(
                    origin=origin, path=resolved_folder, reason=md_err,
                ))
                continue

            parsed = _read_cached_skill(md_path, os.path.basename(resolved_folder))
            if not parsed.get("ok"):
                skipped.append(_skipped_entry(
                    origin=origin, path=resolved_folder,
                    reason=parsed.get("reason") or "unreadable SKILL.md",
                ))
                continue

            payload = copy.deepcopy(parsed["payload"])
            payload.update({
                "origin": origin,
                "origin_path": resolved_folder,
                "folder": resolved_folder,
                "path": md_path,
                "read_only": True,
                "source": "external",
                "scope": "global",
                "_raw_markdown": parsed.get("_raw_markdown", ""),
                "_markdown_path": md_path,
            })
            name = payload["name"]
            key = f"{origin}:{name}"
            if key in toggles:
                enabled = bool(toggles[key])
                disabled_reason = "disabled by user toggle" if not enabled else None
            else:
                enabled = bool(DEFAULT_ENABLED.get(origin, False))
                disabled_reason = "disabled by default" if not enabled else None
            payload["enabled"] = enabled
            payload["active"] = False
            payload["skip_reason"] = None
            candidates.append(payload)

            reason: Optional[str] = None
            winning_path: Optional[str] = None
            winning_origin: Optional[str] = None

            managed_row = managed_map.get(name)
            if managed_row is not None:
                winning_path = str(managed_row.get("path") or managed_row.get("origin_path") or "")
                winning_origin = "managed"
                reason = f"shadowed by managed skill: {winning_path}"
            elif not enabled:
                reason = disabled_reason
            elif name in seen_external:
                winner = seen_external[name]
                winning_path = str(winner.get("origin_path") or "")
                winning_origin = str(winner.get("origin") or "")
                reason = f"shadowed by higher-priority external root: {winning_path}"
            else:
                seen_external[name] = payload
                reason = _eligibility_reason(
                    payload, active_toolsets=active_toolsets, platform=platform,
                )

            if reason:
                payload["skip_reason"] = reason
                skipped.append(_skipped_entry(
                    origin=origin,
                    path=resolved_folder,
                    reason=reason,
                    name=name,
                    enabled=enabled,
                    winning_path=winning_path,
                    winning_origin=winning_origin,
                ))
            else:
                payload["active"] = True

    return {
        "roots": root_entries,
        "candidates": candidates,
        "skipped": skipped,
    }


def public_candidate(candidate: Mapping[str, Any]) -> Dict[str, Any]:
    """Strip internal markdown payloads for API responses."""
    return {k: v for k, v in candidate.items() if not str(k).startswith("_")}


# ---------------------------------------------------------------------------
# Read-only references and files for external skills
# ---------------------------------------------------------------------------

def external_references(folder: str, *, max_items: int = 20) -> List[str]:
    try:
        limit = max(0, min(int(max_items), 50))
    except (TypeError, ValueError):
        limit = 20
    if limit == 0:
        return []
    folder_real = os.path.realpath(str(folder))
    if not os.path.isdir(folder_real):
        return []
    found: List[str] = []
    try:
        for root, dirs, files in os.walk(folder_real, followlinks=False):
            dirs[:] = sorted(
                d for d in dirs
                if not os.path.islink(os.path.join(root, d))
                and _is_within(os.path.join(root, d), folder_real)
            )
            for filename in sorted(files):
                full = os.path.join(root, filename)
                if os.path.islink(full) or not _is_within(full, folder_real):
                    continue
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                rel = os.path.relpath(full, folder_real).replace(os.sep, "/")
                if rel.lower() == "skill.md":
                    continue
                found.append(rel)
    except OSError:
        return []
    return sorted(found)[:limit]


def read_external_reference(folder: str, ref_path: str) -> Optional[str]:
    """Read a reference inside an external skill folder, refusing symlinks/escapes."""
    folder_real = os.path.realpath(str(folder))
    raw = str(ref_path or "").replace("\\", "/").strip()
    if not raw or raw.startswith("/") or os.path.isabs(raw):
        return None
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    current = folder_real
    for part in parts:
        current = os.path.join(current, part)
        if os.path.islink(current):
            return None
    if current == folder_real or not _is_within(current, folder_real):
        return None
    try:
        st = os.stat(current)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        with open(current, encoding="utf-8-sig", errors="replace") as f:
            return f.read()
    except OSError:
        return None
