# Agent runtime

**What this covers:** how chat and agent turns execute, how tools are selected and authorized, how subagents and sandboxes work, and how Deep Research runs.
**Who it is for:** developers changing the agent loop, tools, subagents, or research pipeline.

## Chat versus agent mode

- **Chat mode** sends the conversation to the selected model. It can still use web pre-search, RAG, attachments, presets, and memory, but it does not run the multi-round tool loop.
- **Agent mode** runs `src/agent_loop.py`: the model can call tools over multiple rounds, inspect tool output, and continue until it finishes or hits a limit.
- **Plan mode** is a modifier on agent mode. It restricts tools to a read-only allowlist and adds a plan directive. The user approves a checklist before execution.
- **Research mode** starts a Deep Research job (or injects a short research result into a chat turn).
- **Group chat** lets multiple models participate in one conversation.
- **Incognito** keeps turns in memory for context but does not persist messages to the database or search index.

The chat stream route (`POST /api/chat_stream`) accepts `mode` (`chat` or `agent`), `plan_mode`, `workspace`, `allow_bash`, `allow_web_search`, `use_web`, `use_research`, `use_rag`, `incognito`, `attachments`, `active_doc_id`, `approved_plan`, and model/preset fields. The route can auto-promote a chat turn to agent mode for clear note/reminder/calendar intents, while withholding shell/code/file tools for that light promotion.

## Agent loop

```mermaid
sequenceDiagram
    participant U as User
    participant R as Chat stream route
    participant P as Prepare run
    participant M as Model endpoint
    participant G as Tool policy and security
    participant T as Tool executor
    participant S as Session database

    U->>R: Message + mode + toggles
    R->>P: Resolve session, owner, workspace, privileges, model
    P->>P: Build context, tools, plan/workspace notes
    loop Rounds
        P->>M: Stream request with tool schemas
        M-->>P: Text deltas and/or tool calls
        alt Tool call
            P->>G: Check tool allowlist, owner, plan mode, workspace
            G-->>P: Allowed or blocked
            P->>T: Execute tool
            T-->>P: Output, exit code, diff, or error
            P->>M: Next round with tool result
        else Final answer
            P->>S: Save assistant message and metadata
            P-->>U: SSE delta/metrics/message_saved
        end
    end
```

**What to take from this diagram:** every tool call passes through policy and security checks before execution. The loop continues until the model stops calling tools, the user cancels, or a limit is reached.

### Key modules

| Module | Responsibility |
| --- | --- |
| `src/agent_loop.py` | Top-level streaming agent loop and event emission. |
| `src/agent/prepare.py` | Resolves run config, context, workspace, and tool policy. |
| `src/agent/prompt_builder.py`, `src/agent/prompts.py` | System/tool prompts and workspace notes. |
| `src/agent/tool_schemas.py` | Builds the tool schemas exposed to the model. |
| `src/agent/round_stream.py` | Streams one model round and parses tool calls. |
| `src/agent/tool_executor.py`, `src/agent/tool_runner.py` | Executes tool blocks and appends results. |
| `src/agent/guards.py` | Runaway-call detection, empty-response fallback, verifier subagent. |
| `src/agent/workspace_history.py` | Tracks workspace reads/writes and test-claim checks. |
| `src/agent/events.py` | SSE encoding. |
| `src/agent_runs.py` | Detached run registry for stop/resume/status. |
| `src/agent/checkpoints.py` | Run checkpoints and recovery context. |
| `src/context_budget.py`, `src/context_compactor.py` | Input token budgeting and context compaction. |
| `src/tool_policy.py`, `src/tool_security.py` | Per-turn tool allowlists and server-side safety policy. |
| `src/tool_execution.py`, `src/tool_implementations.py` | Tool execution and implementations. |
| `src/agent_tools/` | Native tool modules: filesystem, subprocess, web, documents, sessions, models, background jobs, admin, interaction, agent bridge. |
| `src/tools/` | Feature tool wrappers: calendar, contacts, cookbook, image, notes, research, search, system, vault. |
| `src/tool_index.py` | RAG-based tool selection for large tool sets. |
| `src/teacher_escalation.py` | Optional escalation to a stronger teacher model. |

### Tool categories

The tool registry includes (among others):

- **Shell and code:** `bash`, `python`.
- **Web:** `web_search`, `web_fetch`.
- **Filesystem:** `read_file`, `write_file`, `edit_file`, `grep`, `glob`, `ls`, `get_workspace`.
- **Documents:** `create_document`, `edit_document`, `update_document`, `suggest_document`, `manage_documents`.
- **Models and images:** `generate_image`, `edit_image`, `chat_with_model`, `ask_teacher`, `pipeline`, `list_models`, `manage_endpoints`.
- **Sessions and memory:** `manage_session`, `create_session`, `list_sessions`, `send_to_session`, `search_chats`, `manage_memory`, `manage_skills`, `skill`.
- **Tasks and notes:** `manage_tasks`, `manage_notes`, `manage_calendar`, `manage_contact`, `resolve_contact`.
- **Research:** `trigger_research`, `manage_research`.
- **Subagents:** `propose_plan`, `spawn_agent`, `manage_agents`.
- **Cookbook:** `download_model`, `serve_model`, `list_served_models`, `stop_served_model`, `tail_serve_output`, `list_downloads`, `cancel_download`, `search_hf_models`, `list_cached_models`, `list_serve_presets`, `serve_preset`, `adopt_served_model`, `list_cookbook_servers`.
- **Integrations and admin:** `manage_mcp`, `manage_webhooks`, `manage_tokens`, `api_call`, `app_api`, `manage_settings`, `manage_bg_jobs`, `ui_control`, `ask_user`, `update_plan`.

