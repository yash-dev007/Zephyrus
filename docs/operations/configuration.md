# Configuration

**What this covers:** environment variables, `data/settings.json`, `data/features.json`, and data paths.
**Who it is for:** operators and developers configuring Zephyrus.

## Where configuration lives

- **`.env`** - deployment-level defaults and secrets loaded at startup. `.env.example` documents the common variables.
- **`data/settings.json`** - application settings changed in the Settings UI or through `/api/auth/settings`.
- **`data/features.json`** - feature flags changed in Admin -> Features or through `/api/auth/features`.
- **`data/auth.json`** - users, privileges, admin flags, signup state.
- **`data/user_prefs.json`** - per-user preferences.
- **`src/constants.py`** - paths and defaults; `ZEPHYRUS_DATA_DIR` moves the data root.

## Environment variables

### Core and deployment

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_BIND` | `127.0.0.1` | Compose host bind address. |
| `APP_PORT` | `7000` | Compose host port and `internal_api_base()` port. |
| `APP_DATA_DIR` | `./data` | Compose host data directory. |
| `APP_LOGS_DIR` | `./logs` | Compose host logs directory. |
| `APP_PUBLIC_URL` | unset | External HTTPS origin behind a reverse proxy; used for shutdown origin checks and MCP OAuth callbacks. |
| `ALLOWED_ORIGINS` | `http://localhost,http://127.0.0.1` | CORS allowed origins. |
| `AUTH_ENABLED` | `true` | Enable authentication middleware. |
| `LOCALHOST_BYPASS` | `false` | Development-only auth bypass for direct loopback requests. |
| `SECURE_COOKIES` | `false` | Mark session cookies Secure. |
| `DATABASE_URL` | `sqlite:///./data/app.db` | SQLAlchemy database URL. |
| `ZEPHYRUS_DATA_DIR` | platform default under app root | Move the data root. |
| `ZEPHYRUS_ADMIN_USER` | `admin` | First admin username. |
| `ZEPHYRUS_ADMIN_PASSWORD` | generated | First admin password (do not commit). |
| `ZEPHYRUS_SKIP_ADMIN_PROMPT` | unset | Skip interactive admin prompt in `setup.py`. |
| `ZEPHYRUS_INTERNAL_BASE` | `http://127.0.0.1:${APP_PORT}` | Base URL for internal loopback calls. |
| `ZEPHYRUS_INTERNAL_TOKEN` | generated at startup | Internal tool loopback token (normally not set manually). |
| `REQUEST_HARD_TIMEOUT` | `45` | Hard request timeout in seconds. |
| `WEB_CONCURRENCY` | `1` | Uvicorn worker count; >1 warns about subagent state. |
| `PUID` / `PGID` | `1000` | Container user/group IDs. |
| `ZEPHYRUS_STARTUP_WARMUPS` | unset | Enable startup tool-index and endpoint warmups. |
| `ZEPHYRUS_MODEL_KEEPALIVE` | unset | Enable periodic endpoint keepalive. |
| `ZEPHYRUS_INPROCESS_TASKS` | `1` | Run the in-process task scheduler; set `0` for external cron. |
| `ZEPHYRUS_INPROCESS_POLLERS` | `1` | Compose default for in-process pollers. |
| `ZEPHYRUS_SCRIPT_HOST` | `localhost` | Host for scheduled `run_script` actions. |
| `ZEPHYRUS_SINGLE_USER` | `1` | Single-user fallback behavior for calendar/contacts. |
| `ZEPHYRUS_FALLBACK_OWNER` | `owner@localhost` | Fallback owner in single-user mode. |
| `ZEPHYRUS_SLOW_REQUEST_LOG_SECONDS` | unset | Slow request logging threshold. |
| `ZEPHYRUS_SKIP_RUN_HINT` | unset | Skip run hint. |

### Models and providers

| Variable | Default | Purpose |
| --- | --- | --- |
| `LLM_HOST` | `localhost` | Default LLM host. |
| `LLM_HOSTS` | unset | Comma-separated hosts for discovery. |
| `OPENAI_API_KEY` | unset | Optional OpenAI key. |
| `OLLAMA_BASE_URL` / `OLLAMA_URL` | unset | Ollama base URL. |
| `RESEARCH_LLM_ENDPOINT` | unset | Research LLM endpoint. |
| `LLM_CA_BUNDLE` | unset | Extra CA bundle for private-CA providers. |
| `LLM_CONNECT_TIMEOUT` | unset | LLM connect timeout. |
| `ZEPHYRUS_MISTRAL_REASONING_EFFORT` | unset | Mistral reasoning effort. |
| `ZEPHYRUS_ALLOW_OLLAMA_CLI_SCAN` | unset | Allow Ollama CLI scan. |
| `ZEPHYRUS_LOCAL_MODEL_GATE` | unset | Local model gate. |
| `CHATGPT_SUBSCRIPTION_BASE_URL` | unset | ChatGPT subscription base URL. |
| `OAUTH_REDIRECT_BASE_URL` | unset | OAuth redirect base override. |

