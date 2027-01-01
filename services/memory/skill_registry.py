"""Thin merged read resolver for managed + enabled global user skills.

Managed ``<data_dir>/skills`` always wins. Only enabled external rows from
``~/.zephyrus/skills`` and ``~/.agents/skills`` are merged for read surfaces;
the existing ranking, eligibility, bounds, and pagination in
:class:`services.memory.skills.SkillsManager` are reused.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, Iterable, List, Optional

from . import skill_discovery as discovery
from .skill_discovery import (
    discover_global_skills,
    load_global_skill_toggles,
    set_global_skill_enabled,
)

logger = logging.getLogger(__name__)


class SkillRegistry:
    def __init__(self, manager, *, state_file: Optional[str] = None):
        self.manager = manager
        self.data_dir = manager.data_dir
        from src.constants import GLOBAL_SKILL_STATE_FILENAME

        self.state_file = state_file or os.path.join(
            self.data_dir, GLOBAL_SKILL_STATE_FILENAME
        )

    # ------------------------------------------------------------------
    # Discovery / feature state
    # ------------------------------------------------------------------

    def feature_enabled(self) -> bool:
        return discovery.global_skills_feature_enabled(self.data_dir)

    def _runtime_platform(self, platform: Optional[str]) -> str:
        if platform:
            return platform
        from .skills import RUNTIME_PLATFORM

        return RUNTIME_PLATFORM

    def _discover(
        self,
        *,
        owner: Optional[str] = None,
        active_toolsets: Optional[Iterable[str]] = None,
        platform: Optional[str] = None,
        apply_eligibility: bool = False,
    ) -> Dict[str, Any]:
        roots = discovery.get_global_skill_roots()
        if not self.feature_enabled():
            return {
                "roots": [
                    {"origin": origin, "path": path, "exists": os.path.isdir(path)}
                    for origin, path in roots
                ],
                "candidates": [],
                "skipped": [],
                "feature_enabled": False,
            }
        managed_rows = self.manager.load(owner=owner)
        managed_map = {
            row.get("name"): row for row in managed_rows if row.get("name")
        }
        toggles = load_global_skill_toggles(self.state_file)
        result = discover_global_skills(
            roots,
            toggles=toggles,
            managed=managed_map,
            active_toolsets=active_toolsets if apply_eligibility else None,
            platform=platform if apply_eligibility else None,
        )
        result["feature_enabled"] = True
        return result

    @staticmethod
    def _public_row(row: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in row.items() if not str(k).startswith("_")}

    def discovery(
        self,
        *,
        owner: Optional[str] = None,
        active_toolsets: Optional[Iterable[str]] = None,
        platform: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Discovery payload for the Skills panel (roots/candidates/skips)."""
        result = self._discover(
            owner=owner,
            active_toolsets=active_toolsets,
            platform=self._runtime_platform(platform),
            apply_eligibility=True,
        )
        result["candidates"] = [
            self._public_row(c) for c in result.get("candidates", [])
        ]
        return result

    def external_rows(
        self,
        *,
        owner: Optional[str] = None,
        active_toolsets: Optional[Iterable[str]] = None,
        platform: Optional[str] = None,
        apply_eligibility: bool = True,
        public: bool = False,
    ) -> List[Dict[str, Any]]:
        result = self._discover(
            owner=owner,
            active_toolsets=active_toolsets,
            platform=platform,
            apply_eligibility=apply_eligibility,
        )
        rows: List[Dict[str, Any]] = []
        for cand in result.get("candidates", []):
            if not cand.get("enabled") or not cand.get("active"):
                continue
            rows.append(self._public_row(cand) if public else cand)
        return rows

    def external_candidate(
        self, name: str, *, owner: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Any valid discovered external candidate (enabled or disabled)."""
        if not self.feature_enabled():
            return None
        result = self._discover(owner=owner, apply_eligibility=False)
        wanted = str(name or "").strip()
        matches = [c for c in result.get("candidates", []) if c.get("name") == wanted]
        if not matches:
            return None
        matches.sort(key=lambda c: (not c.get("enabled"), not c.get("active")))
        return matches[0]

    def find_external_collision(
        self, name: str, *, owner: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        return self.external_candidate(name, owner=owner)

    def preview_external(
        self, name: str, *, origin: Optional[str] = None, owner: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        if not self.feature_enabled():
            return None
        result = self._discover(owner=owner, apply_eligibility=False)
        wanted = str(name or "").strip()
        matches = [
            c for c in result.get("candidates", [])
            if c.get("name") == wanted and (not origin or c.get("origin") == origin)
        ]
        if not matches:
            return None
        matches.sort(key=lambda c: (not c.get("enabled"), not c.get("active")))
        return matches[0]

    def set_enabled(self, origin: str, name: str, enabled: bool) -> Dict[str, bool]:
        return set_global_skill_enabled(
            origin, name, enabled, state_file=self.state_file
        )

    # ------------------------------------------------------------------
    # Merged read API (managed wins; enabled external rows only)
    # ------------------------------------------------------------------

    def merged_load(self, owner: Optional[str] = None) -> List[Dict[str, Any]]:
        managed = self.manager.load(owner=owner)
        external = self.external_rows(
            owner=owner, apply_eligibility=False, public=True
        )
        return list(managed) + external

    def merged_find(
        self, name: str, owner: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        managed = self.manager.find_skill(name, owner=owner)
        if managed is not None:
            return managed
        if not self.feature_enabled():
            return None
        rows = self.external_rows(owner=owner, apply_eligibility=False, public=True)
        return next(
            (r for r in rows if r.get("name") == name or r.get("id") == name),
            None,
        )

    def merged_search(
        self, query: str, owner: Optional[str] = None, *, max_items: int = 10
    ) -> List[Dict[str, Any]]:
        rows = self.merged_load(owner=owner)
        return self.manager.get_relevant_skills(query, rows, max_items=max_items)

    def merged_index(
        self,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[Iterable[str]] = None,
        platform: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        plat = self._runtime_platform(platform)
        managed = self.manager.index_for(
            owner=owner, active_toolsets=active_toolsets, platform=plat
        )
        external = [
            self.manager._index_entry(row)
            for row in self.external_rows(
                owner=owner,
                active_toolsets=active_toolsets,
                platform=plat,
                apply_eligibility=True,
                public=True,
            )
        ]
        combined = list(managed) + external
        combined.sort(key=lambda row: (row.get("category", "general"), row.get("name", "")))
        return combined

    # ------------------------------------------------------------------
    # Raw markdown / references for routes
    # ------------------------------------------------------------------

    def _external_enabled_by_name(
        self, name: str, *, owner: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        if not self.feature_enabled():
            return None
        rows = self.external_rows(owner=owner, apply_eligibility=False)
        return next((r for r in rows if r.get("name") == name), None)

    def read_markdown(
        self,
        name: str,
        owner: Optional[str] = None,
        *,
        local_context: bool = False,
    ) -> Optional[str]:
        managed = self.manager.find_skill(name, owner=owner)
        if managed is not None:
            return self.manager.read_skill_md(
                name, owner=owner, local_context=local_context
            )
        row = self._external_enabled_by_name(name, owner=owner)
        if row is None:
            return None
        return row.get("_raw_markdown")

    def read_reference(
        self,
        name: str,
        ref_path: str,
        owner: Optional[str] = None,
        *,
        local_context: bool = False,
    ) -> Optional[str]:
        if self.manager.find_skill(name, owner=owner) is not None:
            return self.manager.read_skill_reference(
                name, ref_path, owner=owner, local_context=local_context
            )
        row = self._external_enabled_by_name(name, owner=owner)
        if row is None:
            return None
        return discovery.read_external_reference(row.get("origin_path", ""), ref_path)

    # ------------------------------------------------------------------
    # Reader methods (reuse manager eligibility/ranking/bounds)
    # ------------------------------------------------------------------

    def _reader_extra_rows(
        self,
        owner: Optional[str],
        active_toolsets: Optional[Iterable[str]],
        platform: Optional[str],
    ) -> List[Dict[str, Any]]:
        return self.external_rows(
            owner=owner,
            active_toolsets=active_toolsets,
            platform=self._runtime_platform(platform),
            apply_eligibility=True,
            public=False,
        )

    def search_for_reader(
        self,
        query: str = "",
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[Iterable[str]] = None,
        platform: Optional[str] = None,
        max_items: int = 6,
    ) -> List[Dict[str, Any]]:
        plat = self._runtime_platform(platform)
        extra = self._reader_extra_rows(owner, active_toolsets, plat)
        return self.manager.search_for_reader(
            query,
            owner=owner,
            active_toolsets=active_toolsets,
            platform=plat,
            max_items=max_items,
            extra_rows=extra,
        )

    def load_for_reader(
        self,
        name: str,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[Iterable[str]] = None,
        platform: Optional[str] = None,
        offset: int = 0,
        limit: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        plat = self._runtime_platform(platform)
        extra = self._reader_extra_rows(owner, active_toolsets, plat)
        return self.manager.load_for_reader(
            name,
            owner=owner,
            active_toolsets=active_toolsets,
            platform=plat,
            offset=offset,
            limit=limit,
            extra_rows=extra,
        )

    def read_reference_for_reader(
        self,
        name: str,
        ref_path: str,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[Iterable[str]] = None,
        platform: Optional[str] = None,
        offset: int = 0,
        limit: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        plat = self._runtime_platform(platform)
        extra = self._reader_extra_rows(owner, active_toolsets, plat)
        return self.manager.read_reference_for_reader(
            name,
            ref_path,
            owner=owner,
            active_toolsets=active_toolsets,
            platform=plat,
            offset=offset,
            limit=limit,
            extra_rows=extra,
        )

    def references_for_reader(
        self,
        name: str,
        owner: Optional[str] = None,
        *,
        active_toolsets: Optional[Iterable[str]] = None,
        platform: Optional[str] = None,
        max_items: int = 20,
    ) -> List[str]:
        plat = self._runtime_platform(platform)
        extra = self._reader_extra_rows(owner, active_toolsets, plat)
        return self.manager.references_for_reader(
            name,
            owner=owner,
            active_toolsets=active_toolsets,
            platform=plat,
            max_items=max_items,
            extra_rows=extra,
        )
