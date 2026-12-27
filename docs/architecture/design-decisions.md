# Design decisions

**What this covers:** the main architectural choices in Zephyrus and the reasons recorded in code comments, docs, and configuration.
**Who it is for:** contributors who need to understand why the code is shaped this way before changing it.

## Single FastAPI process with a no-build frontend

**Decision:** one FastAPI app serves the API and static files; the frontend is native ES modules in `static/` with no bundler.

**Why:** the project favors direct, inspectable files over a build pipeline. `app.py` mounts `static/` with revalidation for `.js`, `.css`, and `.html` so raw modules do not stay stale after a deploy. The service worker cache version must be bumped when cached assets change.

**Trade-off:** large files such as `static/style.css` and `static/app.js` are hard to navigate; frontend modularization is ongoing work.

## SQLite by default, JSON for small state

**Decision:** relational data uses SQLAlchemy with SQLite (`data/app.db`) by default; small configuration and state use JSON files under `data/`.

**Why:** a self-hosted single-process app should start with no external database. `DATABASE_URL` allows another SQLAlchemy database. JSON files are easy to inspect and back up, and `core/atomic_io.py` writes them atomically.

**Trade-off:** some state is split between SQLite and JSON (for example memories exist in both `memories` and `memory.json`), and multi-worker deployments are not fully supported. The startup log warns that subagents use an in-memory registry and are not multi-worker safe.

## Owner scoping everywhere

**Decision:** user-owned rows carry an `owner` column, and routes filter by the authenticated user. Owner-scope misses return `404` rather than `403` to avoid revealing that another user's resource exists.

**Why:** Zephyrus supports multiple users on one deployment. Sessions, documents, gallery images, notes, tasks, calendar, memories, skills, endpoints, tokens, and research reports are all owner-scoped. Legacy null-owner rows are treated as shared only where explicitly intended; many routes fail closed for authenticated callers.

**Trade-off:** older data created while auth was disabled needs migration or claiming (`scripts/claim_ownerless.py`, hourly null-owner sweep).

## Admin-gated privileged capabilities

**Decision:** shell, Python, file read/write, MCP management, API tokens, webhooks, model serving, vault, backup, and settings are admin-only or restricted by per-user privileges.

**Why:** these capabilities are effectively remote code execution or host control. Non-admin defaults in `core/auth.py:DEFAULT_PRIVILEGES` disable shell and file tools. `src/tool_security.py:NON_ADMIN_BLOCKED_TOOLS` blocks privileged tools and all `mcp__*` tools for non-admins.

**Trade-off:** non-admin users have a smaller feature set; admins must review privileges before exposing a deployment.

## Internal tool loopback with a per-process token

**Decision:** agent tools reach admin-gated HTTP routes through an in-process loopback with `X-Zephyrus-Internal-Token`, generated at startup and never persisted or sent to clients.

**Why:** tools need to call the same routes the UI uses without a user cookie. The token is restricted to direct loopback clients and is compared with `secrets.compare_digest`. The tool layer verifies the session owner is an admin or single-user before issuing the call.

**Trade-off:** the loopback path is security-sensitive; the [threat model](../security/threat-model.md) documents the trust boundary and reserved usernames such as `internal-tool`.

## Prompt-injection hardening

**Decision:** external content is wrapped as untrusted data through `src/prompt_security.py` (`untrusted_context_message`, `UNTRUSTED_CONTEXT_POLICY`, `guarded_source_text`) instead of being injected as system instructions.

**Why:** web results, fetched pages, memories, skills, notes, and tool output can contain instructions. The wrapper tells the model to treat the content as data.

**Trade-off:** this reduces but does not eliminate prompt-injection risk, especially when shell tools are enabled. See [Known limitations](../reference/known-limitations.md).

## SSE streaming with an SSE-safe gzip middleware

**Decision:** chat, agent, research, and shell progress use Server-Sent Events. A custom `SSESafeGZipMiddleware` leaves `text/event-stream` uncompressed.

**Why:** Starlette's default gzip middleware buffers small writes, which makes SSE clients wait until the stream ends. The custom middleware compresses normal responses but passes SSE through directly.

