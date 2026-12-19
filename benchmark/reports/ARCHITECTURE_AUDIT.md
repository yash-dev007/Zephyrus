# Zephyrus architecture audit

19 December 2026 · baseline `0f8b1ebbe2882e9b897e1f02212cb7a013700d70` · [Measurements and reproduction](BASELINE_REPORT.md)

**Verdict.** Zephyrus has a working local orchestration layer. It can dispatch a real file read, return evidence to a child, overlap independent tasks, retry a failed child and resume buffered output. The strongest evidence is for in-process behavior. Live model quality, multi-worker continuity and production throughput remain unverified. The most consequential reproduced failures concerned stream cancellation and replacement of stored history.

A **verified** statement below refers to a named local check. **Traced** means the source path was followed without a complete live transaction. **Partial** means a particular boundary or failure mode remains. References are relative to the repository root. Line numbers refer to the original revision. The pre-existing deletion of `specs/architecture-runtime-inventory.md` was preserved.

## Request map

```mermaid
flowchart TD
    UI["static/js/chat.js · plan and form data"] --> API["FastAPI POST /api/chat_stream"]
    API --> AUTH["AuthMiddleware · identity and token scopes"]
    AUTH --> ROUTE["routes/chat_routes.py · session, mode, policy"]
    ROUTE --> CTX["routes/chat_helpers.py · preset, retrieval, compact, trim"]
    CTX --> MODE{"Execution path"}
    MODE -->|direct chat| LLM["src/llm_core.py · stream and fallback"]
    MODE -->|agent| LOOP["src/agent_loop.py · prepare and run rounds"]
    LOOP --> LLM
    LLM -->|agent chunks| PARSE["round_stream and tool_runner"]
    PARSE -->|calls| EXEC["tool_executor → tool_execution · policy"]
    EXEC --> LOCAL["Local handlers · files, processes, integrations"]
    EXEC --> MCP["McpManager · registered servers"]
    EXEC --> CHILD["SubagentManager · dependency events and limits"]
    CHILD --> SUB["Child loop · profile, budget, optional sandbox"]
    SUB --> LLM
    SUB --> EXEC
    LOCAL --> RESULT["Formatted evidence and lifecycle events"]
    MCP --> RESULT
    CHILD --> RESULT
    RESULT --> LOOP
    LLM -->|direct answer| OUT["Route generator · deltas, metrics, history"]
    PARSE -->|final answer| OUT
    OUT --> DB["SessionManager → SQLAlchemy"]
    OUT -->|normal| RUN["agent_runs · background drain and replay"]
    OUT -->|compare| SSE["StreamingResponse"]
    RUN --> SSE
    SSE --> UI
```

Arrows show logical data flow. For normal chat, the background drain actively drives the generator while the HTTP response subscribes. The generator can persist messages as it runs. Compare mode streams directly, so disconnection can cancel upstream work. Scheduled tasks and the admin shell have independent entry points.

## Execution inventory

