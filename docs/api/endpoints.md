# Endpoint reference

**What this covers:** the HTTP routes registered by Zephyrus, grouped by domain.
**Who it is for:** developers integrating with or debugging the API.

The live OpenAPI schema at `/openapi.json` and Swagger UI at `/docs` are authoritative for request/response models. This page lists the route surface from `routes/` and `app.py`.

## Auth and users (`/api/auth`)

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/auth/setup` | Create the first admin account. |
| POST | `/api/auth/signup` | Register a user when open signup is enabled. |
| POST | `/api/auth/login` | Log in and set the session cookie. |
| POST | `/api/auth/shutdown` | Shut down the server (admin or direct loopback with auth disabled). |
| POST | `/api/auth/logout` | Log out. |
| GET | `/api/auth/status` | Auth status. |
| GET | `/api/auth/policy` | Password/auth policy. |
| POST | `/api/auth/change-password` | Change password. |
| POST | `/api/auth/2fa/setup` | Start TOTP setup. |
| POST | `/api/auth/2fa/confirm` | Confirm TOTP setup. |
| POST | `/api/auth/2fa/disable` | Disable TOTP. |
| GET | `/api/auth/2fa/status` | TOTP status. |
| GET | `/api/auth/users` | List users (admin). |
| POST | `/api/auth/users` | Create user (admin). |
| PUT | `/api/auth/users/{username}/privileges` | Set privileges (admin). |
| PUT | `/api/auth/users/{username}/rename` | Rename user and migrate owner data (admin). |
| PUT | `/api/auth/users/{username}/admin` | Promote/demote admin (admin). |
| POST | `/api/auth/signup-toggle` | Deprecated toggle for open signup. |
| PUT | `/api/auth/open-signup` | Set open signup state (admin). |
| DELETE | `/api/auth/users` | Delete user (admin). |
| GET/POST | `/api/auth/features` | Read/update feature flags (admin). |
| GET/POST | `/api/auth/settings` | Read/update settings (admin). |
| GET | `/api/auth/integrations` | List integrations. |
| GET | `/api/auth/integrations/presets` | Integration presets. |
| POST | `/api/auth/integrations` | Add integration. |
| PUT/DELETE | `/api/auth/integrations/{integration_id}` | Update/delete integration. |
| POST | `/api/auth/integrations/{integration_id}/test` | Test integration. |

## Chat and agent

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/chat` | Non-streaming chat completion. |
| POST | `/api/chat_stream` | Streaming chat/agent turn (SSE). |
| GET | `/api/chat/resume/{session_id}` | Reconnect to a detached run stream. |
| POST | `/api/chat/stop/{session_id}` | Stop a run and its subagents. |
| GET | `/api/chat/stream_status/{session_id}` | Run status. |
| POST | `/api/inject_context/{session_id}` | Inject context into a session. |
| GET | `/api/search` | Search messages across sessions. |
| POST | `/api/rewrite` | Rewrite a message (SSE). |
| GET | `/api/chat/{session_id}/background-jobs` | List background shell jobs. |

