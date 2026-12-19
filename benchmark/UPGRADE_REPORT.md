# Zephyrus reliability and live inference check

This is the earlier checkpoint. See the [subsequent reliability recheck](RELIABILITY_REPORT.md) for shared budgets, process recovery and new live results.

19 December 2026 ? follow-up to the [architecture audit](reports/ARCHITECTURE_AUDIT.md) and [frozen baseline](reports/BASELINE_REPORT.md).

**Assessment: 8/10 for engineering maturity, provisional.** The score is an engineering judgment. The new evidence supports bounded per-stream replay, better cross-session scheduling and lower prompt cost in one policy path. There is still no demonstrated restart-safe continuation of in-flight work or broad autonomous performance across real projects. These gaps rule out a 9/10 assessment today.

## Live results

The running Docker image provided the single enabled model, `deepseekv4.1-flash-1214` through Sarvam. Each run invoked the Python agent loop inside a new Docker exec process. The comparison loaded workspace modules from a temporary directory in that process. The running HTTP workers were neither restarted nor updated. The original agent_loop and prepare files matched the baseline Git revision by normalized source hash. No keys, chat transcripts or private task inputs are included in the results.

| Main-agent measure | Deployed code | Updated code |
|---|---:|---:|
| Exact answers | 6/6 | 6/6 |
| Model stream invocations | 6 | 6 |
| Tool starts | 0 | 0 |
| Reported input tokens | 36,136 | 6,525 |
| Reported output tokens | 333 | 347 |
| Median completion | 736 ms | 865 ms |
| Mean completion | 764 ms | 787 ms |

[Original observations](verification/live.jsonl) ? [Updated observations](verification/live_updated.jsonl) ? [Tasks and scoring](live_model.py)

The 81.94% input reduction applies to a directly constructed ToolPolicy with all tools blocked. The previous path could still advertise schemas when the caller did not enumerate disabled tools. The updated code excludes tool names, skips dynamic capability probing for this mode, and prevents the schema builder from attaching tools. Normal UI guide-only policy already populates hidden names. Do not extrapolate this saving to all chats.

Each synthetic case ran once per version, in order, with a single round, temperature zero, up to 768 output tokens and a 60-second test timeout. Tasks covered arithmetic, Python tracing, transaction extraction, dependency timing, updated facts and JSON formatting. The context window was unspecified, so the raw zero context percentage is unavailable data. Latency increased in this small sample. Provider cache behavior and background load were uncontrolled. No billing rate was verified.

**Live subagent.** In both versions the child requested pending.txt, received a simulated missing-file error, requested current.txt and returned the verified marker. The model selected the calls and arguments. The fixture supplied responses without accessing host files. The [original run](verification/live_child.json) and [updated run](verification/live_child_updated.json) each took three rounds. The updated record measured three collector calls and about 2.03 seconds in the collector. No usage metadata was recorded, so 1,621 estimated tokens were tracked separately. [Recovery fixture](live_child.py)

## Reliability changes

| Control | Behavior and verification |
|---|---|
| Replay bounds | A single per-run event store replaces unbounded client queues. A cursor outside the retained window receives an SSE error with code replay_gap and status field 409, followed by DONE. This also covers an event larger than the window. No truncated answer is presented as a complete replay. |
| Stream deadline | A detached run that exceeds its execution deadline receives cooperative cancellation, cleanup and a terminal SSE error with status field 504. A separate upstream TimeoutError stays distinct. Compare streams retain their original direct lifecycle. |
| Instrumentation | Admin-only GET /api/harness/metrics returns per-process lifecycle counts, retained bytes and events, subscribers, replay gaps and configured limits without session identifiers or payloads. Counts describe drain status, not semantic answer correctness. |
| Child scheduling | The session permit is acquired before the shared permit. A deterministic two-session test kept one session saturated and verified another could start. The cap remains local to the event loop. |
| Child telemetry | Records, snapshots and manager overviews expose model_calls, model_failures, model_wait_ms and estimated_tokens. Counts include retries and failed or cancelled collector calls. Reported token_usage and total_tokens stay separate from estimates. Collector calls can include internal provider retries. |
| Compaction | Long messages retain the start and end with a gap marker within 2,000 characters. The older tail marker reached the summarizer in all 21 fixtures, previously zero. Empty summaries leave history untouched. Retention by a real summarizer remains unscored. |

[Replay stress results](verification/replay.json) ? [Compaction and main-loop results](verification/components_updated.json) ? [100 repeated local batches](verification/batches_updated.json) ? [Regression tests](../tests/test_run_limits.py)

A single-process stress run sent 100,001 events totaling 51,200,005 payload bytes. Four fast readers saw all events in sequence. All 16 stalled readers received explicit gap errors. The retained window held 16,384 events totaling 8,388,608 bytes and zero subscribers after disconnect. This measures UTF-8 payload size. Object overhead, total memory across sessions, network backpressure and process RSS are separate quantities.

**Regression checks.** [740 selected Python cases](verification/upgrade_tests.json) passed with one warning in 71.53 seconds. Both frontend suites passed all 21 tests. The original 100 scripted batches passed again. The Python run used the baseline files.txt plus test_agent_reliability, test_compaction_summary_failure, test_compare_stop_disconnect_poll, test_history_compact_tool_calls, test_run_limits and test_chat_route_tool_policy in an isolated checkout with Docker available.

## Operating limits

| Process environment variable | Default | Scope |
|---|---:|---|
| ZEPHYRUS_REPLAY_BYTES | 8,388,608 | UTF-8 replay payload per detached run |
| ZEPHYRUS_REPLAY_EVENTS | 32,768 | Maximum retained event count per detached run |
| ZEPHYRUS_RUN_TIMEOUT_SECONDS | 3,600 | Detached consumption after acquiring the session lock |

Invalid, nonpositive or oversized values revert to defaults. Set overrides in the service environment. A one-hour deadline can interrupt unattended tasks. This protects cooperative async work and does not kill blocking native code or guarantee cancellation of independent children. Existing round and tool settings retain their prior semantics.

## Reproduction

The live commands use the running service's credentials in a separate process and may consume provider credits. They require one enabled LLM endpoint. The updated main test overlays agent_loop and agent/prepare. The updated child test overlays src/subagents. The Docker helper accepts a container name override. The local stress script uses the workspace Python environment.

```powershell
venv/Scripts/python.exe benchmark/docker_probe.py model
venv/Scripts/python.exe benchmark/docker_probe.py model --updated
venv/Scripts/python.exe benchmark/docker_probe.py child
venv/Scripts/python.exe benchmark/docker_probe.py child --updated
venv/Scripts/python.exe -m benchmark.replay_stress
```

## What would justify 9/10

- Demonstrate crash recovery with durable checkpoints, idempotent writes and restart tests during active tools.
- Enforce aggregate budgets across the agent tree and test admission under concurrent sessions and workers.
- Validate a larger held-out coding and research suite with executable checks, source verification, repeated trials and per-provider usage reconciliation.
- Measure a sustained service soak through the real HTTP and browser layers, including disconnects, memory trends and cancellation cleanup.

The workspace contains these changes. The deployed service continues using its existing image.
