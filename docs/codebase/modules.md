# Module reference

**What this covers:** a reference list of the main route modules, core modules, `src/` modules, services, scripts, and MCP servers.
**Who it is for:** developers locating the module that owns a behavior.

## Route modules (`routes/`)

| Module | Main responsibility |
| --- | --- |
| `admin_wipe_routes.py` | Admin danger-zone wipes by category (`chats`, `memory`, `skills`, `notes`, `tasks`, `documents`, `gallery`, `calendar`, `__all__`). |
| `api_token_routes.py` | API token CRUD, profiles, and scopes. |
| `assistant_routes.py` | Per-user personal assistant settings and check-in tasks. |
| `auth_routes.py` | Setup, login/logout, signup, users, privileges, 2FA, features, settings, integrations. |
| `backup_routes.py` | JSON export/import of memories, presets, skills, settings, features, preferences, and research. |
| `calendar_routes.py` | Local calendar and event CRUD, CalDAV config/sync, ICS import/export, quick parse. |
| `chat_routes.py` | `/api/chat`, `/api/chat_stream`, resume/stop/status, subagent routes, plans, background jobs, context injection, search, rewrite. |
| `chat_helpers.py` | Shared chat helpers: auth resolution, context building, post-response tasks, privilege enforcement. |
| `cleanup_routes.py` | Cleanup preview and execution for inactive sessions. |
| `codex_routes.py` | Scope-gated `/api/codex/*` endpoints for Codex/Claude agent bundles. |
| `cookbook_helpers.py` | Validators and helpers for Cookbook routes. |
| `cookbook_output.py` | Output shaping and error classification for Cookbook tasks. |
| `cookbook_routes.py` | Model download/serve, cache scan, GPU detection, SSH key/test, Cookbook state, HF/vLLM/Ollama discovery. |
| `copilot_routes.py` | Copilot provider routes. |
| `chatgpt_subscription_routes.py` | ChatGPT subscription device-flow setup. |
| `device_flow.py` | Shared OAuth/device-flow route scaffolding. |
| `diagnostics_routes.py` | Service health, logs, DB stats, RAG stats, research test. |
| `document_helpers.py` | Backward-compat shim for `routes/document/document_helpers.py`. |
| `document_routes.py` | Backward-compat shim for `routes/document/document_routes.py`. |
| `editor_draft_routes.py` | Persisted gallery editor drafts. |
| `embedding_routes.py` | FastEmbed model listing/download/status/delete and custom embedding endpoint config. |
| `emoji_routes.py` | Cached emoji SVG serving. |
| `font_routes.py` | Custom font discovery. |
| `gallery_helpers.py` | Backward-compat shim for `routes/gallery/gallery_helpers.py`. |
| `gallery_routes.py` | Backward-compat shim for `routes/gallery/gallery_routes.py`. |
| `harness_routes.py` | Read-only harness metrics and runtime inventory. |
| `history_routes.py` | Backward-compat shim for `routes/history/history_routes.py`. |
| `hwfit_routes.py` | Hardware-fit system, models, profiles, image models. |
| `mcp_routes.py` | MCP server CRUD, reconnect, tools, OAuth authorize/callback/exchange. |
| `memory_routes.py` | Backward-compat shim for `routes/memory/memory_routes.py`. |
| `model_routes.py` | Model listing, endpoint CRUD/probe/test/models, providers, discovery, default chat, tools. |
| `note_routes.py` | Notes/checklists CRUD, pin/archive, item toggle, reminder firing, reorder. |
| `personal_routes.py` | Personal-docs RAG reload, add/remove directory, upload, delete file. |
| `prefs_routes.py` | Per-user key/value preferences. |
| `preset_routes.py` | Presets, custom preset, user templates, prompt expansion, group presets. |
| `research_routes.py` | Backward-compat shim for `routes/research/research_routes.py`. |
| `search_routes.py` | Search config, standalone search, provider list, provider-specific query. |
| `session_routes.py` | Session CRUD, archive, history, export, save, important, compact, auto-sort, context info. |
| `shell_routes.py` | Shell exec/stream and Cookbook package/system-deps/rebuild endpoints. |
| `signature_routes.py` | Saved signature CRUD. |
| `skills_routes.py` | Skills index, slash catalog, built-in skills, import from URL, add/invoke/test/audit/update/delete/search. |
| `task_routes.py` | Scheduled task CRUD, pause/resume/revert/run/stop, runs, metadata, webhook trigger, parse. |
| `upload_routes.py` | Upload cleanup, stats, file fetch, vision metadata. |
| `vault_routes.py` | Vault config, login, unlock, lock, logout. |
| `webhook_routes.py` | Webhook CRUD/test and sync `/api/v1/chat`. |
| `workspace_routes.py` | Workspace picker, browse, vet, and Git project actions. |
| `_validators.py` | Shared validators for remote host, SSH port, and similar inputs. |

