"""Temporary rollout switch for the read-only skill loader and bounded catalogue.

Release 2 ships behind this switch so the previous rendering and tool selection
can be restored together if the paired task evaluation regresses. It must stay
off by default until that evaluation passes.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping

logger = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on", "enabled"}
_FALSE = {"0", "false", "no", "off", "disabled", ""}


def _flag(value: object) -> bool | None:
    """Recognized deployment and persisted flag values; None means invalid."""
    normalized = str(value).strip().lower()
    if normalized in _TRUE:
        return True
    if normalized in _FALSE:
        return False
    return None


def skill_reader_enabled() -> bool:
    """Return True when the bounded suggestions + read-only loader are enabled.

    Precedence: explicit env override, then the persisted setting, then off.
    """
    env = os.environ.get("ZEPHYRUS_SKILL_READER")
    if env is not None:
        override = _flag(env)
        if override is not None:
            return override
    try:
        from src.settings import get_setting

        return _flag(get_setting("skill_reader_enabled", False)) is True
    except Exception:
        return False


def skill_reader_available(owner, disabled_tools=()) -> bool:
    """Apply the deployment, per-turn and per-user gates in that order."""
    if not skill_reader_enabled():
        return False
    if isinstance(disabled_tools, str):
        disabled_tools = (disabled_tools,)
    disabled = frozenset(disabled_tools or ())
    if "skill" in disabled:
        return False
    try:
        if "manage_skills" in disabled:
            from src.tool_security import PLAN_MODE_MARKER
            if PLAN_MODE_MARKER not in disabled:
                return False
        from routes.prefs_routes import _load_for_user
        prefs = _load_for_user(owner)
    except Exception:
        logger.warning("Could not determine skill reader availability", exc_info=True)
        return False
    if prefs is None:
        return True
    return isinstance(prefs, Mapping) and _flag(prefs.get("skills_enabled", True)) is True