### Subagents and plans

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/chat/{session_id}/agents` | List agents in a session. |
| GET | `/api/chat/{session_id}/agents/health` | Agent health. |
| GET | `/api/subagents/profiles` | Built-in subagent profiles. |
| GET | `/api/chat/{session_id}/agents/profiles` | Profiles for a session. |
| GET | `/api/chat/{session_id}/agents/{agent_id}` | Agent details. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/cancel` | Cancel. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/pause` | Pause. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/resume` | Resume. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/approve` | Approve a blocked action. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/reject_approval` | Reject an approval. |
| GET | `/api/chat/{session_id}/agents/{agent_id}/artifacts` | Artifact manifest. |
| GET | `/api/chat/{session_id}/agents/{agent_id}/diff` | Staged diff. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/integrate` | Apply staged changes. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/reject` | Reject staged changes. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/retry` | Retry. |
| POST | `/api/chat/{session_id}/agents/{agent_id}/message` | Send an instruction. |
| POST | `/api/chat/{session_id}/agents/spawn` | Spawn agents. |
| GET | `/api/chat/{session_id}/agents/{agent_id}/sandbox` | Sandbox details. |
| GET | `/api/chat/{session_id}/plans/latest` | Latest plan. |
| GET | `/api/chat/{session_id}/plans/{plan_id}` | Plan details. |
| PUT | `/api/chat/{session_id}/plans/{plan_id}` | Edit plan. |
| POST | `/api/chat/{session_id}/plans/{plan_id}/approve` | Approve plan. |
| POST | `/api/chat/{session_id}/plans/{plan_id}/reject` | Reject plan. |
| GET | `/api/subagents/history` | Cross-session subagent history. |
| GET | `/api/subagents/history/{session_id}` | Session subagent history. |

## Sessions and history

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/sessions` | List active sessions. |
| POST | `/api/session` | Create a session. |
| PATCH | `/api/session/{sid}` | Update a session. |
| POST | `/api/session/{sid}/inject_messages` | Inject messages. |
| POST | `/api/session/{sid}/delete` | Delete a session. |
| DELETE | `/api/session/{sid}` | Delete a session. |
| DELETE | `/api/sessions/all` | Delete all sessions. |
| POST | `/api/session/{sid}/archive` | Archive. |
| POST | `/api/session/{sid}/unarchive` | Unarchive. |
| GET | `/api/sessions/archived` | List archived sessions. |
| GET | `/api/history/{sid}` | Session history (session route). |
| GET | `/api/history/{session_id}` | Session history (history route). |
| GET | `/api/session/{sid}/export` | Export session. |
| POST | `/api/sessions/save` | Save sessions. |
| POST | `/api/session/openai` | OpenAI-compatible session helper. |
| POST | `/api/session/{session_id}/important` | Mark important. |
| POST | `/api/session/{session_id}/compact` | Compact context. |
| POST | `/api/sessions/auto-sort` | Auto-sort sessions. |
| GET | `/api/session/{session_id}/context_info` | Context info. |
| POST | `/api/session/{session_id}/truncate` | Truncate history. |
| POST | `/api/session/{session_id}/message` | Add a message. |
| POST | `/api/session/{session_id}/delete-messages` | Delete messages. |
| POST | `/api/session/{session_id}/edit-message` | Edit a message. |
| POST | `/api/session/{session_id}/mark-stopped` | Mark stopped. |
| POST | `/api/session/{session_id}/update-last-meta` | Update last message metadata. |
| POST | `/api/session/{session_id}/merge-last-assistant` | Merge last assistant messages. |
| POST | `/api/session/{session_id}/fork` | Fork a session. |
| GET | `/api/conversations/topics` | Conversation topics. |

## Models, providers, and embeddings

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/models` | List visible models. |
| GET | `/api/model-endpoints` | List endpoints. |
| POST | `/api/model-endpoints` | Create endpoint. |
| POST | `/api/model-endpoints/test` | Test endpoint. |
| GET | `/api/model-endpoints/{ep_id}/probe` | Probe endpoint (SSE). |
| GET | `/api/model-endpoints/{ep_id}/models` | Endpoint models. |
| PATCH | `/api/model-endpoints/{ep_id}/models` | Update hidden/pinned models. |
| GET | `/api/model-endpoints/{ep_id}/dependents` | Settings/fallbacks using endpoint. |
| PATCH | `/api/model-endpoints/{ep_id}` | Update endpoint. |
| DELETE | `/api/model-endpoints/{ep_id}` | Delete endpoint. |
| GET | `/api/model-endpoints/probe-local` | Probe local ports. |
| GET | `/api/ping` | Ping hosts. |
| GET | `/api/probe` | Probe models. |
| GET | `/api/providers` | Provider metadata. |
| GET | `/api/discover` | Discover local endpoints. |
| GET | `/api/default-chat` | Default chat config. |
| GET/POST | `/api/tools` | List/update tool enablement. |
| GET | `/api/embeddings/models` | List FastEmbed models. |
| POST | `/api/embeddings/models/{model_name:path}/download` | Download model. |
| GET | `/api/embeddings/models/{model_name:path}/status` | Download status. |
| DELETE | `/api/embeddings/models/{model_name:path}` | Delete model. |
| GET/POST/DELETE | `/api/embeddings/endpoint` | Read/set/delete custom embedding endpoint. |

## Search

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/search/config` | Current search configuration. |
| POST | `/api/search` | Standalone search returning `context` and `sources`. |
| GET | `/api/search/providers` | Provider list with availability. |
| POST | `/api/search/query` | Search with a specific provider. |

