"""SQLite-backed skill usage accounting.

Replaces the racy read-modify-write ``_usage.json`` counter path with atomic
SQLite upserts. The sidecar is migrated once inside a single transaction and
then mirrored best-effort for backward compatibility with existing routes,
exports, and tests.

Keys follow the historical contract: ownerless skills use the bare name,
owned skills use ``owner::name``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from typing import Any, Dict, Iterable, Iterator, Optional, Tuple

from core.atomic_io import atomic_write_json

logger = logging.getLogger(__name__)

MIGRATION_ID = "usage_json_v1"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS skill_usage (
    owner TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL,
    uses INTEGER NOT NULL DEFAULT 0,
    last_used INTEGER,
    matched INTEGER NOT NULL DEFAULT 0,
    last_matched INTEGER,
    audit_verdict TEXT,
    audit_by_teacher INTEGER NOT NULL DEFAULT 0,
    audit_worker_model TEXT,
    audit_teacher_model TEXT,
    audited_at REAL,
    necessity_json TEXT,
    extra_json TEXT,
    PRIMARY KEY (owner, name)
);
CREATE TABLE IF NOT EXISTS skill_usage_migrations (
    id TEXT PRIMARY KEY,
    applied_at REAL NOT NULL
);
"""

_KNOWN_FIELDS = {
    "uses", "last_used", "matched", "last_matched",
    "audit_verdict", "audit_by_teacher", "audit_worker_model",
    "audit_teacher_model", "audited_at", "necessity",
}


class SkillUsageMigrationError(RuntimeError):
    """Raised when the legacy sidecar cannot be imported safely."""

    def __init__(self, issues: Iterable[str]):
        self.issues = list(issues)
        super().__init__(
            "Skill usage migration stopped; no rows or marker were committed. "
            "Problems: " + "; ".join(self.issues)
        )


def _key(owner: Optional[str], name: str) -> str:
    owner = (owner or "").strip()
    return f"{owner}::{name}" if owner else name


def _split_key(key: Any) -> Tuple[str, str]:
    if not isinstance(key, str) or not key.strip():
        raise ValueError("key must be a non-empty string")
    if "::" in key:
        owner, _sep, name = key.partition("::")
        if "::" in name:
            raise ValueError("ambiguous key contains more than one '::'")
        owner = owner.strip()
        name = name.strip()
        if not owner or not name:
            raise ValueError("both owner and name must be non-empty")
        return owner, name
    return "", key.strip()


def _as_int(value: Any, field: str, key: str, issues: list[str]) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        issues.append(f"{key}: {field} must be a number, got a boolean")
        return 0
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        issues.append(f"{key}: {field} must be a number, got {value!r}")
        return 0
    if result < 0:
        issues.append(f"{key}: {field} must not be negative")
        return 0
    if result >= 2**63 or (isinstance(value, float) and value != result):
        issues.append(f"{key}: {field} must be a whole number in SQLite integer range")
        return 0
    return result


def _as_optional_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        result = int(value)
        return result if -(2**63) <= result < 2**63 else None
    except (TypeError, ValueError, OverflowError):
        return None


def _as_optional_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError, OverflowError):
        return None


