# Chat

**What this covers:** chat modes, streaming, incognito chats, plan mode, attachments, slash commands, group chat, presets, exports, and session management.
**Who it is for:** users learning the chat surface and developers changing chat routes or the chat UI.

## What chat does

Chat is the main conversation surface. A chat belongs to a session (`sessions` table) and uses a selected model endpoint and model. Depending on the toggles and mode, a turn can include:

- Web pre-search (`use_web` / `allow_web_search`).
- Personal-document retrieval (`use_rag`).
- Attachments (uploaded files and images).
- A prompt preset or character.
- Deep Research (`use_research`) or a research job from the panel.
- Agent tools (`mode=agent`), plan mode (`plan_mode=true`), and a workspace folder.
- Incognito mode (no persistence).
- Group chat with multiple models.

## Modes

| Mode | Behavior |
| --- | --- |
| Chat | Direct model conversation with optional web pre-search, RAG, attachments, presets, and memory. |
| Agent | Multi-round tool loop in a selected workspace. See [Agent mode](agent-mode.md). |
| Plan | Read-only modifier on agent mode. The model proposes a checklist; the user approves before execution. |
| Research | Starts or injects Deep Research. See [Deep Research](deep-research.md). |
| Group chat | Multiple models answer in parallel or round-robin. |
| Incognito | Turns stay in memory for context but are not persisted to the database or search index. |

Chat can auto-promote a turn to agent mode for clear note, reminder, or calendar intents. That light promotion withholds shell, code, and file tools so the model uses the note/calendar tools instead.

## Streaming

The browser posts to `POST /api/chat_stream` with `FormData` or JSON. The server returns Server-Sent Events (SSE). The frontend reads the stream and dispatches each event by `type` (or by `delta` for text chunks):

- `delta` - text chunk.
- `agent_prep`, `agent_step` - agent progress.
- `tool_start`, `tool_progress`, `tool_output` - tool activity.
- `doc_stream_open`, `doc_stream_delta` - live document updates.
- `research_progress`, `research_sources`, `research_done` - research progress.
- `web_sources`, `rag_sources`, `memories_used` - context sources.
- `model_info`, `fallback`, `metrics`, `message_saved` - model and usage metadata.
- `budget_exceeded`, `rounds_exhausted`, `teacher_takeover`, `skill_saved`, `plan_generated`, `context_trimmed`, `compacted`, `error`, `loop_breaker_triggered`, `intent_nudge_exhausted`.

Other chat endpoints:

| Endpoint | Purpose |
| --- | --- |
| `POST /api/chat` | Non-streaming chat completion. |
| `POST /api/chat_stream` | Streaming chat/agent turn. |
| `GET /api/chat/resume/{session_id}` | Reconnect to a detached run's SSE stream. |
| `POST /api/chat/stop/{session_id}` | Stop an active run and its subagents. |
| `GET /api/chat/stream_status/{session_id}` | Check whether a run is active. |
| `POST /api/inject_context/{session_id}` | Inject context into a session. |
| `GET /api/search` | Search messages across sessions. |
| `POST /api/rewrite` | Rewrite a message with the model. |

See [Streaming events](../api/streaming.md) for event payloads.

## Incognito chats

Incognito is a per-session flag. Incognito turns stay in memory for context but are not written to `chat_messages` or the search index. Leftover incognito sessions are purged on startup and lazily on session listing. Starting a new chat leaves incognito mode.

## Plan mode

Plan mode is a real backend contract, not a UI-only label:

- `/plan` toggles it; `/plan on` and `/plan off` set it explicitly.
- `/plan status` shows the mode and stored checklist.
- `/plan approve` disables plan mode, passes the stored checklist to one execution turn, and asks the agent to execute it.
- `/plan clear` removes the stored plan and disables plan mode.

The backend blocks tools outside `PLAN_MODE_READONLY_TOOLS`, including shell and MCP mutation tools. An approved plan is pinned as an active-plan note so it survives history truncation. Approval requires a completed proposal with a checklist, and the plan is session-scoped.

## Attachments

The composer supports file picker, paste, and drag-and-drop. Uploads are stored under `data/uploads/` and referenced by ID in messages. The upload handler validates size, extension, MIME type, and content; dangerous file types are blocked. Chat/agent attachment size is controlled by `ZEPHYRUS_CHAT_UPLOAD_MAX_BYTES` (default 10 MB).

Supported attachment types include text, code, Markdown, JSON, CSV, images, and PDF. Optional dependencies add Office/EPUB extraction (`markitdown`) and PDF form/viewer support (`PyMuPDF`).

## Slash commands

Slash commands are implemented in `static/js/slashCommands.js`. Implemented commands include:

| Command | Purpose |
| --- | --- |
| `/context` (`/ctx`) | Show context window, last measured prompt usage, and lifetime tokens. |
| `/tools` (`/permissions`, `/perms`) | List, enable, disable, or reset the tool registry. |
| `/doctor` (`/health`) | Read-only aggregation of service health, harness runtime, and tools. |
| `/init` | Inspect manifests/CI and write an `AGENTS.md` with real commands. |
| `/review [focus]` | Agent review of changed code (read-only). |
| `/diff` | Working-tree or staged diff in the active workspace. |
| `/status` (`/state`) | Session, model, and toggle state. |
| `/logout` (`/signout`) | Sign out and reload. |
| `/exit` (`/quit`, `/q`) | Shut down Zephyrus for everyone (admin or direct loopback with auth disabled). |
| `!<command>` | Run a chat alias/skill or shell command in the workspace. |
| `/plan` | Toggle or control plan mode. |
| `/help` | List commands. |
| `/setup` | Provider setup helpers (for example `/setup copilot`, `/setup chatgpt-subscription`). |

`/chats clear` clears the visible transcript while keeping context. Deferred commands (`/undo`, `/agents`, `/hooks`, `/share`) are intentionally absent because the backend has no contract for them.

## Group chat

Group chat (`static/js/group.js`) lets multiple models participate in one conversation. Models can answer in parallel or round-robin. After parallel responses, each model's response can be injected into the other sessions so they share context. Group presets are stored through `/api/presets/groups`.

## Presets and characters

Presets define a name, system prompt, temperature, max tokens, and optional inject prefix/suffix. Built-in and custom presets are managed through `/api/presets`, `/api/presets/custom`, `/api/presets/templates`, `/api/presets/expand`, and `/api/presets/groups`. Presets are stored in `data/presets.json`.

## Session management and exports

Sessions are listed and managed through `/api/sessions`, `/api/session`, `/api/session/{sid}`, `/api/history/{session_id}`, `/api/session/{sid}/export`, `/api/session/{session_id}/compact`, `/api/session/{session_id}/context_info`, `/api/sessions/archived`, and related routes. Sessions can be renamed, archived, deleted, forked, marked important, compacted, auto-sorted, and exported as text/HTML/Markdown/JSON.

The chat top bar offers rename, copy chat, PDF export, and save to Documents. The Library modal has Chats, Documents, Research, and Archive tabs.

## Memory, skills, and webhooks during chat

After a response, `run_post_response_tasks` can extract memories, fire webhooks, and auto-name the session. Memory extraction and skill learning are controlled by settings and feature flags. See [Memory and skills](memory-and-skills.md).

## Related pages

- [Agent mode](agent-mode.md)
- [Deep Research](deep-research.md)
- [Memory and skills](memory-and-skills.md)
- [Documents and Library](documents-and-library.md)
- [Streaming events](../api/streaming.md)
