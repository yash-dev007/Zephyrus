# services/memory/skills.py
"""Skills storage layer.

Skills live on disk as `data/skills/<category>/<name>/SKILL.md` files with
YAML frontmatter and a structured markdown body (When to Use / Procedure /
Pitfalls / Verification). See `skill_format.py` for the format.

Usage counters (`uses`, `last_used`, `matched`, `last_matched`) live in a
SQLite table keyed by owner and skill name, mirrored to `data/skills/_usage.json` so the
SKILL.md content doesn't churn on every retrieval. `uses` counts actual
consumption (the procedure was opened or invoked); `matched` counts prompt
surfacing only.

Ownership: skills declare `owner: <username>` in frontmatter. Single-user
deployments can leave that blank.

This module also retains a JSON fallback for any legacy `data/skills.json`
entries — they're surfaced as read-only `Skill` objects so old data still
loads while a user migrates them to disk.
"""

from __future__ import annotations

import heapq
import json
import logging
import math
import os
import sys
from typing import Dict, Iterable, List, Optional

from .skill_catalog import get_catalog
from .skill_discovery import ExternalSkillCollisionError
from .skill_format import Skill, slugify
from .skill_registry import SkillRegistry
from .skill_usage import get_usage_store

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Token / similarity helpers (kept for the relevance fallback)
# ---------------------------------------------------------------------------

def _tokenize(text: str) -> set:
    return {w.strip('.,!?";:()[]') for w in (text or "").lower().split() if len(w) > 1}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    shared = len(a & b)
    return shared / (len(a) + len(b) - shared)


def _to_float(x, default: float = 0.0) -> float:
    """Coerce a possibly hand-edited frontmatter value to float without
    raising — a blank or non-numeric `confidence:` in a SKILL.md must not
    blow up retrieval or eviction."""
    try:
        value = float(x)
        return value if math.isfinite(value) else default
    except (TypeError, ValueError, OverflowError):
        return default


# ---------------------------------------------------------------------------
# SkillsManager
# ---------------------------------------------------------------------------


RUNTIME_PLATFORM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)


