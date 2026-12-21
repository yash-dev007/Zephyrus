# 2026 Slash Command Surface

Status: implemented (frontend + backend wiring)
Date: 2026-12-01
Owner: harness / frontend

## Why this exists

The slash-command registry was a 2024-era session/toggle shortcut layer. It had
no way to inspect context, tool permissions, health, repository state, or the
plan-before-acting workflow that modern coding agents depend on. This document
defines the 2026 surface, records what is real, and states what is deliberately
not shipped.

The rule is simple: **a command may only do something the backend can actually
do.** If a capability does not exist, the command is deferred rather than faked,
and an agent workflow is only used when it is an honest composition of existing
tools (read-only inspection plus an explicit instruction to the model).

## Audit of the old surface

Command logic lives in two places:

- `static/js/slashCommands.js` — `COMMANDS` registry, `LEGACY_ALIASES`,
  dispatcher, handlers.
- `static/js/chat.js` — builds the `/api/chat_stream` request and bridges slash
  submissions into normal turns.

Before this change the registry covered chats, toggles, workspace, memory,
skills, RAG, models, MCP, stats, compact, and tours. `/help` was itself hidden,
so the surface was not discoverable from the composer.

## Implemented commands

| Command | Backing contract | Notes |
| --- | --- | --- |
| `/context` (`/ctx`) | `GET /api/session/{id}/context_info` + session metrics | Shows the context window, last measured prompt usage when available, and lifetime tokens. |
| `/tools` (`/permissions`, `/perms`) | `GET/POST /api/tools` | Lists, enables, disables, resets the real tool registry. |
| `/doctor` (`/health`) | `/api/diagnostics/services`, `/api/harness/runtime`, `/api/tools` | Read-only aggregation; reports `admin required` instead of inventing health. |
| `/init` | Agent turn + `AGENTS.md` | Inspects manifests/CI read-only, then writes one file with real commands only. |
| `/review [focus]` | Agent turn | Runs git inspection and reads changed code; review only, no edits. |
| `/diff` | `POST /api/shell/exec` with `cwd` | Working-tree or staged diff inside the active workspace. |
| `/status` (`/state`) | Session + model + toggle state | Replaced the old `/status` → `/toggle` alias. |
| `/logout` (`/signout`) | `POST /api/auth/logout` | Reloads after sign-out. |
| `/exit` (`/quit`, `/q`) | `POST /api/auth/shutdown` | Stops the Zephyrus server for everyone before closing the window. Requires an admin session or direct loopback access with authentication disabled. |
| `!<command>` | Command resolver or shell with workspace `cwd` | Existing chat aliases and skills take precedence. Use `/sh` for shell commands with colliding names. |
| `/plan` | `plan_mode` + `approved_plan` request fields | Real plan mode; see below. |
| `/help` | Registry | Un-hidden so the surface is discoverable. |

`/chats clear` was renamed in help to "Clear visible transcript (context kept)"
to stop implying that it deletes conversation context.

## `/plan` design

Plan mode already existed in the backend but was hardcoded off in
`routes/chat_routes.py` because the UI never sent it. The command wires the
existing security contract for real.

### Request contract

Planning belongs to the current chat. A draft carries its setting into the
session created on first send. Proposal requests set `plan_mode=true`,
`mode=agent`, and `use_research=false`. Comparison is unavailable while
planning. The completed response's trailing Markdown checklist becomes the
proposal for that chat and turn.

`/plan approve` passes the reviewed checklist directly to its own submission.
The request builder checks the session and proposal before sending
`approved_plan`. A successful execution request switches planning off.

`routes/chat_routes.py` parses `plan_mode` from FormData or JSON, keeps agent
mode as a modifier, and also suppresses research server-side so API callers
cannot route around the allowlist.

### Subcommands

| Command | Effect |
| --- | --- |
| `/plan` | Toggle plan mode. |
| `/plan on` / `off` | Explicit on/off. Turning on ensures agent mode. |
| `/plan status` | Shows the mode and stored checklist for the current chat. |
| `/plan approve` | Disables plan mode, hands the stored checklist to one execution turn, and asks the agent to execute it step by step. |
| `/plan clear` | Removes the stored plan and disables plan mode. |

### Security

- The backend blocks every tool outside `PLAN_MODE_READONLY_TOOLS` through
  `plan_mode_disabled_tools()`, including shell and MCP mutation tools.
- `PLAN_MODE_DIRECTIVE` dominates the system prompt for the proposal turn.
- An approved plan is pinned as an "ACTIVE PLAN" note on the execution turn so
  it survives history truncation.
- Approval requires a completed proposal with a checklist.
- Stored plans are session-scoped; `/plan approve` refuses a plan produced by a
  different chat.

### Limitations

Use `/plan status` to view the checklist. During execution, `plan_update`
events update the checklist for the approved turn.

## Deferred commands

These are intentionally absent because the backend has no contract for them:

- `/undo` — there is no transaction log or reversible edit journal.
- `/agents` — there is no first-class subagent registry/runtime to inspect.
- `/hooks` — hook configuration has no public management API.
- `/share` — there is no public share-link endpoint.

Adding any of these requires a real backend feature first. A command that
prints a success message without performing the action violates the
anti-reference rule against controls that imply capabilities the backend
does not provide.

## Compatibility

- `LEGACY_ALIASES` still maps old flat commands such as `/new` and `/web`.
- `/status` is no longer a legacy alias of `/toggle`; it is a real command.
- `/help` groups commands by category and includes `/plan` plus the shell
  shorthand.
- Autocomplete reads `COMMANDS` directly, so every non-hidden command and
  subcommand is discoverable.

## Verification

- `tests/test_slash_harness_commands.py` pins registration, handlers, `/help`
  visibility, `!cmd` dispatch, and plan-mode wiring.
- `tests/test_harness_context.py` covers `AGENTS.md`/`ZEPHYRUS.md` ingestion
  (precedence, capping, symlink confinement) and shell `cwd`.
- `tests/test_chat_route_tool_policy.py` drives the real `/api/chat_stream`
  route and pins that `plan_mode` is parsed, blocks shell, suppresses research,
  and that `approved_plan` reaches exactly one execution turn.
- `tests/test_plan_mode.py` pins the read-only allowlist and fail-closed
  behaviour.
