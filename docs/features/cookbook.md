# Cookbook

**What this covers:** hardware-fit checks, model discovery, downloads, local and remote model serving, dependency installation, SSH servers, and Cookbook state.
**Who it is for:** users running local models and developers changing Cookbook.

## What Cookbook does

Cookbook is Zephyrus's model management surface. It can:

- Detect hardware (CPU, RAM, GPU, VRAM) and score model fit.
- Search HuggingFace for models and list cached models.
- Download models to the local machine or a remote server over SSH.
- Serve models with vLLM, SGLang, llama.cpp, Ollama, or Diffusers.
- Install optional Python packages and system dependencies.
- Save serve presets and schedule serve windows.
- Register served models as chat endpoints.

The UI lives in `static/js/cookbook*.js`; routes are in `routes/cookbook_routes.py`, `routes/cookbook_helpers.py`, `routes/cookbook_output.py`, and `routes/shell_routes.py` (package endpoints). Hardware-fit logic is in `services/hwfit/`.

## Workflow

1. Open **Cookbook** from the rail.
2. Check **Hardware** to see detected CPU/GPU/RAM/VRAM and recommended profiles.
3. Search or browse models (HuggingFace, Ollama library, vLLM recipes, cached models).
4. Download a model to the local host or a configured SSH server.
5. Install the required serve engine/dependencies if needed.
6. Serve the model with a command or preset; Cookbook tracks the task and registers an endpoint.
7. Select the served model in the chat model picker.

### Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET/POST /api/cookbook/ssh-key` | Read or generate the Cookbook SSH key. |
| `POST /api/cookbook/test-ssh` | Test an SSH server connection. |
| `POST /api/model/download` | Download a HuggingFace model. |
| `GET /api/model/cached` | List cached models. |
| `POST /api/model/serve` | Serve a model. |
| `POST /api/cookbook/setup` | Run Cookbook setup. |
| `GET /api/cookbook/gpus` | Detect GPUs. |
| `POST /api/cookbook/kill-pid` | Kill a process by PID. |
| `GET/POST /api/cookbook/state` | Read or save Cookbook state. |
| `GET /api/cookbook/hf-latest` | Latest HuggingFace models. |
| `GET /api/cookbook/hf-gguf-files` | GGUF files for a repo. |
| `GET /api/cookbook/ollama/library` | Ollama library. |
| `GET /api/cookbook/vllm-recipe-manifest` | vLLM recipe manifest. |
| `GET /api/cookbook/vllm-recipe` | vLLM recipe. |
| `GET /api/cookbook/tasks/status` | Task status. |
| `GET /api/cookbook/packages` | Optional package status. |
| `POST /api/cookbook/packages/install` | Install a package. |
| `POST /api/cookbook/install-system-deps` | Install system dependencies. |
| `POST /api/cookbook/rebuild-engine` | Rebuild a serve engine. |
| `GET /api/hwfit/system` | Hardware summary. |
| `GET /api/hwfit/models` | Model fit list. |
| `GET /api/hwfit/profiles` | Serve profiles. |
| `GET /api/hwfit/image-models` | Image model fit list. |

Request models for download/serve are in `routes/cookbook_helpers.py` (`ModelDownloadRequest`, `ServeRequest`). Inputs such as repo IDs, include patterns, tokens, local directories, GPU lists, SSH hosts, and ports are validated before being placed into shell commands.

## Local and remote execution

- **Local** means the Zephyrus host (or the Zephyrus container in Docker). In Docker, downloads live under `./data/huggingface` and installed packages under `./data/local`.
- **Remote** servers are configured in Cookbook settings and reached over SSH. Generate the Zephyrus SSH key and add its public key to the remote server's `~/.ssh/authorized_keys`.
- Background downloads and serves use `tmux` where available; Windows uses a detached process fallback.
- Cookbook can detect GPUs only if Docker exposes them. See [Deployment](../operations/deployment.md) for GPU overlays.

## State and presets

Cookbook state is stored in `data/cookbook_state.json` (servers, tasks, environment, presets). Serve presets are listed and launched through the UI and the agent tools `list_serve_presets` / `serve_preset`. The agent can also download, serve, stop, tail logs, list downloads, search HuggingFace, list cached models, adopt an existing server, and list Cookbook servers.

## Safety notes

- Host Docker access is an explicit opt-in overlay (`docker/host-docker.yml`) and is high-trust.
- Remote server commands are validated; SSH hosts and ports are checked.
- Model downloads and serves can consume significant disk, network, GPU, and CPU resources.
- The slim Docker image does not bundle CUDA/ROCm userspace or inference engines; install them through Cookbook -> Dependencies or pip.

## Related pages

- [Models and providers](models-and-providers.md)
- [Deployment](../operations/deployment.md)
- [Configuration](../operations/configuration.md)
- [Endpoint reference](../api/endpoints.md)
