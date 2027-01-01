# Getting started with Zephyrus

**What this covers:** prerequisites, installation, environment variables, first run, and the configuration you need to get Zephyrus running locally or on a private server.
**Who it is for:** anyone installing Zephyrus for the first time, or an operator setting up a deployment.

For deployment overlays, backups, monitoring, and upgrades, continue with [Operations](operations/deployment.md). For feature walkthroughs, see [Features](features/README.md).

## Prerequisites

| Requirement | Notes |
| --- | --- |
| Python 3.11+ | Required for native installs. The Docker image uses Python 3.14. |
| Docker with Compose v2 | Recommended for most installs. BuildKit is required for the Dockerfile cache mounts (default in Docker 23+). |
| Git | Needed for cloning and for the agent's Git changes/worktree features. |
| Node.js and npm | Needed for frontend tests and for the optional Playwright MCP browser server. |
| `tmux` | Needed by Cookbook for background model downloads and serving on Linux/macOS. |
| Bash | Needed by the agent shell tool and some Cookbook flows. On Windows, install Git for Windows. |

Local model serving is the heavy part of Zephyrus. The app itself is lightweight; model serving depends on the model, runtime, GPU, and VRAM. Small hosts can connect to API or remote model servers instead.

## Quick start with Docker Compose

```bash
git clone https://github.com/yash-dev007/zephyrus.git
cd zephyrus
cp .env.example .env       # optional, but recommended for explicit defaults
docker compose up -d --build
docker compose logs zephyrus
```

