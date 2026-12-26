# API reference

**What this covers:** how to authenticate, call, and interpret Zephyrus HTTP endpoints, including errors, content types, streaming, and the live OpenAPI schema.
**Who it is for:** developers integrating with Zephyrus or debugging API calls.

## Base URL and OpenAPI

The app serves the API on the same origin as the web UI, by default `http://localhost:7000`. FastAPI exposes the live schema at:

- `/openapi.json` - OpenAPI document.
- `/docs` - Swagger UI.

The static [Endpoint reference](endpoints.md) lists the routes grouped by domain. The live OpenAPI schema is authoritative for request/response models.

## Authentication

Zephyrus supports three credential styles:

1. **Session cookie** - the browser logs in through `/api/auth/login` and receives the `zephyrus_session` cookie. The cookie is `SameSite=Lax`; set `SECURE_COOKIES=true` behind HTTPS.
2. **Bearer API token** - send `Authorization: Bearer zep_<token>`. Tokens are created in Settings or through `/api/tokens` and carry scopes such as `chat`, `todos:read`, `documents:write`, `calendar:read`, `memory:write`, `cookbook:launch`.
3. **Internal tool loopback** - agent tools call admin-gated routes with `X-Zephyrus-Internal-Token` from a direct loopback client. This is not for external clients.

When `AUTH_ENABLED=false`, authentication is disabled. When `LOCALHOST_BYPASS=true`, direct loopback requests bypass auth for development. Keep both safe for shared deployments.

### Auth-exempt paths

When `AUTH_ENABLED=true`, these paths do not require a session or bearer token:

- `/api/auth/setup`, `/api/auth/signup`, `/api/auth/login`, `/api/auth/logout`
- `/api/auth/status`, `/api/auth/policy`, `/api/auth/features`, `/api/auth/settings`, `/api/auth/integrations/presets`
- `/api/health`, `/api/version`, `/login`, `/favicon.ico`
- `/static/*`

Per-task webhook URLs (`/api/tasks/{task_id}/webhook/{token}`) are exempt because the path token is the credential. `/api/ready` is **not** auth-exempt; it requires authentication when auth is enabled.

### Owner scoping

Most user data is owner-scoped. A caller sees their own rows plus legacy null-owner shared rows only where a route explicitly allows it. Owner-scope misses usually return `404` so the existence of another user's resource is not revealed. Admin-only routes return `403` for non-admins.

## Request and response conventions

- Most endpoints accept JSON (`application/json`) or form data (`application/x-www-form-urlencoded` / `multipart/form-data`). Some routes accept both; check the endpoint page or OpenAPI schema.
- Responses are JSON unless the endpoint returns a file, HTML report, or SSE stream.
- Streaming endpoints return `text/event-stream` with `data: <json>\n\n` frames.
- Long-running requests are subject to `REQUEST_HARD_TIMEOUT` (default 45 seconds) unless the path is exempt (chat stream, resume, shell stream, research, model download/probe, cookbook setup, upload, image, memory audit, skill import).
- CORS is controlled by `ALLOWED_ORIGINS`; credentials are allowed.

## Error format

Errors use FastAPI's default shape for `HTTPException`:

```json
{"detail": "Session 'abc' not found"}
```

Auth middleware errors use:

```json
{"error": "Not authenticated"}
```

or

```json
{"error": "Invalid API token"}
```

Common status codes:

| Status | Meaning |
| --- | --- |
| `400` | Invalid input or state. |
| `401` | Missing or invalid credentials. |
| `403` | Authenticated but not allowed (admin-only, privilege, scope, or CSRF/origin check). |
| `404` | Not found or owner-scope miss. |
| `409` | Conflict (for example workspace unavailable, active run, duplicate state). |
| `422` | Validation error (FastAPI/Pydantic). |
| `429` | Rate limited (login/signup/setup/upload). |
| `500` | Server error. |
| `502` | Upstream search/provider failure. |
| `504` | Request exceeded the hard timeout. |

## Health and readiness

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Basic liveness check; public (auth-exempt). |
| `GET /api/ready` | Database and data-directory readiness; requires authentication when `AUTH_ENABLED=true`. |
| `GET /api/version` | App version. |
| `GET /api/runtime` | Runtime information. |
| `POST /api/activity/heartbeat` | Foreground activity heartbeat. |
| `POST /api/client-perf` | Client performance report. |

## Streaming

Chat, agent, research, and shell progress use Server-Sent Events. See [Streaming events](streaming.md) for event names and payload shapes. The browser reads the stream with `fetch` and `ReadableStream`; external clients can use any SSE-capable HTTP client.

## Related pages

- [Endpoint reference](endpoints.md)
- [Data reference](data-reference.md)
- [Streaming events](streaming.md)
- [Security](../security/README.md)
