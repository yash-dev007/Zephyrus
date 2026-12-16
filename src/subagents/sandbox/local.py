"""Local process sandbox.

This provider gives each agent a dedicated workspace, a scrubbed environment,
a new process group, and POSIX resource limits. It is useful for local
development and tests, but it is **not a security boundary**: the process can
still read the host filesystem and reach the network. Use the Docker provider
when isolation matters.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import uuid
from typing import Dict, Optional

try:
    import resource
except ImportError:  # Windows has no POSIX resource module.
    resource = None

from src.subagents.sandbox.base import (
    SandboxHandle,
    SandboxProvider,
    SandboxResult,
    SandboxSpec,
)

_SAFE_ENV_KEYS = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE",
    "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "TERM", "TMPDIR", "TMP", "TEMP",
    "TZ", "PWD", "OLDPWD", "COLUMNS", "LINES", "VIRTUAL_ENV", "CONDA_PREFIX",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PYTHONPATH",
})


def _safe_env(workspace: str) -> Dict[str, str]:
    env = {key: value for key, value in os.environ.items() if key in _SAFE_ENV_KEYS}
    home = os.path.join(workspace, ".home")
    try:
        os.makedirs(home, exist_ok=True)
    except OSError:
        home = workspace
    env.update({
        "TERM": "xterm-256color",
        "COLUMNS": "120",
        "LINES": "40",
        "HOME": home,
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "XDG_CACHE_HOME": os.path.join(home, ".cache"),
    })
    return env


def _limit_resources(limits):
    if resource is None or os.name != "posix":
        return None

    def _apply() -> None:
        if limits.memory_mb:
            value = int(limits.memory_mb) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (value, value))
        if limits.cpus:
            cpu_seconds = max(1, int(limits.timeout_seconds * limits.cpus) + 1)
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        if limits.pids:
            resource.setrlimit(resource.RLIMIT_NPROC, (int(limits.pids), int(limits.pids)))
        if limits.disk_mb:
            value = int(limits.disk_mb) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_FSIZE, (value, value))
    return _apply


def _kill_group(proc) -> None:
    if proc is None or proc.returncode is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except Exception:
            pass


class LocalSandboxProvider(SandboxProvider):
    name = "local"

    @classmethod
    def available(cls) -> bool:
        return True

    async def create(self, spec: SandboxSpec) -> SandboxHandle:
        os.makedirs(spec.workspace, exist_ok=True)
        return SandboxHandle(
            sandbox_id=f"local-{uuid.uuid4().hex[:12]}",
            provider=self.name,
            workspace=spec.workspace,
            status="ready",
            secure=False,
            limits=spec.limits,
        )

    async def exec(self, handle: SandboxHandle, command: str, *, timeout: float) -> SandboxResult:
        return await self._run(handle, shell_command=command, timeout=timeout)

    async def exec_python(self, handle: SandboxHandle, code: str, *, timeout: float) -> SandboxResult:
        interpreter = sys.executable or "python"
        return await self._run(
            handle, argv=[interpreter, "-I", "-c", code], timeout=timeout,
        )

    async def _run(
        self,
        handle: SandboxHandle,
        *,
        timeout: float,
        shell_command: Optional[str] = None,
        argv: Optional[list] = None,
    ) -> SandboxResult:
        env = _safe_env(handle.workspace)
        kwargs = {
            "cwd": handle.workspace,
            "env": env,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
        }
        if os.name == "posix":
            kwargs["start_new_session"] = True
            preexec = _limit_resources(handle.limits)
            if preexec is not None:
                kwargs["preexec_fn"] = preexec
        try:
            if shell_command is not None:
                proc = await asyncio.create_subprocess_shell(shell_command, **kwargs)
            else:
                proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        except Exception as exc:
            return SandboxResult(output="", exit_code=1, error=str(exc))
        handle.process = proc
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
            out = stdout.decode("utf-8", errors="replace").rstrip()
            err = stderr.decode("utf-8", errors="replace").rstrip()
            if err:
                out = (out + "\nSTDERR: " + err).strip() if out else "STDERR: " + err
            return SandboxResult(output=out or "(no output)", exit_code=proc.returncode or 0)
        except asyncio.TimeoutError:
            _kill_group(proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=2)
            except Exception:
                pass
            return SandboxResult(output="", exit_code=124, timed_out=True, error="sandbox command timed out")
        finally:
            handle.process = None

    async def stop(self, handle: SandboxHandle) -> None:
        _kill_group(handle.process)
        handle.process = None
        handle.status = "stopped"

    async def destroy(self, handle: SandboxHandle) -> None:
        await self.stop(handle)
        handle.status = "destroyed"
