# Security

**What this covers:** access control, roles and privileges, owner scoping, tokens, secrets handling, prompt-injection and outbound-request hardening, and known risks.
**Who it is for:** operators deploying Zephyrus and developers changing security-sensitive code.

Zephyrus is a self-hosted AI workspace with privileged local capabilities. Treat it like an admin console. It is designed for trusted users on a private network, not public exposure. The full trust boundary is in the [threat model](threat-model.md); reporting guidance is in [SECURITY.md](../../SECURITY.md).

## Authentication

- **Passwords:** bcrypt hashes; minimum 8 characters, maximum 72 bytes. Login timing is equalized for unknown users.
- **Sessions:** 7-day session tokens stored atomically in `data/sessions.json`; the browser uses the `zephyrus_session` cookie (`SameSite=Lax`; set `SECURE_COOKIES=true` behind HTTPS).
- **2FA:** TOTP with single-use backup codes, verified after password and before session issuance.
- **Reserved usernames:** `internal-tool`, `api`, `demo`, `system` cannot be registered or renamed into. `internal-tool` is security-critical because `require_admin` treats it as the in-process tool loopback.
- **Orphan sessions:** token validation re-checks that the user still exists; a deleted user's cookie is dropped on the next request.
- **Rate limits:** login, signup, and setup have in-memory rate limiters.

## Roles and privileges

Admins have full access. Non-admin defaults are in `core/auth.py:DEFAULT_PRIVILEGES`:

| Capability | Default for non-admin |
| --- | --- |
| `can_use_agent` | true |
| `can_use_browser` | true |
| `can_use_bash` | false |
| `can_use_documents` | true |
| `can_use_research` | true |
| `can_generate_images` | true |
| `can_manage_memory` | true |
| `max_messages_per_day` | 0 (unlimited) |
| `allowed_models` / `allowed_models_restricted` / `block_all_models` | unrestricted |

Admin-only routes and tools include shell/Python, file read/write, MCP management, API tokens, webhooks, model/cookbook serving, vault, backup/export/import, settings, user management, and admin wipes. `src/tool_security.py:NON_ADMIN_BLOCKED_TOOLS` blocks privileged tools and all `mcp__*` tools for non-admins. Admins always get full access regardless of stored privilege values.

## Owner scoping

User-owned rows carry an `owner` column. Routes filter by the authenticated user; owner-scope misses generally return `404` so the existence of another user's resource is not revealed. Legacy null-owner rows are treated as shared only where explicitly intended; many routes fail closed for authenticated callers. The hourly null-owner sweep assigns legacy rows to the admin.

## API tokens and scopes

API tokens use the `zep_` prefix and are stored as bcrypt hashes with a display prefix, owner, scopes, active flag, and last-used time. Allowed scopes: `chat`, `todos:read`, `todos:write`, `documents:read`, `documents:write`, `calendar:read`, `calendar:write`, `memory:read`, `memory:write`, `cookbook:read`, `cookbook:launch`. Write scopes include the matching read scope. Token management is admin-only. Use separate tokens per integration and delete unused ones.

## Internal tool loopback

Agent tools reach admin-gated HTTP routes over an in-process loopback:

1. At startup, `core/middleware.py` generates a random `INTERNAL_TOOL_TOKEN` via `secrets.token_hex(32)`. It is never persisted or sent to clients.
2. Loopback requests carry `X-Zephyrus-Internal-Token: <token>` or have `request.state.current_user == "internal-tool"`.
3. `require_admin` recognizes either signal and grants access.
4. The token is only accepted from a direct loopback client with no proxy-forwarding headers (`is_trusted_loopback`).
5. The agent tool layer verifies the session owner is an admin or single-user before issuing a loopback call.

`X-Zephyrus-Owner` can attribute a loopback request to a real user for owner-scoped data; it is only honored when the internal token is valid and the user exists.

## Secrets handling

- API keys, provider tokens, webhook secrets, signatures, and MCP OAuth tokens are encrypted at rest with Fernet (`data/.app_key`).
- `data/vault.json` stores the Bitwarden session key with restrictive permissions on POSIX.
- `.env`, `data/`, `logs/`, backups, and local databases are gitignored and excluded from the Docker build context.
- Logs redact URLs and secrets through `core/log_safety.py`.
- Settings exposed to non-admin or unauthenticated callers are scrubbed by `src/settings_scrub.py`.
- Never commit real passwords, keys, tokens, or personal data. Rotate any secret that appears in logs, screenshots, demos, or shared chats.