| Area | Path, evidence and limits |
|---|---|
| Frontend and API | **Verified in parts.** FastAPI serves static pages and registers routers in `app.py:687–902`. `static/js/chat.js:1344` sends FormData and timezone headers with an abort signal. `routes/chat_routes.py:682` handles the stream. All 21 Node flow/graph tests passed. No browser-to-provider session was driven. |
| Identity and permissions | **Partial.** `app.py:369–484` handles exemptions, trusted loopback, setup, bearer and cookie identities. Scope and owner checks continue downstream. `core/middleware.py` supplies admin guards. Agent owner, memory scope and tool policy tests passed. A separate auth-enabled pre-setup probe denied read_file. No deployment-wide access review was performed. |
| Request preparation | **Traced.** `routes/chat_helpers.py:701–887` preprocesses the request, adds a preface and session context, conditionally inserts a time hint, compacts and trims. `core/models.py:114` omits slash replies from model context. Prompt positions and stored indices can differ. |
| Main agent | **Verified with scripted inference.** Direct chat uses `stream_llm_with_fallback` at `routes/chat_routes.py:1416`. Agent mode passes budgets, plan, workspace, owner and fallbacks to `stream_agent_loop` at 1582. It builds AgentRunConfig, prepares schemas, iterates rounds, parses calls, threads evidence back and reports metrics. The capped tool-only fixture produced a final answer 20/20 times. |
| Providers and recovery | **Verified with fixtures.** `src/llm/{providers,payloads,messages,streaming}.py` and `src/llm_core.py` adapt provider formats including Ollama and OpenAI-compatible endpoints. At 1838 the wrapper deduplicates candidates, switches on pre-output failure and avoids replaying already visible content. Fallback tests cover usage-only events and duplicate routes. Cross-provider equivalence remains unmeasured. |
| Planning and persistence of work | **Partial.** `src/agent/prepare.py:145–241` applies plan restrictions including MCP filtering. The route accepts an approved plan and conditionally creates a workspace checkpoint at 1575. `src/subagents/tools.py:181` submits batches. `src/task_scheduler.py` separately tracks ScheduledTask and TaskRun records. A checkpoint does not establish restart-safe continuation of arbitrary model turns. |
| Tool execution | **Verified in parts.** `src/agent/tool_runner.py` resolves native and text calls. `tool_executor.py:112–211` checks policy, emits start/progress and batches eligible reads. `src/tool_execution.py:744–1113` binds workspace, checks tool policy and role, and dispatches local or MCP handlers. Real read_file evidence reached the next child request. Unsupported-argument quality across tools remains unscored. |
| MCP | **Partial.** Startup in `app.py:1067` attempts enabled connections. `src/mcp_manager.py:208–308` selects stdio, SSE or streamable HTTP and routes qualified calls. Some legacy tools have local fallbacks. Admin inventory is exposed by `routes/harness_routes.py`. Cache, reconnect, owner and configuration tests ran. A connected third-party server was not exercised. |
| Children | **Verified locally.** `src/subagents/manager.py:404–501` validates limits, resolves dependencies, pre-creates events, schedules tasks, acquires global then session permits and records completion. `src/subagents/loop.py` applies inherited policy/profile, model and tool budgets. State is reported through events, messages and snapshots. Tests cover cancellation, retry limits and dependency failure. The benchmark explicitly requested retries. |
| Files and terminal | **Verified in parts.** Agent file and subprocess handlers live under `src/agent_tools/`. The independent admin route `routes/shell_routes.py:454–866` supports host commands, PTY, tmux and Windows paths. Workspace confinement, symlink, write-before-read and destructive-command checks passed. Terminal behavior varies by host. |
| Sandbox | **Verified for one Docker environment.** At `src/subagents/loop.py:371` enabled isolation is selected for mutating child capabilities. `sandbox/manager.py:132–180` defaults to secure auto selection and refuses an unavailable secure backend. Docker uses a non-root identity, read-only root, writable workspace, dropped capabilities, limits and default network none. The post-fix integration test checked identity, system and workspace writes, secret inheritance and network denial. The local process provider permits host filesystem and network access. |
| Memory and context | **Partial.** `src/chat_processor.py:165,314` provides vector and RAG retrieval. `src/memory_provider.py` defines a native provider and registry. Owner filtering tests passed. `src/context_compactor.py:312` triggers at 85% with at least four conversational messages, summarizes the older half and retains the newer half. Failed summary calls preserve input for subsequent trimming. Semantic recall remains unscored. |
| Browser and research | **Partial.** `src/agent/tool_schemas.py:111` prefers available Browser MCP navigation and snapshot tools for relevant requests. `src/agent_tools/web_tools.py` provides search/fetch. `src/deep_research.py:638–777` gathers search and extraction tasks and uses provider chains. Browser-selection, search-error and synthesis-resilience fixtures passed. No real navigation, source accuracy or citation-quality score. |
| Telemetry and failures | **Verified in parts.** `src/agent/round_stream.py` logs round start and first event. `src/agent/metrics.py` differentiates estimated and real usage. Guards detect repeated signatures, and the loop can emit rounds_exhausted. `src/agent_runs.py` converts stream exceptions to terminal SSE errors. Timing and tool events are available per turn, with incomplete attribution across children and fallback attempts. |
| Storage | **Partial.** `core/database.py` provides SQLAlchemy sessions. `core/session_manager.py:337` reserves uploads and replaces chat rows transactionally. `src/subagents/store.py` uses atomic JSON writes and can degrade to memory. Active streams, subscribers, semaphores and asyncio tasks are process-local. In-memory SQLite tests cannot establish production database contention or disaster recovery. |
| Tests | pytest configuration and taxonomy live in `pyproject.toml` and `tests/conftest.py`. The latter installs optional dependency stubs. [Selected files](../baselines/0f8b1eb/files.txt) cover 48 Python modules. The fixtures include source checks, mocks, real filesystem operations and Docker integration. The full repository suite and a long-duration soak were outside this sample. |

