# Data model

**What this covers:** the relational schema, JSON state files, and the `data/` directory layout.
**Who it is for:** developers adding persistence, writing migrations, or backing up and troubleshooting data.

## Storage overview

Zephyrus uses two persistence styles:

1. **SQLAlchemy models** in `core/database.py`, stored in SQLite by default (`data/app.db`). `DATABASE_URL` can point at another SQLAlchemy-supported database.
2. **JSON and file state** under `data/`, with paths defined in `src/constants.py`. `ZEPHYRUS_DATA_DIR` moves the whole data root.

Encrypted columns use `EncryptedText` / `EncryptedJSON` with a Fernet key stored at `data/.app_key`. The key is created on first use and must be backed up with the database; without it, encrypted values cannot be read.

## Entity relationship diagram

```mermaid
erDiagram
    SESSIONS ||--o{ CHAT_MESSAGES : contains
    SESSIONS ||--o{ DOCUMENTS : owns
    SESSIONS ||--o{ GALLERY_IMAGES : references
    SESSIONS ||--o{ USER_TOOLS : scopes
    SESSIONS ||--o{ CREW_MEMBERS : pins
    SESSIONS ||--o{ SCHEDULED_TASKS : outputs
    DOCUMENTS ||--o{ DOCUMENT_VERSIONS : versions
    GALLERY_ALBUMS ||--o{ GALLERY_IMAGES : groups
    PROVIDER_AUTH_SESSIONS ||--o{ MODEL_ENDPOINTS : auth
    USER_TOOLS ||--o{ USER_TOOL_DATA : stores
    SCHEDULED_TASKS ||--o{ TASK_RUNS : runs
    CALENDARS ||--o{ CALENDAR_EVENTS : contains
    CALENDARS ||--o{ CALENDAR_DELETED_EVENTS : tombstones

    SESSIONS {
        string id PK
        string name
        string endpoint_url
        string model
        string owner
        bool rag
        bool archived
        string folder
        string workspace
        json headers
        string mode
        string crew_member_id
    }
    CHAT_MESSAGES {
        string id PK
        string session_id FK
        string role
        text content
        text metadata
        datetime timestamp
    }
    DOCUMENTS {
        string id PK
        string session_id FK
        string title
        string language
        text current_content
        int version_count
        bool is_active
        bool archived
        string owner
        string tidy_verdict
    }
    DOCUMENT_VERSIONS {
        string id PK
        string document_id FK
        int version_number
        text content
        string summary
        string source
        datetime created_at
    }
    GALLERY_ALBUMS {
        string id PK
        string name
        text description
        string cover_id
        string owner
    }
    GALLERY_IMAGES {
        string id PK
        string filename
        text prompt
        text caption
        string model
        string tags
        text ai_tags
        string session_id FK
        string album_id FK
        string owner
        bool favorite
        string file_hash
    }
    MODEL_ENDPOINTS {
        string id PK
        string name
        string base_url
        text api_key
        bool is_enabled
        text hidden_models
        text cached_models
        text pinned_models
        string model_type
        string owner
        string provider_auth_id
    }
    PROVIDER_AUTH_SESSIONS {
        string id PK
        string provider
        string owner
        string label
        string base_url
        text access_token
        text refresh_token
        datetime last_refresh
        string auth_mode
    }
    MCP_SERVERS {
        string id PK
        string name
        string transport
        string command
        text args
        text env
        string url
        bool is_enabled
        text oauth_config
        text disabled_tools
        text oauth_tokens
    }
    SIGNATURES {
        string id PK
        string owner
        string name
        text data_png
        int width
        int height
        text svg
    }
    API_TOKENS {
        string id PK
        string owner
        string name
        string token_hash
        string token_prefix
        string scopes
        bool is_active
        datetime last_used_at
    }
    WEBHOOKS {
        string id PK
        string name
        string url
        string secret
        string events
        bool is_active
        datetime last_triggered_at
        int last_status_code
        string last_error
    }
    USER_TOOLS {
        string id PK
        string name
        text description
        text html_content
        string scope
        string session_id FK
        string owner
        bool is_pinned
        bool is_active
        int version
    }
    USER_TOOL_DATA {
        int id PK
        string tool_id FK
        string key
        text value
    }
    CREW_MEMBERS {
        string id PK
        string owner
        string name
        string avatar
        string user_name
        text personality
        string model
        string endpoint_url
        text greeting
        text enabled_tools
        string session_id FK
        bool is_default_assistant
        string timezone
    }
    SCHEDULED_TASKS {
        string id PK
        string owner
        string name
        text prompt
        string task_type
        string action
        string schedule
        string scheduled_time
        int scheduled_day
        datetime scheduled_date
        string trigger_type
        string trigger_event
        int trigger_count
        datetime next_run
        datetime last_run
        string status
        string output_target
        string session_id FK
        string model
        string endpoint_url
        string cron_expression
        string then_task_id
        string webhook_token
        string crew_member_id
        int run_count
    }
    TASK_RUNS {
        string id PK
        string task_id FK
        datetime started_at
        datetime finished_at
        string status
        text result
        text error
        int tokens_used
        int steps
        string model
    }
    MEMORIES {
        string id PK
        text text
        string category
        string source
        string owner
        string session_id
        datetime timestamp
    }
    NOTES {
        string id PK
        string owner
        string title
        text content
        text items
        string note_type
        string color
        string label
        bool pinned
        bool archived
        string due_date
        string source
        string session_id
        int sort_order
        string image_url
        string repeat
        text ai_classification
    }
    CALENDARS {
        string id PK
        string owner
        string name
        string color
        string source
        string account_id
        string caldav_base_url
    }
    CALENDAR_EVENTS {
        string uid PK
        string calendar_id FK
        string summary
        text description
        string location
        datetime dtstart
        datetime dtend
        bool all_day
        bool is_utc
        string rrule
        text recurrence_exdates
        string color
        string status
        string importance
        string event_type
        datetime last_pinged
        string origin
        string remote_href
        string remote_etag
        bool caldav_sync_pending
    }
    CALENDAR_DELETED_EVENTS {
        string uid PK
        string owner
        string calendar_id
        string remote_href
        string remote_etag
        string caldav_base_url
        string summary
        string last_error
    }
    EDITOR_DRAFTS {
        string id PK
        string owner
        string name
        string source_image_id
        int width
        int height
        text payload
        text thumbnail
        bool is_active
    }
    INTEGRATIONS {
        string id PK
        string owner
        string name
        string type
        text config
        bool enabled
    }
```