## Prompt-injection hardening

External content that reaches the model is treated as untrusted via `src/prompt_security.py`:

- `untrusted_context_message(label, content)` wraps content in a user-role message with a header telling the model not to follow instructions inside it.
- `UNTRUSTED_CONTEXT_POLICY` is a system-prompt preamble stating the same policy.
- `guarded_source_text` wraps skill/source text.

Untrusted surfaces include web search results, fetched URLs, saved memories, skill text, notes, and tool output sourced from outside the server. Injecting untrusted content directly into the system role is a security bug.

## Outbound request safety

- `src/url_safety.py` and `src/url_security.py` validate outbound URLs for web fetch, webhooks, integrations, CardDAV, image result URLs, and similar calls.
- Private-IP blocking is configurable for some surfaces (`IMAGE_BLOCK_PRIVATE_IPS`, `CARDDAV_BLOCK_PRIVATE_IPS`, `EMBEDDING_BLOCK_PRIVATE_IPS`, `REMINDER_WEBHOOK_BLOCK_PRIVATE_IPS`).
- Web fetch downloads are bounded (5 MB soft, 20 MB hard).
- Workspace paths are vetted (`vet_workspace`) and file tools are confined to the workspace; shell is not sandboxed by default.

## HTTP security headers

`SecurityHeadersMiddleware` sets:

- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: no-referrer`
- `Permissions-Policy: camera=(), microphone=(), geolocation=()`
- HSTS on HTTPS
- `X-Frame-Options: DENY` and `frame-ancestors 'none'` on normal routes
- A nonce-based CSP for scripts (`script-src 'self' 'nonce-...' https://cdn.jsdelivr.net`), with `style-src 'unsafe-inline'` intentionally retained for inline styles
- Relaxed policies for research report pages and tool render iframes; `SAMEORIGIN` for document PDF preview

## Deployment guidance

- Keep `AUTH_ENABLED=true` for any network-accessible deployment.
- Keep `LOCALHOST_BYPASS=false` outside local development.
- Set `SECURE_COOKIES=true` behind HTTPS.
- Use HTTPS beyond localhost and put the authenticated app behind a trusted reverse proxy or private access layer (Cloudflare Access, Tailscale, VPN).
- Keep ChromaDB, SearXNG, Ollama, vLLM, llama.cpp, databases, and raw model/provider APIs internal-only.
- Disable open signup unless intentionally needed; keep demo/test users non-admin.
- Give admin accounts strong passwords and enable 2FA where possible.
- Leave high-risk agent tools restricted to admins.
- Review `data/auth.json` after first boot.

## Known gaps and risks

From the [threat model](threat-model.md) and the codebase:

1. **No shell/filesystem sandbox by default.** Agent `bash` and file tools run as the app process user with no network egress filtering or filesystem confinement. A successful prompt injection in a shell-enabled admin session can make outbound requests to internal services. Use a dedicated restricted OS account for untrusted projects, or the opt-in container execution (`ZEPHYRUS_AGENT_CONTAINER_IMAGE`) / subagent sandbox.
2. **SSRF via `/api/v1/chat` `base_url` parameter.** A chat-scoped API token can supply an arbitrary `base_url`; the server forwards the LLM request to that host without validating the scheme or address. The [threat model](threat-model.md) notes PR #1039 fixes this; verify the current code before relying on it. **Needs verification** for the current tree.
3. **Search compatibility shims.** `src/search/*.py` are compatibility shims to `services/search`; keep them as shims rather than reintroducing duplicate implementations.
4. **Single-process assumptions.** Subagents and some caches are in-memory and not multi-worker safe. Run a single uvicorn worker.
5. **Docker host access is high-trust.** The host-Docker overlay mounts the Docker socket and can grant broad control over the host daemon.
6. **Backups contain secrets.** `scripts/zephyrus-backup` includes the Fernet key, vault, sessions, and tokens. Store backups privately and prefer encrypted destinations.

## Related pages

- [Threat model](threat-model.md)
- [Security policy](../../SECURITY.md)
- [Configuration](../operations/configuration.md)
- [Deployment](../operations/deployment.md)
- [Known limitations](../reference/known-limitations.md)