### Route subpackages

| Module | Main responsibility |
| --- | --- |
| `routes/contacts/contacts_routes.py` | CardDAV/local contacts list, search, add, import/export, config, edit/delete, clear. |
| `routes/document/document_routes.py` | Document create/list/library/get/update/patch/delete, versions/restore, PDF import/export/render, tidy, AI tidy, AI fill annotations. |
| `routes/gallery/gallery_routes.py` | Gallery upload/replace/rename/rotate, AI upscale/style transfer, tags, library, albums, stats, AI tagging, download zip, image transforms. |
| `routes/history/history_routes.py` | History fetch, truncate, message add/delete/edit, mark stopped, update last metadata, merge, fork, topics, compact. |
| `routes/memory/memory_routes.py` | Memory debug/add/search/timeline/by-session/extract/audit/import/pin/get/update/delete. |
| `routes/research/research_routes.py` | Research active/status/cancel/result/report, image hide/unhide, library, detail, archive, delete, start, stream, result peek, spinoff. |

## Core modules (`core/`)

| Module | Responsibility |
| --- | --- |
| `core/auth.py` | `AuthManager`, password hashing, sessions, TOTP, users, privileges, reserved usernames. |
| `core/database.py` | SQLAlchemy engine/session, ORM models, encrypted columns, migrations, stats helpers. |
| `core/middleware.py` | `require_admin`, internal tool token, loopback trust, SSE-safe gzip, security headers. |
| `core/session_manager.py` | In-memory session cache and persistence. |
| `core/constants.py` | Re-exports `src.constants`. |
| `core/atomic_io.py` | Atomic JSON/text writes. |
| `core/log_safety.py` | URL/secret redaction for logs. |
| `core/platform_compat.py` | Cross-platform process, shell, chmod, and path helpers. |
| `core/models.py` | Chat message and session dataclasses. |
| `core/exceptions.py` | Domain exceptions. |

## Application modules (`src/`)

### LLM and models

| Module | Responsibility |
| --- | --- |
| `src/llm_core.py` | Provider detection, request building, streaming, fallbacks, model normalization. |
| `src/llm/` | Provider-specific LLM helpers. |
| `src/endpoint_resolver.py` | Resolve endpoints/models/headers for chat, utility, research, task, vision, image. |
| `src/model_discovery.py` | Discover local and configured model endpoints. |
| `src/model_capabilities.py` | Detect native tool-calling support per endpoint/model. |
| `src/model_context.py` | Context window estimation. |
| `src/tls_overrides.py` | Extended TLS trust store for private-CA providers. |
| `src/api_key_manager.py` | Encrypt/decrypt stored API keys. |
| `src/secret_storage.py` | Fernet encryption helpers. |
| `src/copilot.py`, `src/chatgpt_subscription.py` | Provider-specific auth helpers. |

### Agent and tools

