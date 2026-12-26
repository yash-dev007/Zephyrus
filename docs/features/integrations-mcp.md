# Integrations, MCP, and tokens

**What this covers:** MCP servers, webhooks, scoped API tokens, Codex and Claude bundles, generic API integrations, and related integration surfaces.
**Who it is for:** users connecting Zephyrus to other tools and developers changing integration code.

## MCP servers

MCP (Model Context Protocol) servers expose tools to the agent. Zephyrus supports stdio servers (command, args, env), SSE/HTTP servers (URL), OAuth configuration, and per-server disabled tool lists. Server definitions live in the `mcp_servers` table; OAuth files live under `data/mcp_oauth/`.

### Built-in servers

`src/builtin_mcp.py` registers built-in servers at startup:

- `image_gen` - `mcp_servers/image_gen_server.py`
- `memory` - `mcp_servers/memory_server.py`
- `rag` - `mcp_servers/rag_server.py`
- `builtin_browser` - npx `@playwright/mcp` (starts only when cached, or via the Compose browser service)

Set `ZEPHYRUS_DISABLE_MCP=1` to disable MCP. `ZEPHYRUS_MCP_ALLOWED_COMMANDS` can restrict allowed stdio commands.

### MCP routes

| Endpoint | Purpose |
| --- | --- |
| `GET /api/mcp/servers` | List saved and built-in servers with status. |
| `POST /api/mcp/servers` | Add a server. |
| `POST /api/mcp/servers/{server_id}/reconnect` | Reconnect. |
| `PATCH /api/mcp/servers/{server_id}` | Update. |
| `DELETE /api/mcp/servers/{server_id}` | Delete. |
| `GET /api/mcp/tools` | List available tools. |
| `GET /api/mcp/servers/{server_id}/tools` | Tools for one server. |
| `PATCH /api/mcp/servers/{server_id}/tools` | Enable/disable tools. |
| `GET /api/mcp/oauth/authorize/{server_id}` | Start OAuth. |
| `GET /api/mcp/oauth/callback` | OAuth callback. |
| `POST /api/mcp/oauth/exchange/{server_id}` | Exchange OAuth code. |

MCP management is admin-only. Non-admin users cannot call `mcp__*` tools. OAuth file paths are confined to `data/mcp_oauth/`.

## Webhooks

Outgoing webhooks POST to a URL when events occur. Webhooks are stored in the `webhooks` table with an encrypted secret, event list, active flag, and last status/error. URLs are validated against private/internal addresses.

### Webhook routes

| Endpoint | Purpose |
| --- | --- |
| `GET /api/webhooks` | List webhooks. |
| `POST /api/webhooks` | Create a webhook. |
| `POST /api/webhooks/{webhook_id}/test` | Send a test event. |
| `PATCH /api/webhooks/{webhook_id}` | Update. |
| `DELETE /api/webhooks/{webhook_id}` | Delete. |
| `POST /api/v1/chat` | Sync chat endpoint authenticated by a chat-scoped API token. |

Webhook management is admin-only. The sync chat endpoint enforces strict session ownership for token callers.

## API tokens

API tokens let external clients call Zephyrus with `Authorization: Bearer zep_...`. Tokens are stored hashed (`token_hash`) with a display prefix, owner, scopes, active flag, and last-used time. The auth middleware caches active tokens and invalidates the cache when tokens change.

### Scopes

Allowed scopes: `chat`, `todos:read`, `todos:write`, `documents:read`, `documents:write`, `calendar:read`, `calendar:write`, `memory:read`, `memory:write`, `cookbook:read`, `cookbook:launch`. Write scopes automatically include the matching read scope.

Profiles: `chat`, `codex_todos`, `codex_documents`.

### Token routes

| Endpoint | Purpose |
| --- | --- |
| `GET /api/tokens` | List tokens. |
| `GET /api/tokens/profiles` | List profiles and allowed scopes. |
| `POST /api/tokens` | Create a token (raw token shown once). |
| `PATCH /api/tokens/{token_id}` | Update. |
| `DELETE /api/tokens/{token_id}` | Delete. |

Token management is admin-only. Use separate tokens per integration and delete unused ones.

## Codex and Claude bundles

`integrations/codex/` and `integrations/claude/` contain skill/plugin bundles that call the scope-gated `/api/codex/*` endpoints. The setup flow is:

1. Open **Settings -> Integrations** and add a Codex or Claude Agent.
2. Copy the setup commands shown after the generated token.
3. Toggle the tools the agent may use.
4. Download the bundle with the token and install it in the terminal client.

The `/api/codex/*` routes enforce token scopes server-side (`todos:*`, `documents:*`, `calendar:*`, `memory:*`, `cookbook:*`). The `codex` path is historic and shared by all agent integrations. See `integrations/codex/README.md` and `integrations/claude/README.md`.

## Generic API integrations

Generic integrations are stored in the `integrations` table and `data/integrations.json`. They define a name, type, config, enabled flag, and owner. Presets and CRUD are managed through `/api/auth/integrations` and `/api/auth/integrations/presets`; `POST /api/auth/integrations/{integration_id}/test` tests a connection. The agent calls them through the `api_call` tool. Secrets are masked in responses.

## Other integration surfaces

| Surface | Routes | Notes |
| --- | --- | --- |
| Personal assistant | `/api/assistant/session`, `/api/assistant/settings`, `/api/assistant/run/{task_id}`, `/api/assistant/run-status/{task_id}`, `/api/assistant/available-timezones` | Per-user `CrewMember` with a pinned session and daily check-in tasks. |
| Presets and characters | `/api/presets*` | Built-in/custom presets, user templates, prompt expansion, group presets. |
| Signatures | `/api/signatures*` | Saved PNG/SVG signatures, encrypted at rest. |
| Uploads | `/api/upload/*` | Upload cleanup, stats, file fetch, vision metadata. |
| Diagnostics | `/api/diagnostics/services`, `/api/diagnostics/logs`, `/api/db/stats`, `/api/rag/stats`, `/api/test-research` | Admin-only health and diagnostics. |
| Cleanup | `GET /api/cleanup/preview`, `POST /api/cleanup` | Archive inactive sessions and delete old low-message sessions. |
| Harness | `/api/harness/metrics`, `/api/harness/runtime` | Admin-only runtime metrics and MCP server status. |
| Admin wipes | `DELETE /api/admin/wipe/{kind}` | Admin-only per-category wipes. |
| Device flow | `/api/copilot/device/start|poll|cancel`, `/api/chatgpt-subscription/device/start|poll|cancel` | Shared OAuth/device-flow scaffolding for provider setup. |
| Provider auth | `/api/copilot/*`, `/api/chatgpt-subscription/*` | Copilot and ChatGPT subscription setup. |

## Related pages

- [Models and providers](models-and-providers.md)
- [Search and web](search-and-web.md)
- [Security](../security/README.md)
- [Endpoint reference](../api/endpoints.md)
