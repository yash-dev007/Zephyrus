"""Docker sandbox provider.

The container is the isolation boundary: no network by default, a read-only
root filesystem, a tmpfs ``/tmp``, a single writable bind mount for the agent's
workspace, a non-root user, all capabilities dropped, ``no-new-privileges``,
and CPU/memory/PID limits. The host Docker socket is never mounted.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import uuid
from typing import Optional

from src.constants import DATA_DIR
from src.host_docker_access import local_docker_available, running_in_container
from src.subagents.sandbox.base import (
    SandboxError,
    SandboxHandle,
    SandboxProvider,
    SandboxResult,
    SandboxSpec,
    SandboxUnavailable,
)

_AVAILABLE: Optional[bool] = None


def _docker_bin() -> Optional[str]:
    return shutil.which("docker")


def _host_workspace_path(workspace: str) -> str:
    """Translate a workspace under DATA_DIR to its host path when running in Docker."""
    if not running_in_container():
        return workspace
    real_workspace = os.path.realpath(workspace)
    real_data = os.path.realpath(DATA_DIR)
    if not (real_workspace == real_data or real_workspace.startswith(real_data + os.sep)):
        raise SandboxUnavailable(
            f"Sandbox workspace '{workspace}' is outside the host-mounted data directory."
        )
    binary = _docker_bin()
    if not binary:
        raise SandboxUnavailable(
            "Cannot translate the sandbox workspace path without the Docker CLI."
        )
    try:
        result = subprocess.run(
            [binary, "inspect", "--format", "{{json .Mounts}}", socket.gethostname()],
            capture_output=True, text=True, timeout=5,
        )
    except Exception as exc:
        raise SandboxUnavailable(
            f"Could not inspect the Zephyrus container mounts: {exc}"
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:200]
        raise SandboxUnavailable(
            "Could not determine the host path for the sandbox workspace"
            + (f": {detail}" if detail else ".")
        )
    try:
        mounts = json.loads((result.stdout or "") or "[]")
    except (TypeError, ValueError) as exc:
        raise SandboxUnavailable("Docker returned invalid container mount data.") from exc
    if not isinstance(mounts, list):
        raise SandboxUnavailable("Docker returned invalid container mount data.")
    best_dest = None
    best_source = None
    for mount in mounts:
        if not isinstance(mount, dict):
            continue
        dest = os.path.normpath(str(mount.get("Destination") or ""))
        source = str(mount.get("Source") or "")
        if dest == "." or not source:
            continue
        if dest != "/" and real_data != dest and not real_data.startswith(dest + os.sep):
            continue
        if best_dest is None or len(dest) > len(best_dest):
            best_dest = dest
            best_source = source
    if best_dest is None or best_source is None:
        raise SandboxUnavailable(
            "Sandbox workspace is not on a host-mounted data directory; "
            "mount the Zephyrus data directory as a Docker bind mount or volume."
        )
    return os.path.join(best_source, os.path.relpath(real_workspace, best_dest))


class DockerSandboxProvider(SandboxProvider):
    name = "docker"

    @classmethod
    def available(cls) -> bool:
        global _AVAILABLE
        if _AVAILABLE is not None:
            return _AVAILABLE
        binary = _docker_bin()
        if not binary or not local_docker_available(cli_available=True):
            _AVAILABLE = False
            return False
        try:
            result = subprocess.run(
                [binary, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True, text=True, timeout=5,
            )
            # Some Docker CLIs exit 0 even when the daemon is unreachable; require
            # an actual server version so an unreachable daemon is not misreported
            # as a missing sandbox image.
            _AVAILABLE = result.returncode == 0 and bool((result.stdout or "").strip())
        except Exception:
            _AVAILABLE = False
        return _AVAILABLE

    def _network_args(self, network: str) -> list:
        if network == "none":
            return ["--network", "none"]
        if network == "egress":
            # Bridge networking is not an allowlist. It is opt-in and the
            # caller is warned that egress is unrestricted.
            return ["--network", "bridge"]
        raise SandboxUnavailable(
            f"Network policy '{network}' is not implemented; refusing to start."
        )

    async def create(self, spec: SandboxSpec) -> SandboxHandle:
        binary = _docker_bin()
        if not binary:
            raise SandboxUnavailable("Docker is not installed.")
        if not self.available():
            raise SandboxUnavailable("Docker daemon is not reachable.")
        try:
            inspect = await asyncio.create_subprocess_exec(
                binary, "image", "inspect", spec.image,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            if await inspect.wait() != 0:
                raise SandboxUnavailable(
                    f"Sandbox image '{spec.image}' is not available locally. "
                    f"Pull it with `docker pull {spec.image}` or update subagents_sandbox_image."
                )
        except SandboxUnavailable:
            raise
        except Exception as exc:
            raise SandboxUnavailable(f"Could not inspect sandbox image: {exc}")

        os.makedirs(spec.workspace, exist_ok=True)
        name = f"zephyrus-sandbox-{uuid.uuid4().hex[:12]}"
        limits = spec.limits
        entrypoint = spec.entrypoint or "sh"
        args = [
            binary, "run", "-d", "--rm",
            "--name", name,
            *self._network_args(limits.network),
            "--read-only",
            "--tmpfs", f"/tmp:rw,noexec,nosuid,size={int(limits.disk_mb)}m",
            "--user", limits.user,
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--memory", f"{int(limits.memory_mb)}m",
            "--memory-swap", f"{int(limits.memory_mb)}m",
            "--cpus", str(limits.cpus),
            "--pids-limit", str(int(limits.pids)),
            "--ulimit", "nofile=256:256",
            "-v", f"{_host_workspace_path(os.path.realpath(spec.workspace))}:/workspace:rw",
            "-w", "/workspace",
            "--label", "zephyrus.sandbox=1",
            "--entrypoint", entrypoint,
        ]
        for key, value in (spec.env or {}).items():
            args.extend(["-e", f"{key}={value}"])
        args.extend([spec.image, "-c", "while true; do sleep 3600; done"])

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
        except asyncio.TimeoutError:
            raise SandboxUnavailable("Docker sandbox creation timed out.")
        except Exception as exc:
            raise SandboxError(f"Docker sandbox creation failed: {exc}")
        if proc.returncode != 0:
            detail = (stderr or stdout or b"").decode("utf-8", errors="replace")[:500]
            raise SandboxError(f"Docker sandbox creation failed: {detail}")
        container_id = (stdout or b"").decode("utf-8", errors="replace").strip()
        if not container_id:
            raise SandboxError("Docker did not return a container id.")
        return SandboxHandle(
            sandbox_id=name,
            provider=self.name,
            workspace=spec.workspace,
            container_id=container_id,
            status="ready",
            secure=True,
            limits=limits,
            mount_path="/workspace",
        )

    async def exec(self, handle: SandboxHandle, command: str, *, timeout: float) -> SandboxResult:
        binary = _docker_bin()
        if not binary or not handle.container_id:
            return SandboxResult(output="", exit_code=1, error="sandbox is not running")
        return await self._exec_argv(
            handle, binary, "sh", "-c", command, timeout=timeout,
        )

    async def exec_python(self, handle: SandboxHandle, code: str, *, timeout: float) -> SandboxResult:
        binary = _docker_bin()
        if not binary or not handle.container_id:
            return SandboxResult(output="", exit_code=1, error="sandbox is not running")
        return await self._exec_argv(
            handle, binary, "python", "-c", code, timeout=timeout,
        )

    async def _exec_argv(
        self, handle: SandboxHandle, binary: str, *command: str, timeout: float,
    ) -> SandboxResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                binary, "exec", "-i", handle.container_id, *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as exc:
            return SandboxResult(output="", exit_code=1, error=str(exc))
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            out = stdout.decode("utf-8", errors="replace").rstrip()
            err = stderr.decode("utf-8", errors="replace").rstrip()
            if err:
                out = (out + "\nSTDERR: " + err).strip() if out else "STDERR: " + err
            return SandboxResult(output=out or "(no output)", exit_code=proc.returncode or 0)
        except asyncio.TimeoutError:
            # Kill the container: a docker exec cannot reliably kill the
            # process it started, and the agent is done with this sandbox.
            await self._kill(handle)
            return SandboxResult(output="", exit_code=124, timed_out=True, error="sandbox command timed out")

    async def _kill(self, handle: SandboxHandle) -> None:
        binary = _docker_bin()
        if not binary or not handle.container_id:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                binary, "kill", handle.container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=10)
        except Exception:
            pass

    async def stop(self, handle: SandboxHandle) -> None:
        binary = _docker_bin()
        if not binary or not handle.container_id:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                binary, "stop", "-t", "1", handle.container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=15)
        except Exception:
            await self._kill(handle)
        handle.status = "stopped"

    async def destroy(self, handle: SandboxHandle) -> None:
        binary = _docker_bin()
        if not binary or not handle.container_id:
            return
        try:
            proc = await asyncio.create_subprocess_exec(
                binary, "rm", "-f", handle.container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=15)
        except Exception:
            pass
        handle.status = "destroyed"