## Deep Research

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/research/active` | Active research jobs. |
| GET | `/api/research/status/{session_id}` | Job status. |
| POST | `/api/research/cancel/{session_id}` | Cancel job. |
| POST | `/api/research/result/{session_id}` | Read result. |
| GET | `/api/research/report/{session_id}` | HTML report. |
| POST | `/api/research/{session_id}/hide-image` | Hide an image. |
| POST | `/api/research/{session_id}/unhide-images` | Unhide images. |
| GET | `/api/research/library` | Research library. |
| GET | `/api/research/detail/{session_id}` | Full report JSON. |
| POST | `/api/research/{session_id}/archive` | Archive report. |
| DELETE | `/api/research/{session_id}` | Delete report. |
| POST | `/api/research/start` | Start a research job. |
| GET | `/api/research/stream/{session_id}` | Research SSE stream. |
| POST | `/api/research/result-peek/{session_id}` | Peek at result. |
| POST | `/api/research/spinoff/{session_id}` | Start a spinoff job. |

## Memory and skills

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/memory` | List the caller's memories. |
| POST | `/api/memory/debug` | Debug memory relevance. |
| POST | `/api/memory/add` | Add memory. |
| POST | `/api/memory/search` | Search memories. |
| GET | `/api/memory/timeline` | Memory timeline. |
| GET | `/api/memory/by-session/{session_id}` | Memories by session. |
| POST | `/api/memory/extract` | Extract memories. |
| POST | `/api/memory/audit` | Audit memories. |
| POST | `/api/memory/import` | Import memories. |
| POST | `/api/memory/{memory_id}/pin` | Pin memory. |
| GET/PUT/DELETE | `/api/memory/{memory_id}` | Read/update/delete memory. |
| GET | `/api/skills` | List skills. |
| GET | `/api/skills/index` | Skill index. |
| GET | `/api/skills/slash-catalog` | Slash catalog. |
| GET | `/api/skills/builtin` | Built-in skills. |
| GET/PUT/DELETE | `/api/skills/builtin/{name}` | Built-in skill. |
| POST | `/api/skills/import-from-url` | Import skill bundle. |
| POST | `/api/skills/add` | Add skill. |
| POST | `/api/skills/{skill_id}/invoke` | Invoke skill. |
| GET | `/api/skills/{skill_id}` | Read skill. |
| GET/POST | `/api/skills/{skill_id}/markdown` | Read/write `SKILL.md`. |
| POST | `/api/skills/{skill_id}/test` | Test skill. |
| GET | `/api/skills/{skill_id}/test-status` | Test status. |
| POST | `/api/skills/audit-all` | Audit all skills. |
| GET | `/api/skills/audit-all/status` | Audit status. |
| POST | `/api/skills/audit-all/cancel` | Cancel audit. |
| PUT/DELETE | `/api/skills/{skill_id}` | Update/delete skill. |
| POST | `/api/skills/search` | Search skills. |

