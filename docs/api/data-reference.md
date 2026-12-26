# Data reference

**What this covers:** the database tables, their main columns, the JSON state files, and the `data/` directory layout.
**Who it is for:** developers writing queries or migrations, and operators backing up or inspecting state.

## Database

The default database is SQLite at `data/app.db` (`DATABASE_URL` overrides it). Models are defined in `core/database.py`. Encrypted columns use `EncryptedText` / `EncryptedJSON` with the Fernet key at `data/.app_key`.

### `sessions`

`id` (PK), `name`, `endpoint_url`, `model`, `owner`, `rag`, `archived`, `folder`, `workspace`, `headers` (encrypted JSON), `last_accessed`, `last_message_at`, `is_important`, `message_count`, `total_input_tokens`, `total_output_tokens`, `mode` (`agent`, `chat`, `research`), `crew_member_id`, timestamps.

### `chat_messages`

`id` (PK), `session_id` (FK `sessions.id`, cascade), `role`, `content`, `meta_data` (JSON string), `timestamp`.

### `documents` and `document_versions`

`documents`: `id` (PK), `session_id` (FK, set null), `title`, `language`, `current_content`, `version_count`, `is_active`, `archived`, `owner`, `tidy_verdict`, timestamps.

`document_versions`: `id` (PK), `document_id` (FK, cascade), `version_number`, `content`, `summary`, `source` (`ai` or `user`), `created_at`.

### `gallery_albums` and `gallery_images`

`gallery_albums`: `id` (PK), `name`, `description`, `cover_id`, `owner`, timestamps.

`gallery_images`: `id` (PK), `filename` (unique), `prompt`, `caption`, `model`, `size`, `quality`, `tags`, `ai_tags`, `session_id` (FK, set null), `album_id` (FK, set null), `owner`, `is_active`, `favorite`, `file_hash`, `taken_at`, `camera_make`, `camera_model`, `gps_lat`, `gps_lng`, `width`, `height`, `file_size`, timestamps.

### `model_endpoints` and `provider_auth_sessions`

`model_endpoints`: `id` (PK), `name`, `base_url`, `api_key` (encrypted), `is_enabled`, `hidden_models`, `cached_models`, `pinned_models`, `model_type` (`llm` or `image`), `endpoint_kind`, `model_refresh_mode`, `model_refresh_interval`, `model_refresh_timeout`, `supports_tools`, `owner`, `provider_auth_id`, timestamps.

`provider_auth_sessions`: `id` (PK), `provider`, `owner`, `label`, `base_url`, `access_token` (encrypted), `refresh_token` (encrypted), `last_refresh`, `auth_mode`, timestamps.

### `mcp_servers`

`id` (PK), `name`, `transport` (`stdio` or `sse`), `command`, `args` (JSON), `env` (JSON), `url`, `is_enabled`, `oauth_config` (JSON), `disabled_tools` (JSON), `oauth_tokens` (encrypted), timestamps.

### `signatures`, `api_tokens`, `webhooks`

`signatures`: `id` (PK), `owner`, `name`, `data_png` (encrypted), `width`, `height`, `svg` (encrypted), timestamps.

`api_tokens`: `id` (PK), `owner`, `name`, `token_hash`, `token_prefix`, `scopes`, `is_active`, `last_used_at`, timestamps.

`webhooks`: `id` (PK), `name`, `url`, `secret` (encrypted), `events`, `is_active`, `last_triggered_at`, `last_status_code`, `last_error`, timestamps.

### `user_tools` and `user_tool_data`

`user_tools`: `id` (PK), `name`, `description`, `icon`, `html_content`, `scope` (`global` or session id), `session_id` (FK, set null), `owner`, `is_pinned`, `is_active`, `version`, `author`, timestamps.

`user_tool_data`: `id` (PK autoincrement), `tool_id` (FK, cascade), `key`, `value`, `created_at`, `updated_at`.

### `crew_members`

`id` (PK), `owner`, `name`, `avatar`, `user_name`, `personality`, `model`, `endpoint_url`, `greeting`, `enabled_tools` (JSON or `all`), `session_id` (FK, set null), `is_active`, `sort_order`, `is_default_assistant`, `timezone`, timestamps.

### `scheduled_tasks` and `task_runs`

`scheduled_tasks`: `id` (PK), `owner`, `name`, `prompt`, `task_type` (`llm`, `action`, `research`), `action`, `schedule`, `scheduled_time`, `scheduled_day`, `scheduled_date`, `trigger_type` (`schedule`, `event`, `webhook`), `trigger_event`, `trigger_count`, `trigger_counter`, `next_run`, `last_run`, `status` (`active`, `paused`, `completed`), `output_target`, `session_id` (FK, set null), `model`, `endpoint_url`, `run_count`, `cron_expression`, `then_task_id`, `webhook_token`, `crew_member_id`, `character_id`, `max_steps`, `notifications_enabled`, timestamps.

