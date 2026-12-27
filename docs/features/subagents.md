# Dynamic subagents

**What this covers:** enabling subagents, how the orchestrator spawns them, task plans, dependency graphs, sandbox execution, validation, durable state, profiles, safety rules, limits, and routes.
**Who it is for:** users coordinating multi-part agent work and developers changing `src/subagents/`.

The main agent can spawn specialized subagents for independent parts of a
complex task. Subagents are a thin orchestration layer over the existing
harness — they reuse the same model adapters, tool dispatcher, tool policy,
context trimmer, and session/stream infrastructure. There is no second agent
framework.

## Enable

Subagents are off by default. Turn them on in **Admin → Features → Dynamic
Subagents**, or set the flag in `data/features.json`:

```json
{ "subagents": true }
```

When the flag is off, `spawn_agent` / `manage_agents` are filtered out of the
model's tool schemas and the Agents rail button is hidden.

## How the orchestrator uses it

The main agent calls `spawn_agent` with one or more agent specs:

```json
{
  "agents": [
    {
      "name": "Security Auditor",
      "role": "security",
      "task": "Audit the authentication implementation",
      "instructions": "Identify vulnerabilities and recommend fixes",
      "context": "routes/auth_routes.py, src/auth_helpers.py",
      "tools": ["read_file", "grep"],
      "model": "inherit"
    }
  ],
  "wait": true
}
```

With `wait: true` (default) the tool returns each agent's structured result.
With `wait: false` it returns agent ids immediately; the orchestrator can
inspect them later with `manage_agents`.

`manage_agents` actions: `list`, `status`, `result`, `message`, `cancel`,
`retry`, `profiles`.

### Task plans

For substantial multi-part work the orchestrator calls `propose_plan` with a
title and a list of tasks (`id`, `title`, `role`, `task`, `depends_on`,
`on_failure`, optional budgets). The plan is stored per session and shown in
the Agents panel. The user can edit tasks, approve (which spawns the agents
through the normal dependency-aware scheduler), or reject. Routine low-risk
tasks can proceed without a plan.

Routes:

```
GET  /api/chat/{session_id}/plans/latest
GET  /api/chat/{session_id}/plans/{plan_id}
PUT  /api/chat/{session_id}/plans/{plan_id}
POST /api/chat/{session_id}/plans/{plan_id}/approve
POST /api/chat/{session_id}/plans/{plan_id}/reject
```

### Dependency graph

Give each agent an `id` and list the ids/names it waits for:

```json
{
  "agents": [
    {"id": "research", "name": "Research", "role": "research", "task": "..."},
    {"id": "review", "name": "Review", "role": "reviewer", "task": "...", "depends_on": ["research"]},
    {"id": "test", "name": "Test", "role": "testing", "task": "...", "depends_on": ["review"]}
  ]
}
```

A dependent waits for its dependencies before it acquires a concurrency slot,
so a chain never deadlocks even with `max_concurrent=1`. Cycles are rejected
before any task starts. If a dependency fails or is cancelled, the dependent is
marked `failed` with a `dependency failed` blocker unless `on_failure` is
`"continue"`. Cancelling an agent cancels its dependents.

Set `"dedupe": true` on a single-agent spawn to reuse an existing non-failed
agent with the same task instead of creating a duplicate. Leave it off when
the user explicitly wants two independent reviews of the same work.

### Sandbox execution

Coding, testing, and debugging agents run in a disposable sandbox (Docker by
default): no network, read-only root, a single writable workspace, non-root,
all capabilities dropped, and CPU/memory/PID limits. The project is copied into
the sandbox; changed files are transferred back with path/size checks and a
baseline conflict check so a user edit is never overwritten. Read-only agents
use the host workspace read-only. See
[subagents-sandbox.md](subagents-sandbox.md) for the verified isolation
boundary and settings.

### Validation gate

When `subagents_validation_command` is set (for example `python -m pytest -q`),
a coding/testing agent runs it inside the sandbox after its final round and
before artifact transfer. The result is stored in `validation` (`command`,
`exit_code`, `passed`, `output`). A failed validation marks the agent `failed`;
the orchestrator never reports success from the agent's claim alone.

### Durable state

Terminal records are persisted to `data/subagents_state.json` (atomic writes)
and restored when the session's manager is created again. A record that was
still running when the process stopped is restored as `interrupted` with a
`server restarted while running` error. Persistence failures degrade to
in-memory behaviour and never break a run.

## Profiles

Built-in profiles live in `src/subagents/profiles.py`:

| Profile | Access | Tools |
| --- | --- | --- |
| research | read-only | read, grep, glob, ls, web |
| coding | write | read, write, edit, shell |
| frontend | write | read, write, edit, shell |
| backend | write | read, write, edit, shell |
| testing | write | read, shell |
| security | read-only | read, grep, glob, ls |
| reviewer | read-only | read, grep, glob, ls |
| debugging | write | read, shell |
| documentation | write | read, write, edit |

A custom profile can override the instructions, tool allowlist, and read-only
flag. Unknown roles become a generic custom agent.

## Lifecycle

`pending → initializing → running → blocked → completed / failed / cancelled /
interrupted / timed_out`, with `blocked` also used while paused or waiting for
a dependency. Every agent has a unique id, task id, parent id, trace id,
timestamps, duration, token usage, cost estimate, tool-call log, structured
messages, and a structured result (summary, work completed, findings, verified
files, claimed files, recommendations, errors, blockers, remaining work,
validation).

Pause/resume is cooperative: the loop checks between rounds. A paused agent
holds no model call; resume continues from the next round. Interrupted and
timed-out agents can be retried.