## Documents and personal docs

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/document` | Create document. |
| POST | `/api/documents/import-pdf` | Import PDF. |
| GET | `/api/documents/library` | Document library. |
| GET | `/api/documents/{session_id}` | Session documents. |
| GET | `/api/document/{doc_id}` | Read document. |
| POST | `/api/document/{doc_id}/archive` | Archive document. |
| POST | `/api/document/{doc_id}/extract-pdf-text` | Extract PDF text. |
| POST | `/api/documents/export-zip` | Export zip. |
| PUT | `/api/document/{doc_id}` | Update content. |
| PATCH | `/api/document/{doc_id}` | Update metadata. |
| DELETE | `/api/document/{doc_id}` | Delete document. |
| GET | `/api/document/{doc_id}/versions` | List versions. |
| GET | `/api/document/{doc_id}/version/{num}` | Read version. |
| POST | `/api/document/{doc_id}/restore/{num}` | Restore version. |
| POST | `/api/documents/tidy` | Tidy documents. |
| POST | `/api/documents/ai-tidy` | AI tidy. |
| POST | `/api/document/{doc_id}/export-pdf/preview` | PDF export preview. |
| GET | `/api/document/{doc_id}/render-pages` | Render pages. |
| GET | `/api/document/{doc_id}/page/{page_no}.png` | Render page PNG. |
| POST | `/api/document/{doc_id}/ai-fill-annotations` | AI-fill annotations. |
| GET | `/api/document/{doc_id}/render-pdf` | Render PDF viewer. |
| GET | `/api/document/{doc_id}/export-pdf` | Export PDF. |
| GET | `/api/personal` | List personal-doc sources. |
| POST | `/api/personal/reload` | Reload personal docs. |
| POST | `/api/personal/add_directory` | Add directory. |
| DELETE | `/api/personal/remove_directory` | Remove directory. |
| POST | `/api/personal/upload` | Upload personal document. |
| DELETE | `/api/personal/file` | Remove file. |

## Gallery and editor

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/gallery/upload` | Upload image. |
| POST | `/api/gallery/{image_id}/replace` | Replace image. |
| POST | `/api/gallery/{image_id}/rename` | Rename image. |
| POST | `/api/gallery/{image_id}/rotate` | Rotate image. |
| POST | `/api/gallery/ai-upscale` | AI upscale. |
| POST | `/api/gallery/style-transfer` | Style transfer. |
| GET | `/api/gallery/tags` | List tags. |
| GET | `/api/gallery/library` | Gallery library. |
| GET/POST | `/api/gallery/albums` | List/create albums. |
| GET | `/api/gallery/stats` | Stats. |
| POST | `/api/gallery/ai-tag-batch` | Batch AI tagging. |
| GET | `/api/gallery/{image_id}` | Read image. |
| PATCH | `/api/gallery/{image_id}` | Update image. |
| POST | `/api/gallery/download-zip` | Download zip. |
| POST | `/api/gallery/clear-user-tags` | Clear user tags. |
| POST | `/api/gallery/clear-ai-tags` | Clear AI tags. |
| POST | `/api/gallery/dedupe-tags` | Dedupe tags. |
| DELETE | `/api/gallery/{image_id}` | Delete image. |
| POST | `/api/image/inpaint` | Inpaint. |
| POST | `/api/image/harmonize` | Harmonize. |
| POST | `/api/image/sharpen` | Sharpen. |
| POST | `/api/image/denoise` | Denoise. |
| POST | `/api/image/upscale-local` | Local upscale. |
| POST | `/api/image/remove-bg` | Remove background. |
| POST | `/api/image/enhance-face` | Enhance face. |
| PUT/DELETE | `/api/gallery/albums/{album_id}` | Update/delete album. |
| POST | `/api/gallery/albums/{album_id}/add` | Add to album. |
| POST | `/api/gallery/albums/{album_id}/remove` | Remove from album. |
| POST | `/api/gallery/{image_id}/favorite` | Toggle favorite. |
| POST | `/api/gallery/{image_id}/ai-tag` | AI-tag image. |
| GET/POST | `/api/editor-drafts` | List/create drafts. |
| GET/PUT/DELETE | `/api/editor-drafts/{draft_id}` | Read/update/delete draft. |

## Notes, tasks, calendar, contacts

