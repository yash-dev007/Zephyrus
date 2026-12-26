# Backend architecture

**What this covers:** how `app.py`, middleware, routers, `core/`, `src/`, and `services/` fit together, including startup and shutdown behavior.
**Who it is for:** developers changing server code or debugging request handling.

## Entrypoint and app wiring

`app.py` is the FastAPI entrypoint. It:

- Forces the Windows Proactor event loop so subprocess tools work when launched outside uvicorn.
- Registers stable MIME types for `.js` and `.mjs` files.
- Loads `.env` with `encoding="utf-8-sig"` so a Windows BOM does not break the first key.
- Configures console and rotating file logging (`data/logs/app.log`, 5 MB, 3 backups).
- Creates the FastAPI app, adds middleware, mounts `/static`, includes every router, and defines health/readiness/version/runtime endpoints.
- Runs startup and shutdown work through an async lifespan context manager.

### Middleware order

The app adds middleware in this order (later additions wrap earlier ones):

1. **CORS** - allowed origins from `ALLOWED_ORIGINS` (default `http://localhost,http://127.0.0.1`), credentials enabled, methods `GET/POST/PUT/PATCH/DELETE`, and an explicit header allowlist including `Authorization`, `X-API-Key`, `X-Auth-Token`, `X-Zephyrus-Internal-Token`, `X-Zephyrus-Owner`, and `X-TZ-Offset`.
2. **SSE-safe gzip** - compresses normal responses over 1 KB but leaves `text/event-stream` uncompressed so streaming is not buffered.
3. **Security headers** - sets `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, HSTS on HTTPS, and a nonce-based CSP. Tool render iframes and research report pages get relaxed policies.
4. **Request hard timeout** - returns `504` after `REQUEST_HARD_TIMEOUT` (default 45 seconds) for ordinary requests. Streaming and long-running prefixes are exempt.
5. **Interactive activity tracking** - records foreground activity so background work can yield to the user.
6. **Slow request logging** - logs requests that exceed `ZEPHYRUS_SLOW_REQUEST_LOG_SECONDS`.
7. **Auth middleware** - enabled when `AUTH_ENABLED` is not `false`. Handles CORS preflight, auth-exempt paths, internal tool loopback, `LOCALHOST_BYPASS`, bearer API tokens, and cookie sessions.
8. **Client disconnect handling** - suppresses noisy disconnect errors for reloads and SSE reconnects.

Because later additions wrap earlier ones, the request execution order is the reverse: client disconnect, auth, slow-request logging, interactive activity, request timeout, security headers, SSE-safe gzip, CORS, then the route handler.

### Authentication flow

```mermaid
flowchart TD
    Req["Incoming request"] --> Pre{"CORS preflight?"}
    Pre -->|yes| Pass["Pass through"]
    Pre -->|no| Exempt{"Auth-exempt path?"}
    Exempt -->|yes| Pass
    Exempt -->|no| Internal{"Internal tool token + trusted loopback?"}
    Internal -->|yes| Imp["Set current_user to internal-tool or X-Zephyrus-Owner"]
    Imp --> Pass
    Internal -->|no| Bypass{"LOCALHOST_BYPASS and direct loopback?"}
    Bypass -->|yes| Pass
    Bypass -->|no| Configured{"Auth configured?"}
    Configured -->|no| Setup["Redirect to /login or 401 Setup required"]
    Configured -->|yes| Bearer{"Authorization: Bearer zep_...?"}
    Bearer -->|yes| Token["Validate token hash, set api_token state"]
    Token --> Pass
    Bearer -->|no| Cookie{"Valid session cookie?"}
    Cookie -->|yes| User["Set current_user"]
    User --> Pass
    Cookie -->|no| Deny["401 or redirect to /login"]
