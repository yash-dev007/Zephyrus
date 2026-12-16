"""Controlled artifact transfer from a sandbox workspace to the project.

Only regular files that changed inside the sandbox are copied. Symlinks,
sensitive paths, and files outside the project root are rejected. The caller
gets a manifest so the orchestrator can report exactly what was integrated.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass, field
from typing import List, Optional

_IGNORED_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".mypy_cache", ".pytest_cache", ".ruff_cache",
})
_SENSITIVE_NAMES = frozenset({
    ".env", ".netrc", ".git-credentials", "id_rsa", "id_ed25519",
    "authorized_keys", "known_hosts",
})
_MAX_FILE_BYTES = 5 * 1024 * 1024
_MAX_TOTAL_BYTES = 50 * 1024 * 1024


@dataclass
class ArtifactTransferResult:
    files: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)
    bytes_copied: int = 0
    error: str = ""
    hashes: dict[str, str] = field(default_factory=dict)

    def snapshot(self) -> dict:
        return {
            "files": list(self.files),
            "skipped": list(self.skipped),
            "conflicts": list(self.conflicts),
            "bytes_copied": self.bytes_copied,
            "error": self.error,
        }


def _hash(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as handle:
            digest = hashlib.sha256()
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
            return digest.hexdigest()
    except OSError:
        return None


def _inside(root: str, path: str) -> bool:
    try:
        root_real = os.path.realpath(root)
        path_real = os.path.realpath(path)
        return os.path.commonpath([root_real, path_real]) == root_real
    except (ValueError, OSError):
        return False


def _is_sensitive(relative: str) -> bool:
    parts = [part.casefold() for part in relative.split(os.sep)]
    if any(part in _IGNORED_DIRS for part in parts):
        return True
    return bool(parts) and parts[-1] in _SENSITIVE_NAMES


def verify_staged_files(workspace: str, destination: str, paths, reviewed: dict) -> str:
    """Freeze approved content in a private directory, returning any review error."""
    total = 0
    for relative in paths:
        source = os.path.join(workspace, relative)
        target = os.path.join(destination, relative)
        if relative not in reviewed or not _inside(destination, target):
            return f"Unreviewed file: {relative}"
        if not _inside(workspace, source) or not os.path.isfile(source) or os.path.islink(source):
            return f"Staged file unavailable: {relative}"
        try:
            with open(source, "rb") as handle:
                data = handle.read(_MAX_FILE_BYTES + 1)
            total += len(data)
            if len(data) > _MAX_FILE_BYTES or total > _MAX_TOTAL_BYTES:
                return f"Staged file exceeds transfer limits: {relative}"
            if hashlib.sha256(data).hexdigest() != reviewed[relative]:
                return f"Staged file changed: {relative}"
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "xb") as handle:
                handle.write(data)
            shutil.copystat(source, target)
        except OSError as exc:
            return f"Staged file unavailable: {relative}: {exc}"
    return ""


def transfer_artifacts(
    sandbox_workspace: str,
    project_workspace: str,
    *,
    apply: bool = True,
    baseline: Optional[dict] = None,
) -> ArtifactTransferResult:
    """Copy changed regular files from the sandbox to the project.

    ``baseline`` is the project manifest captured when the sandbox was
    created. If a project file changed since then, the sandbox version is not
    copied: it is reported as a conflict so a user edit is never overwritten.
    """
    result = ArtifactTransferResult()
    if not sandbox_workspace or not project_workspace:
        result.error = "missing workspace"
        return result
    if not os.path.isdir(sandbox_workspace) or not os.path.isdir(project_workspace):
        result.error = "workspace is not a directory"
        return result

    total = 0
    for root, dirs, files in os.walk(sandbox_workspace, followlinks=False):
        dirs[:] = [
            name for name in dirs
            if name not in _IGNORED_DIRS
            and not os.path.islink(os.path.join(root, name))
        ]
        for name in files:
            source = os.path.join(root, name)
            if os.path.islink(source) or not os.path.isfile(source):
                result.skipped.append(os.path.relpath(source, sandbox_workspace))
                continue
            relative = os.path.relpath(source, sandbox_workspace)
            # A user edit to an untouched file is not an agent change.
            digest = _hash(source)
            if digest is None:
                result.skipped.append(relative)
                continue
            if baseline is not None and digest == baseline.get(relative):
                continue
            if _is_sensitive(relative):
                result.skipped.append(relative)
                continue
            target = os.path.join(project_workspace, relative)
            if not _inside(project_workspace, target):
                result.skipped.append(relative)
                continue
            try:
                size = os.path.getsize(source)
            except OSError:
                result.skipped.append(relative)
                continue
            if size > _MAX_FILE_BYTES or total + size > _MAX_TOTAL_BYTES:
                result.skipped.append(relative)
                continue
            if os.path.exists(target) and digest == _hash(target):
                continue
            result.hashes[relative] = digest
            if baseline is not None:
                expected = baseline.get(relative)
                current = _hash(target) if os.path.exists(target) else None
                if current != expected:
                    # The project changed (or appeared/disappeared) after the
                    # sandbox snapshot. Never overwrite a user edit.
                    result.conflicts.append(relative)
                    continue
            if apply:
                try:
                    os.makedirs(os.path.dirname(target) or project_workspace, exist_ok=True)
                    shutil.copy2(source, target)
                except OSError as exc:
                    result.skipped.append(f"{relative}: {exc}")
                    continue
            result.files.append(relative)
            total += size
    result.bytes_copied = total
    return result