| Method | Path | Purpose |
| --- | --- | --- |
| GET/POST | `/api/notes` | List or create notes. |
| GET/PUT/DELETE | `/api/notes/{note_id}` | Read/update/delete note. |
| POST | `/api/notes/{note_id}/pin` | Pin note. |
| POST | `/api/notes/{note_id}/archive` | Archive note. |
| POST | `/api/notes/{note_id}/items/{index}/toggle` | Toggle checklist item. |
| POST | `/api/notes/fire-reminder` | Fire reminder. |
| POST | `/api/notes/reorder` | Reorder notes. |
| GET/POST | `/api/tasks` | List or create tasks. |
| GET/POST | `/api/tasks/onboarding` | Onboarding state. |
| GET | `/api/tasks/notifications` | Task notifications. |
| GET/PUT/DELETE | `/api/tasks/{task_id}` | Read/update/delete task. |
| POST | `/api/tasks/{task_id}/pause` | Pause task. |
| POST | `/api/tasks/{task_id}/resume` | Resume task. |
| POST | `/api/tasks/{task_id}/revert` | Revert task. |
| POST | `/api/tasks/{task_id}/run` | Run task now. |
| POST | `/api/tasks/{task_id}/stop` | Stop task. |
| GET | `/api/tasks/runs/recent` | Recent runs. |
| GET | `/api/tasks/{task_id}/runs` | Task runs. |
| GET | `/api/tasks/meta/output-targets` | Output targets. |
| GET | `/api/tasks/meta/actions` | Built-in actions. |
| GET | `/api/tasks/meta/events` | Event names. |
| POST | `/api/tasks/{task_id}/webhook/{token}` | Webhook trigger. |
| POST | `/api/tasks/{task_id}/webhook-regenerate` | Regenerate webhook token. |
| POST | `/api/tasks/parse` | Parse task text. |
| GET/POST | `/api/calendar/config` | Calendar config. |
| GET/POST | `/api/calendar/config/accounts` | CalDAV accounts. |
| PUT/DELETE | `/api/calendar/config/accounts/{account_id}` | Update/delete account. |
| POST | `/api/calendar/test` | Test CalDAV. |
| POST | `/api/calendar/sync` | Sync CalDAV. |
| GET/POST | `/api/calendar/calendars` | List/create calendars. |
| PUT/DELETE | `/api/calendar/calendars/{cal_id}` | Update/delete calendar. |
| GET/POST | `/api/calendar/events` | List/create events. |
| PUT/DELETE | `/api/calendar/events/{uid}` | Update/delete event. |
| POST | `/api/calendar/import` | Import ICS. |
| GET | `/api/calendar/export/{cal_id}` | Export ICS. |
| POST | `/api/calendar/quick-parse` | Parse event text. |
| GET | `/api/contacts/list` | List contacts. |
| GET | `/api/contacts/search` | Search contacts. |
| POST | `/api/contacts/add` | Add contact. |
| POST | `/api/contacts/import` | Import vCards. |
| GET | `/api/contacts/export` | Export vCards. |
| GET/PUT | `/api/contacts/config` | CardDAV config. |
| DELETE | `/api/contacts/clear` | Clear contacts. |
| PUT/DELETE | `/api/contacts/{uid}` | Update/delete contact. |

## Cookbook, shell, and workspace

