# Troubleshooting

**What this covers:** common problems and fixes for installation, startup, models, search, agent tools, Cookbook, documents, and the frontend.
**Who it is for:** users and operators fixing a problem.

For deeper diagnostics, see [Debugging](../development/debugging.md) and [Monitoring](../operations/monitoring.md).

## Installation and startup

### The app is not reachable

- Check `docker compose ps` and `docker compose logs --tail=120 zephyrus`.
- Open `http://localhost:7000/api/health` (public). After signing in, `/api/ready` checks database and data-directory readiness.
- Check the port: `APP_PORT` (default 7000); macOS `start-macos.sh` uses 7860.
- Check the bind address: Compose binds `127.0.0.1` by default; native uvicorn binds the `--host` you pass.

### `AUTH_ENABLED=false` is ignored / still forced to log in

If `.env` was saved with a UTF-8 BOM, the first key can be parsed as `?AUTH_ENABLED`. Zephyrus loads `.env` with `encoding="utf-8-sig"` to tolerate a BOM, but re-save `.env` as UTF-8 without BOM.

### `chromadb-client` conflicts with embedded ChromaDB

If `chromadb-client` is installed alongside the full `chromadb` package, ChromaDB can silently fall back to HTTP-only mode and fail.

```bash
./venv/bin/pip uninstall chromadb-client -y
./venv/bin/pip install --force-reinstall chromadb
```

### macOS: app is not at port 7000

macOS AirPlay Receiver usually holds port 7000. `start-macos.sh` serves on 7860. Open `http://localhost:7860`, or free 7000 (System Settings -> General -> AirDrop & Handoff -> turn off AirPlay Receiver) and set `APP_PORT=7000`.

### Copy buttons do nothing over a plain-HTTP LAN/Tailscale URL

Browsers only expose `navigator.clipboard` on secure origins (HTTPS or localhost). Serve over HTTPS; localhost is exempt.



### Calendar/contacts (Radicale) will not sync

Point Zephyrus at the full collection URL with its trailing slash, for example `http://host:5232/<user>/<collection-id>/`, not the server root.

## Models and providers

### No models appear

- Check the endpoint URL is reachable from the Zephyrus host/container.
- In Docker, use `http://host.docker.internal:11434/v1` for host Ollama and start Ollama with `OLLAMA_HOST=0.0.0.0:11434 ollama serve`.
- Use Settings test or `GET /api/model-endpoints/{id}/probe`.
- Check provider API keys and TLS (`LLM_CA_BUNDLE` for private CAs).

### Model calls fail or fall back

- Check `default_model_fallbacks` and endpoint enabled state.
- Check `data/logs/app.log` for provider errors.
- For non-admin users, confirm the model is allowed by privileges.

### Embeddings fail

- Check `EMBEDDING_URL`/`EMBEDDING_MODEL` or the FastEmbed cache under `data/fastembed_cache/`.
- Look for FastEmbed load errors in the log; the app degrades to keyword fallback when vector search is unavailable.

## Search and research

### Search returns nothing

- Check `SEARXNG_INSTANCE` and provider keys.
- Run `GET /api/search/providers` to see availability.
- Check circuit breaker logs; a failing provider is skipped for 60 seconds after 3 failures.
- In Docker, run `docker compose ps` and `docker compose logs searxng`.

### Research job fails

- Check the research/utility/default model configuration.
- Check `GET /api/research/status/{id}` and `data/deep_research/` for checkpoints.
- Check `data/logs/app.log` for extraction or model errors.

## Agent and tools

### Agent cannot read or write files

- Confirm a workspace is selected and vetted.
- Check `tool_path_extra_roots` and workspace confinement.
- Non-admin users are blocked from file/shell tools by default.

### Shell tool is disabled

- Enable Shell and Python access in the composer.
- Non-admin users need `can_use_bash` (admin-only by default).
- On Windows, install Git for Windows for `bash.exe`.

### Agent loops or stops early

- Check `agent_max_rounds`, `agent_max_tool_calls`, context budget, and `loop_breaker_triggered` events.
- Check `agent_test_idle_seconds` for long-running tests.
- Use Continue/resume for interrupted runs with a checkpoint.

### Subagent fails

- Check Docker availability for the sandbox and `subagents_sandbox_require_secure`.
- Check `data/subagents_state.json` and the Agents panel sandbox tab.
- A coding/testing/debugging agent with no secure provider fails closed.

### MCP server disconnected

- Check `GET /api/mcp/servers`, server command/URL, OAuth tokens, and startup logs.
- For the browser MCP on native installs, run `npx -y @playwright/mcp@latest --version` once.
- In Compose, check the `browser` service and `ZEPHYRUS_BROWSER_MCP_URL`.

## Cookbook and model serving

### GPU not detected

- Check the Docker GPU overlay and `nvidia-smi` or `/dev/kfd`/`/dev/dri`.
- Run `scripts/check-docker-gpu.sh` or `scripts/check-docker-amd-gpu.sh`.
- The slim image does not bundle CUDA/ROCm userspace or inference engines.

### Serve fails with CUDA errors

- Reinstall the serve engine via Cookbook -> Dependencies.
- GPU passthrough is not the same as a CUDA-enabled build.

### Port already in use

Cookbook preflight checks `/v1/models` on the target port. Stop the old server or choose another port.

### Download fails

- Check `HF_TOKEN` for gated models, disk space, and task output.
- Check the remote server SSH key and connection.

## Documents, gallery, and uploads

### PDF viewer/form tools unavailable

Install optional `PyMuPDF` (AGPL-3.0) or build Docker with `INSTALL_OPTIONAL=true`.

### Office extraction unavailable

Install optional `markitdown` (`requirements-optional.txt`).

### Upload rejected

Check the size limit (`ZEPHYRUS_*_UPLOAD_MAX_BYTES`) and allowed extensions/MIME types. Dangerous file types are blocked.

### Gallery transform fails

Check the configured image endpoint and optional dependencies (for example `rembg`, Real-ESRGAN).

## Frontend

### UI loads but clicks fail

Check the browser console for MIME/module errors. `app.py` registers `.js`/`.mjs` MIME types. Hard-refresh if a stale service worker is cached.

### Stale JS/CSS after deploy

Static files use `Cache-Control: no-cache`. Bump `static/sw.js` cache version when cached assets change.

### Streaming appears all at once

Check whether a proxy is buffering SSE. The app's SSE-safe gzip middleware leaves `text/event-stream` uncompressed.

## Related pages

- [Debugging](../development/debugging.md)
- [Monitoring](../operations/monitoring.md)
- [FAQ](faq.md)
- [Known limitations](known-limitations.md)