### Search and web

| Variable | Default | Purpose |
| --- | --- | --- |
| `SEARXNG_INSTANCE` | `http://localhost:8080` | SearXNG URL. |
| `SEARXNG_SECRET` | generated in Compose | SearXNG cookie/CSRF secret. |
| `SEARXNG_GENERAL_ENGINES` | `yandex,mwmbl` in Compose | General search engines. |
| `SEARXNG_NEWS_ENGINES` | `bing news,yandex,mwmbl` in Compose | News engines. |
| `SEARXNG_FALLBACK_ENGINES` | `bing,google` | Fallback engines. |
| `WEB_SEARCH_TIMEOUT_SECONDS` | `60` | Budget for one agent web search call. |
| `DATA_BRAVE_API_KEY` | unset | Brave Search key. |
| `GOOGLE_API_KEY` / `GOOGLE_PSE_CX` | unset | Google Programmable Search credentials. |
| `TAVILY_API_KEY` | unset | Tavily key. |
| `SERPER_API_KEY` | unset | Serper key. |
| `ZEPHYRUS_BROWSER_MCP_URL` | unset | Browser MCP URL (Compose sets `http://browser:8931/mcp`). |
| `WEB_FETCH_USER_AGENT` | desktop UA | Outbound fetch user agent. |

### Embeddings, vectors, and data

