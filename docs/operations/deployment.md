# Deployment

**What this covers:** deployment options for Zephyrus: Docker Compose, overlays, systemd, native launchers, portable builds, and the agent container.
**Who it is for:** operators deploying or maintaining Zephyrus.

## Docker Compose (recommended)

```bash
git clone https://github.com/yash-dev007/zephyrus.git
cd zephyrus
cp .env.example .env
docker compose up -d --build
```

The default stack starts:

| Service | Image/build | Purpose | Host port |
| --- | --- | --- | --- |
| `zephyrus` | `Dockerfile` | FastAPI app and UI | `${APP_BIND:-127.0.0.1}:${APP_PORT:-7000}:7000` |
| `browser` | `docker/browser` | Playwright MCP browser | none |
| `chromadb` | `chromadb/chroma:latest` | Vector store | `${CHROMADB_BIND:-127.0.0.1}:8100:8000` |
| `searxng` | pinned `searxng/searxng` | Web search | `127.0.0.1:8080:8080` |

Volumes:

- `${APP_DATA_DIR:-./data}:/app/data`
- `${APP_LOGS_DIR:-./logs}:/app/logs`
- `${APP_DATA_DIR:-./data}/ssh:/app/.ssh`
- `${APP_DATA_DIR:-./data}/huggingface:/app/.cache/huggingface`
- `${APP_DATA_DIR:-./data}/local:/app/.local`
- Named volumes: `searxng-data`, `chromadb-data`.

The app container runs as `PUID:PGID` (default `1000:1000`) through `docker/entrypoint.sh`, which repairs ownership on bind mounts and drops privileges with `gosu`. The browser container has a read-only root, dropped capabilities, a seccomp profile, a temporary profile, and no app mounts or published ports.

### Dockerfile notes

- Base image is pinned by digest (`python:3.14-slim`).
- BuildKit cache mounts are used for apt and pip.
- If `requirements.docker-linux-<arch>-py314.lock` exists, it is installed instead of `requirements.txt`.
- `INSTALL_OPTIONAL=true` installs `requirements-optional.txt` (includes AGPL PyMuPDF).
- The image includes `tmux`, `openssh-client`, `git`, `cmake`, `nodejs`, `npm`, `gosu`, and runtime libs for OpenCV.
- `python-magic` is installed in the image for MIME sniffing.

### Stopping and logs

```bash
docker compose ps
docker compose logs --tail=120 zephyrus
docker compose stop
```

`/exit` (admin) stops the Zephyrus container. Supporting services keep running unless stopped separately. The app uses `restart: on-failure`.

## Overlays

Compose overlays are selected with `COMPOSE_FILE` (colon-separated on Linux/macOS, semicolon on Windows).

### NVIDIA GPU

```bash
COMPOSE_FILE=docker-compose.yml:docker/gpu.nvidia.yml
```

Requires the NVIDIA Container Toolkit on the host. The overlay exposes `NVIDIA_VISIBLE_DEVICES=all` and `NVIDIA_DRIVER_CAPABILITIES=compute,utility`. The slim image does not bundle CUDA userspace or inference engines; install them via Cookbook -> Dependencies.

### AMD ROCm

```bash
COMPOSE_FILE=docker-compose.yml:docker/gpu.amd.yml
RENDER_GID=989
```

Requires ROCm drivers, `/dev/kfd`, `/dev/dri`, and host membership in `video`/`render`. The overlay adds the devices and groups.

### Host Docker access (high trust)

```bash
COMPOSE_FILE=docker-compose.yml:docker/host-docker.yml
DOCKER_GID=963
```

Mounts `/var/run/docker.sock` and sets `ZEPHYRUS_ENABLE_HOST_DOCKER=true`. This grants broad control over the host Docker daemon. Default Compose does not mount the socket.

### Agent container overlay

`docker/agent.yml` adds a persistent coding-agent service and mounts one host project at `/workspace`:

```dotenv
COMPOSE_FILE=docker-compose.yml;docker/agent.yml
AGENT_WORKSPACE=D:/Projects/Zephyrus-Docker-Test
```

Build the coding image once:

```powershell
Get-Content -Raw Dockerfile.agent | docker build -t zephyrus-agent:1.0 -
```

The agent service runs with `network_mode: none`, read-only root, dropped capabilities, resource limits, and a private Unix socket. The app and agent must use the same non-root PUID/PGID. See [Agent mode](../features/agent-mode.md) for the Windows workspace picker workflow.

### Standalone GPU stacks

For stack UIs that accept only one Compose file:

- `docker-compose.gpu-nvidia.yml`
- `docker-compose.gpu-amd.yml`

These mirror the base stack plus the GPU overlay. The base file plus `docker/gpu.*.yml` remains the source of truth.

## systemd

`deploy/systemd/zephyrus-ui.service` is a template unit:

```ini
[Unit]
Description=Zephyrus UI
After=network.target

[Service]
Type=simple
User=YOURUSER
WorkingDirectory=/home/YOURUSER/zephyrus-ui
ExecStart=/home/YOURUSER/zephyrus-ui/venv/bin/uvicorn app:app --port 7000 --host 0.0.0.0
Restart=always
RestartSec=3
EnvironmentFile=-/home/YOURUSER/zephyrus-ui/.env

[Install]
WantedBy=multi-user.target
```

`install-service.sh` delegates to `deploy/systemd/install-service.sh`. Edit the user, paths, and bind address before installing.

## Native launchers

- **Linux/macOS:** `python setup.py` then `python -m uvicorn app:app --host 127.0.0.1 --port 7000`.
- **macOS Apple Silicon:** `./start-macos.sh` (port 7860, Homebrew deps, llama.cpp/Ollama for Metal). `./build-macos-app.sh` builds `dist/Zephyrus.app` and `dist/Zephyrus.dmg` as a launcher wrapper (it drives the repo venv; it does not bundle Python).
- **Windows:** `launch-windows.ps1` creates the venv, installs deps, runs setup, and starts uvicorn. `build-windows-portable.ps1` builds a PyInstaller portable folder with `launcher.py` (splash screen, tray icon, browser open). `update_windows.bat` is the Windows update helper.
- **Windows Compose folder picker:** `Start Workspace Picker.cmd` starts `scripts/windows_workspace_picker.py` in the desktop session for the agent overlay.

## Deployment layout

```mermaid
flowchart TB
    subgraph Host["Host"]
        subgraph Compose["Compose project"]
            Z["zephyrus"]
            B["browser"]
            C["chromadb"]
            S["searxng"]
            A["agent (optional overlay)"]
            Z --- B
            Z --- C
            Z --- S
            Z --- A
        end
        Data["Host ./data, ./logs"]
        GPU["GPU devices (optional)"]
        Sock["Docker socket (optional)"]
    end
    Client["Browser / API client"] -->|HTTP/SSE| Z
    Z --> Data
    Z -.-> GPU
    Z -.-> Sock
```

**What to take from this diagram:** the app is the only published entrypoint by default. Overlays add GPU devices, the Docker socket, or an agent container; each is an explicit opt-in.

## Related pages

- [Configuration](configuration.md)
- [Monitoring](monitoring.md)
- [Backup and restore](backup-restore.md)
- [Getting started](../setup.md)
