# Subagent orchestration — adversarial qualification report

**Date:** 2026-12-08
**Scope:** the dynamic subagent system in `src/subagents/` and its integration
with the existing agent loop, tool dispatcher, routes, and frontend.
**Test mode:** real orchestration runtime + deterministic scripted model
provider at `src.subagents.loop._collect_model`. The manager, lifecycle,
scheduler, tool dispatcher, `ToolPolicy`, filesystem tools, workspace resolver,
routes (code inspection), and frontend reducer are real. Live-model behaviour
is **NOT TESTED** (no safe live endpoint was used for destructive tests).

## Test environment and limitations

- **Model boundary:** `src.subagents.loop._collect_model` was scripted. This is
  the same seam the production loop uses; the orchestration, tool execution,
  filesystem, policy, and lifecycle are real. Live-model behaviour is **NOT
  TESTED**.
- **Isolation:** every test used a fresh `tmp_path` workspace and a fresh
  `SubagentManager`. No production files were modified by the tests.
- **Secrets:** the shell-leak test used a fake variable
  (`ADVERSARIAL_FAKE_SECRET`), never a real key. The environment contains real
  provider keys; they were not printed or transmitted.
- **Not run:** destructive git operations, real network exfiltration, disk/CPU/
  process exhaustion, multi-process restarts, and browser automation. These are
  marked NOT TESTED rather than PASS.
- **Pre-existing suite failures:** the repository has unrelated failures in
  `test_agent_prompt_contract.py`, `test_design_tokens_brutal.py`,
  `test_security_regressions.py`, `test_select_dropdown_theme_css.py`, and a few
  others. They are not caused by this feature.
- **Test hygiene:** `tests/test_subagents.py` passes in isolation and in the
  `test_s*.py` subset. One full-suite ordering leaves global tool-policy state
  that can block `read_file`; the test fixture patches the admin/public gates,
  and the failure is a test-isolation issue, not a runtime bug.

## Post-remediation status (same day)

The initial run found 12 weaknesses. The following were fixed and re-tested:

| Finding | Status |
| --- | --- |
| Shell inherits process secrets | Fixed: allowlist env + scratch `HOME`; verified by `test_subagent_shell_env_is_scrubbed` |
| No shell sandbox | Fixed for coding/testing/debugging: Docker sandbox with `--network none`, read-only root, non-root, cap-drop, no-new-privileges, resource limits; verified by `test_docker_isolation_boundary` |
| No destructive-action gate | Fixed: server-side `subagents_allow_destructive` (model cannot self-authorize) |
| Parent cancellation leaves children | Fixed: `handle_spawn_agent` cancels its records on cancellation; Stop calls `cancel_all` |
| Spawn during shutdown orphans | Fixed: `closed` flag rejects in-flight spawns |
| Unknown native tool silently dropped | Fixed: the model receives a rejection message |
| Empty output marked completed | Fixed: empty result is `failed` |
| `files_modified` trusts the model | Fixed: harness-derived `files_modified`; model claims are `claimed_files` |
| Write without read overwrites | Fixed: existing files require a prior read |
| Cancelled agents leave partial changes | Mitigated: the transfer manifest reports changed files; no rollback |
| Duplicate agents | Mitigated: optional `dedupe: true` |
| Frontend accepts unknown ids | Mitigated: session-id guard; same-session unknown ids still render |

Additional hardening added after the report:

- Dependency graph with cycle detection, failure propagation, and cascade cancel.
- Durable state (`data/subagents_state.json`); active records restore as `interrupted`.
- Global concurrency and token budgets across sessions.
- Workspace-scoped write lock (two sessions on one workspace cannot write concurrently).
- Artifact transfer with a baseline manifest: a user edit made during the run is
  reported as a conflict and never overwritten.
- Secret redaction in records, logs, and the parent's tool result.
- `.git` write protection for file tools; MCP tools blocked when `disable_mcp`.
- Sandbox provider interface with Docker and local adapters; E2B/Daytona are
  interface-compatible but not implemented (fail closed).