| Method | Path | Purpose |
| --- | --- | --- |
| GET/POST | `/api/cookbook/ssh-key` | Read/generate SSH key. |
| POST | `/api/cookbook/test-ssh` | Test SSH. |
| POST | `/api/model/download` | Download model. |
| GET | `/api/model/cached` | Cached models. |
| POST | `/api/model/serve` | Serve model. |
| POST | `/api/cookbook/setup` | Cookbook setup. |
| GET | `/api/cookbook/gpus` | Detect GPUs. |
| POST | `/api/cookbook/kill-pid` | Kill PID. |
| GET/POST | `/api/cookbook/state` | Cookbook state. |
| GET | `/api/cookbook/hf-latest` | Latest HF models. |
| GET | `/api/cookbook/hf-gguf-files` | GGUF files. |
| GET | `/api/cookbook/ollama/library` | Ollama library. |
| GET | `/api/cookbook/vllm-recipe-manifest` | vLLM recipe manifest. |
| GET | `/api/cookbook/vllm-recipe` | vLLM recipe. |
| GET | `/api/cookbook/tasks/status` | Task status. |
| POST | `/api/shell/exec` | Execute shell command. |
| POST | `/api/shell/stream` | Stream shell command (SSE). |
| GET | `/api/cookbook/packages` | Package status. |
| POST | `/api/cookbook/packages/install` | Install package. |
| POST | `/api/cookbook/install-system-deps` | Install system deps. |
| POST | `/api/cookbook/rebuild-engine` | Rebuild engine. |
| POST | `/api/workspace/pick` | Open folder picker. |
| GET | `/api/workspace/pick/{ticket}` | Picker status. |
| GET | `/api/workspace/browse` | Browse server directories. |
| GET | `/api/workspace/vet` | Validate workspace path. |
| POST | `/api/workspace/git` | Git summary/info/create worktree. |
| GET | `/api/hwfit/system` | Hardware summary. |
| GET | `/api/hwfit/models` | Model fit. |
| GET | `/api/hwfit/profiles` | Serve profiles. |
| GET | `/api/hwfit/image-models` | Image model fit. |

## MCP, webhooks, tokens, backup, and admin