```

**What to take from this diagram:** every request passes through one auth gate. Internal agent loopback calls are restricted to direct loopback clients with the in-process token; proxy-forwarded requests do not qualify.

### Auth-exempt paths

When `AUTH_ENABLED=true`, these paths are exempt:

- `/api/auth/setup`, `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout`
- `/api/auth/status`, `/api/auth/policy`, `/api/auth/features`, `/api/auth/settings`, `/api/auth/integrations/presets`
- `/api/health`, `/api/version`, `/login`, `/favicon.ico`
- `/static/*`

Per-task webhook URLs (`/api/tasks/{task_id}/webhook/{token}`) are exempt because the path token is the credential. `/api/ready` is not exempt; it requires authentication when auth is enabled.

### Startup and shutdown

Startup (`_startup_event`) does the following:

- Purges leftover incognito sessions from a previous process.
- Starts upload cleanup and the background-job monitor.
- Registers built-in MCP servers and connects enabled MCP servers (non-blocking, with a timeout).
- Optionally warms the tool index and model endpoints when `ZEPHYRUS_STARTUP_WARMUPS=1`.
- Reconciles default scheduled tasks and the personal assistant for each user.
- Backfills legacy skill owners.
- Starts the in-process task scheduler unless `ZEPHYRUS_INPROCESS_TASKS=0`.
- Starts the hourly null-owner sweep, nightly skill audit, and Cookbook serve lifecycle loop.

Shutdown cancels upload cleanup, stops the task scheduler, shuts down research jobs, drains subagents, closes the webhook manager, and disconnects MCP servers.

## Route layer

`routes/` contains one module per feature area. Most modules expose a `setup_*_routes(...)` factory that receives shared managers (session manager, memory manager, research handler, MCP manager, and so on) and returns an `APIRouter`. `app.py` includes each router.

Route modules generally:

1. Parse and validate input (Pydantic models, form data, or JSON).
2. Check authentication and owner scope (`get_current_user`, `require_user`, `require_admin`, `effective_user`, `owner_filter`).
3. Enforce feature privileges (`require_privilege`) and feature flags (`is_feature_enabled`).
4. Call into `src/` or `services/` for domain logic.
5. Return JSON, a file response, or a `StreamingResponse` for SSE.

Some top-level route files are backward-compatibility shims that re-export canonical modules under subdirectories:

- `routes/contacts_routes.py` -> `routes/contacts/contacts_routes.py`
- `routes/document_routes.py` and `routes/document_helpers.py` -> `routes/document/`
- `routes/gallery_routes.py` and `routes/gallery_helpers.py` -> `routes/gallery/`
- `routes/history_routes.py` -> `routes/history/history_routes.py`
- `routes/memory_routes.py` -> `routes/memory/memory_routes.py`
- `routes/research_routes.py` -> `routes/research/research_routes.py`

## Core layer

| Module | Responsibility |
| --- | --- |
| `core/database.py` | SQLAlchemy engine/session, ORM models, encrypted column types, migrations and helper queries. |
| `core/auth.py` | `AuthManager`: bcrypt passwords, session tokens, TOTP 2FA, users, privileges, signup state, reserved usernames. |
| `core/middleware.py` | Auth helpers, `require_admin`, internal tool token, loopback trust check, SSE-safe gzip, security headers. |
| `core/session_manager.py` | In-memory session cache and persistence bridge for chat sessions and messages. |
| `core/constants.py` | Backward-compatible re-export of `src.constants`. |
| `core/atomic_io.py` | Atomic JSON/text writes used for state files. |
| `core/log_safety.py` | URL and secret redaction helpers for logs. |
| `core/platform_compat.py` | Cross-platform helpers (bash discovery, process groups, chmod, detached process flags). |
| `core/models.py` | Lightweight dataclasses for chat messages and sessions. |
| `core/exceptions.py` | Domain exceptions mapped to HTTP responses in `app.py`. |

## Application logic (`src/`)

`src/` is a flat collection of modules plus subpackages:

- `src/llm/` and `src/llm_core.py` - provider detection, request building, streaming, fallbacks, TLS overrides.
- `src/agent/` and `src/agent_loop.py` - agent run preparation, prompts, tool schemas, round streaming, guards, workspace history, and tool execution.
- `src/agent_tools/` - native tool implementations: filesystem, subprocess, web, documents, sessions, models, background jobs, admin, interaction, and the agent bridge.
- `src/tools/` - tool wrappers for calendar, contacts, cookbook, image, notes, research, search, system, and vault.
- `src/subagents/` - subagent manager, loop, profiles, plans, state, store, tools, and sandbox providers.
- `src/search/` - compatibility aliases for `services/search`.
- `src/chat_processor.py`, `src/chat_handler.py`, `src/chat_helpers.py` - chat preprocessing, memory commands, context building, post-response tasks.
- `src/deep_research.py`, `src/research_handler.py`, `src/research_utils.py`, `src/visual_report.py` - research engine, job registry, utilities, HTML report generation.
- `src/memory.py`, `src/memory_vector.py`, `src/memory_provider.py` - memory manager and vector store.
- `src/settings.py`, `src/settings_scrub.py` - settings/features defaults and secret scrubbing.
- `src/task_scheduler.py`, `src/builtin_actions.py`, `src/task_action_policy.py` - scheduled tasks and built-in actions.
- `src/mcp_manager.py`, `src/mcp_oauth.py`, `src/builtin_mcp.py` - MCP server lifecycle and OAuth.
- `src/webhook_manager.py`, `src/event_bus.py` - outgoing webhooks and internal events.
- `src/tool_security.py`, `src/tool_policy.py`, `src/prompt_security.py`, `src/url_safety.py`, `src/url_security.py` - permission and safety boundaries.
- `src/constants.py` - single source of truth for paths, version, limits, and `internal_api_base()`.

## Service layer (`services/`)

| Package | Responsibility |
| --- | --- |
| `services/search/` | Provider implementations, ranking, caching, content fetching, extraction, analytics, and the search service facade. |
| `services/memory/` | Memory manager, extractor, vector store, skills manager, skill catalog, `SKILL.md` parser/writer, importer, and usage accounting. |
| `services/research/` | Compatibility facades for the research handler and service. |
| `services/docs/` | Document service facade. |
| `services/shell/` | Shell service facade. |
| `services/hwfit/` | Hardware detection, model fitting, profiles, HuggingFace discovery, and image model registry for Cookbook. |
| `services/workspace_git.py` | Read Git status and manage native linked worktrees for an approved project. |

## Built-in MCP servers

`mcp_servers/` contains stdio MCP servers for image generation, memory, and RAG. They are registered at startup by `src/builtin_mcp.py`. The browser MCP server is npx-based and only starts when its package is cached (or when Compose provides the browser service).

## Error handling and responses

- Domain exceptions (`SessionNotFoundError`, `InvalidFileUploadError`, `LLMServiceError`, `WebSearchError`) are mapped to JSON error responses in `app.py`.
- Most route errors use `HTTPException` with a status code and a short detail message.
- Auth failures return `401` with `{"error": "Not authenticated"}` or `{"error": "Invalid API token"}`.
- Admin-only routes return `403` with `"Admin only"`.
- Owner-scope misses generally return `404` so the existence of another user's resource is not revealed.
- Request timeouts return `504` with `{"detail": "Request exceeded Ns timeout"}`.

See [API reference](../api/README.md) for conventions and [Endpoint reference](../api/endpoints.md) for the route list.

## Related pages

- [Architecture overview](overview.md)
- [Frontend architecture](frontend.md)
- [Data model](data-model.md)
- [Agent runtime](agent-runtime.md)
- [Codebase guide](../codebase/README.md)