The exact schemas live in `src/tool_schemas.py` and `src/tool_index.py`.

### Tool policy and security

- **Per-turn policy** (`src/tool_policy.py`) composes disabled tools, plan-mode restrictions, web/search toggles, and workspace rules.
- **Server-side safety** (`src/tool_security.py`) blocks non-admin users from privileged tools (`NON_ADMIN_BLOCKED_TOOLS`), blocks `mcp__*` tools for non-admins, and enforces plan-mode restrictions.
- **Workspace confinement** limits file tools to the vetted workspace; shell starts in the workspace but is not a sandbox by default.
- **Prompt-injection hardening** (`src/prompt_security.py`) wraps untrusted content (web results, fetched pages, memories, skills, notes, tool output) as data with a policy header instead of system instructions.
- **Outbound URL checks** (`src/url_safety.py`, `src/url_security.py`) validate URLs for web fetch, webhooks, integrations, and similar outbound calls.
- **Internal loopback** lets agent tools call admin-gated HTTP routes with an in-process token; the tool layer first verifies the session owner is an admin or single-user.

### Limits and recovery

Settings include `agent_max_tool_calls`, `agent_max_rounds`, `agent_input_token_budget`, `agent_input_token_hard_max`, `agent_stream_timeout_seconds`, and `agent_test_idle_seconds`. Defaults allow unlimited rounds/tool calls unless configured. Context trimming, compaction, checkpoints, and resume/continue behavior are handled in the agent modules.

## Subagents

Dynamic subagents are off by default (`features.json` `"subagents": true` enables them). The main agent calls `spawn_agent` with one or more agent specs; `manage_agents` lists, reads, messages, cancels, retries, or inspects them. `propose_plan` stores an editable task plan that the user can approve or reject.

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> initializing
    initializing --> running
    running --> blocked: pause / dependency / approval
    blocked --> running: resume / approve
    running --> completed
    running --> failed
    running --> cancelled
    running --> interrupted: server restart
    running --> timed_out
    completed --> [*]
    failed --> [*]
    cancelled --> [*]
    interrupted --> running: retry
    timed_out --> running: retry
```

**What to take from this diagram:** subagents have an explicit lifecycle with pause/resume, dependency blocking, approval waits, interruption recovery, and retry.

Key properties:

- **Profiles** (`src/subagents/profiles.py`): research, coding, frontend, backend, testing, security, reviewer, debugging, documentation. Read-only profiles cannot be escalated by spawn payload.
- **Dependencies:** agents can declare `depends_on`; cycles are rejected; failed dependencies mark dependents failed unless `on_failure` is `"continue"`.
- **Sandbox:** coding/testing/debugging agents use a disposable sandbox (Docker by default) with no network, read-only root, one writable workspace, non-root user, dropped capabilities, and resource limits. Read-only agents use the host workspace read-only.
- **Artifacts:** changed files are transferred back with path/size checks and a baseline conflict check; staged changes are reviewed with diff and explicit integrate/reject routes.
- **Validation:** optional `subagents_validation_command` runs inside the sandbox; a failed validation marks the agent failed.
- **Durable state:** terminal records persist to `data/subagents_state.json`; plans persist to `data/subagents_plans.json`.
- **Limits:** concurrency, token, time, round, tool-call, retry, and cost settings are documented in [Subagents](../features/subagents.md).

See [Subagents](../features/subagents.md), [Subagents UI](../features/subagents-ui.md), and [Subagent sandbox](../features/subagents-sandbox.md).

## Deep Research

Deep Research runs as a background asyncio task owned by a user. The core loop lives in `src/deep_research.py` (`DeepResearcher`). It plans, generates queries, searches, extracts evidence, synthesizes an evolving report, decides whether to continue, and writes a final report with citations. The job registry and persistence live in `src/research_handler.py`; reports are stored in `data/deep_research/` and rendered as standalone HTML by `src/visual_report.py`.

```mermaid
sequenceDiagram
    participant U as User
    participant R as Research routes
    participant H as ResearchHandler
    participant D as DeepResearcher
    participant S as Search service
    participant L as LLM endpoint
    participant F as Research storage

    U->>R: POST /api/research/start
    R->>H: Create job, resolve endpoint/model
    H->>D: Start background task
    loop Rounds
        D->>L: Plan / generate queries
        D->>S: Search queries
        S-->>D: Results and pages
        D->>L: Extract findings and synthesize
        D->>L: Decide continue or stop
        D-->>U: SSE progress events
    end
    D->>L: Write final report
    D->>F: Save JSON report and checkpoint
    D-->>U: research_done / report available
```

**What to take from this diagram:** research is decoupled from the chat request. The panel starts a job, streams progress, and reads the saved report later.

Key endpoints: `POST /api/research/start`, `GET /api/research/stream/{session_id}`, `GET /api/research/status/{session_id}`, `POST /api/research/cancel/{session_id}`, `POST /api/research/result/{session_id}`, `GET /api/research/report/{session_id}`, `GET /api/research/library`, `GET /api/research/detail/{session_id}`, `POST /api/research/{session_id}/archive`, `DELETE /api/research/{session_id}`.

See [Deep Research](../features/deep-research.md) for the full workflow and settings.

## Related pages

- [Backend architecture](backend.md)
- [Chat feature](../features/chat.md)
- [Agent mode](../features/agent-mode.md)
- [Subagents](../features/subagents.md)
- [Deep Research](../features/deep-research.md)
- [Security](../security/README.md)
