"""Provider-neutral sandbox execution for subagents."""

from src.subagents.sandbox.artifacts import ArtifactTransferResult, transfer_artifacts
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
from src.subagents.sandbox.manager import SandboxConfig, SandboxManager, configured_config

__all__ = [
    "ArtifactTransferResult",
    "DockerSandboxProvider",
    "LocalSandboxProvider",
    "SandboxConfig",
    "SandboxError",
    "SandboxHandle",
    "SandboxLimits",
    "SandboxManager",
    "SandboxProvider",
    "SandboxResult",
    "SandboxSpec",
    "SandboxUnavailable",
    "configured_config",
    "transfer_artifacts",
]