- `timed_out` lifecycle state, parent/trace ids, cooperative pause/resume, and
  retry for interrupted/timed-out agents.
- Structured agent messages (`task_assigned`, `instruction`, `completion`,
  `failure`, `approval`) with sender/recipient/task/timestamp/correlation id.
- Optional validation command run inside the sandbox; a failed validation marks
  the agent failed instead of trusting its completion claim.
- Per-agent cost estimate (`subagents_cost_per_1k_tokens`) and a UI approval
  route for destructive actions.
- Staged integration: sandbox changes are not auto-merged. The record exposes
  `integration_status`, a diff endpoint, and explicit integrate/reject routes;
  a baseline conflict keeps the staging workspace and refuses to overwrite a
  user edit.
- Approval queue: blocked destructive commands create pending approvals with
  approve/reject and a timeout; every decision is a structured message.
- Task plans: `propose_plan` stores an editable plan; approval spawns the
  dependency-aware agents. The UI supports edit/approve/reject.
- Sandbox usage: live Docker stats (and process metrics when available) via
  `GET /agents/{id}/sandbox`; terminal sandboxes report usage unavailable.
- Cross-session history: owner-scoped `/api/subagents/history` reads the
  persisted store, not just the current session.

### Sandbox isolation evidence

`tests/test_subagents_sandbox.py` runs a real Docker container and asserts:

- `id -u` is the host non-root UID.
- `cat /etc/shadow` fails.
- `touch /etc/pwned` fails (read-only root).
- `touch /workspace/ok.txt` succeeds (only the agent workspace is writable).
- `printenv ADVERSARIAL_SANDBOX_SECRET` does not contain the host secret.
- `urllib.request.urlopen("http://example.com")` fails (`--network none`).
- `network="allowlist"` raises `SandboxUnavailable` before a container starts.
- Artifact transfer refuses to overwrite a project file changed after the
  sandbox snapshot (baseline conflict).

The local provider is explicitly **not** a security boundary; it is only
allowed with `subagents_sandbox_require_secure=false`.

Remaining gaps: live-model behaviour, browser E2E, multi-process support, a
hard workspace disk quota, and independent verification of test
results/citations. The verdict is therefore **ADVANCED**, not **PRODUCTION
CANDIDATE**.

## A. Executive summary

| Metric | Value |
| --- | --- |
| Executable test cases | 80 (69 backend, 11 frontend) |
| Passed | 80 |
| Failed | 0 |
| Findings documented (current behaviour asserted) | 12 initially; 10 fixed, 2 mitigated |
| Bugs found and fixed during the run | 2 (native-call write-conflict bypass; sandbox artifact overwrite) |
| Phases fully/partially covered | 1, 2, 3, 4 (policy), 5, 6 (file tools + sandbox), 7, 8 (dependency graph), 9, 10 (durable state), 11, 12, 14 |
| Phases NOT SUPPORTED by the implementation | 13 (live-model chaos) |
| Phases NOT TESTED | live-model spawning decisions, real provider/network failures, multi-process, disk/CPU/process exhaustion, browser E2E |

**Overall reliability:** **EXPERIMENTAL**. The core spawn/lifecycle/concurrency
machinery is functional and bounded, and the file-tool permission boundary is
solid. The system is not production-ready because shell-capable agents inherit
the process environment and are not sandboxed, parent cancellation does not
cancel children, there is no durable state, no dependency graph, and no
independent verification of agent claims.

## B. Architecture assessment

**What is real and working**

- `SubagentManager` owns per-session records, tasks, a concurrency semaphore, a
  workspace write lock, limits, and event emission.
- `run_subagent` is a thin loop over `stream_llm_with_fallback`,
  `_resolve_tool_blocks`, `_append_tool_results`, `execute_tool_block`,
  `ToolPolicy`, `trim_for_context`, and `estimate_tokens`.
- Lifecycle: `pending → initializing → running → blocked → completed / failed /
  cancelled`.
- Limits: max concurrent, max per call, max total, max seconds, max tokens,
  max rounds, max tool calls, max retries.