| Variable | Default | Purpose |
| --- | --- | --- |
| `CHROMADB_HOST` | `localhost` | ChromaDB host. |
| `CHROMADB_PORT` | `8100` | ChromaDB port. |
| `CHROMADB_CONNECT_TIMEOUT` | unset | ChromaDB connect timeout. |
| `EMBEDDING_URL` | unset | OpenAI-compatible embeddings endpoint. |
| `EMBEDDING_MODEL` | unset | Embedding model name. |
| `EMBEDDING_API_KEY` | unset | Embedding API key. |
| `EMBEDDING_BATCH_SIZE` | unset | Embedding batch size. |
| `EMBEDDING_MAX_CHARS` | unset | Max chars per embedding input. |
| `EMBEDDING_BLOCK_PRIVATE_IPS` | unset | Block private IPs for embedding endpoint. |
| `FASTEMBED_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Local FastEmbed model. |
| `FASTEMBED_CACHE_PATH` | `<data>/fastembed_cache` | FastEmbed cache path. |
| `FASTEMBED_RETRY_BASE_SECONDS` | `60` | Retry backoff base. |
| `FASTEMBED_RETRY_MAX_SECONDS` | `1800` | Retry backoff max. |
| `HF_TOKEN` / `HUGGING_FACE_HUB_TOKEN` | unset | HuggingFace token for gated models. |
| `HF_HOME` / `HUGGINGFACE_HUB_CACHE` | unset | HuggingFace cache paths. |
| `ZEPHYRUS_MAIL_ATTACHMENTS_DIR` | `<data>/mail-attachments` | Legacy mail attachment path. |
| `IMAGE_BLOCK_PRIVATE_IPS` | `false` | Block private IPs for image result URLs. |
| `CARDDAV_URL`, `CARDDAV_USERNAME`, `CARDDAV_PASSWORD` | unset | CardDAV config fallback. |
| `CARDDAV_BLOCK_PRIVATE_IPS` | unset | Block private IPs for CardDAV. |
| `ZEPHYRUS_ALLOW_PRIVATE_CALDAV` | unset | Allow private CalDAV URLs. |
| `REMINDER_WEBHOOK_BLOCK_PRIVATE_IPS` | unset | Block private IPs for reminder webhooks. |

### Upload limits

| Variable | Default | Purpose |
| --- | --- | --- |
| `ZEPHYRUS_CHAT_UPLOAD_MAX_BYTES` | `10485760` | Chat/agent attachment cap. |
| `ZEPHYRUS_GALLERY_UPLOAD_MAX_BYTES` | `104857600` | Gallery upload cap. |
| `ZEPHYRUS_GALLERY_TRANSFORM_UPLOAD_MAX_BYTES` | `26214400` | Gallery transform input cap. |
| `ZEPHYRUS_MEMORY_IMPORT_MAX_BYTES` | `10485760` | Memory import cap. |
| `ZEPHYRUS_PERSONAL_UPLOAD_MAX_BYTES` | `26214400` | Personal document upload cap. |
| `ZEPHYRUS_ICS_MAX_BYTES` | `10485760` | Calendar ICS import cap. |

### Agent, MCP, and subagents

| Variable | Default | Purpose |
| --- | --- | --- |
| `ZEPHYRUS_AGENT_CONTAINER_IMAGE` | unset | Trusted local Linux image for containerized native shell/Python. |
| `ZEPHYRUS_AGENT_SOCKET` | unset | Unix socket for the persistent agent runner. |
| `ZEPHYRUS_PICKER_DIR` | unset | Shared control directory for the Windows workspace picker. |
| `ZEPHYRUS_PROJECT_SOURCE` | unset | Host project path mounted at `/workspace`. |
| `ZEPHYRUS_DISABLE_MCP` | unset | Disable MCP. |
| `ZEPHYRUS_MCP_ALLOWED_COMMANDS` | unset | Restrict allowed stdio MCP commands. |
| `ZEPHYRUS_COMPACT_WORKSPACE_HISTORY` | unset | Experimental extra workspace-history compression. |
| `ZEPHYRUS_SKILL_READER` | unset | Enable read-only skill reader rollout. |
| `ZEPHYRUS_GLOBAL_SKILLS` | unset | Force user-global skill discovery off (`0`/`false`/`off`) or on (`1`/`true`/`on`). |
| `ZEPHYRUS_ENABLE_HOST_DOCKER` | unset | Enable host Docker access (overlay). |
| `BACKGROUND_TASK_BROWSER_ACTIVE_SECONDS` | unset | Background task foreground gate tuning. |
| `BACKGROUND_TASK_FOREGROUND_GATE` | unset | Background task foreground gate. |
| `BACKGROUND_TASK_MAX_WAIT_SECONDS` | unset | Background task max wait. |
| `BACKGROUND_TASK_QUIET_MS` | unset | Background task quiet period. |

## Global user skills

User-global skill discovery reads `~/.zephyrus/skills` and `~/.agents/skills` read-only (managed `data/skills` always wins). Home resolves with `Path.home()`; there is no `ZEPHYRUS_HOME` relocation variable and `get_default_data_dir()` is unchanged.

`ZEPHYRUS_GLOBAL_SKILLS` is the kill switch and operator override:

- `0` / `false` / `off` forces the feature off.
- `1` / `true` / `on` forces it on.
- Otherwise it is on for `AUTH_ENABLED=false`, a missing `auth.json`, or an `auth.json` with zero or one account; it is off for multi-account auth files and unreadable/malformed auth files.

In a multi-account deployment the feature fails closed by default because the server user's home is shared. Setting `ZEPHYRUS_GLOBAL_SKILLS=1` exposes server-installed global skills to every account by explicit operator choice; per-skill toggles are stored server-wide in `data/global_skill_state.json` (`GLOBAL_SKILL_STATE_FILE`). Per-skill state defaults: `~/.zephyrus/skills` enabled, `~/.agents/skills` disabled; stale toggles for removed folders are ignored.

## `data/settings.json`

Settings are loaded through `src/settings.py` with defaults merged in. Important groups:

- **Models:** `default_endpoint_id`, `default_model`, `default_model_fallbacks`, `utility_endpoint_id`, `utility_model`, `utility_model_fallbacks`, `research_endpoint_id`, `research_model`, `task_endpoint_id`, `task_model`, `teacher_model`, `teacher_enabled`, `teacher_tier2_enabled`, `vision_model`, `vision_enabled`, `vision_model_fallbacks`, `image_gen_enabled`, `image_model`, `image_quality`, `share_defaults_with_users`.
- **Search:** `search_provider`, `search_fallback_chain`, `search_url`, `search_result_count`, `search_safesearch`, provider keys.
- **Research:** `research_max_tokens`, `research_extraction_timeout_seconds`, `research_planning_timeout_seconds`, `research_query_timeout_seconds`, `research_extraction_concurrency`, `research_min_rounds`, `research_max_urls_per_round`, `research_final_report_reserve_seconds`, `research_retention_days`, `research_run_timeout_seconds`.
- **Agent:** `agent_max_tool_calls`, `agent_max_rounds`, `agent_input_token_budget`, `agent_input_token_hard_max`, `agent_stream_timeout_seconds`, `agent_test_idle_seconds`, `tool_path_extra_roots`.
- **Skills:** `skill_autosave_min_confidence`, `skill_max_injected`, `skill_audit_nightly`, `skill_audit_hour`, `skill_audit_batch`.
- **Reminders:** `reminder_channel`, `reminder_llm_synthesis`, `reminder_llm_persona`, `reminder_webhook_integration_id`, `reminder_webhook_payload_template`.
- **UI:** `keybinds`, appearance preferences.
- **Subagents:** `subagents_*` limits and safety settings (see [Subagents](../features/subagents.md)).

## `data/features.json`

Defaults:

```json
{
  "web_search": true,
  "web_fetch": true,
  "deep_research": true,
  "memory": true,
  "document_editor": true,
  "rag": true,
  "sensitive_filter": true,
  "gallery": true,
  "subagents": false
}
```

Feature flags can be changed in Admin -> Features or through `/api/auth/features`. Some features also require per-user privileges (`can_use_agent`, `can_use_browser`, `can_use_bash`, `can_use_documents`, `can_use_research`, `can_generate_images`, `can_manage_memory`).

## Related pages

- [Getting started](../setup.md)
- [Deployment](deployment.md)
- [Security](../security/README.md)
- [Data reference](../api/data-reference.md)
