# Codebase guide

**What this covers:** the repository folder structure, the main modules, and where to make common changes.
**Who it is for:** developers who need to find the right file quickly.

## Top-level layout

```text
Zephyrus/
├── app.py                     # FastAPI entrypoint, middleware, router wiring, lifespan
├── launcher.py                # Windows portable launcher entrypoint
├── setup.py                   # First-run setup: dirs, database, admin user
├── core/                      # Shared infrastructure: auth, database, middleware, constants
├── routes/                    # HTTP route handlers by feature
├── src/                       # Application logic: LLM, agent, tools, research, memory, settings
├── services/                  # Service layer: search, memory, research, docs, shell, hwfit, git
├── mcp_servers/               # Built-in stdio MCP servers
├── static/                    # Browser UI: index.html, app.js, js/, style.css, sw.js
├── scripts/                   # CLI tools, maintenance scripts, backup, feature CLIs
├── tests/                     # pytest suite, Node tests, helpers, test tooling
├── docs/                      # Documentation set
├── docker/                    # Entrypoint, browser image, GPU/host-docker/agent overlays
├── deploy/                    # systemd unit and installer
├── config/                    # SearXNG settings and limiter config
├── integrations/              # Claude and Codex skill bundles
├── licenses/                  # Third-party license texts
├── data/                      # Runtime state (gitignored)
├── logs/                      # Runtime logs (gitignored)
├── screenshots/               # Review screenshots (gitignored)
├── Dockerfile                 # Main image
├── Dockerfile.agent           # Coding-agent sandbox image
├── docker-compose.yml         # Default stack
├── docker-compose.gpu-*.yml   # Standalone GPU stacks for stack UIs
├── requirements.txt           # Core Python dependencies
├── requirements-optional.txt  # Optional extras (ddgs, PyMuPDF, markitdown)
├── pyproject.toml             # pytest config and taxonomy markers
├── package.json               # Node dev dependency (bombadil)
└── .env.example               # Environment variable reference
```

## Where to make common changes

| I want to change... | Start here | Also check |
| --- | --- | --- |
| An HTTP endpoint | `routes/<feature>_routes.py` | `app.py` router registration, `docs/api/endpoints.md` |
| Authentication, users, privileges | `core/auth.py`, `routes/auth_routes.py` | `core/middleware.py`, [threat model](../security/threat-model.md), security tests |
| Database schema or query | `core/database.py` | `docs/architecture/data-model.md`, migrations in `core/database.py` |
| A new setting or feature flag | `src/settings.py` | `routes/auth_routes.py` settings/features endpoints, `docs/operations/configuration.md` |
| Model calls or provider behavior | `src/llm_core.py`, `src/llm/`, `src/endpoint_resolver.py` | `routes/model_routes.py`, `docs/features/models-and-providers.md` |
| Agent loop or tool policy | `src/agent_loop.py`, `src/agent/`, `src/tool_policy.py` | `src/tool_security.py`, `src/tool_schemas.py`, `docs/architecture/agent-runtime.md` |
| A tool implementation | `src/agent_tools/` or `src/tools/` | `src/tool_schemas.py`, `src/tool_index.py`, `src/tool_execution.py` |
| Subagents | `src/subagents/` | `routes/chat_routes.py`, `docs/features/subagents.md` |
| Deep Research | `src/deep_research.py`, `src/research_handler.py`, `routes/research/research_routes.py` | `docs/features/deep-research.md` |
| Web search | `services/search/`, `routes/search_routes.py` | `docs/features/search-and-web.md` |
| Memory or skills | `services/memory/`, `routes/memory/memory_routes.py`, `routes/skills_routes.py` | `docs/features/memory-and-skills.md` |
| Documents or Library | `routes/document/`, `static/js/document.js`, `static/js/documentLibrary.js` | `docs/features/documents-and-library.md` |
| Gallery or image editor | `routes/gallery/`, `static/js/gallery.js`, `static/js/editor/` | `docs/features/gallery-and-editor.md` |
| Notes, tasks, calendar, contacts | `routes/note_routes.py`, `routes/task_routes.py`, `routes/calendar_routes.py`, `routes/contacts/` | `docs/features/notes-tasks-calendar-contacts.md` |
| Cookbook | `routes/cookbook_routes.py`, `routes/cookbook_helpers.py`, `services/hwfit/`, `static/js/cookbook*.js` | `docs/features/cookbook.md` |
| MCP, webhooks, tokens | `routes/mcp_routes.py`, `routes/webhook_routes.py`, `routes/api_token_routes.py`, `src/mcp_manager.py` | `docs/features/integrations-mcp.md` |
| Frontend UI | `static/index.html`, `static/app.js`, `static/js/<feature>.js`, `static/style.css` | `static/sw.js` cache version, `docs/architecture/frontend.md` |
| Backup or restore | `scripts/zephyrus-backup`, `routes/backup_routes.py` | `docs/operations/backup-restore.md` |
| Deployment | `docker-compose.yml`, `Dockerfile`, `docker/`, `deploy/` | `docs/operations/deployment.md` |
| Tests | `tests/` | `tests/README.md`, `tests/TESTING_STANDARD.md`, `docs/development/testing.md` |

## Project conventions

The short version (full details in [Conventions](../development/conventions.md)):

- Use `src/constants.py` for paths and `internal_api_base()` for internal loopback URLs. Do not hardcode `data/...` or `http://localhost:7000`.
- Preserve authentication, owner scoping, workspace confinement, and outbound URL checks. Add a negative test when changing a permission boundary.
- The browser loads files from `static/` directly. Update the service worker cache version when changing cached assets.
- Use Zephyrus in product copy. Describe storage, remote providers, and permissions accurately. Keep third-party notices intact.
- Save review screenshots under `screenshots/<feature>/`.
- Keep setup instructions in `docs/setup.md` and link new guides from `docs/README.md`.

## Related pages

- [Module reference](modules.md)
- [Architecture overview](../architecture/overview.md)
- [Backend architecture](../architecture/backend.md)
- [Frontend architecture](../architecture/frontend.md)
- [Development guide](../development/README.md)