| Module | Responsibility |
| --- | --- |
| `src/agent_loop.py` | Streaming agent loop. |
| `src/agent/` | Run preparation, prompts, schemas, round streaming, tool execution, guards, workspace history, events, metrics. |
| `src/agent_tools/` | Native tool implementations and agent bridge. |
| `src/tools/` | Feature tool wrappers. |
| `src/tool_execution.py`, `src/tool_implementations.py` | Tool execution and implementations. |
| `src/tool_policy.py`, `src/tool_security.py` | Per-turn policy and server-side safety. |
| `src/tool_schemas.py`, `src/tool_parsing.py`, `src/tool_index.py`, `src/tool_utils.py` | Tool schemas, parsing, RAG tool selection, utilities. |
| `src/agent_runs.py` | Detached run registry. |
| `src/bg_jobs.py`, `src/bg_monitor.py` | Background shell jobs and auto-continue monitor. |
| `src/context_budget.py`, `src/context_compactor.py` | Token budgeting and compaction. |
| `src/teacher_escalation.py` | Teacher-model escalation. |
| `src/prompt_security.py` | Untrusted-content wrappers. |
| `src/url_safety.py`, `src/url_security.py` | Outbound URL validation. |
| `src/action_intents.py` | Lightweight intent routing hints. |
| `src/interactive_gate.py` | Foreground activity gate for background work. |
| `src/turn_budget.py` | Shared turn budget. |

### Chat, research, memory, and skills

| Module | Responsibility |
| --- | --- |
| `src/chat_processor.py`, `src/chat_handler.py`, `src/chat_helpers.py` | Chat preprocessing, memory commands, context building, post-response tasks. |
| `src/ai_interaction.py` | Model resolution and AI interaction helpers. |
| `src/deep_research.py` | Deep Research engine. |
| `src/research_handler.py`, `src/research_utils.py` | Research job registry, lifecycle, persistence, utilities. |
| `src/visual_report.py` | Standalone HTML report generation. |
| `src/goal_based_extractor.py` | Extraction prompts. |
| `src/memory.py`, `src/memory_vector.py`, `src/memory_provider.py` | Memory manager and vector store. |
| `src/rag_manager.py`, `src/rag_singleton.py`, `src/rag_vector.py`, `src/chroma_client.py`, `src/embeddings.py`, `src/embedding_lanes.py` | RAG, ChromaDB, and embeddings. |
| `src/personal_docs.py` | Personal-docs manager. |
| `src/document_processor.py`, `src/document_actions.py`, `src/office_doc.py`, `src/pdf_forms.py`, `src/pdf_form_doc.py`, `src/pdf_runtime.py`, `src/markitdown_runtime.py` | Document processing, Office/PDF helpers. |
| `src/upload_handler.py`, `src/upload_limits.py`, `src/attachment_refs.py` | Upload handling, limits, attachment references. |
| `src/session_search.py`, `src/session_actions.py`, `src/topic_analyzer.py` | Session search, actions, topic analysis. |

### Settings, tasks, integrations, and operations

| Module | Responsibility |
| --- | --- |
| `src/settings.py`, `src/settings_scrub.py` | Settings/features defaults, load/save, secret scrubbing. |
| `src/constants.py`, `src/runtime_paths.py` | Paths, version, limits, `internal_api_base()`. |
| `src/task_scheduler.py`, `src/builtin_actions.py`, `src/task_action_policy.py`, `src/task_endpoint.py` | Scheduled tasks, built-in actions, policy, endpoint resolution. |
| `src/mcp_manager.py`, `src/mcp_oauth.py`, `src/builtin_mcp.py` | MCP lifecycle, OAuth, built-in servers. |
| `src/webhook_manager.py`, `src/event_bus.py` | Outgoing webhooks and internal events. |
| `src/integrations.py` | Generic API integrations and presets. |
| `src/caldav_sync.py`, `src/caldav_writeback.py` | CalDAV sync and write-back. |
| `src/cookbook_serve_lifecycle.py` | Kills scheduler-launched serves after their window. |
| `src/host_docker_access.py` | Host Docker access policy checks. |
| `src/cleanup_service.py` | Session cleanup. |
| `src/service_health.py` | Consolidated service health reporting. |
| `src/readiness.py` | Database and data-directory readiness checks. |
| `src/rate_limiter.py` | In-memory rate limiting. |
| `src/event_bus.py` | Internal event dispatch. |
| `src/assistant_log.py`, `src/reminder_personas.py`, `src/user_time.py` | Assistant logging, reminder personas, user time helpers. |
| `src/text_helpers.py`, `src/optional_deps.py`, `src/generated_images.py` | Text cleanup, optional dependency helpers, and generated image paths. |