Structured messages (`task_assigned`, `instruction`, `completion`, `failure`,
`approval`) carry sender, recipient, task id, type, timestamp, payload, and a
correlation id. They are visible in the Agents panel.

## Safety

- **Read-only by default.** Research, security, and review profiles cannot
  write or run shell commands. A read-only profile cannot be escalated by
  passing write/shell tools in the spawn payload.
- **Tool allowlist.** Each agent's `ToolPolicy` disables every tool outside its
  profile, plus the parent turn's disabled tools. Both native and fenced tool
  calls go through the same `execute_tool_block` check.
- **No recursion.** `spawn_agent` / `manage_agents` are hard-disabled for every
  subagent, even if a spawn payload asks for them.
- **Scrubbed shell environment.** Subagent `bash`/`python` receive an allowlist
  environment (no provider keys, tokens, or database URLs) and a scratch
  `HOME`, so `printenv` and `~/.ssh` reads do not expose the user's secrets.
- **Destructive-command gate.** `rm -rf`, `git push`, `git reset --hard`,
  `git clean -f`, `mkfs`, `dd`, `shutdown`, `kill -9`, and `curl | sh` are
  blocked unless the deployment sets `subagents_allow_destructive`. The model
  cannot self-authorize it.
- **Write serialization.** Write-capable agents share a workspace-scoped write
  lock by default (`subagents_allow_parallel_writes` can opt out). Two writers
  in the same workspace never run at the same time, even across sessions.
- **Conflict detection.** An agent's file hash is recorded when it reads a
  file. A write is rejected if the file changed since that read, or if the file
  already exists and the agent never read it.
- **Workspace confinement.** Subagents use the parent turn's vetted workspace;
  file-tool path resolution stays inside it. `.git` is write-protected for file
  tools.
- **Secret redaction.** Tool commands, outputs, and logs are redacted for
  common key/token/password patterns before they reach the record, the panel,
  or the parent's context.
- **Verified vs claimed files.** `files_modified` is derived from actual write
  tool calls. The model's own list is stored separately as `claimed_files`
  (unverified).
- **Staged integration.** Sandbox changes are staged, not auto-merged. The
  record exposes `integration_status` (`pending`/`approved`/`rejected`/
  `conflict`/`not_applicable`), a diff endpoint, and explicit
  `integrate`/`reject` routes. A baseline conflict keeps the staging workspace
  and refuses to overwrite a user edit.
- **Approval queue.** A blocked destructive command creates a pending approval
  on the record. The user can approve (sets `allow_destructive` for that agent)
  or reject; pending approvals expire after `subagents_approval_timeout`
  (default 300s). Every decision is recorded as a structured message.

## Limits

Settings (all optional, read through `src.settings.get_setting`):

| Setting | Default |
| --- | --- |
| `subagents_max_concurrent` | 3 |
| `subagents_global_max_concurrent` | 6 |
| `subagents_global_max_tokens` | 2,000,000 |
| `subagents_max_per_call` | 6 |
| `subagents_max_total` | 32 |
| `subagents_max_seconds` | 180 |
| `subagents_max_tokens` | 32000 |
| `subagents_max_rounds` | 6 |
| `subagents_max_tool_calls` | 12 |
| `subagents_max_retries` | 1 |
| `subagents_allow_parallel_writes` | false |
| `subagents_allow_destructive` | false |
| `subagents_validation_command` | empty (disabled) |
| `subagents_cost_per_1k_tokens` | 0.0 |

Completed records are pruned oldest-first when a session reaches
`subagents_max_total`.

## UI

- **Inline cards** in the chat stream show each agent's name, role, status,
  model, duration, tokens, summary, findings, files, errors, and Cancel/Retry
  controls. Updates arrive over the existing SSE stream
  (`subagent_spawned`, `subagent_updated`, `subagent_finished`).
- **Agents panel** (rail button) lists every agent in the session with an
  overview, details (task, instructions, logs, tool calls, output), and
  controls. It polls the real backend snapshots; it never fabricates progress.
- **Spawn agent** in the panel lets a user create an agent directly.

Routes:

```
GET  /api/chat/{session_id}/agents
GET  /api/chat/{session_id}/agents/profiles
GET  /api/chat/{session_id}/agents/{agent_id}
POST /api/chat/{session_id}/agents/spawn
POST /api/chat/{session_id}/agents/{agent_id}/cancel
POST /api/chat/{session_id}/agents/{agent_id}/retry
POST /api/chat/{session_id}/agents/{agent_id}/message
```

## Tests

```bash
python -m pytest -q tests/uncategorized/test_subagents.py
node --test tests/frontend/agent-flow.test.mjs
```

## Limitations

- The registry is single-process. Terminal records survive a restart via
  `data/subagents_state.json`, but multi-process deployments are not supported:
  each worker would have its own registry.
- Write isolation is serialization + hash conflict detection, not git
  worktrees. Shell commands are serialized but their file effects are not
  hash-checked.
- Sandboxing depends on the provider. Coding/testing/debugging agents use the
  Docker sandbox by default; read-only agents do not run shell tools, and the
  local provider is not a security boundary. The environment is scrubbed and
  `HOME` points at a scratch dir, but a local-provider shell can still read
  files the process user can read (for example a workspace `.env`). Use a
  secure provider or a container for untrusted projects.
- The destructive-command gate is a heuristic, not a policy engine. It is a
  backstop; the real control is the deployment-level
  `subagents_allow_destructive` setting.
- Inline cards are not persisted with chat history; the Agents panel is the
  durable view for the session.