Open [http://localhost:7000](http://localhost:7000) when the containers are healthy.

On first setup, Zephyrus creates an admin account (`admin` unless `ZEPHYRUS_ADMIN_USER` is set) and prints a temporary password in the terminal. For Docker installs, the same line is in `docker compose logs zephyrus`. Use that for the first login, then change it in **Settings**.

Defaults work out of the box: clone, run, then configure models and search inside **Settings**. Only edit `.env` for deployment-level overrides such as `APP_BIND`, `APP_PORT`, `AUTH_ENABLED`, `DATABASE_URL`, or a pre-seeded admin password.

### Docker services

The default `docker-compose.yml` starts:

| Service | Purpose | Default host port |
| --- | --- | --- |
| `zephyrus` | FastAPI app and web UI | `127.0.0.1:7000` |
| `browser` | Playwright MCP browser container on a private network | none published |
| `chromadb` | Vector store | `127.0.0.1:8100` |
| `searxng` | Web search | `127.0.0.1:8080` |

Zephyrus and the bundled services bind to loopback by default. Set `APP_BIND=0.0.0.0` only when you intentionally want LAN or reverse-proxy access.

### Stopping and restarting

Use `/exit` (also `/quit` or `/q`) as an administrator to shut down Zephyrus for everyone. Active requests have up to 15 seconds to finish by default. With authentication disabled, shutdown is available only from a direct loopback connection.

In detached Compose mode, a clean exit stops the Zephyrus container. The supporting services keep running. Run `docker compose stop` to stop them too. For the whole stack to stop together, start it in the foreground with `docker compose up --build --abort-on-container-exit`. The app uses `restart: on-failure`, so it does not start automatically when Docker restarts. Run `docker compose up -d` to start it again.

### Optional extras in the Docker image

To include optional extras in the image (PDF viewer, Office extraction; includes AGPL PyMuPDF), build with:

```bash
docker compose build --build-arg INSTALL_OPTIONAL=true
docker compose up -d
```

### Apple Silicon

Docker on macOS cannot use the Metal GPU, so Cookbook serves local models on CPU only. For GPU-accelerated model serving, run natively:

```bash
git clone https://github.com/yash-dev007/zephyrus.git
cd zephyrus
./start-macos.sh
```

It launches at `http://127.0.0.1:7860`. To expose it to another computer over a trusted LAN/VPN such as Tailscale, bind all interfaces:

```bash
ZEPHYRUS_HOST=0.0.0.0 ./start-macos.sh
# then open http://<tailscale-ip>:7860
```

The script also reads `.env` at startup, so `APP_BIND=0.0.0.0` and `APP_PORT` set there are picked up automatically without a command-line override each run.

Keep `AUTH_ENABLED=true` (the default) before binding outside loopback. Do not expose this port directly to the public internet. To build a clickable app wrapper:

```bash
./build-macos-app.sh
```

## Native Linux and macOS

```bash
git clone https://github.com/yash-dev007/zephyrus.git
cd zephyrus
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python setup.py
python -m uvicorn app:app --host 127.0.0.1 --port 7000
```

Requirements: Python 3.11+. Cookbook also needs `tmux` for background model downloads and serves. Use `--host 0.0.0.0` only when you intentionally want LAN or reverse-proxy access.

`python setup.py` creates the data directories, initializes the database, and creates the initial admin user. It is safe to re-run and skips what already exists.

## Native Windows

One-command launcher (creates the venv, installs dependencies, runs setup, starts the server; safe to re-run):

```powershell
git clone https://github.com/yash-dev007/zephyrus.git
cd zephyrus
powershell -ExecutionPolicy Bypass -File .\launch-windows.ps1
```

Or do it by hand:

```powershell
git clone https://github.com/yash-dev007/zephyrus.git
cd zephyrus
py -3.11 -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
python setup.py
python -m uvicorn app:app --host 127.0.0.1 --port 7000
```

If `python` points at an older interpreter, use `py -3.12` (or another installed 3.11+ version) for the venv step.

**Exposing on a LAN/Tailscale (Windows):** the launcher binds to `127.0.0.1` and does not read `APP_BIND` / `ZEPHYRUS_HOST` from `.env`, so editing `.env` alone leaves the native Windows server on loopback. Pass the launcher's `-BindHost` flag instead:

```powershell
powershell -ExecutionPolicy Bypass -File .\launch-windows.ps1 -BindHost 0.0.0.0
```

The manual `uvicorn` command takes the same address as `--host 0.0.0.0`. Bind outside loopback only for a trusted LAN/VPN such as Tailscale: keep `AUTH_ENABLED=true` and do not expose the port directly to the public internet.

**Requirements:** Python 3.11+. The core app (chat, agent, memory, documents, calendar, deep research) runs fully native. For full Cookbook background model downloads and the agent shell tool, also install [Git for Windows](https://git-scm.com/download/win) (provides `bash.exe`). Local GPU serving of vLLM/SGLang needs Linux/WSL2; for a local model on Windows, [Ollama](https://ollama.com/download) is the easiest path - point Zephyrus at `http://localhost:11434/v1` in Settings.

Open `http://localhost:7000`, log in with the generated admin password, and configure everything else inside **Settings**.

## First run and configuration

Most setup is done inside the app with `/setup` or **Settings**. Use `.env` for deployment-level defaults and secrets you want present before first boot.

Key settings:

| Variable | Default | Description |
| --- | --- | --- |
| `LLM_HOST` | `localhost` | Your LLM server (for example `llm-host.local:8000`). |
| `LLM_HOSTS` | unset | Comma-separated list for model discovery. |
| `OPENAI_API_KEY` | unset | Optional OpenAI key. Prefer adding providers in the app unless pre-seeding. |
| `SEARXNG_INSTANCE` | `http://localhost:8080` | SearXNG URL. Docker overrides this to `http://searxng:8080`. |
| `SEARXNG_SECRET` | generated on first Docker boot | Optional SearXNG cookie/CSRF secret. |
| `SEARXNG_GENERAL_ENGINES` | `yandex,mwmbl` in Compose | Comma-separated SearXNG engines for general searches. |
| `SEARXNG_NEWS_ENGINES` | `bing news,yandex,mwmbl` in Compose | Comma-separated SearXNG engines for news/fresh queries. |
| `SEARXNG_FALLBACK_ENGINES` | `bing,google` | Secondary engine set used when the primary pin returns nothing. |
| `APP_BIND` | `127.0.0.1` | Docker Compose host bind address for the web UI. |
| `APP_PORT` | `7000` | Docker Compose host port for the web UI. |
| `APP_DATA_DIR` | `./data` | Docker Compose host directory for application data volumes. |
| `APP_LOGS_DIR` | `./logs` | Docker Compose host directory for application logs. |
| `AUTH_ENABLED` | `true` | Enable/disable login. |
| `LOCALHOST_BYPASS` | `false` | Development-only auth bypass for direct loopback requests. |
| `ALLOWED_ORIGINS` | `http://localhost,http://127.0.0.1` | Comma-separated exact permitted origins for cross-origin browser/API clients. |
| `SECURE_COOKIES` | `false` | Set true when serving Zephyrus through HTTPS at a trusted proxy or private access gateway. |
| `APP_PUBLIC_URL` | unset | External HTTPS origin behind a reverse proxy, for example `https://zephyrus.example.com`. Also used for MCP OAuth callbacks unless overridden by `OAUTH_REDIRECT_BASE_URL`. |
| `DATABASE_URL` | `sqlite:///./data/app.db` | Database connection string. |
| `CHROMADB_HOST` | `localhost` | ChromaDB host for vector memory. Docker overrides this to `chromadb`. |
| `CHROMADB_PORT` | `8100` | ChromaDB port for manual host runs. Docker overrides this to `8000`. |
| `EMBEDDING_URL` | unset | OpenAI-compatible embeddings endpoint. |
| `ZEPHYRUS_DATA_DIR` | platform default under the app root | Moves everything under `data/` to another path. |
| `ZEPHYRUS_CHAT_UPLOAD_MAX_BYTES` | `10485760` | Chat/agent attachment cap in bytes. |
| `ZEPHYRUS_GALLERY_UPLOAD_MAX_BYTES` | `104857600` | Gallery image upload cap in bytes (100 MB). |
| `ZEPHYRUS_GALLERY_TRANSFORM_UPLOAD_MAX_BYTES` | `26214400` | Gallery transform input cap in bytes (25 MB). |
| `ZEPHYRUS_MEMORY_IMPORT_MAX_BYTES` | `10485760` | Memory import file cap in bytes (10 MB). |
| `ZEPHYRUS_PERSONAL_UPLOAD_MAX_BYTES` | `26214400` | Personal document upload cap in bytes (25 MB). |
| `ZEPHYRUS_ICS_MAX_BYTES` | `10485760` | Calendar `.ics` import cap in bytes (10 MB). |

All upload-limit variables are validated (must be a positive integer) and optional; an invalid value fails fast at startup. See [Configuration](operations/configuration.md) for the full environment reference and `settings.json`/`features.json` details.

### Global user skills with `npx skills`

Zephyrus reads two user-global folders without copying files into `data/skills`:

| OS | Zephyrus global | npx global |
| --- | --- | --- |
| Linux | `~/.zephyrus/skills` | `~/.agents/skills` |
| macOS | `~/.zephyrus/skills` | `~/.agents/skills` |
| Windows | `%USERPROFILE%\.zephyrus\skills` | `%USERPROFILE%\.agents\skills` |

Install global skills with the `-g` flag and no `-a`:

```bash
npx skills add -g <source>
```

This writes to `~/.agents/skills`, where Zephyrus discovers it as a disabled read-only global skill. Open **Brain → Skills → Discovered global skills**, preview it, and toggle it on to make it available to the agent.

- `npx skills add <source>` (without `-g`) installs project-local skills. Zephyrus does not scan project or workspace folders.
- `npx skills add -g -a claude-code <source>` writes only `~/.claude/skills`. That folder is not scanned in Slice 1.
- To place a skill manually, create `~/.zephyrus/skills/<name>/SKILL.md`. Skills in this folder are enabled by default.
- Do not symlink `~/.zephyrus/skills` to `~/.agents/skills`; startup creates `~/.zephyrus/skills` first, so the link would nest as `skills/skills` and find nothing. Zephyrus reads both folders directly.
- In Docker, home is `/app`. `docker-compose.yml` mounts `${HOME}/.agents/skills` read-only and `${HOME}/.zephyrus` so startup can create `${HOME}/.zephyrus/skills` on the host with the app user's ownership. No manual `mkdir` is needed; recreate the container with `docker compose up -d` after changing the compose file.

### Built-in MCP servers (optional setup)

Zephyrus auto-registers a few built-in MCP servers at startup. The npx-based browser server (`@playwright/mcp`) only starts when its npm package is already in the local npx cache. If a package is not cached, that server is skipped with a startup log message explaining what to do, so a fresh install does not block on a multi-minute npm download.

To enable the browser MCP (page navigation, screenshots, vision), run once:

```bash
npx -y @playwright/mcp@latest --version
```

That installs `@playwright/mcp` plus Playwright (~300 MB total). Restart Zephyrus and the server registers at startup. In Docker Compose, the `browser` service provides the browser MCP endpoint through `ZEPHYRUS_BROWSER_MCP_URL`.

## Optional dependencies

`requirements-optional.txt` contains packages that unlock extra features. It is not installed by default.

| Package | Feature unlocked |
| --- | --- |
| `PyMuPDF` | PDF page rendering in the side viewer panel and form-filling. Note: AGPL-3.0. |
| `markitdown` | Office/EPUB document text extraction (converts `.docx`, `.xlsx`, `.pptx`, `.xls`, `.epub` to Markdown). |

## Reproducible installs with uv (optional)

[uv](https://docs.astral.sh/uv/) works as a drop-in replacement for the venv and pip steps. After installing `uv`:

```bash
uv venv venv --python 3.13
uv pip install -r requirements.txt
# then continue as usual: python setup.py, uvicorn, ...
```

`requirements.txt` is intentionally unpinned, so two installs at different times can produce different package versions. To snapshot and restore exact versions:

```bash
uv pip compile requirements.txt -o requirements.lock
uv pip sync requirements.lock
```

`requirements.lock` is gitignored and platform-specific. Regenerate it deliberately when you want to take upgrades.

## Faster Docker rebuilds

The Dockerfile uses BuildKit cache mounts for apt and pip, so package downloads survive rebuilds. The base image is pinned by digest. If the matching `requirements.docker-linux-<arch>-py314.lock` exists, the image installs from it instead of the unpinned `requirements.txt`. Generate it for the image platform:

```bash
scripts/lock-requirements.sh            # linux/amd64
scripts/lock-requirements.sh linux/arm64
```

The lock is gitignored. Without it the build still works, just with more index traffic. A cold build downloads roughly 600 MB-1 GB.

## Cookbook, GPU, and Ollama notes

**Docker bundled services.** Compose starts Zephyrus, ChromaDB, SearXNG, and the browser container. Zephyrus and the bundled service ports bind to `127.0.0.1` by default.

**Cookbook storage in Docker.** Downloads live in `./data/huggingface` (`~/.cache/huggingface` in the container). Cookbook-installed Python CLIs and serve engines live in `./data/local` (`~/.local` in the container), so they survive container recreation.

**Remote servers.** In **Cookbook -> Settings -> Servers**, generate the Zephyrus SSH key and add the public key to the remote server's `~/.ssh/authorized_keys`. From the host you can also run:

```bash
ssh-copy-id -i data/ssh/id_ed25519.pub user@server
```

**Host Docker access (explicit opt-in).** Default Docker Compose intentionally does not mount `/var/run/docker.sock`. You can still connect Zephyrus to existing Ollama, vLLM, and other OpenAI-compatible endpoints without Docker socket access. Cookbook local Docker-daemon management requires the opt-in overlay:

```bash
COMPOSE_FILE=docker-compose.yml:docker/host-docker.yml
DOCKER_GID=<host docker group gid>
```

Combine host Docker access with a GPU overlay when both are intentionally required:

```bash
COMPOSE_FILE=docker-compose.yml:docker/gpu.nvidia.yml:docker/host-docker.yml
# or
COMPOSE_FILE=docker-compose.yml:docker/gpu.amd.yml:docker/host-docker.yml
```

Raw Docker socket access is high-trust and can grant broad control over the host Docker daemon. Remote server Docker workflows over SSH remain preferred.

**Docker GPU overlays.** Cookbook can only detect GPUs that Docker exposes to the container. For NVIDIA, `scripts/check-docker-gpu.sh` diagnoses GPU passthrough and can optionally install the host runtime or update `.env`:

```bash
# Read-only diagnostic (default - installs nothing, never edits .env):
scripts/check-docker-gpu.sh

# Print OS-specific install commands without running them:
scripts/check-docker-gpu.sh --print-install-commands

# Install NVIDIA Container Toolkit on Ubuntu/Debian (requires sudo):
scripts/check-docker-gpu.sh --install-nvidia-toolkit

# Write COMPOSE_FILE to .env (only when GPU passthrough is confirmed working):
scripts/check-docker-gpu.sh --enable-nvidia-overlay

# Full assisted setup - install toolkit, then enable overlay if passthrough works:
scripts/check-docker-gpu.sh --install-nvidia-toolkit --enable-nvidia-overlay
```

Safety notes:
- The app never installs host GPU runtime automatically.
- The app never edits `.env` automatically.
- `.env` is only modified when `--enable-nvidia-overlay` is explicitly passed, and only after GPU passthrough succeeds.
- `.env.bak.*` backups created by `--enable-nvidia-overlay` are ignored by Git and the Docker build context.

To enable manually without the script, add this to `.env`:

```bash
COMPOSE_FILE=docker-compose.yml:docker/gpu.nvidia.yml
```

**AMD / ROCm.** AMD setup is read-only diagnostic plus manual `.env` edit. Run:

```bash
scripts/check-docker-amd-gpu.sh
```

Then add the reported values to `.env`, replacing `RENDER_GID` with your host's numeric render group id:

```bash
COMPOSE_FILE=docker-compose.yml:docker/gpu.amd.yml
RENDER_GID=989
```

For NVIDIA/AMD GPU support, also read the comments in `docker/gpu.nvidia.yml` or `docker/gpu.amd.yml`.

**Stack-management UIs (Portainer, Coolify, Dockhand, etc.).** These tools often accept only a single Compose file and do not reliably honor `COMPOSE_FILE` or multiple `-f` overlays. For stack UIs, point the stack at one of the standalone files instead:

- `docker-compose.gpu-nvidia.yml` - still requires the NVIDIA Container Toolkit on the host.
- `docker-compose.gpu-amd.yml` - still requires host ROCm/kfd/DRI setup, the `video`/`render` group membership, and `RENDER_GID` when needed.

The base `docker-compose.yml` plus the `docker/gpu.*.yml` overlays remain the source of truth; the standalone files mirror them for single-file deployments.

Verify after enabling either overlay:

```bash
docker compose exec zephyrus nvidia-smi -L   # NVIDIA
docker compose exec zephyrus sh -lc 'test -e /dev/kfd && test -d /dev/dri && ls -l /dev/kfd /dev/dri/renderD*'  # AMD
```

GPU passthrough is not the same as a CUDA/ROCm-enabled inference engine. If Cookbook logs show `Unable to find cudart library`, `Could NOT find CUDAToolkit`, `CUDA Toolkit not found`, or tensors/layers assigned to CPU, reinstall the serve engine via **Cookbook -> Dependencies** to get a CUDA-enabled build. For AMD/ROCm, seeing `/dev/kfd` and `/dev/dri` confirms device passthrough, not ROCm userspace or a ROCm-enabled vLLM/llama.cpp build.

**Ollama with Docker.** If Ollama runs on the host, add this endpoint in Settings:

```text
http://host.docker.internal:11434/v1
```

Ollama must listen outside its own loopback interface:

```bash
OLLAMA_HOST=0.0.0.0:11434 ollama serve
```

This connects Zephyrus in Docker to an Ollama server that is already running on your host machine; it does not start Ollama inside the container. `host.docker.internal` is Docker's hostname for the host machine from inside the container. Cookbook **Serve** is a separate workflow for serving downloaded models through Zephyrus/llama.cpp, so Windows users with an existing Ollama install usually only need to add the endpoint in Settings.

**Useful checks.**

```bash
docker compose ps
docker compose logs --tail=120 zephyrus
docker compose logs zephyrus | grep -E 'ChromaDB|MemoryVectorStore|DEGRADED'
```

**macOS details.** `start-macos.sh` installs Homebrew deps, creates the venv, runs setup, and starts uvicorn on port `7860` because AirPlay often holds `7000`. It uses llama.cpp/Ollama for Metal. vLLM/SGLang are CUDA/ROCm-only and do not run on macOS. MLX-only models are not served by Zephyrus.

## Troubleshooting and advanced setup

### `chromadb-client` conflicts with embedded ChromaDB

If `chromadb-client` (the lightweight HTTP-only package) is installed alongside the full `chromadb` package, Zephyrus starts but ChromaDB silently falls back to HTTP-only mode and fails.

**Fix:** uninstall `chromadb-client` and force-reinstall the full package:

```bash
./venv/bin/pip uninstall chromadb-client -y
./venv/bin/pip install --force-reinstall chromadb
```

### HTTPS + LAN/Tailscale exposure

To expose Zephyrus on a local network or Tailscale with HTTPS:

1. Change the bind address to `0.0.0.0` in `.env` (`APP_BIND=0.0.0.0` or `ZEPHYRUS_HOST=0.0.0.0`).
2. Generate a locally-trusted cert for your LAN/Tailscale IPs using [mkcert](https://github.com/FiloSottile/mkcert):

   ```bash
   mkcert -install
   mkcert -cert-file cert.pem -key-file key.pem 192.168.1.100 tailscale-ip
   ```

3. Run `uvicorn` with the generated certs:

   ```bash
   python -m uvicorn app:app --host 0.0.0.0 --port 7000 --ssl-certfile=cert.pem --ssl-keyfile=key.pem
   ```

4. Install the `mkcert` CA on any other device you want to access Zephyrus from.

### Common self-host traps (30-second fixes)

- **`AUTH_ENABLED=false` is ignored / you are still forced to log in (Windows).** If you edited `.env` in Notepad it may have saved a UTF-8 BOM, turning the first key into `?AUTH_ENABLED` so it is never matched. Zephyrus loads `.env` with `encoding="utf-8-sig"` to tolerate a leading BOM, but the safe fix is to re-save `.env` as UTF-8 without BOM.
- **macOS: the app is not at `http://localhost:7000`.** macOS AirPlay Receiver usually holds port `7000`, so the macOS start script serves on `7860` instead - open `http://localhost:7860`. To use `7000`, free it (System Settings -> General -> AirDrop & Handoff -> turn off AirPlay Receiver) and set `APP_PORT=7000`.
- **Copy buttons do nothing over a plain-HTTP Tailscale/LAN URL.** Browsers only expose the clipboard API (`navigator.clipboard`) on secure origins - HTTPS, or `localhost`. Over `http://100.x.y.z:7860` it is blocked. Serve over HTTPS; `localhost` is exempt, so copy still works on the host itself.
- **Calendar/contacts (Radicale) will not sync.** Point Zephyrus at the full collection URL with its trailing slash - for example `http://host:5232/<user>/<collection-id>/` - not just the server root. Radicale shows this address for each calendar/address book in its web UI.

See [Troubleshooting](reference/troubleshooting.md) for more.

## Security notes

Zephyrus is a self-hosted workspace with powerful local tools: shell access, file uploads, model downloads, web research, calendar/contacts integrations, and API tokens. Treat it like an admin console.

- Keep `AUTH_ENABLED=true` for any network-accessible deployment.
- Keep `LOCALHOST_BYPASS=false` outside local development.
- Use `SECURE_COOKIES=true` when Zephyrus is served through HTTPS by a trusted reverse proxy or private access gateway.
- Do not expose it directly to the public internet without HTTPS and a trusted reverse proxy or private access layer.
- Keep `.env`, `data/`, `logs/`, databases, uploads, generated media, backups, auth/session files, API keys, and model/provider tokens out of Git and private shares. They are ignored by default.
- Review `data/auth.json` after first boot: disable open signup unless you intentionally want it, make only your own account admin, and keep demo/test accounts non-admin.
- Non-admin users do not get shell/Python/file read/write by default, and admin-only routes/tools such as MCP management, API tokens, webhooks, model/cookbook serving, backup/vault, and app settings are admin-gated. Other features are controlled by per-user privileges, so review each user's privileges before exposing a deployment.
- Rotate any API keys or tokens that were ever pasted into a shared chat, demo, screenshot, or log.
- If you enable API tokens or webhooks, create separate tokens per integration and delete unused ones.
- Prefer binding manual development runs to `127.0.0.1`; bind to `0.0.0.0` only when you intentionally want LAN/reverse-proxy access.
- Keep ChromaDB, SearXNG, Ollama, vLLM, llama.cpp, databases, and raw model/provider APIs internal-only. Expose only the authenticated Zephyrus web/API entrypoint through your trusted proxy or private access layer.
- Before publishing a fork, run `git status --short` and confirm no private files from `.env`, `data/`, `logs/`, uploads, backups, or local databases are staged.

### Private or proxied deployments

Zephyrus serves plain HTTP on its app port. Docker Compose binds Zephyrus and the bundled services to `127.0.0.1` by default, so a typical production/private setup is:

1. Keep Zephyrus on localhost, for example `127.0.0.1:7000`.
2. Terminate HTTPS at a trusted reverse proxy or private access gateway.
3. Put the authenticated Zephyrus web/API entrypoint behind that layer.
4. Keep raw service and model ports internal-only.

Cloudflare Access, Tailscale, Caddy, nginx, and Traefik can all fit this pattern; none are required by Zephyrus. If your access layer reaches Zephyrus on the same host, proxy to `http://127.0.0.1:7000` and keep `AUTH_ENABLED=true`, `LOCALHOST_BYPASS=false`, and `SECURE_COOKIES=true`. `ALLOWED_ORIGINS` lists exact permitted origins for cross-origin browser/API clients; ordinary same-origin reverse-proxy access usually does not need a special CORS entry.

Common internal-only ports from the default docs/compose setup:

| Port | Service |
| --- | --- |
| `7000` | Zephyrus raw app port |
| `8080` | SearXNG |
| `8100` | ChromaDB host port for manual/compose access |
| `11434` | Ollama |
| `8000-8020` | Common local model/provider APIs |

## Architecture at a glance

```text
app.py                   # FastAPI entry point and middleware wiring
core/                    # auth, database, middleware, constants, session manager
src/                     # LLM, agent loop, tools, chat processor, research, memory, settings
routes/                  # HTTP route handlers grouped by feature
services/                # docs, memory, search, research, shell, hwfit, workspace git
static/                  # index.html + app.js + style.css + js/ (no-build frontend)
mcp_servers/             # built-in stdio MCP servers (image_gen, memory, rag)
scripts/                 # CLI tools and one-shot scripts
docs/                    # documentation
```

See [Architecture overview](architecture/overview.md) for diagrams and component details.

## Data

The default SQLite deployment stores application data in `data/` (gitignored): `app.db` (sessions, messages, documents, tasks, notes, calendar, and more), `memory.json`, `presets.json`, `uploads/`, `personal_docs/`, `chroma/`, `settings.json`, `features.json`, and other state files.

To back up or restore everything in `data/`, see the [Backup and restore guide](operations/backup-restore.md). For the full data layout, see [Data reference](api/data-reference.md).