## Bugs reproduced and corrected after measurement

1. **Session stream ordering and stale status.** A cancelled intermediate task could exit while awaiting its predecessor, before entering the cleanup block. A third stream emitted while the first was closing. Immediate cancellation could also leave a running status. `src/agent_runs.py` now passes each run directly to its task, shares a session lock across replacements and finalizes subscribers from a completion callback. The regression gates the first close, checks the waiting subscriber terminates and verifies the order of saves and output. The test establishes overlap on the old code. It does not establish that a user's database was corrupted.
2. **Compaction changed the wrong history entries.** The old implementation counted every system message as a stored prefix. An interleaved instruction left MARK0 in history and removed MARK4, even though the returned prompt contained MARK4. A transient preface, filtered slash reply and edit during summarization also exposed mismatches. `src/context_compactor.py` now matches stored conversational roles and content, keeps system and slash entries and declines replacement when the prefix changed.
3. **Rejected write diverged from memory.** The compactor previously replaced session.history after replace_messages returned false. The manager now controls the memory update whenever a durable session is present. A rejected-write fixture verifies that the original history object survives.
4. **Windows and test contracts.** The seven initial pytest failures were one stale positive-round assertion, one Apple Silicon simulation that still used the Windows OS flag, three unavailable Unix socket fixtures, one home-directory/path separator mismatch and one POSIX-only Docker UID test. The round default remains zero. Platform detection is tested as a pure function. The shell path uses native joins. Socket tests use a socket-mode fixture where native binding is unavailable. Docker now tests the runtime UID selection and explicitly asserts non-root. No failing case was skipped.

See [regression tests](../../tests/test_agent_reliability.py) and the [baseline report](BASELINE_REPORT.md). The additional seven regression cases all failed before fixes and passed in the [632-case final run](../verification/final.json).

## Remaining risks, gaps and priorities

| Priority | Finding and evidence | Next validation or improvement |
|---|---|---|
| High | Live replay uses an append-only list and unbounded subscriber queues. The 180-second grace timer is for terminal runs. The main route defaults both round and tool budgets to zero, and the loop uses an open-ended counter. A repeated-signature guard cannot bound every changing sequence. | Benchmark a slow subscriber and a long changing stream. Add byte limits, explicit replay-gap handling and deployment-level deadlines before unattended high-volume use. |
| High | Host admin shell, local execution and isolated children have different trust boundaries. Docker egress mode selects bridge networking, with no destination allowlist. Local fallback for some MCP tools changes where work runs. | Publish the effective execution backend per call. Verify exposure settings, role policy, disabled tools and fail-closed behavior for each deployment. |
| High | The summarizer receives only the first 2,000 characters of each older message. The probe's tail marker was absent in every case. Repeated summaries remain system context. | Evaluate head/tail and structured evidence retention under a fixed token budget, including repeated compactions. Changing this budget requires a quality and latency comparison. |
| Medium | The child manager takes the global permit before the session permit. One busy session can occupy shared capacity while waiting locally. Global limits are scoped to an event loop. JSON state and live replay do not provide distributed scheduling or cross-worker resume. | Measure two-session queue delay and fairness before changing admission order. Test routing across workers and restart during save. |
| Medium | The session lock serializes detached drains. Request preparation, history edits and other processes are outside that lock. Comparing the summarized prefix reduces stale writes but provides no database revision check. | Test simultaneous edits with a durable DB and use a revision check if multiple writers are supported. |
| Medium | Round logs include endpoint details and tool-start events include full commands. No secret disclosure was demonstrated. | Check redaction and retention at each log, replay and export boundary using synthetic markers. |

**Duplication and dead code.** The executable bodies of `_is_casual_low_signal` in `routes/chat_helpers.py:40` and `src/agent/intent.py:150` match. Both are live, with separate module-level patterns. Consolidation should preserve retrieval and routing behavior. `src/database.py` re-exports the canonical database and `src/search/core.py` aliases the services implementation. These are compatibility paths. The route still calls the legacy agent wrapper. No safely removable dead subsystem was established. A limited AST check of the main execution modules found no obvious statements immediately following unconditional exits in the same body. Dynamic registration and optional integrations limit static reachability claims.