class SkillsManager:
    """Read/write SKILL.md files under <data_dir>/skills/."""

    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.skills_root = os.path.join(data_dir, "skills")
        self.usage_file = os.path.join(self.skills_root, "_usage.json")
        self.legacy_file = os.path.join(data_dir, "skills.json")  # back-compat
        os.makedirs(self.skills_root, exist_ok=True)
        # Shared immutable metadata snapshot. Usage counters stay outside it.
        self.catalog = get_catalog(data_dir)
        self.usage_store = get_usage_store(data_dir)
        self.registry = SkillRegistry(self)

    # ----------------------------------------------------------------------
    # Path helpers
    # ----------------------------------------------------------------------

    def _skill_dir(self, category: str, name: str) -> str:
        cat = slugify(category or "general", fallback="general")
        nm = slugify(name, fallback="skill")
        return os.path.join(self.skills_root, cat, nm)

    def _reserve_bundle(self, category: str, base: str) -> str:
        existing = {row["name"] for row in self.catalog.all_metadata()}
        name = base
        suffix = 2
        while True:
            if name not in existing:
                try:
                    os.makedirs(self._skill_dir(category, name), exist_ok=False)
                    return name
                except FileExistsError:
                    pass
            name = f"{base}-{suffix}"
            suffix += 1

    def _skill_file(self, category: str, name: str) -> str:
        return os.path.join(self._skill_dir(category, name), "SKILL.md")

    # ----------------------------------------------------------------------
    # Usage accounting (SQLite + compatibility mirror)
    # ----------------------------------------------------------------------

    def _load_usage(self) -> Dict[str, Dict]:
        return self.usage_store.all_entries()

    def _save_usage(self, usage: Dict[str, Dict]) -> None:
        # Retained for callers that hand-assembled a mapping. The authoritative
        # store is SQLite; this only refreshes the compatibility sidecar.
        try:
            from core.atomic_io import atomic_write_json
            atomic_write_json(self.usage_file, usage, indent=2)
        except Exception:
            tmp = self.usage_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(usage, f, indent=2)
            os.replace(tmp, self.usage_file)

    def _mirror_usage(self) -> None:
        try:
            self.usage_store.mirror_to_json(self.usage_file)
        except Exception as exc:  # pragma: no cover - best effort
            logger.debug("Skill usage mirror failed: %s", exc)

    @staticmethod
    def _usage_key(name: str, owner: Optional[str] = None) -> str:
        # Skill names are not globally unique once multiple owners are present.
        # Keep the usage sidecar keyed the same way the skill file is scoped.
        return f"{owner}::{name}" if owner else name

    def _usage_entry(self, usage: Dict[str, Dict], name: str, owner: Optional[str] = None) -> Dict:
        key = self._usage_key(name, owner)
        entry = usage.get(key)
        if isinstance(entry, dict):
            return entry
        return {}

    def set_audit(self, name: str, verdict: str, by_teacher: bool = False,
                  worker_model: str = "", teacher_model: str = "",
                  owner: Optional[str] = None) -> None:
        """Record the last test/audit result for a skill (so it surfaces in
        load() without touching SKILL.md). Drives the 'verified' check +
        teacher mark on the card."""
        self.usage_store.set_audit(
            name, verdict, by_teacher=by_teacher,
            worker_model=worker_model, teacher_model=teacher_model,
            owner=owner,
        )
        self._mirror_usage()

    def set_necessity(self, name: str, necessary: bool,
                      redundant_with=None, reason: str = "",
                      owner: Optional[str] = None) -> None:
        """Record the advisory 'is this skill necessary?' judgment. Surfaced
        on the card as a flag; never acts on the skill."""
        self.usage_store.set_necessity(
            name, necessary, redundant_with=redundant_with,
            reason=reason, owner=owner,
        )
        self._mirror_usage()

    # ----------------------------------------------------------------------
    # Disk scan
    # ----------------------------------------------------------------------

    def _iter_skill_files(self) -> Iterable[str]:
        if not os.path.isdir(self.skills_root):
            return
        for root, _, files in os.walk(self.skills_root, followlinks=False):
            path = os.path.join(root, "SKILL.md")
            if "SKILL.md" in files and not os.path.islink(path):
                yield path

    def _read_bundle_manifest(self, path: str) -> Optional[tuple[Skill, str]]:
        try:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            return Skill.from_markdown(text, path=path), text
        except Exception as exc:
            logger.warning("Failed to read skill %s: %s", path, exc)
            return None

    def _read_skill(self, path: str) -> Optional[Skill]:
        manifest = self._read_bundle_manifest(path)
        return manifest[0] if manifest else None

    def _write_skill(self, sk: Skill, path: Optional[str] = None) -> str:
        path = path or self._skill_file(sk.category or "general", sk.name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        from core.atomic_io import atomic_write_text
        atomic_write_text(path, sk.to_markdown())
        sk.path = path
        # Publish only after the write completes so another worker cannot
        # rebuild from a half-written bundle.
        self.catalog.bump_revision()
        return path

    def backfill_owner(self, primary_owner: str, valid_owners: Optional[set[str]] = None) -> int:
        """Assign legacy/unclaimed skill files to the primary owner.

        Skills are disk-backed, so the DB legacy-owner migration cannot fix
        them. If strict owner filtering is enabled and SKILL.md files have no
        owner or an owner from a deleted/test account, the UI appears empty even
        though files still exist. This mirrors the DB legacy-owner sweep.
        """
        primary_owner = (primary_owner or "").strip()
        if not primary_owner:
            return 0
        valid_owners = set(valid_owners or [])
        changed = 0
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk:
                continue
            owner = (sk.owner or "").strip()
            if owner == primary_owner:
                continue
            if owner and owner in valid_owners:
                continue
            sk.owner = primary_owner
            self._write_skill(sk, path)
            changed += 1
        return changed

    # ----------------------------------------------------------------------
    # Public API — keeps the old method names so callers don't break
    # ----------------------------------------------------------------------

    def _merge_usage_rows(self, raw_rows: List[Dict]) -> List[Dict]:
        if not raw_rows:
            return []
        usage = self._load_usage()
        out: List[Dict] = []
        for raw in raw_rows:
            d = dict(raw)
            name = d.get("name") or ""
            owner = d.get("owner")
            if d.get("_legacy"):
                # Legacy JSON rows already carry their own counters.
                d.setdefault("uses", 0)
                d.setdefault("matched", 0)
                out.append(d)
                continue
            u = self._usage_entry(usage, name, owner)
            d["uses"] = int(u.get("uses", 0))
            d["last_used"] = u.get("last_used")
            # `matched` counts prompt surfacing; `uses` counts actual
            # consumption (view/invoke). Keeping them separate stops a skill
            # from looking "used" merely because it was offered to the model.
            d["matched"] = int(u.get("matched", 0))
            d["last_matched"] = u.get("last_matched")
            d["audit_verdict"] = u.get("audit_verdict")
            d["audit_by_teacher"] = bool(u.get("audit_by_teacher"))
            d["audit_worker_model"] = u.get("audit_worker_model")
            d["audit_teacher_model"] = u.get("audit_teacher_model")
            d["audited_at"] = u.get("audited_at")
            d["necessity"] = u.get("necessity")
            out.append(d)
        return out

    def load_all(self) -> List[Dict]:
        """Return every skill as a plain dict, plus any legacy JSON entries.

        This is the low-level all-owners view used by backup/export and
        migration tooling. Caller-facing reads should use :meth:`load`, which
        fails closed for an absent owner in an authenticated deployment.
        """
        return self._merge_usage_rows(self.catalog.all_metadata())

    def find_skill(self, skill_id: str, owner: Optional[str] = None) -> Optional[Dict]:
        """Resolve a name or legacy ID within the same visibility scope as load()."""
        rows = self._visible_rows(owner)
        row = next((row for row in rows if row.get("name") == skill_id or row.get("id") == skill_id), None)
        return self._merge_usage_rows([row])[0] if row is not None else None

    def load(self, owner: Optional[str] = None) -> List[Dict]:
        return self._merge_usage_rows(self._visible_rows(owner))

    def _visible_rows(self, owner: Optional[str]):
        if owner:
            return self.catalog.live_rows_for(owner)
        if self.catalog.requires_owner():
            return []
        return self.catalog.all_metadata()

    # ----------------------------------------------------------------------
    # CRUD — disk-backed
    # ----------------------------------------------------------------------

    def add_skill(
        self,
        title: str = "",
        problem: str = "",
        solution: str = "",
        steps: Optional[List[str]] = None,
        tags: Optional[List[str]] = None,
        source: str = "learned",
        teacher_model: Optional[str] = None,
        confidence: float = 0.8,
        session_id: Optional[str] = None,
        owner: Optional[str] = None,
        # New-schema fields (optional; fall back to old shape if absent)
        name: Optional[str] = None,
        description: Optional[str] = None,
        category: str = "general",
        when_to_use: Optional[str] = None,
        procedure: Optional[List[str]] = None,
        pitfalls: Optional[List[str]] = None,
        verification: Optional[List[str]] = None,
        platforms: Optional[List[str]] = None,
        requires_toolsets: Optional[List[str]] = None,
        fallback_for_toolsets: Optional[List[str]] = None,
        status: str = "draft",
        version: str = "1.0.0",
    ) -> Dict:
        # Normalize name
        nm = slugify(name or title or description or "skill")
        collision = self.registry.find_external_collision(nm, owner=owner)
        if collision is not None:
            raise ExternalSkillCollisionError(
                nm, str(collision.get("origin_path") or ""),
                str(collision.get("origin") or "external"),
            )

        # Free dedup-at-creation (always, no API): for LLM-authored skills,
        # skip if a near-identical skill already exists (Jaccard over
        # name+description+when_to_use+procedure). User-authored skills are
        # never auto-skipped — a human asked for it. The every-X AI audit
        # handles the fuzzier near-duplicates this cheap check won't catch.
        if source != "user":
            cand = _tokenize(" ".join([
                nm, (description or title or ""),
                (when_to_use if when_to_use is not None else (problem or "")),
                " ".join(procedure if procedure is not None else (steps or [])),
            ]))
            if cand:
                for s in self.load(owner=owner):
                    ex = _tokenize(" ".join([
                        s.get("name", ""), s.get("description", ""),
                        s.get("when_to_use", ""),
                        " ".join(s.get("procedure", []) or []),
                    ]))
                    if _jaccard(cand, ex) >= 0.82:
                        # Near-identical — don't grow the library; record that
                        # it was matched again and return it so the caller
                        # knows it already exists. Not a `use`: nothing was
                        # opened or invoked.
                        try:
                            self.record_match(s["name"], owner=s.get("owner"))
                        except Exception:
                            pass
                        return {**s, "_deduped": True, "_duplicate_of": s.get("name")}

        sk = Skill(
            name=nm,
            description=(description or title or "").strip(),
            version=version,
            category=category or "general",
            tags=list(tags or []),
            platforms=list(platforms or []),
            requires_toolsets=list(requires_toolsets or []),
            fallback_for_toolsets=list(fallback_for_toolsets or []),
            status=status or "draft",
            confidence=float(confidence),
            source=source,
            teacher_model=teacher_model,
            owner=owner,
            when_to_use=(when_to_use if when_to_use is not None else (problem or "")),
            procedure=list(procedure if procedure is not None else (steps or [])),
            pitfalls=list(pitfalls or []),
            verification=list(verification or []),
            body_extra=(solution if solution and not procedure else ""),
        )
        sk.name = self._reserve_bundle(sk.category, sk.name)
        self._write_skill(sk)

        return sk.to_dict()

    def import_bundle_from_files(
        self,
        files: Dict[str, str],
        *,
        owner: Optional[str] = None,
        source_url: str = "",
        category: str = "imported",
    ) -> Dict:
        """Install a fetched skill bundle (relative path → text) under skills/."""
        from .skill_importer import SkillImportError, pick_skill_md, _safe_relpath
        from core.atomic_io import atomic_write_text

        if not files:
            raise SkillImportError("empty bundle")
        _rel, skill_md = pick_skill_md(files)
        sk = Skill.from_markdown(skill_md)
        nm = slugify(sk.name or os.path.basename(os.path.dirname(_rel)) or "skill")
        cat = slugify(category or sk.category or "imported", fallback="imported")
        collision = self.registry.find_external_collision(nm, owner=owner)
        if collision is not None:
            raise SkillImportError(
                f"Skill '{nm}' is a read-only global skill at "
                f"{collision.get('origin_path', '')}. Remove or rename the global "
                "folder before importing a copy."
            )

        safe_files = [(_safe_relpath(rel), content) for rel, content in files.items()]
        nm = self._reserve_bundle(cat, nm)
        skill_dir = self._skill_dir(cat, nm)

        # Preserve bundle layout (templates/, references/, etc.) under the skill dir.
        for safe, content in safe_files:
            if os.path.basename(safe).lower() == "skill.md":
                continue  # Publish only the normalized, owner-stamped manifest below.
            dest = os.path.join(skill_dir, safe)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            atomic_write_text(dest, content)

        sk.name = nm
        sk.category = cat
        sk.owner = owner
        sk.source = "imported"
        if source_url:
            extra = (sk.body_extra or "").strip()
            note = f"Imported from {source_url}"
            sk.body_extra = f"{extra}\n\n{note}".strip() if extra else note
        atomic_write_text(self._skill_file(cat, nm), sk.to_markdown())
        sk.path = self._skill_file(cat, nm)
        self.catalog.bump_revision()
        return sk.to_dict()

    def update_skill(self, skill_id: str, updates: Dict, owner: Optional[str] = None) -> bool:
        """`skill_id` is the slug name. Allows updating any field plus
        renames if `name` changes (file is moved on disk).

        The call is owner-scoped: it matches a skill on disk only if
        `skill.owner == owner` (string compare; both empty-string and
        None mean "ownerless"). When `owner is None` (the default), the
        call only matches skills whose own `owner` field is empty —
        callers that want to edit an owned skill must pass the matching
        owner explicitly. This prevents a caller with one owner from
        mutating a file owned by another user that happens to share
        the same slug across category directories. The `owner` key in
        `updates` is also ignored — ownership is not an editable field
        via this path; rename or admin tooling is required for that.
        """
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk or sk.name != skill_id:
                continue
            if (sk.owner or "") != (owner or ""):
                continue

            old_dir = os.path.dirname(path)

            scalar_keys = (
                "description", "version", "category", "status", "confidence",
                "source", "teacher_model", "when_to_use",
                "body_extra",
            )
            for k in scalar_keys:
                if k in updates:
                    setattr(sk, k, updates[k])
            list_keys = ("tags", "procedure", "pitfalls", "verification",
                         "platforms", "requires_toolsets", "fallback_for_toolsets")
            for k in list_keys:
                if k in updates:
                    setattr(sk, k, list(updates[k] or []))

            # Old-schema field aliases
            if "title" in updates and "description" not in updates:
                sk.description = updates["title"]
            if "problem" in updates and "when_to_use" not in updates:
                sk.when_to_use = updates["problem"]
            if "solution" in updates and "body_extra" not in updates and not sk.procedure:
                sk.body_extra = updates["solution"]
            if "steps" in updates and "procedure" not in updates:
                sk.procedure = list(updates["steps"] or [])

            # Rename
            new_name = slugify(updates.get("name") or sk.name)
            if new_name != sk.name:
                collision = self.registry.find_external_collision(new_name, owner=sk.owner)
                if collision is not None:
                    raise ExternalSkillCollisionError(
                        new_name, str(collision.get("origin_path") or ""),
                        str(collision.get("origin") or "external"),
                    )
                sk.name = new_name

            # Write to potentially new path
            new_path = self._skill_file(sk.category, sk.name)
            if new_path != path:
                # Move the whole skill directory if rename or recategorize
                new_dir = os.path.dirname(new_path)
                if os.path.isdir(new_dir):
                    logger.warning(f"Skill rename target exists: {new_dir}")
                    return False
                os.makedirs(os.path.dirname(new_dir), exist_ok=True)
                os.rename(old_dir, new_dir)
                # Also rename usage key (SQLite + mirror).
                self.usage_store.rename(skill_id, sk.name, old_owner=sk.owner, new_owner=sk.owner)
                self._mirror_usage()
            self._write_skill(sk)
            return True
        return False

    def delete_skill(self, skill_id: str, owner: Optional[str] = None) -> bool:
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk or sk.name != skill_id:
                continue
            if (sk.owner or "") != (owner or ""):
                continue
            skill_dir = os.path.dirname(path)
            try:
                # Remove the whole skill dir
                for root, dirs, files in os.walk(skill_dir, topdown=False):
                    for f in files:
                        os.remove(os.path.join(root, f))
                    for d in dirs:
                        os.rmdir(os.path.join(root, d))
                os.rmdir(skill_dir)
            except Exception as e:
                logger.warning(f"Failed to remove skill dir {skill_dir}: {e}")
                return False
            usage = self._load_usage()
            usage_key = self._usage_key(skill_id, sk.owner)
            if usage_key in usage:
                self.usage_store.delete(skill_id, owner=sk.owner)
                self._mirror_usage()
            self.catalog.bump_revision()
            return True
        return False

    def record_use(self, skill_id: str, owner: Optional[str] = None) -> None:
        """Count an actual consumption: the skill was opened (view/invoke),
        not merely offered to the model in the prompt."""
        self.usage_store.record_use(skill_id, owner=owner)
        self._mirror_usage()

    def record_match(self, skill_id: str, owner: Optional[str] = None) -> None:
        """Count a prompt surfacing (the skill was matched and injected).

        Deliberately separate from `record_use`: a match says the procedure
        was *offered*, not that the model followed it or that it helped.
        """
        self.usage_store.record_match(skill_id, owner=owner)
        self._mirror_usage()

    def record_matches(self, skill_ids: Iterable[str], owner: Optional[str] = None) -> None:
        """Count several prompt surfacings with one SQLite write + one mirror."""
        ids = [s for s in (skill_ids or []) if s]
        if not ids:
            return
        self.usage_store.record_matches(ids, owner=owner)
        self._mirror_usage()

    # ----------------------------------------------------------------------
    # Reading a single skill (used by the skill_view tool)
    # ----------------------------------------------------------------------

    def read_skill_md(
        self,
        name: str,
        owner: Optional[str] = None,
        *,
        local_context: bool = False,
    ) -> Optional[str]:
        for path in self._iter_skill_files():
            manifest = self._read_bundle_manifest(path)
            if not manifest:
                continue
            skill, text = manifest
            if skill.name == name and (local_context or (skill.owner or "") == (owner or "")):
                return text
        return None

    def read_skill_reference(
        self,
        name: str,
        ref_path: str,
        owner: Optional[str] = None,
        *,
        local_context: bool = False,
    ) -> Optional[str]:
        """Read a sub-file under the skill's directory (references/, etc).
        Refuses path traversal."""
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk or sk.name != name:
                continue
            if not local_context and (sk.owner or "") != (owner or ""):
                continue
            base = os.path.realpath(os.path.dirname(path))
            target = os.path.realpath(os.path.join(base, ref_path))
            try:
                inside = os.path.commonpath([base, target]) == base
            except ValueError:
                # Windows raises when the two paths are on different drives,
                # and commonpath also rejects mixed absolute/relative input.
                # Either way the target cannot be inside the bundle.
                inside = False
            if not inside or target == base:
                return None
            if not os.path.isfile(target):
                return None
            try:
                with open(target, encoding="utf-8") as f:
                    return f.read()
            except Exception:
                return None
        return None

    # ----------------------------------------------------------------------
    # Index — the lightweight summary injected into the system prompt
    # ----------------------------------------------------------------------

    def index_for(
        self,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
        extra_rows: Optional[List[Dict]] = None,
    ) -> List[Dict]:
        """Return the `[{name, description, category, status}]` list the
        agent sees in its system prompt.

        Includes:
          - All published skills.
          - Drafts written by the teacher-escalation loop
            (`source == "teacher-escalation"`). The whole point of
            the teacher loop is for the student to find the new
            procedure on the very next turn — waiting for a manual
            publish click defeats the loop.

        Excludes user-created drafts (status=draft, source != teacher-
        escalation) — those are work-in-progress and pollute the
        prompt with half-finished procedures.
        """
        rows = self._eligible_rows(owner, active_toolsets, platform, extra_rows=extra_rows)
        return [self._index_entry(row) for row in rows]

    @staticmethod
    def _index_entry(row: Dict) -> Dict:
        return {
            "name": row["name"],
            "description": row.get("description") or row.get("title", ""),
            "category": row.get("category", "general"),
            "status": row.get("status") or "published",
        }

    @staticmethod
    def _available(row, platform, active):
        if row.get("platforms") and platform not in row["platforms"]:
            return False
        if active is None:
            return True
        return (active.issuperset(row.get("requires_toolsets") or ())
                and active.isdisjoint(row.get("fallback_for_toolsets") or ()))

    def _eligible_rows(self, owner, active_toolsets, platform, extra_rows=None):
        active = set(active_toolsets) if active_toolsets is not None else None
        platform = platform or RUNTIME_PLATFORM
        combined = list(self.catalog.load_metadata(owner=owner))
        if extra_rows:
            combined.extend(dict(row) for row in extra_rows)
        rows = (
            row for row in combined
            if (row.get("status") in (None, "published")
                or (row.get("status") == "draft" and row.get("source") == "teacher-escalation"))
            and self._available(row, platform, active)
        )
        return sorted(rows, key=lambda row: (row.get("category", "general"), row["name"]))

    # ----------------------------------------------------------------------
    # Read-only skill reader (Release 2)
    # ----------------------------------------------------------------------

    SKILL_READ_MAX_CHARS = 16000
    SKILL_SEARCH_MAX_ITEMS = 6

    def search_for_reader(
        self,
        query: str = "",
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
        max_items: int = SKILL_SEARCH_MAX_ITEMS,
        extra_rows: Optional[List[Dict]] = None,
    ) -> List[Dict]:
        """Search the *eligible* catalogue, bounded to ``max_items``.

        Eligibility is the same as :meth:`index_for`: published, pre-status
        legacy, and teacher-escalation drafts; platform + toolset gated.
        """
        rows = self.select_for_turn(query, owner, active_toolsets=active_toolsets,
                                    platform=platform, max_items=max_items,
                                    extra_rows=extra_rows)
        return [self._index_entry(row) for row in rows]

    def select_for_turn(
        self,
        query: str = "",
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
        max_items: int = SKILL_SEARCH_MAX_ITEMS,
        extra_rows: Optional[List[Dict]] = None,
    ) -> List[Dict]:
        """Return the ranked eligible metadata used for both prompt and tools.

        The caller computes this once per turn and reuses it for bounded
        suggestions and for the selected skills' ``requires_toolsets``.
        """
        try:
            limit = max(0, min(int(max_items or 0), self.SKILL_SEARCH_MAX_ITEMS))
        except (TypeError, ValueError, OverflowError):
            limit = self.SKILL_SEARCH_MAX_ITEMS
        if not limit:
            return []
        pool = self._eligible_rows(owner, active_toolsets, platform, extra_rows=extra_rows)
        query = str(query or "").strip()
        if not query:
            return pool[:limit]

        matched = self._rank_skills(query, pool, threshold=0.2, max_items=limit)
        # Fill remaining slots for substring queries such as a hyphenated name.
        seen = {row["name"] for row in matched}
        needle = query.lower()
        for row in pool:
            if len(matched) == limit:
                break
            name = row["name"]
            if name not in seen and needle in f"{name} {row.get('description', '')}".lower():
                matched.append(row)
                seen.add(name)
        return matched

    def _eligible_reader_names(
        self,
        owner: Optional[str],
        active_toolsets: Optional[List[str]],
        platform: Optional[str],
        extra_rows: Optional[List[Dict]] = None,
    ) -> set:
        return {
            s.get("name") for s in self.index_for(
                owner=owner, active_toolsets=active_toolsets, platform=platform,
                extra_rows=extra_rows,
            )
            if s.get("name")
        }

    @staticmethod
    def _external_row_for(name: str, extra_rows: Optional[List[Dict]]) -> Optional[Dict]:
        for row in extra_rows or []:
            if row.get("source") == "external" and row.get("name") == name:
                return row
        return None

    def _managed_folder_for(self, name: str, owner: Optional[str], local_context: bool) -> Optional[str]:
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk or sk.name != name:
                continue
            if local_context or (sk.owner or "") == (owner or ""):
                return os.path.dirname(path)
        return None

    def references_for_reader(
        self,
        name: str,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
        max_items: int = 20,
        extra_rows: Optional[List[Dict]] = None,
    ) -> List[str]:
        """Return bounded relative reference names for an eligible skill.

        Eligibility still comes from the catalog index; the bundle directory is
        resolved from the live disk state and ownership is re-checked so a
        revoked skill cannot enumerate files through a stale cache entry.
        """
        name = name.strip() if isinstance(name, str) else str(name or "").strip()
        if not name:
            return []
        if name not in self._eligible_reader_names(owner, active_toolsets, platform, extra_rows=extra_rows):
            return []
        ext = self._external_row_for(name, extra_rows)
        if ext is not None:
            from .skill_discovery import external_references
            return external_references(ext.get("origin_path", ""), max_items=max_items)
        try:
            limit = max(0, min(int(max_items), 50))
        except (TypeError, ValueError):
            limit = 20
        if limit == 0:
            return []
        for path in self._iter_skill_files():
            sk = self._read_skill(path)
            if not sk or sk.name != name:
                continue
            if not (not owner and not self.catalog.requires_owner()):
                if (sk.owner or "") != (owner or ""):
                    continue
            base = os.path.realpath(os.path.dirname(path))
            def iter_references():
                for root, dirs, files in os.walk(base, followlinks=False):
                    dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
                    for filename in files:
                        full = os.path.join(root, filename)
                        if not os.path.islink(full):
                            rel = os.path.relpath(full, base).replace(os.sep, "/")
                            if rel != "SKILL.md":
                                yield rel
            try:
                return heapq.nsmallest(limit, iter_references())
            except OSError:
                return []
        return []

    def load_for_reader(
        self,
        name: str,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
        offset: int = 0,
        limit: Optional[int] = None,
        extra_rows: Optional[List[Dict]] = None,
    ) -> Optional[Dict]:
        """Return a bounded procedure body for an eligible skill.

        ``None`` denies ineligible, foreign, or missing bundles. The caller can
        continue with ``offset=next_offset`` when ``truncated`` is true.
        """
        name = name.strip() if isinstance(name, str) else str(name or "").strip()
        if not name:
            return None
        if name not in self._eligible_reader_names(owner, active_toolsets, platform, extra_rows=extra_rows):
            return None
        ext = self._external_row_for(name, extra_rows)
        if ext is not None:
            text = ext.get("_raw_markdown")
            if not isinstance(text, str):
                return None
            page = self._bounded_text(text, offset=offset, limit=limit, name=name)
            page.update({
                "folder": ext.get("origin_path"),
                "read_only": True,
                "source": "external",
                "origin": ext.get("origin"),
                "origin_path": ext.get("origin_path"),
                "references": self.references_for_reader(
                    name, owner=owner, active_toolsets=active_toolsets,
                    platform=platform, extra_rows=extra_rows,
                ),
            })
            return page
        local_context = (not owner and not self.catalog.requires_owner())
        text = self.read_skill_md(name, owner=owner, local_context=local_context)
        if text is None:
            return None
        page = self._bounded_text(text, offset=offset, limit=limit, name=name)
        page.update({
            "folder": self._managed_folder_for(name, owner, local_context),
            "references": self.references_for_reader(
                name, owner=owner, active_toolsets=active_toolsets,
                platform=platform, extra_rows=extra_rows,
            ),
        })
        return page

    def read_reference_for_reader(
        self,
        name: str,
        ref_path: str,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
        offset: int = 0,
        limit: Optional[int] = None,
        extra_rows: Optional[List[Dict]] = None,
    ) -> Optional[Dict]:
        name = name.strip() if isinstance(name, str) else str(name or "").strip()
        ref_path = ref_path.strip() if isinstance(ref_path, str) else str(ref_path or "").strip()
        if not name or not ref_path:
            return None
        if name not in self._eligible_reader_names(owner, active_toolsets, platform, extra_rows=extra_rows):
            return None
        ext = self._external_row_for(name, extra_rows)
        if ext is not None:
            from .skill_discovery import read_external_reference
            text = read_external_reference(ext.get("origin_path", ""), ref_path)
            if text is None:
                return None
            page = self._bounded_text(text, offset=offset, limit=limit, name=name)
            page.update({
                "folder": ext.get("origin_path"),
                "read_only": True,
                "source": "external",
                "origin": ext.get("origin"),
                "origin_path": ext.get("origin_path"),
            })
            return page
        local_context = (not owner and not self.catalog.requires_owner())
        text = self.read_skill_reference(
            name, ref_path, owner=owner, local_context=local_context,
        )
        if text is None:
            return None
        page = self._bounded_text(text, offset=offset, limit=limit, name=name)
        page["folder"] = self._managed_folder_for(name, owner, local_context)
        return page

    def _bounded_text(
        self,
        text: str,
        *,
        offset: int,
        limit: Optional[int],
        name: str,
    ) -> Dict:
        try:
            cap = int(limit) if limit is not None else self.SKILL_READ_MAX_CHARS
        except (TypeError, ValueError):
            cap = self.SKILL_READ_MAX_CHARS
        cap = max(1, min(cap, self.SKILL_READ_MAX_CHARS))
        try:
            offset = max(0, int(offset or 0))
        except (TypeError, ValueError):
            offset = 0
        total = len(text)
        chunk = text[offset:offset + cap]
        next_offset = offset + len(chunk)
        truncated = next_offset < total
        return {
            "name": name,
            "results": chunk,
            "offset": offset,
            "limit": cap,
            "total_chars": total,
            "truncated": truncated,
            "next_offset": next_offset if truncated else None,
        }

    # ----------------------------------------------------------------------
    # Relevance search (kept for the existing /api/skills/search endpoint
    # and the `manage_skills` action="search"). Now operates on the new
    # field set.
    # ----------------------------------------------------------------------

    def get_relevant_skills(
        self,
        query: str,
        skills: Optional[List[Dict]] = None,
        threshold: float = 0.3,
        max_items: int = 5,
        min_confidence: float = 0.0,
        active_toolsets: Optional[List[str]] = None,
        platform: Optional[str] = None,
    ) -> List[Dict]:
        if skills is None:
            skills = self.load()
        if not skills or not query.strip():
            return []
        # Consider published AND draft skills for relevance retrieval.
        # The teacher-escalation loop writes new skills as drafts; the
        # whole point is for the student to find them on the next try
        # without a manual publish click. The UI flags teacher-written
        # entries with a 🎓 badge so users can demote / delete bad
        # ones when they spot them.
        platform = platform or RUNTIME_PLATFORM
        active = set(active_toolsets) if active_toolsets is not None else None
        skills = [s for s in skills if s.get("status") in ("published", "draft")
                  and self._available(s, platform, active)]
        # Confidence gate (used by prompt-injection, NOT by search): a DRAFT
        # skill must clear the bar to be injected. Published skills are already
        # vetted, so they always qualify. Missing confidence = treat as 1.0
        # (legacy skills shouldn't silently vanish). 0 disables the gate.
        if min_confidence > 0:
            def _passes(s):
                if s.get("status") == "published":
                    return True
                # Teacher-escalation drafts are auto-written from a (possibly
                # untrusted) trace and injected as authoritative guidance, so they
                # must EARN injection with an explicit, parseable confidence that
                # clears the bar — fail closed on a missing/garbage value instead
                # of treating it as 1.0. Hand-authored legacy drafts keep the
                # lenient "unset → keep" behavior so they don't silently vanish.
                if s.get("source") == "teacher-escalation":
                    c = s.get("confidence")
                    if c is None:
                        return False
                    return _to_float(c, 0.0) >= min_confidence  # unparseable → fail closed
                c = s.get("confidence")
                if c is None:
                    return True  # unset → don't filter (legacy)
                return _to_float(c, 1.0) >= min_confidence  # unparseable → pass
            skills = [s for s in skills if _passes(s)]
        return self._rank_skills(query, skills, threshold, max_items)

    @staticmethod
    def _rank_skills(query: str, skills: List[Dict], threshold: float, max_items: int) -> List[Dict]:
        needle = query.lower()
        query_tokens = _tokenize(query)
        scored = []
        for sk in skills:
            text = " ".join([
                sk.get("name", ""),
                sk.get("description", ""),
                sk.get("when_to_use", ""),
                " ".join(sk.get("tags", []) or []),
                " ".join(sk.get("procedure", []) or []),
            ])
            score = _jaccard(query_tokens, _tokenize(text))
            for tag in sk.get("tags", []) or []:
                # Match tags as whole tokens, not substrings: `tag in query`
                # boosted e.g. a "ai" tag for any query containing "email".
                tag_tokens = _tokenize(tag)
                if tag_tokens and tag_tokens <= query_tokens:
                    score = max(score, 0.3) * 1.3
            if needle in (sk.get("description") or "").lower():
                score = max(score, 0.6)
            score *= 1.0 + _to_float(sk.get("confidence"), 0.5) * 0.1
            if sk.get("uses", 0) > 0:
                score *= 1.05
            if score >= threshold:
                scored.append((score, sk))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [sk for _, sk in scored[:max_items]]
