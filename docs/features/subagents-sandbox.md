# Subagent sandbox execution

**What this covers:** the sandbox provider interface, Docker isolation boundary, local provider, workspace and artifact flow, and fail-closed behavior.
**Who it is for:** developers changing subagent execution and operators verifying isolation.

Coding, testing, and debugging subagents run inside a disposable sandbox. The
orchestrator never hands a shell-capable agent the host workspace directly.

## Components

| Component | File | Responsibility |
| --- | --- | --- |
| Provider interface | `src/subagents/sandbox/base.py` | `SandboxProvider`, `SandboxSpec`, `SandboxHandle`, `SandboxResult`, limits |
| Docker provider | `src/subagents/sandbox/docker.py` | Real container isolation (default when Docker is available) |
| Local provider | `src/subagents/sandbox/local.py` | Process sandbox for local development; **not a security boundary** |
| Sandbox manager | `src/subagents/sandbox/manager.py` | Provider selection, workspace allocation, lifecycle, cleanup |
| Artifact transfer | `src/subagents/sandbox/artifacts.py` | Validated copy of changed files back to the project |

The provider interface is deliberately small (`create`, `exec`, `stop`,
`destroy`, `snapshot`). E2B and Daytona adapters can implement the same
interface without touching the orchestrator.

## Isolation boundary (Docker)

The Docker provider starts a container with:

- `--network none` by default (no egress; `egress` is opt-in and unrestricted;
  `allowlist` fails closed until a proxy is configured).
- `--read-only` root filesystem.
- `--tmpfs /tmp:rw,noexec,nosuid,size=<disk>m`.
- One writable bind mount: the agent's dedicated workspace at `/workspace`.
- `--user <host uid>:<host gid>` (non-root inside the container).
- `--cap-drop ALL` and `--security-opt no-new-privileges`.
- `--memory`, `--memory-swap`, `--cpus`, `--pids-limit`, `--ulimit nofile`.
- No host environment variables; only an explicit allowlist (empty by default).
- No Docker socket, no host home, no host `/etc`, no other agent's workspace.

The host Docker daemon is trusted. A container escape via a kernel or Docker
vulnerability is out of scope for this layer.

### Verified by `tests/uncategorized/test_subagents_sandbox.py`

The Docker test runs inside the container and asserts:

- `id -u` is the host non-root UID.
- `cat /etc/shadow` fails.
- `touch /etc/pwned` fails (read-only root).
- `touch /workspace/ok.txt` succeeds (workspace is writable).
- `printenv ADVERSARIAL_SANDBOX_SECRET` does not contain the host secret.
- `urllib.request.urlopen("http://example.com")` fails (network none).
- `network="allowlist"` raises `SandboxUnavailable` before a container starts.

## Local provider

The local provider gives each agent a dedicated workspace, a scrubbed
environment, a new process group, and `RLIMIT_AS` / `RLIMIT_CPU` /
`RLIMIT_NPROC` / `RLIMIT_FSIZE`. It does **not** isolate the filesystem or
network. It is only allowed when `subagents_sandbox_require_secure=false`, and
the agent record reports `sandbox_provider="local"` / `secure=false`.

## Workspace and artifact flow

1. The manager copies the project workspace into
   `data/subagents/sandboxes/<session>/<agent>/workspace` (ignoring `.git`,
   `node_modules`, caches, and symlinks; capped by
   `subagents_sandbox_max_copy_mb`).
2. The agent's file tools and shell operate on that copy.
3. On completion the manager transfers changed regular files back:
   - symlinks, `.git`, `.env`, credentials, and paths outside the project are
     rejected;
   - files larger than 5 MB or a 50 MB total are skipped;
   - a baseline manifest captured at sandbox creation is compared with the
     project. If the user changed a file during the run, the sandbox version is
     **not** copied; it is reported as a conflict.
4. The sandbox container and workspace are destroyed.

The agent record exposes `sandbox_id`, `sandbox_provider`, `sandbox_status`,
`artifacts` (files, skipped, conflicts, bytes), `files_modified` (verified
transfers), and `claimed_files` (model claims, unverified).

## Fail-closed behaviour

- A coding/testing/debugging agent with no secure provider fails with
  `sandbox unavailable` when `subagents_sandbox_require_secure=true`.
- Default Docker Compose does not mount the host Docker socket, so the Docker
  sandbox provider is unavailable inside that container. Enable
  `docker/host-docker.yml` (see [Deployment](../operations/deployment.md)) or
  run Zephyrus natively. Setting `subagents_sandbox_require_secure=false`
  allows the local provider for development only; it is not a security boundary.
- An unknown network policy fails before the container starts.
- A sandbox creation error fails the agent; it never falls back to host
  execution.
- Read-only research/review agents do not need a sandbox and use the host
  workspace read-only.

## Settings

| Setting | Default |
| --- | --- |
| `subagents_sandbox_enabled` | true |
| `subagents_sandbox_provider` | `auto` (Docker if available, else local) |
| `subagents_sandbox_require_secure` | true |
| `subagents_sandbox_image` | `python:3.12-slim` |
| `subagents_sandbox_entrypoint` | `sh` |
| `subagents_sandbox_network` | `none` |
| `subagents_sandbox_memory_mb` | 512 |
| `subagents_sandbox_cpus` | 1.0 |
| `subagents_sandbox_pids` | 128 |
| `subagents_sandbox_disk_mb` | 512 |
| `subagents_sandbox_timeout` | 180 |
| `subagents_sandbox_max_copy_mb` | 200 |
| `subagents_sandbox_cleanup_ttl` | 3600 |

## Limitations

- The workspace bind mount is not disk-quota capped; `disk_mb` caps `/tmp`.
  Use a filesystem quota or a tmpfs workspace for a hard workspace cap.
- The project copy is capped by `max_copy_mb`; very large repositories fail
  closed rather than silently running on a partial copy.
- E2B and Daytona are interface-compatible but not implemented; configuring
  them raises `SandboxUnavailable`.
- The local provider is not a security boundary.
- The Docker daemon and host kernel are trusted.