class SkillUsageStore:
    """Atomic counters for one ``app.db`` file."""

    def __init__(self, db_path: str, *, sidecar_path: Optional[str] = None):
        self.db_path = os.path.realpath(os.path.abspath(str(db_path)))
        self.sidecar_path = (
            os.path.realpath(os.path.abspath(str(sidecar_path)))
            if sidecar_path else None
        )
        self._lock = threading.RLock()
        self._schema_ready = False
        self._migration_checked = False

    # ------------------------------------------------------------------
    # Connection / schema
    # ------------------------------------------------------------------

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.db_path, timeout=15.0)) as conn:
            conn.row_factory = sqlite3.Row
            with conn:
                yield conn

    def _ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._lock:
            if self._schema_ready:
                return
            os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
            with self._connection() as conn:
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                except sqlite3.OperationalError:
                    logger.debug("Using existing SQLite journal mode", exc_info=True)
                conn.executescript(_SCHEMA)
            self._schema_ready = True

    def _ensure_ready(self) -> None:
        self._ensure_schema()
        if self._migration_checked:
            return
        with self._lock:
            if self._migration_checked:
                return
            if self.sidecar_path:
                self.migrate_from_json(self.sidecar_path)
            self._migration_checked = True

    # ------------------------------------------------------------------
    # Migration
    # ------------------------------------------------------------------

    def _marker_exists(self, conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT 1 FROM skill_usage_migrations WHERE id=?", (MIGRATION_ID,)
        ).fetchone()
        return row is not None

    def _parse_sidecar(self, sidecar_path: str) -> list[Dict[str, Any]]:
        def unique_fields(pairs):
            fields = {}
            for key, value in pairs:
                if key in fields:
                    raise ValueError(f"duplicate JSON field {key!r}")
                fields[key] = value
            return fields

        try:
            with open(sidecar_path, encoding="utf-8") as f:
                raw = json.load(f, object_pairs_hook=unique_fields)
        except Exception as exc:
            raise SkillUsageMigrationError([f"could not read sidecar: {exc}"]) from exc
        if not isinstance(raw, dict):
            raise SkillUsageMigrationError(["sidecar root must be a JSON object"])

        rows: list[Dict[str, Any]] = []
        issues: list[str] = []
        seen = set()
        for raw_key, value in raw.items():
            try:
                owner, name = _split_key(raw_key)
            except ValueError as exc:
                issues.append(f"{raw_key!r}: {exc}")
                continue
            if (owner, name) in seen:
                issues.append(f"{raw_key!r}: duplicate normalized owner and skill name")
                continue
            seen.add((owner, name))
            if not isinstance(value, dict):
                issues.append(f"{raw_key!r}: entry must be an object")
                continue

            uses = _as_int(value.get("uses", 0), "uses", raw_key, issues)
            matched = _as_int(value.get("matched", 0), "matched", raw_key, issues)
            necessity = value.get("necessity")
            if necessity is not None and not isinstance(necessity, dict):
                issues.append(f"{raw_key!r}: necessity must be an object")
                necessity = None
            extra = {k: v for k, v in value.items() if k not in _KNOWN_FIELDS}
            rows.append({
                "owner": owner,
                "name": name,
                "uses": uses,
                "last_used": _as_optional_int(value.get("last_used")),
                "matched": matched,
                "last_matched": _as_optional_int(value.get("last_matched")),
                "audit_verdict": (
                    str(value["audit_verdict"])
                    if value.get("audit_verdict") is not None else None
                ),
                "audit_by_teacher": 1 if value.get("audit_by_teacher") else 0,
                "audit_worker_model": (
                    str(value["audit_worker_model"])
                    if value.get("audit_worker_model") is not None else None
                ),
                "audit_teacher_model": (
                    str(value["audit_teacher_model"])
                    if value.get("audit_teacher_model") is not None else None
                ),
                "audited_at": _as_optional_float(value.get("audited_at")),
                "necessity_json": json.dumps(necessity) if necessity is not None else None,
                "extra_json": json.dumps(extra) if extra else None,
            })

        if issues:
            raise SkillUsageMigrationError(issues)
        return rows

    def migrate_from_json(self, sidecar_path: str, *, backup: bool = True) -> int:
        """Import a legacy sidecar atomically. Returns the number of rows.

        Malformed or ambiguous entries abort the import *before* any row or
        marker is committed, so the old reader can still be used safely.
        """
        self._ensure_schema()
        sidecar_path = os.path.abspath(str(sidecar_path))
        with self._lock, self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._marker_exists(conn):
                return 0
            rows = []
            try:
                os.stat(sidecar_path)
            except FileNotFoundError:
                pass  # Commit the empty migration before admitting the first writer.
            else:
                rows = self._parse_sidecar(sidecar_path)
                if backup:
                    shutil.copyfile(sidecar_path, sidecar_path + ".bak")
            imported = conn.executemany(
                """
                INSERT INTO skill_usage
                    (owner, name, uses, last_used, matched, last_matched,
                     audit_verdict, audit_by_teacher, audit_worker_model,
                     audit_teacher_model, audited_at, necessity_json, extra_json)
                VALUES (:owner, :name, :uses, :last_used, :matched, :last_matched,
                        :audit_verdict, :audit_by_teacher, :audit_worker_model,
                        :audit_teacher_model, :audited_at, :necessity_json, :extra_json)
                ON CONFLICT(owner, name) DO NOTHING
                """,
                rows,
            ).rowcount
            conn.execute(
                "INSERT INTO skill_usage_migrations (id, applied_at) VALUES (?,?)",
                (MIGRATION_ID, time.time()),
            )
            return imported

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_entry(row: sqlite3.Row) -> Dict[str, Any]:
        necessity = None
        if row["necessity_json"]:
            try:
                necessity = json.loads(row["necessity_json"])
            except Exception:
                necessity = None
        extra: Dict[str, Any] = {}
        if row["extra_json"]:
            try:
                parsed = json.loads(row["extra_json"])
                if isinstance(parsed, dict):
                    extra = parsed
            except Exception:
                pass
        entry = {
            "uses": int(row["uses"] or 0),
            "last_used": row["last_used"],
            "matched": int(row["matched"] or 0),
            "last_matched": row["last_matched"],
            "audit_verdict": row["audit_verdict"],
            "audit_by_teacher": bool(row["audit_by_teacher"]),
            "audit_worker_model": row["audit_worker_model"],
            "audit_teacher_model": row["audit_teacher_model"],
            "audited_at": row["audited_at"],
            "necessity": necessity,
        }
        entry.update(extra)
        return entry

    def get(self, name: str, owner: Optional[str] = None) -> Dict[str, Any]:
        self._ensure_ready()
        owner_key = (owner or "").strip()
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM skill_usage WHERE owner=? AND name=?",
                (owner_key, name),
            ).fetchone()
        if row is None:
            return {
                "uses": 0, "last_used": None, "matched": 0,
                "last_matched": None, "audit_verdict": None,
                "audit_by_teacher": False, "audit_worker_model": None,
                "audit_teacher_model": None, "audited_at": None,
                "necessity": None,
            }
        return self._row_to_entry(row)

    def all_entries(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_ready()
        with self._connection() as conn:
            return {
                _key(row["owner"], row["name"]): self._row_to_entry(row)
                for row in conn.execute("SELECT * FROM skill_usage")
            }

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def record_use(self, name: str, owner: Optional[str] = None) -> None:
        self._ensure_ready()
        owner_key = (owner or "").strip()
        now = int(time.time())
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO skill_usage (owner, name, uses, last_used, matched)
                VALUES (?,?,1,?,0)
                ON CONFLICT(owner, name) DO UPDATE SET
                    uses = skill_usage.uses + 1,
                    last_used = MAX(COALESCE(skill_usage.last_used, excluded.last_used), excluded.last_used)
                """,
                (owner_key, name, now),
            )

    def record_match(self, name: str, owner: Optional[str] = None) -> None:
        self.record_matches((name,), owner=owner)

    def record_matches(self, names: Iterable[str], owner: Optional[str] = None) -> None:
        """Count several prompt surfacings in one transaction.

        The prompt path surfaces up to six skills per turn. Recording them one
        by one opened a connection and rewrote the compatibility sidecar for
        each, which is pure overhead on the hot path.
        """
        self._ensure_ready()
        owner_key = (owner or "").strip()
        now = int(time.time())
        if isinstance(names, str):
            names = (names,)
        unique = dict.fromkeys(name for name in names or () if name)
        if not unique:
            return
        with self._connection() as conn:
            conn.executemany(
                """
                INSERT INTO skill_usage (owner, name, matched, last_matched)
                VALUES (?,?,1,?)
                ON CONFLICT(owner, name) DO UPDATE SET
                    matched = skill_usage.matched + 1,
                    last_matched = MAX(COALESCE(skill_usage.last_matched, excluded.last_matched),
                                       excluded.last_matched)
                """,
                ((owner_key, name, now) for name in unique),
            )

    def set_audit(
        self,
        name: str,
        verdict: str,
        by_teacher: bool = False,
        worker_model: str = "",
        teacher_model: str = "",
        owner: Optional[str] = None,
    ) -> None:
        self._ensure_ready()
        owner_key = (owner or "").strip()
        now = time.time()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO skill_usage
                    (owner, name, uses, matched, audit_verdict, audit_by_teacher,
                     audit_worker_model, audit_teacher_model, audited_at)
                VALUES (?,?,0,0,?,?,?,?,?)
                ON CONFLICT(owner, name) DO UPDATE SET
                    audit_verdict = excluded.audit_verdict,
                    audit_by_teacher = excluded.audit_by_teacher,
                    audited_at = excluded.audited_at,
                    audit_worker_model = COALESCE(excluded.audit_worker_model, audit_worker_model),
                    audit_teacher_model = COALESCE(excluded.audit_teacher_model, audit_teacher_model)
                """,
                (
                    owner_key, name, verdict, 1 if by_teacher else 0,
                    worker_model or None, teacher_model or None, now,
                ),
            )

    def set_necessity(
        self,
        name: str,
        necessary: bool,
        redundant_with=None,
        reason: str = "",
        owner: Optional[str] = None,
    ) -> None:
        self._ensure_ready()
        owner_key = (owner or "").strip()
        payload = json.dumps({
            "necessary": bool(necessary),
            "redundant_with": list(redundant_with or []),
            "reason": str(reason or ""),
        })
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO skill_usage (owner, name, uses, matched, necessity_json)
                VALUES (?,?,0,0,?)
                ON CONFLICT(owner, name) DO UPDATE SET
                    necessity_json = excluded.necessity_json
                """,
                (owner_key, name, payload),
            )

    def delete(self, name: str, owner: Optional[str] = None) -> None:
        self._ensure_ready()
        owner_key = (owner or "").strip()
        with self._connection() as conn:
            conn.execute(
                "DELETE FROM skill_usage WHERE owner=? AND name=?",
                (owner_key, name),
            )

    def rename(
        self,
        old_name: str,
        new_name: str,
        old_owner: Optional[str] = None,
        new_owner: Optional[str] = None,
    ) -> None:
        self._ensure_ready()
        old_owner_key = (old_owner or "").strip()
        new_owner_key = (new_owner if new_owner is not None else old_owner or "").strip()
        if (old_owner_key, old_name) == (new_owner_key, new_name):
            return
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            self._move_usage(conn, old_owner_key, old_name, new_owner_key, new_name)

    @staticmethod
    def _move_usage(
        conn: sqlite3.Connection, old_owner: str, old_name: str, new_owner: str, new_name: str,
    ) -> None:
        source = (old_owner, old_name)
        target = (new_owner, new_name)
        moved = conn.execute(
            "UPDATE OR IGNORE skill_usage SET owner=?, name=? WHERE owner=? AND name=?",
            (*target, *source),
        )
        if moved.rowcount:
            return
        src = conn.execute(
            "SELECT * FROM skill_usage WHERE owner=? AND name=?", source,
        ).fetchone()
        if src is None:
            return

        dst = conn.execute(
            "SELECT * FROM skill_usage WHERE owner=? AND name=?", target,
        ).fetchone()
        extra = json.loads(src["extra_json"] or "{}")
        extra.update(json.loads(dst["extra_json"] or "{}"))
        # Keep the verdict, assessor and timestamp from the same audit.
        audit = dst if dst["audit_verdict"] is not None else src
        conn.execute(
            """
            UPDATE skill_usage SET
                uses = uses + :uses,
                matched = matched + :matched,
                last_used = COALESCE(MAX(last_used, :last_used), last_used, :last_used),
                last_matched = COALESCE(MAX(last_matched, :last_matched), last_matched, :last_matched),
                audit_verdict = :audit_verdict, audit_by_teacher = :audit_by_teacher,
                audit_worker_model = :audit_worker_model, audit_teacher_model = :audit_teacher_model,
                audited_at = :audited_at, necessity_json = COALESCE(necessity_json, :necessity_json),
                extra_json = :extra_json
            WHERE owner = :target_owner AND name = :target_name
            """,
            {
                **dict(src),
                **{field: audit[field] for field in (
                    "audit_verdict", "audit_by_teacher", "audit_worker_model",
                    "audit_teacher_model", "audited_at",
                )},
                "extra_json": json.dumps(extra) if extra else None,
                "target_owner": new_owner, "target_name": new_name,
            },
        )
        conn.execute("DELETE FROM skill_usage WHERE owner=? AND name=?", source)

    def rename_owner(self, old_owner: str, new_owner: str) -> int:
        self._ensure_ready()
        old_key = (old_owner or "").strip().lower()
        new_key = (new_owner or "").strip()
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT owner, name FROM skill_usage WHERE lower(owner)=? AND owner<>?",
                (old_key, new_key),
            ).fetchall()
            for row in rows:
                self._move_usage(conn, row["owner"], row["name"], new_key, row["name"])
            return len(rows)

    # ------------------------------------------------------------------
    # Compatibility mirror
    # ------------------------------------------------------------------

    def mirror_to_json(self, path: Optional[str] = None) -> None:
        target = path or self.sidecar_path
        if not target:
            return
        with self._lock:
            payload = self.all_entries()
            try:
                atomic_write_json(target, payload, indent=2)
            except OSError:
                logger.warning("Could not mirror skill usage to %s", target, exc_info=True)

    def export_to_json(self, path: str) -> None:
        """Write a complete rollback export and propagate publication failures."""
        with self._lock:
            atomic_write_json(path, self.all_entries(), indent=2)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_STORES: Dict[str, SkillUsageStore] = {}
_REGISTRY_LOCK = threading.Lock()


def get_usage_store(data_dir: str) -> SkillUsageStore:
    key = os.path.realpath(os.path.abspath(str(data_dir)))
    with _REGISTRY_LOCK:
        store = _STORES.get(key)
        if store is None:
            store = SkillUsageStore(
                os.path.join(key, "app.db"),
                sidecar_path=os.path.join(key, "skills", "_usage.json"),
            )
            _STORES[key] = store
        return store


def reset_usage_stores() -> None:
    with _REGISTRY_LOCK:
        _STORES.clear()
