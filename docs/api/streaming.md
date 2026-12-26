# Streaming events

**What this covers:** the Server-Sent Events (SSE) emitted by chat, agent, research, and shell endpoints.
**Who it is for:** developers building clients or debugging the streaming UI.

All streams use `text/event-stream` with `data: <json>\n\n` frames. The browser reads them with `fetch` and `ReadableStream`; the chat UI dispatches by `type` (or by `delta` for text chunks).

## Chat and agent stream (`POST /api/chat_stream`, `GET /api/chat/resume/{session_id}`)

Common event shapes:

| Event | Example payload | Meaning |
| --- | --- | --- |
| Text delta | `{"delta": "Hello"}` | Incremental assistant text. |
| Attachments | `{"type": "attachments", "data": [...]}` | Attachment metadata for the turn. |
| RAG sources | `{"type": "rag_sources", "data": [...]}` | Retrieved personal-document sources. |
| Web sources | `{"type": "web_sources", "data": [...]}` | Web search sources. |
| Memories used | `{"type": "memories_used", "data": [...]}` | Memories injected into context. |
| Research progress | `{"type": "research_progress", "data": {...}}` | Research progress during a chat turn. |
| Research sources | `{"type": "research_sources", "data": [...]}` | Research sources. |
| Research findings | `{"type": "research_findings", "data": [...]}` | Research findings. |
| Research done | `{"type": "research_done", "data": {"session_id": "..."}}` | Research finished. |
| Compacted | `{"type": "compacted", "context_length": N}` | Context was compacted. |
| Context trimmed | `{"type": "context_trimmed", "data": {...}}` | Context was trimmed to budget. |
| Agent step | `{"type": "agent_step", "round": N}` | Next agent round. |
| Tool start | `{"type": "tool_start", "tool": "...", ...}` | Tool execution started. |
| Tool output | `{"type": "tool_output", "tool": "...", ...}` | Tool execution finished. |
| Document open | `{"type": "doc_stream_open", "title": "...", "language": "..."}` | Live document stream opened. |
| Document delta | `{"type": "doc_stream_delta", "content": "..."}` | Live document content. |
| Metrics | `{"type": "metrics", "data": {...}}` | Token/cost/timing metrics. |
| Model info | `{"type": "model_info", ...}` | Requested/actual model. |
| Fallback | `{"type": "fallback", ...}` | Model fallback occurred. |
| Message saved | `{"type": "message_saved", ...}` | Persisted message id. |
| Error | `{"type": "error", "error": "..."}` | Stream error. |
| Rounds exhausted | `{"type": "rounds_exhausted", "rounds": N}` | Agent hit the round limit. |
| Plan generated | `{"type": "plan_generated"}` | Plan proposal ready. |
| Loop breaker | `{"type": "loop_breaker_triggered", ...}` | Repeated tool loop stopped. |
| Intent nudge exhausted | `{"type": "intent_nudge_exhausted", ...}` | Intent guidance exhausted. |

The frontend also handles `agent_prep`, `tool_progress`, `budget_exceeded`, `teacher_takeover`, `skill_saved`, `user_message_saved`, `compacted`, and `context_trimmed` events. Exact payload fields for every event are defined by the emitters in `routes/chat_routes.py`, `src/agent_loop.py`, and `src/agent/round_stream.py`.

## Research stream (`GET /api/research/stream/{session_id}`)

The research stream emits progress objects merged with `status`, then a final event:

```json
{"status": "running", "phase": "searching", "round": 2, "...": "..."}
```

```json
{"status": "done", "final": true}
```

If the job is missing, it emits `{"status": "not_found"}`. If the job errors, the final event includes an `error` string. The stream sends `: keepalive` comments while waiting.

## Shell stream (`POST /api/shell/stream`)

Shell streaming emits output chunks and a final exit code:

```json
{"stream": "stdout", "data": "line of output"}
```

```json
{"stream": "stderr", "data": "error line"}
```

```json
{"exit_code": 0}
```

On timeout or failure, `exit_code` is `-1` and an error message may be included. PTY mode is POSIX-only; Windows uses pipe streaming or a detached process/tmux fallback.

## Related pages

- [API reference](README.md)
- [Chat](../features/chat.md)
- [Agent mode](../features/agent-mode.md)
- [Deep Research](../features/deep-research.md)