| Method | Path | Purpose |
| --- | --- | --- |
| GET/POST | `/api/mcp/servers` | List/add MCP servers. |
| POST | `/api/mcp/servers/{server_id}/reconnect` | Reconnect. |
| PATCH/DELETE | `/api/mcp/servers/{server_id}` | Update/delete. |
| GET | `/api/mcp/tools` | List MCP tools. |
| GET/PATCH | `/api/mcp/servers/{server_id}/tools` | Read/update tools. |
| GET | `/api/mcp/oauth/authorize/{server_id}` | OAuth authorize. |
| GET | `/api/mcp/oauth/callback` | OAuth callback. |
| POST | `/api/mcp/oauth/exchange/{server_id}` | OAuth exchange. |
| GET/POST | `/api/webhooks` | List/create webhooks. |
| POST | `/api/webhooks/{webhook_id}/test` | Test webhook. |
| PATCH/DELETE | `/api/webhooks/{webhook_id}` | Update/delete. |
| POST | `/api/v1/chat` | Sync chat with API token. |
| GET | `/api/tokens` | List tokens. |
| GET | `/api/tokens/profiles` | Token profiles. |
| POST | `/api/tokens` | Create token. |
| PATCH/DELETE | `/api/tokens/{token_id}` | Update/delete token. |
| GET | `/api/export` | Export user data JSON. |
| POST | `/api/import` | Import user data JSON. |
| GET | `/api/diagnostics/services` | Service health. |
| GET | `/api/diagnostics/logs` | App log tail. |
| GET | `/api/db/stats` | Database stats. |
| GET | `/api/rag/stats` | RAG stats. |
| POST | `/api/test-research` | Test research. |
| GET | `/api/cleanup/preview` | Cleanup preview. |
| POST | `/api/cleanup` | Run cleanup. |
| GET | `/api/harness/metrics` | Harness metrics. |
| GET | `/api/harness/runtime` | Harness runtime. |
| DELETE | `/api/admin/wipe/{kind}` | Wipe a category. |
| GET | `/api/prefs` | List user preferences. |
| GET/PUT | `/api/prefs/{key}` | User preference. |
| GET | `/api/presets` | Presets. |
| POST | `/api/presets/custom` | Update custom preset. |
| GET/POST | `/api/presets/templates` | User templates. |
| DELETE | `/api/presets/templates/{template_id}` | Delete template. |
| POST | `/api/presets/expand` | Expand character prompt. |
| GET/POST | `/api/presets/groups` | Group presets. |
| GET | `/api/signatures` | List signatures. |
| POST | `/api/signatures` | Create signature. |
| DELETE | `/api/signatures/{sig_id}` | Delete signature. |
| POST | `/api/upload` | Upload a file. |
| POST | `/api/upload/cleanup` | Cleanup uploads. |
| GET | `/api/upload/stats` | Upload stats. |
| GET | `/api/upload/{file_id}` | Fetch upload. |
| GET/PUT | `/api/upload/{file_id}/vision` | Vision metadata. |
| GET/POST | `/api/vault/config` | Vault config. |
| POST | `/api/vault/login` | Vault login. |
| POST | `/api/vault/unlock` | Vault unlock. |
| POST | `/api/vault/lock` | Vault lock. |
| POST | `/api/vault/logout` | Vault logout. |
| GET | `/api/emoji/{code}.svg` | Emoji SVG. |
| GET | `/api/fonts/custom` | Custom fonts. |
| GET | `/api/assistant/session` | Assistant session. |
| GET/PATCH | `/api/assistant/settings` | Assistant settings. |
| POST | `/api/assistant/run/{task_id}` | Run assistant check-in. |
| GET | `/api/assistant/run-status/{task_id}` | Run status. |
| GET | `/api/assistant/available-timezones` | Timezones. |
| POST | `/api/copilot/device/start` | GitHub Copilot device flow start. |
| POST | `/api/copilot/device/poll` | GitHub Copilot device flow poll. |
| POST | `/api/copilot/device/cancel` | GitHub Copilot device flow cancel. |
| POST | `/api/chatgpt-subscription/device/start` | ChatGPT Subscription device flow start. |
| POST | `/api/chatgpt-subscription/device/poll` | ChatGPT Subscription device flow poll. |
| POST | `/api/chatgpt-subscription/device/cancel` | ChatGPT Subscription device flow cancel. |
| GET | `/api/codex/capabilities` | Codex capabilities. |
| GET | `/api/codex/plugin.zip` | Codex plugin bundle. |
| GET/POST | `/api/codex/todos` | Codex todos. |
| GET/POST | `/api/codex/memory` | Codex memory. |
| DELETE | `/api/codex/memory/{memory_id}` | Delete memory. |
| GET/POST | `/api/codex/calendar/events` | Codex calendar events. |
| DELETE | `/api/codex/calendar/events/{uid}` | Delete event. |
| GET/POST | `/api/codex/documents` | Codex documents. |
| GET/DELETE | `/api/codex/documents/{doc_id}` | Read/delete document. |
| GET | `/api/codex/cookbook/tasks` | Cookbook tasks. |
| GET | `/api/codex/cookbook/servers` | Cookbook servers. |
| GET | `/api/codex/cookbook/output/{session_id}` | Cookbook output. |
| POST | `/api/codex/cookbook/serve` | Serve model. |
| POST | `/api/codex/cookbook/stop/{session_id}` | Stop serve. |
| GET | `/api/codex/cookbook/cached` | Cached models. |
| GET | `/api/codex/cookbook/presets` | Presets. |
| POST | `/api/codex/cookbook/preset/{name}` | Run preset. |
| POST | `/api/codex/cookbook/adopt` | Adopt server. |

## App-level routes

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/` | Main UI. |
| GET | `/login` | Login UI. |
| GET | `/notes`, `/calendar`, `/cookbook`, `/memory`, `/gallery`, `/tasks`, `/library`, `/backgrounds` | Deep-link UI routes. |
| GET | `/favicon.ico` | Favicon. |
| GET | `/api/health` | Health check. |
| GET | `/api/ready` | Readiness check. |
| GET | `/api/version` | Version. |
| GET | `/api/runtime` | Runtime info. |
| POST | `/api/activity/heartbeat` | Activity heartbeat. |
| POST | `/api/client-perf` | Client performance report. |
| GET | `/api/generated-image/{filename}` | Serve a generated/gallery image with owner check. |

## Related pages

- [API reference](README.md)
- [Data reference](data-reference.md)
- [Streaming events](streaming.md)
- [Features](../features/README.md)
