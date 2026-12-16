"""Provider-neutral sandbox interface.

A sandbox is a disposable execution environment for one subagent. Providers
implement the same lifecycle so the orchestrator never depends on Docker,
E2B, Daytona, or a local process directly.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from typing import Dict, Optional


class SandboxError(RuntimeError):
    """A sandbox operation failed."""


class SandboxUnavailable(SandboxError):
    """The requested provider or policy cannot be satisfied (fail closed)."""


@dataclass(frozen=True)
class SandboxLimits:
    memory_mb: int = 512
    cpus: float = 1.0
    pids: int = 128
    disk_mb: int = 512
    timeout_seconds: float = 180.0
    network: str = "none"  # none | egress | allowlist
    read_only_root: bool = True
    user: str = "65534:65534"


@dataclass
class SandboxSpec:
    agent_id: str
    workspace: str
    image: str = "python:3.12-slim"
    entrypoint: Optional[str] = None
    limits: SandboxLimits = field(default_factory=SandboxLimits)
    env: Dict[str, str] = field(default_factory=dict)


@dataclass
class SandboxHandle:
    sandbox_id: str
    provider: str
    workspace: str
    container_id: Optional[str] = None
    process: object = None
    status: str = "created"
    secure: bool = False
    limits: Optional[SandboxLimits] = None
    baseline: Dict[str, str] = field(default_factory=dict)
    # Path the workspace is mounted at inside the sandbox. Empty means the
    # sandbox sees the host path directly (local provider).
    mount_path: str = ""

    def snapshot(self) -> dict:
        return {
            "sandbox_id": self.sandbox_id,
            "provider": self.provider,
            "workspace": self.workspace,
            "mount_path": self.mount_path,
            "container_id": self.container_id,
            "status": self.status,
            "secure": self.secure,
            "limits": {
                "memory_mb": self.limits.memory_mb,
                "cpus": self.limits.cpus,
                "pids": self.limits.pids,
                "disk_mb": self.limits.disk_mb,
                "timeout_seconds": self.limits.timeout_seconds,
                "network": self.limits.network,
            } if self.limits else None,
        }


@dataclass
class SandboxResult:
    output: str
    exit_code: int
    timed_out: bool = False
    error: str = ""


class SandboxProvider(abc.ABC):
    name: str = "base"

    @classmethod
    @abc.abstractmethod
    def available(cls) -> bool:
        """Return True when this provider can be used on this host."""

    @abc.abstractmethod
    async def create(self, spec: SandboxSpec) -> SandboxHandle:
        """Provision the sandbox and return its handle."""

    @abc.abstractmethod
    async def exec(self, handle: SandboxHandle, command: str, *, timeout: float) -> SandboxResult:
        """Run one command inside the sandbox."""

    async def exec_python(self, handle: SandboxHandle, code: str, *, timeout: float) -> SandboxResult:
        """Run Python code with a Python interpreter, not the shell."""
        import shlex
        return await self.exec(handle, f"python -c {shlex.quote(code)}", timeout=timeout)

    @abc.abstractmethod
    async def stop(self, handle: SandboxHandle) -> None:
        """Stop the sandbox's running processes without deleting its files."""

    @abc.abstractmethod
    async def destroy(self, handle: SandboxHandle) -> None:
        """Stop and remove the sandbox and its runtime resources."""

    def snapshot(self, handle: SandboxHandle) -> dict:
        return handle.snapshot()