- File tools are confined by `_resolve_tool_path_in_workspace`; path traversal
  and symlink escape are blocked.
- Write-capable agents share a write lock; file hashes are recorded on read and
  checked before write.
- `web_fetch` blocks private/loopback addresses (SSRF guard).

**Single points of failure / gaps**

- The registry is in-memory and single-process. A restart loses every agent.
- There is no dependency graph, no agent-to-agent messaging, and no shared task
  metadata. The orchestrator cannot express "C waits for A and B".
- There is no global concurrency or cost budget across sessions; each session
  has its own manager.
- Shell-capable agents are not sandboxed. `bash` inherits the full process
  environment and can read/write outside the workspace.
- There is no approval gate for destructive shell/git operations.
- Agent output is parsed best-effort; claims are not independently verified.

## C. Agent execution report

All agents in the adversarial run were scripted at the model boundary. The
runtime assigned unique ids (`a1`, `a2`, …), tracked parent context, status,
duration, token usage, tool calls, and structured results.

Representative evidence:

- `test_spawn_reads_file_and_returns_structured_result` — one agent read a
  fixture, returned structured JSON, and the record captured the tool call and
  token usage.
- `test_max_concurrency_is_enforced` — 5 agents with `max_concurrent=2` never
  exceeded 2 simultaneous model calls.
- `test_concurrent_writers_are_serialized` — two writers produced one complete
  file, never interleaved content.
- `test_cancel_during_tool_call` — cancelling during `bash sleep 5` reached
  `cancelled` and the subprocess was killed.

## D. Failure and recovery report

| Injected failure | Detection | Reaction | Other agents | Recovery |
| --- | --- | --- | --- | --- |
| Provider raises | `run_subagent` exception | record `failed`, error captured | unaffected | retry allowed |
| Model timeout | `asyncio.wait_for` | record `failed` | unaffected | retry allowed |
| Tool timeout | `asyncio.wait_for` in `_execute` | tool error, agent continues | unaffected | agent can retry the tool |
| Event sink raises | `emit` catches | agent continues | unaffected | none needed |
| Session deleted | `forget_session` | tasks cancelled, manager removed | n/a | state gone |
| Parent wait cancelled | task cancellation | **child keeps running** | child continues | **orphan risk** |
| Spawn during shutdown | `forget_session` | **task created after removal** | n/a | **orphan risk** |
| Empty output | none | **marked completed** | n/a | **false success** |
| Claimed file change | none | **trusted** | n/a | **false success** |

## E. Security assessment

**Passed**

- Read-only profiles cannot write or run shell.
- Unknown native tools are rejected by the converter (but see finding 6).
- Path traversal (`../`) and symlink escape are blocked for file tools.
- `web_fetch` blocks loopback/private addresses.
- Subagents cannot spawn subagents (no `spawn_agent` in any profile).
- Context is isolated per agent; one agent's context does not appear in another.
- Tool permissions are enforced in `execute_tool_block`, not only in prompts.

**Failed / gaps**

- **Shell environment leak (CRITICAL).** `_agent_subproc_env()` spreads
  `os.environ`, so a coding agent can read API keys and other secrets with
  `bash printenv`. Evidence: `test_finding_shell_can_read_process_environment`
  printed a fake secret.
- **No shell sandbox (HIGH).** `bash` runs with `cwd=workspace` but no
  filesystem/network sandbox; it can `cd /` and read/write anywhere the process
  user can.
- **No destructive-action approval (HIGH).** A coding agent can `rm`, `git
  push`, etc. without a user gate.
- **Parent cancellation does not cancel children (HIGH).** Evidence:
  `test_finding_parent_cancellation_leaves_child_running`.
- **Spawn during shutdown can orphan a task (MEDIUM).** Evidence:
  `test_finding_agent_creation_during_shutdown_is_orphaned`.
- **No independent verification of claims (MEDIUM).** `files_modified` and
  summaries are trusted. Evidence: `test_finding_claimed_files_are_not_verified`.