**What to take from this diagram:** most user-owned rows carry an `owner` column used for owner scoping. Sessions and documents are linked; calendar events belong to calendars; scheduled tasks produce task runs. JSON state files hold the remaining small state.

## Table summary

| Table | Purpose |
| --- | --- |
| `sessions` | Chat sessions: name, endpoint, model, owner, RAG/archive flags, workspace, encrypted headers, mode, assistant link. |
| `chat_messages` | Messages per session with role, content, JSON metadata, timestamp. |
| `documents` | Document editor documents with title, language, current content, version count, owner, tidy verdict. |
| `document_versions` | Immutable document versions with content, summary, source (`ai` or `user`), timestamp. |
| `gallery_albums` | Gallery albums with name, description, cover image, owner. |
| `gallery_images` | Gallery images with prompt, caption, model, tags, AI tags, album, owner, favorite, hash, EXIF fields. |
| `model_endpoints` | Configured LLM/image endpoints with base URL, encrypted API key, enabled flag, cached/hidden/pinned models, owner, provider auth link. |
| `provider_auth_sessions` | OAuth/device-flow provider sessions with encrypted access/refresh tokens. |
| `mcp_servers` | MCP server definitions (stdio/SSE), command/args/env/url, OAuth config and tokens, disabled tools. |
| `signatures` | Saved PNG/SVG signatures, encrypted at rest. |
| `api_tokens` | Hashed API tokens with prefix, scopes, owner, active flag, last used time. |
| `webhooks` | Outgoing webhooks with URL, encrypted secret, event list, status fields. |
| `user_tools` / `user_tool_data` | User-defined HTML tools and their key/value data. |
| `crew_members` | Personas/assistants, including the per-user default assistant and its pinned session. |
| `scheduled_tasks` | Scheduled, event-triggered, or webhook-triggered tasks with schedule, action, output target, model, and chaining. |
| `task_runs` | Execution history for scheduled tasks. |
| `memories` | Persistent memory rows (the memory manager also uses `data/memory.json`). |
| `notes` | Notes/checklists with pin/archive, due date, repeat, labels, colors, AI classification. |
| `calendars` / `calendar_events` / `caldav_deleted_events` | Local and CalDAV calendars, events, recurrence, and deletion tombstones. |
| `editor_drafts` | Persisted in-progress gallery editor sessions. |
| `integrations` | Generic API integrations with type, config, enabled flag, owner. |

