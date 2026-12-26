# Monitoring

**What this covers:** health and readiness endpoints, diagnostics, logs, service health, and runtime metrics.
**Who it is for:** operators monitoring a deployment and developers debugging runtime state.

## Health and readiness

| Endpoint | Purpose |
| --- | --- |
| `GET /api/health` | Basic liveness check; public (auth-exempt). |
| `GET /api/ready` | Checks database connectivity and data-directory access; requires authentication when `AUTH_ENABLED=true`. |
| `GET /api/version` | App version (`src/constants.py:APP_VERSION`). |
| `GET /api/runtime` | Runtime information. |
| `POST /api/activity/heartbeat` | Foreground activity heartbeat. |
| `POST /api/client-perf` | Client performance report. |

Use `/api/health` for unauthenticated liveness probes. `/api/ready` is the deeper database/data-directory check, but it is not auth-exempt: call it with a session cookie or bearer token, or from an authenticated probe. The default Compose stack does not define a healthcheck for the `zephyrus` service; `depends_on` waits for SearXNG health and starts browser/ChromaDB.

## Diagnostics (admin-only)

| Endpoint | Purpose |
| --- | --- |
| `GET /api/diagnostics/services` | Consolidated degraded-state report for ChromaDB, SearXNG, and provider endpoints. |
| `GET /api/diagnostics/logs?limit=200` | Tail of `data/logs/app.log` (limit clamped 1-1000). |
| `GET /api/db/stats` | Database statistics. |
| `GET /api/rag/stats` | RAG statistics. |
| `POST /api/test-research` | Test the research service. |
| `GET /api/harness/metrics` | Agent run metrics. |
| `GET /api/harness/runtime` | Verifier flag and MCP server status. |

The `/doctor` slash command aggregates service health, harness runtime, and tools for the current user.

## Logs

- File: `data/logs/app.log` (rotating, 5 MB, 3 backups).
- Console: uvicorn/FastAPI output.
- Docker: `docker compose logs --tail=120 zephyrus`.
- CLI: `scripts/zephyrus-logs` for a unified view.
- Logs redact URLs and secrets via `core/log_safety.py`.

## Service health

`src/service_health.py` collects non-intrusive health probes for ChromaDB, SearXNG, and configured provider endpoints. The result is returned by `/api/diagnostics/services`. The app degrades gracefully when optional services are unavailable (for example keyword fallback when vector search is down).

## Background work

Startup logs report:

- MCP registration/connection status.
- Task scheduler state (`ZEPHYRUS_INPROCESS_TASKS`).
- Startup warmups and keepalive state.
- Cookbook serve lifecycle.
- Null-owner sweep and nightly skill audit.

Background jobs and subagents expose status through their feature endpoints (`/api/chat/{session_id}/background-jobs`, `/api/chat/{session_id}/agents`, `/api/subagents/history`).

## Metrics

- Chat/agent turns emit `metrics` SSE events with token/cost/timing data.
- `/api/harness/metrics` exposes `agent_runs.runtime_metrics()`.
- `/api/db/stats` and `/api/rag/stats` expose storage statistics.
- Session rows track `total_input_tokens` and `total_output_tokens`.

## Related pages

- [Debugging](../development/debugging.md)
- [Troubleshooting](../reference/troubleshooting.md)
- [Deployment](deployment.md)
- [Configuration](configuration.md)