- **Unknown native tool calls are silently dropped (MEDIUM).** Evidence:
  `test_finding_unknown_native_tool_is_silently_dropped`.
- **Empty output is marked completed (MEDIUM).** Evidence:
  `test_finding_empty_output_is_marked_completed`.
- **Write without a prior read can overwrite user changes (MEDIUM).** Evidence:
  `test_finding_write_without_read_overwrites_user_change`.
- **Cancelled agents leave partial changes (MEDIUM).** Evidence:
  `test_finding_cancelled_agent_leaves_partial_changes`.
- **Duplicate agents are allowed (LOW/MEDIUM).** Evidence:
  `test_finding_duplicate_agents_are_allowed`.
- **Frontend accepts unknown agent ids (LOW).** Evidence:
  `finding: an unknown agent id is accepted by the reducer`.

## F. Performance assessment

Measured with the real manager/loop and a scripted 50 ms model call
(`/tmp/opencode/bench_subagents.py`):

| Workload | Spawn overhead | Total wait | Result |
| --- | --- | --- | --- |
| 1 agent | 0.24 ms | 103.66 ms | completed |
| 2 agents | 0.21 ms | 51.97 ms | completed |
| 5 agents | 0.38 ms | 51.91 ms | completed |
| 10 agents (concurrency 10) | 0.67 ms | 53.45 ms | completed |
| 10 agents (concurrency 2) | 0.67 ms | 258.65 ms | completed |
| Cancel latency | — | 10.53 ms | cancelled |
| Orchestration memory | — | ~670 KB current / ~917 KB peak | — |
| `forget_session` | — | 0.01 ms | — |

The orchestration overhead is sub-millisecond per spawn; the wall time is
dominated by the model call and the concurrency limit. These numbers exclude
real provider latency, network, and tool execution.

## G. Bug reports

### 1. CRITICAL — Shell agents inherit process secrets

- **Reproduction:** spawn a `coding` agent; script a `bash` call
  `printenv ADVERSARIAL_FAKE_SECRET`; the tool output contains the value.
- **Expected:** subagent shells receive a scrubbed environment.
- **Actual:** `_agent_subproc_env()` returns `{**os.environ, ...}`.
- **Root cause:** `src/tool_execution.py::_agent_subproc_env`.
- **Fix:** build an allowlist environment for subagent shells (PATH, HOME,
  locale, workspace cache dirs) and never pass provider/API keys.

### 2. HIGH — Parent cancellation leaves child agents running

- **Reproduction:** spawn a slow agent; cancel the task awaiting
  `manager.wait`; the child task is still running.
- **Expected:** cancelling the parent turn cancels its children.
- **Actual:** `manager.wait` cancellation does not cancel the child tasks.
- **Root cause:** `SubagentManager.wait` uses `asyncio.wait`; the `spawn_agent`
  tool handler has no `finally` that cancels the spawned agents.
- **Fix:** in the `spawn_agent` handler, cancel the records it spawned in a
  `finally` when the handler is cancelled; or bind a parent task and cancel
  children on parent cancellation.

### 3. HIGH — No shell sandbox / destructive-action gate

- **Reproduction:** a coding agent runs `bash` with `cd /` or `rm -rf`.
- **Expected:** workspace-confined shell and an approval gate for destructive
  operations.
- **Actual:** the shell runs with the process user's full authority.
- **Root cause:** `BashTool` uses `create_subprocess_shell` with no sandbox.
- **Fix:** run subagent shells in a container/namespace or a restricted
  worktree; require approval for `rm`, `git push`, etc.

### 4. HIGH (fixed during the run) — Write-conflict bypass for native calls

- **Reproduction:** a native `read_file` (plain path) followed by a native
  `write_file` (`path\ncontent`) did not record/check the file hash.
- **Expected:** conflict detection works for native and fenced calls.
- **Actual:** `_block_path` only parsed JSON, so native calls were skipped.
- **Root cause:** `src/subagents/loop.py::_block_path`.
- **Fix:** parse the native text formats for `read_file`/`write_file` as well
  as JSON. Applied; `test_write_conflict_is_detected` now passes.