## JSON state files under `data/`

Paths are defined in `src/constants.py`:

| Path | Purpose |
| --- | --- |
| `data/auth.json` | Users, password hashes, admin flags, privileges, signup state. |
| `data/sessions.json` | Persisted session tokens and auth session state. |
| `data/settings.json` | Application settings (models, search, reminders, agent limits, and more). |
| `data/features.json` | Feature flags (`web_search`, `web_fetch`, `deep_research`, `memory`, `document_editor`, `rag`, `sensitive_filter`, `gallery`, `subagents`). |
| `data/user_prefs.json` | Per-user preferences. |
| `data/presets.json` | Prompt presets, custom preset, user templates, group presets. |
| `data/integrations.json` | Generic API integrations. |
| `data/contacts.json` | Local contacts when CardDAV is not configured. |
| `data/memory.json` | Memory entries (also mirrored in the `memories` table). |
| `data/skills.json` | Legacy skills store; current skills live as `SKILL.md` files under `data/skills/`. |
| `data/cookbook_state.json` | Cookbook servers, tasks, environment, and presets. |
| `data/subagents_state.json` | Durable subagent records. |
| `data/subagents_plans.json` | Subagent task plans. |
| `data/vault.json` | Vault server URL, email, and Bitwarden session key (restricted permissions). |
| `data/embedding_endpoint.json` | Custom embedding endpoint configuration. |
| `data/model_capabilities.json` | Detected tool-calling capabilities per endpoint/model. |
| `data/bg_jobs.json` | Background shell job state. |
| `data/tidy_calendar_state.json` | Calendar tidy state. |
| `data/.app_key` | Fernet key for encrypted columns and secrets. |

## Data directory layout

| Path | Contents |
| --- | --- |
| `data/app.db` | SQLite database. |
| `data/logs/app.log` | Rotating application log. |
| `data/uploads/` | Chat and agent uploads. |
| `data/personal_docs/` | Personal documents indexed for RAG. |
| `data/personal_uploads/` | Personal document uploads. |
| `data/rag/` | RAG indexes. |
| `data/chroma/` | Local ChromaDB data (native installs). |
| `data/memory_vectors/` | Memory vector store. |
| `data/fastembed_cache/` | FastEmbed model cache. |
| `data/generated_images/` | Generated images. |
| `data/gallery/` and `data/gallery_uploads/` | Gallery images and uploads. |
| `data/deep_research/` | Research reports and checkpoints. |
| `data/skills/` | `SKILL.md` skill trees by category. |
| `data/subagents/` | Subagent sandbox workspaces. |
| `data/subagent-home/` | Scratch home for subagent shells. |
| `data/mcp_oauth/` | MCP OAuth keys and tokens. |
| `data/ssh/` | Cookbook SSH identity. |
| `data/huggingface/` | Cookbook model cache (Docker mount). |
| `data/local/` | Cookbook-installed Python packages (Docker mount). |
| `data/mail-attachments/` | Legacy/cached mail attachments (not used by current routes). |
| `data/emoji_cache/` | Cached emoji SVGs. |
| `data/models/`, `data/hwfit/` | Local model and hardware-fit data. |

## Migrations and compatibility

- `core/database.py` creates tables with `Base.metadata.create_all` and runs lightweight in-place migrations for legacy columns and owner backfills.
- `scripts/update_database.py` exists for database updates; take a backup first (see [Backup and restore](../operations/backup-restore.md)).
- `scripts/claim_ownerless.py` claims ownerless rows for a specific user.
- `scripts/migrate_faiss_to_chroma.py` migrates legacy FAISS indexes to ChromaDB.
- `scripts/index_documents.py` indexes documents for RAG.

## Related pages

- [Data reference](../api/data-reference.md) - table-by-table reference and JSON file details.
- [Backup and restore](../operations/backup-restore.md)
- [Configuration](../operations/configuration.md)
