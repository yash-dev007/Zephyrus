"""Helpers for resolving runtime paths in source and frozen builds."""

import os
import sys
from pathlib import Path


def get_app_root() -> str:
    """Return the app root directory.

    In normal source runs, this is the repository root. In a frozen Windows
    build, it is the bundle content root (PyInstaller's internal directory)
    so bundled runtime folders like `static/`, `scripts/`, and `data/` stay
    together with the executable payload.
    """
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_default_data_dir() -> str:
    """Return the default path to the data directory.

    In normal runs, this is a 'data' subdirectory under the app root.
    In frozen builds, it is a persistent user directory (~/.zephyrus/data)
    to prevent SQLite databases and other persistent files from being
    written to the ephemeral, temporary extraction bundle directory.
    """
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.expanduser("~"), ".zephyrus", "data")
    return os.path.join(get_app_root(), "data")

def get_zephyrus_home() -> str:
    """Return the per-user Zephyrus config/home directory.

    Uses ``Path.home()`` so the same dot-folder layout works on Linux, macOS,
    and Windows (``HOME`` on POSIX, ``USERPROFILE`` on Windows).
    """
    return str(Path.home() / ".zephyrus")


def get_user_skills_dir() -> str:
    """Return Zephyrus's user-global read-only skills directory."""
    return os.path.join(get_zephyrus_home(), "skills")


def get_agents_skills_dir() -> str:
    """Return the npx/agents user-global skills directory (``~/.agents/skills``)."""
    return str(Path.home() / ".agents" / "skills")


def ensure_user_skills_dir() -> str | None:
    """Create ``~/.zephyrus/skills`` best-effort at startup.

    Never raises: an unwritable home must not prevent startup. ``~/.agents``
    is never created by Zephyrus.
    """
    import logging

    path = get_user_skills_dir()
    try:
        os.makedirs(path, exist_ok=True)
        return path
    except Exception as exc:
        logging.getLogger(__name__).debug(
            "Could not create user skills directory %s: %s", path, exc
        )
        return None