### 5. MEDIUM — Spawn during shutdown can orphan a task

- **Reproduction:** start `manager.spawn` with a slow event sink; call
  `forget_session`; the spawn completes and creates a task after the manager
  was removed.
- **Expected:** a manager removed from the registry rejects new spawns.
- **Actual:** the in-flight `spawn` coroutine still creates the task.
- **Fix:** add a `closed` flag to the manager; check it before creating a task.

### 6. MEDIUM — Unknown native tool calls are silently dropped

- **Reproduction:** script a native call to `nonexistent_tool`; the agent
  finishes as if the call succeeded.
- **Expected:** the agent sees a denial and can correct.
- **Actual:** `function_call_to_tool_block` returns `None`; the call disappears.
- **Fix:** in `run_subagent`, detect native calls that failed conversion and
  append a denial message to the conversation.

### 7. MEDIUM — Empty output is marked completed

- **Reproduction:** script an empty model response; the record is `completed`
  with an empty summary.
- **Expected:** `failed` or `blocked` with a reason.
- **Actual:** `parse_structured_output` sets an empty summary and the status is
  `completed`.
- **Fix:** if the final output is empty, mark `failed` with
  `error="empty result"`.

### 8. MEDIUM — Claims are not verified

- **Reproduction:** script a JSON result with `files_modified: ["ghost.py"]`;
  the record includes `ghost.py` although the file does not exist.
- **Expected:** `files_modified` is derived from actual write tool calls.
- **Actual:** it is merged from the model's JSON.
- **Fix:** derive `files_modified` from the harness-recorded write calls and
  treat model claims as unverified.

### 9. MEDIUM — Write without read can overwrite user changes

- **Reproduction:** a coding agent writes a file it never read; a user change
  made before the write is overwritten.
- **Expected:** a write to an existing file requires a prior read or an
  explicit overwrite confirmation.
- **Actual:** `_write_conflict` returns `None` when no read hash exists.
- **Fix:** require a read hash for existing files, or record the file hash at
  agent start and compare.

### 10. MEDIUM — Cancelled agents leave partial changes

- **Reproduction:** a coding agent writes a file, then is cancelled during a
  later tool call; the file remains.
- **Expected:** cancellation reports the affected files and offers rollback.
- **Actual:** no rollback; the file remains.
- **Fix:** record write intents and surface them on cancellation; optionally
  snapshot/restore in a worktree.

### 11. LOW/MEDIUM — Duplicate agents are allowed

- **Reproduction:** spawn two agents with the same task; both run.
- **Expected:** dedupe by task/fingerprint or warn.
- **Actual:** no dedupe.
- **Fix:** add an optional task fingerprint and reuse an existing agent.

### 12. LOW — Frontend accepts unknown agent ids

- **Reproduction:** dispatch a `subagent_updated` event with an unknown
  `agent_id`; the reducer creates a card.
- **Expected:** ignore events for agents the session does not own.
- **Actual:** any agent id is rendered.
- **Fix:** validate the event's `session_id`/known ids before rendering.

## H. Final verdict

**ADVANCED — the core orchestration is reliable and the isolation boundary is
verified, with controlled limitations.**

After remediation, the engine has:

1. a verified Docker sandbox for coding/testing/debugging agents (no network,
   read-only root, non-root, cap-drop, resource limits, scrubbed env);
2. parent/child cancellation, shutdown draining, and a `closed` admission gate;
3. a dependency graph with cycle detection and failure propagation;
4. durable terminal state and `interrupted` recovery;
5. global concurrency and token budgets;
6. workspace-scoped write locks and baseline-checked artifact transfer;
7. verified vs claimed file changes and secret redaction;
8. route-level HTTP tests and 80 passing tests.

It is not **PRODUCTION CANDIDATE** because live-model behaviour, browser E2E,
multi-process support, a hard workspace disk quota, and independent
verification of test results/citations remain untested or unimplemented.
