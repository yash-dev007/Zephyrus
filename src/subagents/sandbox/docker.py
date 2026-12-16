"""Docker sandbox provider.

The container is the isolation boundary: no network by default, a read-only
root filesystem, a tmpfs ``/tmp``, a single writable bind mount for the agent's
workspace, a non-root user, all capabilities dropped, ``no-new-privileges``,
and CPU/memory/PID limits. The host Docker socket is never mounted.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import uuid
from typing import Optional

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


class DockerSandboxProvider(SandboxProvider):
    name = "docker"

    @classmethod
    def available(cls) -> bool:
        global _AVAILABLE
        if _AVAILABLE is not None:
            return _AVAILABLE
        binary = _docker_bin()
        if not binary:
            _AVAILABLE = False
            return False
        try:
            result = subprocess.run(
                [binary, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True, text=True, timeout=5,
            )
            _AVAILABLE = result.returncode == 0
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
                    f"Sandbox image '{spec.image}' is not available locally."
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
            "-v", f"{os.path.realpath(spec.workspace)}:/workspace:rw",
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
