<p align="center"><img alt="Zephyrus" src="static/icons/Zephyrus-Logo.png" width="360"></p>

# Zephyrus

Zephyrus is a self-hosted AI workspace for chat, agentic coding, deep research, document search, and local model management. Connect a model server or a hosted API, give an agent access to a project directory, search your files, and keep notes, tasks, a calendar, and an image gallery in one private web application.

It is designed for trusted users on a private network. Treat it like an admin console: an admin can run shell commands, read and write files, manage model serving, and connect external services.

[Getting started](docs/setup.md) | [Documentation index](docs/README.md) | [Features](docs/features/README.md) | [API reference](docs/api/README.md) | [Operations](docs/operations/deployment.md) | [Security](docs/security/README.md) | [Troubleshooting](docs/reference/troubleshooting.md)

![Zephyrus chat workspace](docs/Zephyrus-Chat.png)

## Key features

- **Chat and agent modes** - streamed chat with multiple models, attachments, incognito chats, plan mode, slash commands, and an agent loop that can read, edit, search, and run commands in a selected workspace.
- **Subagents** - optional dynamic subagents with profiles, task plans, dependency graphs, sandboxed execution, and staged artifact integration.
- **Deep Research** - multi-round planning, web search, evidence extraction, synthesis, and a saved HTML report with citations.
- **Memory and skills** - persistent user memories with vector search, and reusable `SKILL.md` procedures that can be imported, tested, audited, and suggested to the agent.
- **Documents and Library** - a document editor with version history, PDF import/export, a document library, and personal-document retrieval (RAG).
- **Notes, tasks, calendar, contacts** - Google Keep-style notes and reminders, scheduled tasks and event triggers, local and CalDAV calendars, and CardDAV/local contacts.
- **Gallery and image editor** - image upload, albums, tags, favorites, AI tagging, and a canvas editor with inpaint, upscale, background removal, and related tools.
- **Cookbook** - hardware-fit checks, HuggingFace model discovery and downloads, and local or remote model serving with vLLM, SGLang, llama.cpp, Ollama, and Diffusers.
- **Models and providers** - OpenAI-compatible endpoints, provider probing, model fallbacks, embeddings, vision and image models, and OAuth/device-flow provider setup.
- **Integrations** - MCP servers, webhooks, scoped API tokens, Codex and Claude bundles, and generic API integrations.
- **Operations** - Docker Compose deployment, GPU and host-Docker overlays, systemd, native Windows/macOS launchers, backup/restore, diagnostics, and health endpoints.

## Tech stack

| Layer | Technology |
| --- | --- |
| Backend | Python 3.11+ (Docker image uses Python 3.14), FastAPI, Uvicorn |
| Data | SQLAlchemy, SQLite by default (`DATABASE_URL` override), JSON state files under `data/` |
| Vectors and embeddings | ChromaDB client, FastEmbed (ONNX), optional HTTP embedding endpoint |
| Search | SearXNG, Brave, DuckDuckGo, Google Programmable Search, Tavily, Serper |
| Frontend | No-build vanilla ES modules in `static/`, `static/app.js`, `static/js/*.js`, `static/style.css`, service worker `static/sw.js` |
| Integrations | MCP SDK 1.x, webhooks, scoped API tokens, Codex/Claude skill bundles |
| Deployment | Docker Compose, GPU overlays, host-Docker overlay, agent overlay, systemd, native launchers, PyInstaller portable build |
| Tests | pytest, Node `node:test` frontend/streaming tests, focused taxonomy runner |

## Quick start

Install Git and Docker with Compose, then run:

```sh
git clone https://github.com/yash-dev007/Zephyrus.git
cd Zephyrus
cp .env.example .env
docker compose up -d --build
docker compose logs zephyrus
```

1. Open [http://localhost:7000](http://localhost:7000).
2. On first launch, sign in as `admin` with the temporary password printed in the logs, unless you configured `ZEPHYRUS_ADMIN_USER` and `ZEPHYRUS_ADMIN_PASSWORD`.
3. Change the password in **Settings**.
4. Add a model endpoint in **Settings**. You can use Ollama, LM Studio, vLLM, or a hosted provider. The endpoint must be reachable from the Zephyrus container.
5. Select a model and send a message. If the UI is unavailable, check `docker compose ps` and [http://localhost:7000/api/health](http://localhost:7000/api/health). After signing in, `/api/ready` reports database and data-directory readiness.

For native Linux/macOS, Apple Silicon, Windows, GPU support, environment variables, and troubleshooting, see the [setup guide](docs/setup.md). Deployment settings are listed in [`.env.example`](.env.example).

## Documentation

| I want to... | Start here |
| --- | --- |
| Install and run Zephyrus | [Getting started](docs/setup.md) |
| Understand the system | [Architecture overview](docs/architecture/overview.md) |
| Find where to change code | [Codebase guide](docs/codebase/README.md) |
| Learn a feature end to end | [Features](docs/features/README.md) |
| Call the HTTP API | [API reference](docs/api/README.md) |
| Develop and test | [Development](docs/development/README.md) |
| Deploy and operate | [Operations](docs/operations/deployment.md) |
| Review security | [Security](docs/security/README.md) |
| Fix a problem | [Troubleshooting](docs/reference/troubleshooting.md) |

Other project documents: [Contributing](CONTRIBUTING.md), [Security policy](SECURITY.md), [Threat model](docs/security/threat-model.md), [Acknowledgments](ACKNOWLEDGMENTS.md), [Agent instructions](AGENTS.md), [Test guide](tests/README.md).

## Data and permissions

The default SQLite installation stores conversations, settings, uploads, and indexes under `data/`. A deployment can use an external database or vector store. [Back up the application data](docs/operations/backup-restore.md) and any external stores before upgrading.

Model providers can receive prompts, conversation context, document excerpts, and tool results. Web search and integrations can send queries and files to other services. Review your endpoints and tool permissions before working with sensitive material.

Keep authentication enabled. Compose binds the UI to loopback by default. Review the [threat model](docs/security/threat-model.md) before enabling remote access or granting shell and filesystem permissions.

## Development

FastAPI serves the browser UI directly from `static/`. Start with `app.py` for server wiring, `routes/` for HTTP handlers, `core/` for shared infrastructure, and `src/` and `services/` for application logic.

In a Python 3.11+ virtual environment, install the dependencies and run the tests. Some tests also use Node.js and Bash.

```sh
python -m pip install -r requirements.txt
python -m pytest
```

See the [development guide](docs/development/README.md), [test guide](tests/README.md), [contributing guidelines](CONTRIBUTING.md), and [agent instructions](AGENTS.md).

## License

Original Zephyrus code is available under the [MIT License](LICENSE). Third-party code and dependencies retain their [respective licenses and notices](ACKNOWLEDGMENTS.md).