## Services (`services/`)

| Module | Responsibility |
| --- | --- |
| `services/search/` | Provider implementations, ranking, caching, content fetching, extraction, analytics, service facade. |
| `services/memory/` | Memory manager, extractor, vector store, skills manager, skill catalog, `SKILL.md` parser/writer, importer, usage store. |
| `services/research/` | Research handler and service facades. |
| `services/docs/` | Document service facade. |
| `services/shell/` | Shell service facade. |
| `services/hwfit/` | Hardware detection, model fitting, profiles, HuggingFace discovery, image model registry. |
| `services/workspace_git.py` | Git status and native linked worktrees. |

## Scripts (`scripts/`)

| Script | Purpose |
| --- | --- |
| `zephyrus` | Dispatcher for `zephyrus-*` subcommands. |
| `zephyrus-backup` | Snapshot, list, verify, and restore `data/`. |
| `zephyrus-calendar`, `zephyrus-contacts`, `zephyrus-cookbook`, `zephyrus-docs`, `zephyrus-gallery`, `zephyrus-logs`, `zephyrus-mcp`, `zephyrus-memory`, `zephyrus-notes`, `zephyrus-personal`, `zephyrus-preset`, `zephyrus-research`, `zephyrus-sessions`, `zephyrus-signature`, `zephyrus-skills`, `zephyrus-tasks`, `zephyrus-webhook` | Feature CLIs. |
| `check-docker-gpu.sh`, `check-docker-amd-gpu.sh` | GPU passthrough diagnostics and optional setup. |
| `check_agent_docker.py`, `check_compose_agent.py` | Agent container checks. |
| `check_search_answer.py`, `check_search_runtime.py` | Live search acceptance checks. |
| `windows_workspace_picker.py` | Windows desktop folder picker helper for Compose. |
| `lock-requirements.sh` | Generate Docker requirement lock files. |
| `update_database.py` | Database update helper. |
| `claim_ownerless.py` | Claim ownerless data for a user. |
| `migrate_faiss_to_chroma.py` | Migrate legacy FAISS indexes to ChromaDB. |
| `index_documents.py` | Index documents for RAG. |
| `pr_blocker_audit.py` | Read-only pull request overlap audit. |
| `diffusion_server.py` | Minimal OpenAI-compatible image generation server. |
| `hf_download.py` | HuggingFace download helper. |
| `add_hwfit_models.py`, `backfill_model_release_dates.py`, `import_from_vllm_recipes.py` | Hardware-fit/model catalog maintenance. |
| `agent_migration_manifest.py` | Build a neutral agent migration manifest. |
| `encode_previews.sh` | Encode preview media. |

## Built-in MCP servers (`mcp_servers/`)

| Server | Purpose |
| --- | --- |
| `image_gen_server.py` | Image generation MCP server. |
| `memory_server.py` | Memory MCP server. |
| `rag_server.py` | RAG MCP server. |

## Related pages

- [Codebase guide](README.md)
- [Architecture overview](../architecture/overview.md)
- [Endpoint reference](../api/endpoints.md)
- [Data reference](../api/data-reference.md)
