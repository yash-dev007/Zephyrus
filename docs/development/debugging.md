# Debugging

**What this covers:** where logs live, which diagnostics endpoints exist, and how to investigate common failure paths.
**Who it is for:** developers and operators troubleshooting Zephyrus.

## Logs

- Application log: `data/logs/app.log` (rotating, 5 MB, 3 backups).
- Console output: uvicorn/FastAPI logs.
- Docker: `docker compose logs --tail=120 zephyrus`.
- Log tail API: `GET /api/diagnostics/logs?limit=200` (admin-only).
- CLI: `scripts/zephyrus-logs` provides a unified view of log files.

Logs redact URLs and secrets through `core/log_safety.py`. Still, avoid pasting raw logs with personal data into public issues.

## Health and diagnostics endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Basic liveness check; public (auth-exempt). |
| `GET /api/ready` | Database and data-directory readiness; requires authentication when `AUTH_ENABLED=true`. |
| `GET /api/version` | App version. |
| `GET /api/runtime` | Runtime information. |
| `GET /api/diagnostics/services` | Consolidated service health for ChromaDB, SearXNG, and provider endpoints (admin). |
| `GET /api/diagnostics/logs` | Tail of `data/logs/app.log` (admin). |
| `GET /api/db/stats` | Database statistics (admin). |
| `GET /api/rag/stats` | RAG statistics (admin). |
| `GET /api/harness/metrics` | Agent run metrics (admin). |
| `GET /api/harness/runtime` | Verifier flag and MCP server status (admin). |
| `POST /api/test-research` | Test the research service (admin). |

The `/doctor` slash command aggregates service health, harness runtime, and tools.

## Common failure paths

### Startup and auth

- **App redirects to `/login` and will not accept setup**: check `data/auth.json` exists and is valid JSON; check logs for auth load errors.
- **`AUTH_ENABLED=false` ignored**: `.env` may have a UTF-8 BOM; re-save as UTF-8 without BOM.
- **401 on API calls**: check the session cookie or `Authorization: Bearer zep_...` token; check token is active and has the required scope.
- **403 Admin only**: the user is not an admin or the route requires admin; check `data/auth.json` and user privileges.
- **403 on workspace/shell**: workspace and shell routes are admin-only or require `can_use_bash`.

### Models and providers

- **No models listed**: check the endpoint URL is reachable from the Zephyrus host/container; use `/api/model-endpoints/{id}/probe` or Settings test.
- **Model call fails**: check provider key, base URL, TLS (`LLM_CA_BUNDLE`), and logs. For Docker, use `host.docker.internal` for host services.
- **Fallback loops**: check `default_model_fallbacks` and endpoint enabled state.
- **Embeddings fail**: check `EMBEDDING_URL`/`EMBEDDING_MODEL` or FastEmbed cache; see `data/logs/app.log` for FastEmbed load errors.

### Search and research

- **Search returns nothing**: check `SEARXNG_INSTANCE` and provider keys; run `GET /api/search/providers`; check circuit breaker logs.
- **SearXNG unreachable in Docker**: run `docker compose ps` and `docker compose logs searxng`; Compose sets `SEARXNG_INSTANCE=http://searxng:8080`.
- **Research job fails**: check the research model/endpoint, `data/deep_research/` for checkpoints, and `GET /api/research/status/{id}`.

### Agent and tools

- **Agent cannot read/write files**: confirm a workspace is selected and vetted; check `tool_path_extra_roots` and workspace confinement.
- **Shell tool disabled**: enable Shell and Python access in the composer; non-admin users are blocked by default.
- **Agent loops or stops**: check `agent_max_rounds`, `agent_max_tool_calls`, context budget, and `loop_breaker_triggered` events.
- **Subagent fails**: check Docker availability for the sandbox, `subagents_sandbox_require_secure`, and `data/subagents_state.json`.
- **MCP server disconnected**: check `GET /api/mcp/servers`, server command/URL, OAuth tokens, and startup logs.

### Cookbook and model serving

- **GPU not detected**: check Docker GPU overlay and `nvidia-smi`/`/dev/kfd`; see [Deployment](../operations/deployment.md).
- **Serve fails with CUDA errors**: reinstall the serve engine via Cookbook -> Dependencies; GPU passthrough is not the same as CUDA userspace.
- **Port already in use**: Cookbook preflight checks `/v1/models` on the target port; stop the old server or choose another port.
- **Download fails**: check `HF_TOKEN` for gated models, disk space, and task output.

### Documents, gallery, and uploads

- **PDF viewer/form tools unavailable**: install optional `PyMuPDF` (AGPL) or build Docker with `INSTALL_OPTIONAL=true`.
- **Office extraction unavailable**: install optional `markitdown`.
- **Upload rejected**: check size limits (`ZEPHYRUS_*_UPLOAD_MAX_BYTES`) and allowed extensions/MIME types.
- **Gallery transform fails**: check the configured image endpoint and optional dependencies (for example `rembg`, Real-ESRGAN).

### Frontend

- **UI loads but clicks fail**: check browser console for MIME/module errors; `app.py` registers `.js`/`.mjs` MIME types. Hard-refresh if a stale service worker is cached.
- **Stale JS/CSS after deploy**: static files use `Cache-Control: no-cache`; bump `static/sw.js` cache version when cached assets change.
- **Streaming appears all at once**: check whether a proxy is buffering SSE; the app's SSE-safe gzip middleware leaves `text/event-stream` uncompressed.

## Debugging tests

- Run the failing test file directly with the project venv.
- Use `tests/run_focus.py --last-failed` for the last failing set.
- Use `tests/run_order_report.py` to check order sensitivity.
- Check `tests/conftest.py` for stubs and the in-memory default database.
- For browser tests, run the relevant Node test and check desktop layouts.

## Related pages

- [Troubleshooting](../reference/troubleshooting.md)
- [Monitoring](../operations/monitoring.md)
- [Testing](testing.md)
- [Getting started](../setup.md)