**Trade-off:** streaming routes are exempt from the 45-second request hard timeout; they have their own timeouts and cancellation paths.

## Separate chat and agent modes with explicit tool policy

**Decision:** chat mode is a direct model conversation; agent mode runs a multi-round tool loop. Plan mode is a read-only modifier on agent mode.

**Why:** most chat turns do not need tools, and exposing tool schemas to small local models increases prompt size and failure modes. Agent mode composes a per-turn tool policy from disabled tools, plan mode, web toggles, and workspace rules. Chat can auto-promote to agent for clear note/reminder/calendar intents while withholding shell/code/file tools.

**Trade-off:** behavior differs between modes, and the auto-promotion rules are heuristic.

## Subagents reuse the existing harness

**Decision:** subagents are a thin orchestration layer over the existing model adapters, tool dispatcher, tool policy, context trimmer, and session/stream infrastructure. There is no second agent framework.

**Why:** reusing the harness keeps behavior consistent and avoids duplicating tool security. Subagents are off by default because they spend extra model calls and can write to the workspace.

**Trade-off:** subagent state is in-memory per process and is not multi-worker safe; terminal records are persisted to `data/subagents_state.json`.

## Sandboxed coding subagents

**Decision:** coding, testing, and debugging subagents run in a disposable Docker sandbox by default: no network, read-only root, one writable workspace, non-root user, dropped capabilities, and resource limits. The local provider is only allowed when `subagents_sandbox_require_secure=false` and is not a security boundary.

**Why:** the main agent's shell is not sandboxed; subagents that write code need a stronger boundary. Artifacts are transferred back with path/size checks and a baseline conflict check so a user edit is never overwritten.

**Trade-off:** Docker must be available; without a secure provider, coding/testing/debugging agents fail closed.

## Deep Research as a background job

**Decision:** research runs as a background asyncio task with a job registry, checkpoints, SSE progress, and saved JSON/HTML reports.

**Why:** multi-round research can take minutes and should survive UI navigation. Reports are saved under `data/deep_research/` and indexed in the Library. Ephemeral/incognito research stays in memory and is purged after 300 seconds.

**Trade-off:** research consumes model and search quota; settings control rounds, timeouts, extraction concurrency, and retention.

## Search provider chain with circuit breakers

**Decision:** web search tries the configured provider, then a fallback chain (DuckDuckGo by default), with per-provider circuit breakers and caching.

**Why:** self-hosted SearXNG instances and free providers can be rate-limited or unreachable. The circuit breaker skips a failing provider for 60 seconds after 3 consecutive failures. SafeSearch is translated per provider.

**Trade-off:** live search quality varies by provider and network; see [Search and web](../features/search-and-web.md).

## Cookbook as a local/remote model manager

**Decision:** Cookbook manages HuggingFace downloads, local or SSH-remote serving, dependency installation, hardware-fit checks, and serve presets. It uses tmux for background jobs where available.

**Why:** local model serving is the heaviest operational task; centralizing it in the app makes it usable without hand-written shell commands. Docker keeps downloads and installed packages under `data/` so they survive container recreation.

**Trade-off:** GPU passthrough and CUDA/ROCm userspace are separate concerns; the slim image does not bundle inference engines. Host Docker access is an explicit high-trust opt-in.

## Backup uses SQLite's backup API

**Decision:** `scripts/zephyrus-backup` snapshots `data/` into a gzip tarball, using SQLite's `.backup` API for databases so a running app can be backed up safely.

**Why:** raw file copies of a live SQLite database can corrupt the snapshot. Restore renames the current `data/` to `data.before-restore-<timestamp>` before extracting, and validates archive entries.

**Trade-off:** Docker's ChromaDB volume is outside `./data` and must be backed up separately; the backup contains secrets and must be stored privately.

## Related pages

- [Architecture overview](overview.md)
- [Backend architecture](backend.md)
- [Security](../security/README.md)
- [Known limitations](../reference/known-limitations.md)
- [Threat model](../security/threat-model.md)