`task_runs`: `id` (PK), `task_id` (FK), `started_at`, `finished_at`, `status`, `result`, `error`, `tokens_used`, `steps`, `model`.

### `memories`

`id` (PK), `text`, `category`, `source`, `owner`, `session_id`, `timestamp`.

### `notes`

`id` (PK), `owner`, `title`, `content`, `items` (JSON), `note_type`, `color`, `label`, `pinned`, `archived`, `due_date`, `source`, `session_id`, `sort_order`, `image_url`, `repeat`, `ai_classification`, `ai_content_hash`, `agent_session_id`, timestamps.

### `calendars`, `calendar_events`, `caldav_deleted_events`

`calendars`: `id` (PK), `owner`, `name`, `color`, `source`, `account_id`, `caldav_base_url`, timestamps.

`calendar_events`: `uid` (PK), `calendar_id` (FK), `summary`, `description`, `location`, `dtstart`, `dtend`, `all_day`, `is_utc`, `rrule`, `recurrence_exdates`, `color`, `status`, `importance`, `event_type`, `last_pinged`, `origin`, `remote_href`, `remote_etag`, `caldav_sync_pending`.

`caldav_deleted_events`: `uid` (PK), `owner`, `calendar_id`, `remote_href`, `remote_etag`, `caldav_base_url`, `summary`, `last_error`.

### `editor_drafts` and `integrations`

`editor_drafts`: `id` (PK), `owner`, `name`, `source_image_id`, `width`, `height`, `payload`, `thumbnail`, `is_active`, timestamps.

`integrations`: `id` (PK), `owner`, `name`, `type`, `config`, `enabled`, timestamps.

## JSON state files

| File | Contents |
| --- | --- |
| `data/auth.json` | Users, password hashes, admin flags, privileges, signup state. |
| `data/sessions.json` | Session tokens and auth session state. |
| `data/settings.json` | Application settings (models, search, reminders, agent limits, and more). |
| `data/features.json` | Feature flags. |
| `data/user_prefs.json` | Per-user preferences. |
| `data/presets.json` | Presets, custom preset, user templates, group presets. |
| `data/integrations.json` | Generic API integrations. |
| `data/contacts.json` | Local contacts when CardDAV is not configured. |
| `data/memory.json` | Memory entries. |
| `data/skills.json` | Legacy skills store. |
| `data/cookbook_state.json` | Cookbook servers, tasks, environment, presets. |
| `data/subagents_state.json` | Durable subagent records. |
| `data/subagents_plans.json` | Subagent task plans. |
| `data/vault.json` | Vault config and session key (restricted permissions). |
| `data/embedding_endpoint.json` | Custom embedding endpoint. |
| `data/model_capabilities.json` | Detected tool-calling capabilities. |
| `data/bg_jobs.json` | Background shell job state. |
| `data/tidy_calendar_state.json` | Calendar tidy state. |
| `data/.app_key` | Fernet key for encrypted values. |

## Data directory

| Path | Contents |
| --- | --- |
| `data/app.db` | SQLite database. |
| `data/logs/app.log` | Rotating app log. |
| `data/uploads/` | Chat/agent uploads. |
| `data/personal_docs/` | Personal documents for RAG. |
| `data/personal_uploads/` | Personal document uploads by owner. |
| `data/rag/` | RAG indexes. |
| `data/chroma/` | Local ChromaDB data (native installs). |
| `data/memory_vectors/` | Memory vector store. |
| `data/fastembed_cache/` | FastEmbed model cache. |
| `data/generated_images/` | Generated and gallery images. |
| `data/gallery/`, `data/gallery_uploads/` | Gallery storage. |
| `data/deep_research/` | Research reports and checkpoints. |
| `data/skills/` | `SKILL.md` trees by category. |
| `data/subagents/` | Subagent sandbox workspaces. |
| `data/subagent-home/` | Scratch home for subagent shells. |
| `data/mcp_oauth/` | MCP OAuth keys and tokens. |
| `data/ssh/` | Cookbook SSH identity. |
| `data/huggingface/` | Cookbook model cache (Docker mount). |
| `data/local/` | Cookbook-installed packages (Docker mount). |
| `data/mail-attachments/` | Legacy/cached mail attachments. |
| `data/emoji_cache/` | Cached emoji SVGs. |
| `data/models/`, `data/hwfit/` | Local model and hardware-fit data. |

## Related pages

- [Data model](../architecture/data-model.md)
- [Backup and restore](../operations/backup-restore.md)
- [Configuration](../operations/configuration.md)
