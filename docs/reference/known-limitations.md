# Known limitations

**What this covers:** acknowledged gaps, risks, and unfinished areas in the current tree.
**Who it is for:** users planning deployments and contributors choosing work.

This page collects limitations from the [threat model](../security/threat-model.md), code comments, and the current module inventory. Items marked **Needs verification** should be confirmed against the current code before relying on them.

## Security and isolation

- **No shell/filesystem sandbox by default.** Agent `bash` and file tools run as the app process user with no network egress filtering or filesystem confinement. Use a dedicated restricted OS account for untrusted projects, or the opt-in container execution (`ZEPHYRUS_AGENT_CONTAINER_IMAGE`) / subagent sandbox.
- **Host Docker access is high-trust.** The `docker/host-docker.yml` overlay mounts the Docker socket and can grant broad control over the host daemon.
- **Prompt injection is mitigated, not eliminated.** Untrusted content is wrapped as data, but a shell-enabled admin session can still be influenced by malicious content.
- **SSRF via `/api/v1/chat` `base_url`.** The [threat model](../security/threat-model.md) notes a chat-scoped API token can supply an arbitrary `base_url`; PR #1039 is referenced as a fix. **Needs verification** for the current tree.
- **Search compatibility shims.** `src/search/*.py` are compatibility shims to `services/search`; keep them as shims rather than reintroducing duplicate implementations.
- **Single-process assumptions.** Subagents and some caches are in-memory and not multi-worker safe. Run a single uvicorn worker.

## Features and behavior

- **Email is not present in the current tree.** There are no `routes/email*` or `src/*email*` modules; older docs and data directories mention email. Treat email as removed/legacy unless you add it.
- **Docker worktrees are disabled.** Docker supports Changes on the mounted project, but creating linked worktrees is disabled there.
- **Subagents are off by default.** Enable them in Admin -> Features; coding/testing/debugging agents need a secure sandbox provider (Docker) or they fail closed.
- **Local subagent provider is not a security boundary.** It is only allowed when `subagents_sandbox_require_secure=false`.
- **Cookbook GPU serving depends on host setup.** GPU passthrough is not the same as CUDA/ROCm userspace or an inference engine build; install engines via Cookbook -> Dependencies.
- **Docker on Apple Silicon cannot use Metal.** Run natively for GPU-accelerated Cookbook.
- **Docker ChromaDB volume is outside `./data`.** `zephyrus-backup` does not capture it; back it up separately.
- **Optional dependencies unlock features.** PDF form/viewer tools need `PyMuPDF` (AGPL); Office/EPUB extraction needs `markitdown`; DuckDuckGo library search needs `ddgs`.
- **Open registration and demo users.** Disable open signup and remove demo/test users on serious deployments.
- **No public share links.** `/share` is intentionally absent.
- **No undo journal.** `/undo` is intentionally absent.
- **No first-class subagent registry command.** `/agents` is intentionally absent; use the Agents panel.
- **No hook management API.** `/hooks` is intentionally absent.

## Frontend and UX

- **Large legacy files.** `static/style.css` and `static/app.js` are large and hard to navigate; frontend modularization is ongoing.
- **No build step.** Raw ES modules are served directly; update `static/sw.js` cache version when cached assets change.
- **Single theme.** Zephyrus has one Ice/Arctic theme; there is no theme switcher.
- **Browser tests may skip.** Some browser E2E tests skip when Chromium is unavailable.

## Testing and environment

- **Tests may require optional packages.** Use the project virtualenv; the system Python may lack pinned dependencies.
- **Live checks are opt-in.** Search/model/Docker checks require credentials or services and are not part of the default offline suite.
- **Windows is not actively tested by all contributors.** Docker on Linux or a Linux/macOS manual install is the safer path for some workflows.
- **Existing suite failures.** Some reports mention pre-existing failures in specific test files; verify against the current tree before attributing a failure to your change.

## Documentation

- **Historical reports may be stale.** `docs/reports/runtime-inventory-2026-06.md` is a historical snapshot; counts and module lists have drifted.
- **Some behavior needs verification.** Items marked **Needs verification** in this documentation set should be confirmed in code before relying on them.

## Needs verification

These items were not confirmed against a running instance or current code path during this documentation pass:

- Whether the `/api/v1/chat` `base_url` SSRF fix referenced in the [threat model](../security/threat-model.md) (PR #1039) is present in the current tree.
- Exact payload fields for every SSE event beyond the emitters inspected in `routes/chat_routes.py`, `src/agent_loop.py`, `src/agent/round_stream.py`, `routes/research/research_routes.py`, and `routes/shell_routes.py`.
- Live behavior of optional integrations that require external services (Codex/Claude bundles, Copilot/ChatGPT subscription flows, CardDAV/CalDAV servers, Bitwarden CLI, remote Cookbook servers, GPU passthrough).
- Whether any legacy email data or routes remain outside the files searched in this pass.
- Docker Compose and native install commands were not re-run during this documentation pass; they are documented from the repository configuration and existing setup notes.

## Related pages

- [Security](../security/README.md)
- [Threat model](../security/threat-model.md)
- [Troubleshooting](troubleshooting.md)
- [FAQ](faq.md)
