"""Sandbox lifecycle, workspace allocation, and artifact integration."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from typing import Optional

from src.constants import DATA_DIR
from src.host_docker_access import HOST_DOCKER_ACCESS_HINT, running_in_container
from src.settings import get_setting

from src.subagents.sandbox.artifacts import (
    ArtifactTransferResult, transfer_artifacts, verify_staged_files,
)
from src.subagents.sandbox.base import (
    SandboxError,
    SandboxHandle,
    SandboxLimits,
    SandboxProvider,
    SandboxResult,
    SandboxSpec,
    SandboxUnavailable,
)
from src.subagents.sandbox.docker import DockerSandboxProvider
from src.subagents.sandbox.local import LocalSandboxProvider

logger = logging.getLogger(__name__)

_IGNORED_COPY_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    "dist", "build", ".mypy_cache", ".pytest_cache", ".ruff_cache",
})


def _int(name: str, default: int) -> int:
    try:
        return int(get_setting(name, default))
    except (TypeError, ValueError):
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(get_setting(name, default))
    except (TypeError, ValueError):
        return default


def _bool(name: str, default: bool) -> bool:
    value = get_setting(name, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _hash_file(path: str) -> str:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return ""


_DEFAULT_SANDBOX_USER = "65534:65534"


def _sandbox_user() -> str:
    """Return a Docker ``uid:gid`` that works on every host OS.

    Windows has no ``os.getuid``/``os.getgid``. Even on POSIX, mapping the host
    root user (0:0) into the container would defeat the non-root boundary, so
    root falls back to the unprivileged nobody user.
    """
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if getuid is None or getgid is None:
        return _DEFAULT_SANDBOX_USER
    try:
        uid, gid = int(getuid()), int(getgid())
    except Exception:
        return _DEFAULT_SANDBOX_USER
    if uid == 0 or gid == 0:
        return _DEFAULT_SANDBOX_USER
    return f"{uid}:{gid}"


def discard_session_storage(session_id: str) -> None:
    """Remove only a direct session directory under sandbox storage."""
    root = os.path.realpath(os.path.join(DATA_DIR, "subagents", "sandboxes"))
    if not session_id or session_id in (".", "..") or os.path.basename(session_id) != session_id:
        return
    target = os.path.join(root, session_id)
    if os.path.dirname(os.path.realpath(target)) == root and not os.path.islink(target):
        shutil.rmtree(target, ignore_errors=True)


def _is_sandbox_storage_path(path: str) -> bool:
    storage_root = os.path.normcase(
        os.path.realpath(os.path.join(DATA_DIR, "subagents"))
    )
    try:
        real = os.path.normcase(os.path.realpath(path))
        return real == storage_root or real.startswith(storage_root + os.sep)
    except OSError:
        return False


@dataclass
class SandboxConfig:
    enabled: bool = True
    provider: str = "auto"
    require_secure: bool = True
    image: str = "python:3.12-slim"
    entrypoint: str = "sh"
    network: str = "none"
    memory_mb: int = 512
    cpus: float = 1.0
    pids: int = 128
    disk_mb: int = 512
    timeout_seconds: float = 180.0
    max_copy_mb: int = 200
    cleanup_ttl_seconds: int = 3600


def configured_config() -> SandboxConfig:
    return SandboxConfig(
        enabled=_bool("subagents_sandbox_enabled", True),
        provider=str(get_setting("subagents_sandbox_provider", "auto") or "auto").lower(),
        require_secure=_bool("subagents_sandbox_require_secure", True),
        image=str(get_setting("subagents_sandbox_image", "python:3.12-slim") or "python:3.12-slim"),
        entrypoint=str(get_setting("subagents_sandbox_entrypoint", "sh") or "sh"),
        network=str(get_setting("subagents_sandbox_network", "none") or "none").lower(),
        memory_mb=max(64, _int("subagents_sandbox_memory_mb", 512)),
        cpus=max(0.1, _float("subagents_sandbox_cpus", 1.0)),
        pids=max(16, _int("subagents_sandbox_pids", 128)),
        disk_mb=max(64, _int("subagents_sandbox_disk_mb", 512)),
        timeout_seconds=max(5.0, _float("subagents_sandbox_timeout", 180.0)),
        max_copy_mb=max(1, _int("subagents_sandbox_max_copy_mb", 200)),
        cleanup_ttl_seconds=max(60, _int("subagents_sandbox_cleanup_ttl", 3600)),
    )


class SandboxManager:
    def __init__(self, session_id: Optional[str], config: Optional[SandboxConfig] = None):
        self.session_id = session_id or "default"
        self.config = config or configured_config()
        # Reviewing saved files does not require a running container engine.
        self._provider = self._select_provider() if config is not None else None

    @property
    def provider(self) -> SandboxProvider:
        if self._provider is None:
            self._provider = self._select_provider()
        return self._provider

    def _docker_unavailable_hint(self) -> str:
        return f" {HOST_DOCKER_ACCESS_HINT}" if running_in_container() else ""

    def _select_provider(self) -> SandboxProvider:
        name = self.config.provider
        if name == "auto":
            if DockerSandboxProvider.available():
                return DockerSandboxProvider()
            if self.config.require_secure:
                raise SandboxUnavailable(
                    "No secure sandbox provider is available. Install Docker or "
                    "set subagents_sandbox_require_secure=false for local development."
                    + self._docker_unavailable_hint()
                )
            return LocalSandboxProvider()
        if name == "docker":
            if not DockerSandboxProvider.available():
                raise SandboxUnavailable(
                    "Docker sandbox provider is unavailable."
                    + self._docker_unavailable_hint()
                )
            return DockerSandboxProvider()
        if name == "local":
            if self.config.require_secure:
                raise SandboxUnavailable(
                    "The local sandbox is not a security boundary. "
                    "Set subagents_sandbox_require_secure=false to allow it."
                )
            return LocalSandboxProvider()
        raise SandboxUnavailable(f"Unknown sandbox provider: {name}")

    def _limits(self, network: Optional[str] = None) -> SandboxLimits:
        return SandboxLimits(
            memory_mb=self.config.memory_mb,
            cpus=self.config.cpus,
            pids=self.config.pids,
            disk_mb=self.config.disk_mb,
            timeout_seconds=self.config.timeout_seconds,
            network=network or self.config.network,
            user=_sandbox_user(),
        )

    def workspace_for(self, agent_id: str) -> str:
        return os.path.join(
            DATA_DIR, "subagents", "sandboxes", self.session_id, agent_id, "workspace"
        )

    def _copy_project(self, project_workspace: str, sandbox_workspace: str) -> dict:
        if not project_workspace or not os.path.isdir(project_workspace):
            raise SandboxUnavailable("The project workspace is not available.")
        total = 0
        cap = self.config.max_copy_mb * 1024 * 1024
        manifest = {}
        for root, dirs, files in os.walk(project_workspace, followlinks=False):
            dirs[:] = [
                name for name in dirs
                if name not in _IGNORED_COPY_DIRS
                and not os.path.islink(os.path.join(root, name))
                and not _is_sandbox_storage_path(os.path.join(root, name))
            ]
            for name in files:
                source = os.path.join(root, name)
                if os.path.islink(source) or _is_sandbox_storage_path(source):
                    continue
                try:
                    total += os.path.getsize(source)
                except OSError:
                    continue
                if total > cap:
                    raise SandboxUnavailable(
                        f"Project workspace exceeds the sandbox copy limit "
                        f"({self.config.max_copy_mb} MB)."
                    )
                relative = os.path.relpath(source, project_workspace)
                target = os.path.join(sandbox_workspace, relative)
                os.makedirs(os.path.dirname(target) or sandbox_workspace, exist_ok=True)
                try:
                    shutil.copy2(source, target)
                    manifest[relative] = _hash_file(target)
                except OSError:
                    continue
        return manifest

    async def create(
        self,
        agent_id: str,
        project_workspace: str,
        *,
        network: Optional[str] = None,
    ) -> SandboxHandle:
        if not self.config.enabled:
            raise SandboxUnavailable("Sandbox execution is disabled.")
        provider = self.provider
        workspace = self.workspace_for(agent_id)
        if os.path.isdir(workspace):
            shutil.rmtree(workspace, ignore_errors=True)
        os.makedirs(workspace, exist_ok=True)
        try:
            baseline = self._copy_project(project_workspace, workspace)
            spec = SandboxSpec(
                agent_id=agent_id,
                workspace=workspace,
                image=self.config.image,
                entrypoint=self.config.entrypoint,
                limits=self._limits(network),
                env={},
            )
            handle = await provider.create(spec)
            handle.baseline = baseline
            return handle
        except (Exception, asyncio.CancelledError):
            shutil.rmtree(workspace, ignore_errors=True)
            raise

    async def usage(self, handle: SandboxHandle) -> dict:
        """Live CPU/memory/IO for a running sandbox, when the provider can report it."""
        if isinstance(self.provider, DockerSandboxProvider) and handle.container_id:
            binary = shutil.which("docker")
            if not binary:
                return {"available": False, "reason": "docker unavailable"}
            try:
                proc = await asyncio.create_subprocess_exec(
                    binary, "stats", "--no-stream", "--format", "{{json .}}",
                    handle.container_id,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                out, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
                data = json.loads((out or b"{}").decode("utf-8", errors="replace") or "{}")
                return {
                    "available": True,
                    "cpu": data.get("CPUPerc"),
                    "memory": data.get("MemUsage"),
                    "block_io": data.get("BlockIO"),
                    "network": data.get("NetIO"),
                }
            except Exception as exc:
                return {"available": False, "reason": str(exc)[:200]}
        if (
            isinstance(self.provider, LocalSandboxProvider)
            and handle.process is not None
            and handle.process.returncode is None
        ):
            try:
                import psutil
                proc = psutil.Process(handle.process.pid)
                return {
                    "available": True,
                    "cpu": f"{proc.cpu_percent(interval=0.1):.1f}%",
                    "memory": f"{proc.memory_info().rss // (1024 * 1024)} MB",
                }
            except Exception:
                return {"available": False, "reason": "process metrics unavailable"}
        return {"available": False, "reason": "sandbox not running"}

    def _command_timeout(self, timeout: Optional[float]) -> float:
        limit = self.config.timeout_seconds
        return limit if timeout is None else min(limit, timeout)

    async def exec(self, handle: SandboxHandle, command: str, *, timeout: Optional[float] = None) -> SandboxResult:
        return await self.provider.exec(
            handle, command, timeout=self._command_timeout(timeout),
        )

    async def exec_python(self, handle: SandboxHandle, code: str, *, timeout: Optional[float] = None) -> SandboxResult:
        return await self.provider.exec_python(
            handle, code, timeout=self._command_timeout(timeout),
        )

    def _agent_dir(self, agent_id: str) -> str:
        return os.path.join(
            DATA_DIR, "subagents", "sandboxes", self.session_id, agent_id,
        )

    def _baseline_path(self, agent_id: str) -> str:
        return os.path.join(self._agent_dir(agent_id), "baseline.json")

    def _write_baseline(self, agent_id: str, manifest: dict) -> None:
        os.makedirs(self._agent_dir(agent_id), exist_ok=True)
        with open(self._baseline_path(agent_id), "w", encoding="utf-8") as handle:
            json.dump(manifest, handle)

    def _read_baseline(self, agent_id: str) -> dict:
        try:
            with open(self._baseline_path(agent_id), "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _remove_agent_dir(self, agent_id: str) -> None:
        shutil.rmtree(self._agent_dir(agent_id), ignore_errors=True)

    async def stage(
        self,
        handle: SandboxHandle,
        project_workspace: str,
        agent_id: str,
    ) -> ArtifactTransferResult:
        """Compute the changed-file manifest and keep the workspace for review.

        Nothing is copied into the project here. The container is destroyed;
        the workspace and baseline stay until the user integrates or rejects.
        """
        result = transfer_artifacts(
            handle.workspace, project_workspace, apply=False, baseline=handle.baseline,
        )
        try:
            await self.provider.destroy(handle)
        except Exception:
            logger.debug("sandbox destroy during stage failed", exc_info=True)
        try:
            self._write_baseline(agent_id, {
                "baseline": handle.baseline,
                "reviewed": result.hashes,
            })
        except OSError as exc:
            result.error = f"Cannot save review manifest: {exc}"
        handle.status = "staged"
        return result

    def integrate(
        self,
        agent_id: str,
        staging_workspace: str,
        project_workspace: str,
        expected_files=None,
    ) -> ArtifactTransferResult:
        """Apply staged files after the user approves; keep conflicts staged."""
        manifest = self._read_baseline(agent_id)
        reviewed = manifest.get("reviewed")
        baseline = manifest.get("baseline")
        if not isinstance(reviewed, dict) or not isinstance(baseline, dict):
            return ArtifactTransferResult(error="Missing or invalid review manifest")
        if expected_files is None:
            expected_files = reviewed
        # Verify the exact copies we will apply, before touching the project.
        with tempfile.TemporaryDirectory() as verified:
            error = verify_staged_files(staging_workspace, verified, expected_files, reviewed)
            if error:
                return ArtifactTransferResult(error=error)
            result = transfer_artifacts(verified, project_workspace, baseline=baseline)
        if not result.conflicts and not result.error and not result.skipped:
            self._remove_agent_dir(agent_id)
        return result

    def discard(self, agent_id: str) -> None:
        self._remove_agent_dir(agent_id)

    async def destroy(
        self,
        handle: SandboxHandle,
        project_workspace: Optional[str] = None,
        *,
        transfer: bool = True,
        keep_workspace: bool = False,
    ) -> ArtifactTransferResult:
        result = ArtifactTransferResult()
        try:
            if transfer and project_workspace:
                result = transfer_artifacts(
                    handle.workspace, project_workspace, baseline=handle.baseline,
                )
        finally:
            try:
                await self.provider.destroy(handle)
            except Exception:
                logger.debug("sandbox destroy failed", exc_info=True)
            if not keep_workspace and not (result.error or result.skipped or result.conflicts):
                shutil.rmtree(handle.workspace, ignore_errors=True)
        return result

    def cleanup_expired(self, now: Optional[float] = None) -> int:
        """Remove sandbox workspaces older than the configured TTL."""
        root = os.path.join(DATA_DIR, "subagents", "sandboxes", self.session_id)
        if not os.path.isdir(root):
            return 0
        cutoff = (now or time.time()) - self.config.cleanup_ttl_seconds
        removed = 0
        for name in os.listdir(root):
            path = os.path.join(root, name)
            try:
                if os.path.isfile(os.path.join(path, "baseline.json")):
                    continue  # Awaiting an explicit review decision.
                if os.path.getmtime(path) < cutoff:
                    shutil.rmtree(path, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
        return removed

    def snapshot(self) -> dict:
        return {
            "provider": self.provider.name,
            "secure": isinstance(self.provider, DockerSandboxProvider),
            "enabled": self.config.enabled,
            "network": self.config.network,
            "limits": {
                "memory_mb": self.config.memory_mb,
                "cpus": self.config.cpus,
                "pids": self.config.pids,
                "disk_mb": self.config.disk_mb,
                "timeout_seconds": self.config.timeout_seconds,
            },
        }
