# Zephyrus engineering recheck

19 December 2026 ? [Earlier assessment](UPGRADE_REPORT.md) ? [Baseline](reports/BASELINE_REPORT.md)

## Findings

The single-host harness now shares model budgets between a detached turn and its children, records operations before dispatch, and can recover interrupted read-only work on explicit retry. The strongest evidence comes from a real process exit, concurrent requests through loopback HTTP, and live model tasks scored against fixed answers and required source reads. Distributed execution and arbitrary task recovery remain open.

## Live team results

Six children ran with concurrency two. Every child had four rounds, three tool calls, 12,000 tokens and 60 seconds available. A live Sarvam DeepSeek model chose calls, arguments and final answers. A restricted fixture replaced the tool dispatcher, allowing only reads of named synthetic files. Each case had to complete, read exactly the required set of files successfully and put the expected result in its summary. Repeated reads were allowed. The test covers code interpretation, small corrections, time arithmetic and reconciliation of conflicting sources. It does not execute generated code or browse the web.

| Run | Exact passes | Model attempts | Reported tokens | Wall time |
|---|---:|---:|---:|---:|
| [Initial](verification/team.json) | 4/6 | 13 | 9,851 | 4.26 s |
| [Failed cases repeated](verification/team_diagnostic.json) | 0/2 | 6 | 4,820 | 2.91 s |
| [Same six after change](verification/team_recheck.json) | 6/6 | 14 | 11,404 | 5.35 s |
| [Separate holdout](verification/team_holdout.json) | 6/6 | 18 | 15,833 | 6.61 s |

All six initial workers reported completion. Two answers were incorrect despite successful source reads. On the diagnostic repeat the retry calculation gave 49 instead of 30 seconds, and the time-zone result gave 85 instead of 25 minutes. The subagent collector previously requested disabled thinking on every round. It now allows provider-default reasoning after native tool evidence when at least 2,048 output tokens are available. Initial selection and smaller requests retain the previous setting. Provider behavior can differ.

The fixed set used 1,553 more reported tokens and took about 1.08 seconds longer. The holdout was written after the change and run once. It uses different inputs but related task types. Neither set establishes a general success probability or isolates the effect of provider variability. These probes ran in separate Docker exec processes with temporary workspace modules. The deployed workers and their conversations were left alone.

## Resource control

- Each detached run installs a [shared ledger](../src/turn_budget.py) inherited by descendant asyncio tasks. `ZEPHYRUS_RUN_TOKEN_LIMIT` defaults to 2,000,000. The existing `subagents_global_max_tokens` is a separate process-level control for child work. The ledgers overlap. Adding their counts would double-count child usage.
- [Provider dispatch](../src/llm_core.py) reserves estimated prompt input and requested output before making a call. Streams can use a reduced output ceiling. Nonstream calls require enough capacity for the requested reply so a shortened result cannot occupy a full-length cache key. Cache hits consume no additional model budget.
- The ledger settles reported usage and estimates missing values. Per-turn reservations are released on completion, error and cancellation. A budget denial returns 429 and cannot be bypassed by choosing a streaming fallback. The admin metrics endpoint exposes totals for retained turns.
- These limits govern admission. Token estimates can differ from the provider's tokenizer and can undercount media or server-added content. They are not a hard currency cap. Independent requests, processes and external tools do not share the turn ledger. Requests prepared before the detached drain and direct compare streams are outside it.
- Shared child admission reserves output before waiting on the model. The reservation is released in a finally block, then the measured or estimated charge is reconciled. A test with a 100-token pool reserved 25+55 for one child and capped a second child's 12+100 request at 12+8. A further request was denied.

## Failure recovery

The [restart probe](restart_probe.py) used a disposable worker, real read_file execution and scripted model responses. The first worker exited abruptly with code 37 after the read. A fresh process loaded an interrupted record, kept the original budgets and completed on explicit retry using one model call with zero repeated reads. [Observed result](verification/restart.json)

The restored limits are clamped to current administrator limits. The retry checks the original workspace and owner. Read-only recovery can supply up to four recent authorized read observations as untrusted, potentially stale evidence. An interrupted child with an unresolved mutating action refuses retry. Workspace checkpoints record unknown outcomes before shell and file actions, then update them after results. A completed tool may have taken effect even if the application lost the response.

No arbitrary writes are automatically replayed. The store is still best-effort atomic JSON in a single process. A failed checkpoint write, a lost filesystem, or a worker on another host can defeat recovery. No exactly-once or automatic restart guarantee is implied.

## Transport and regression evidence

The final isolated run passed all 944 selected Python tests in 103.15 seconds with one warning. This extends the earlier 740-case selection with the turn-budget tests and remaining test_llm_core modules. Both frontend suites passed all 21 tests. All 100 scripted local batches also passed.

[Loopback HTTP](verification/http_soak.json) ran for 60.11 seconds through a fixture FastAPI route and Uvicorn with 12 concurrent clients. It used the actual detached run manager and synthetic SSE events. All 3,096 sessions delivered their expected ordered sequence, including 774 clients deliberately disconnected after the first event and resumed from the beginning. Median completion was 170.92 ms and P95 was 243.43 ms. After the test's shortened one-second retention window and a 1.5-second drain, retained runs, subscribers and replay payload bytes were zero. This tests transport behavior under short load. It does not measure a production server's RSS, browser rendering, authentication or long-horizon inference.

[Replay stress](verification/replay_final.json) again delivered 100,001 events to four fast readers and signaled gaps to 16 stalled readers. [Local orchestration](verification/batches_final.json) ran the original 100 scripted batches. See [budget and recovery tests](../tests/test_turn_budget.py) for failure injection and the [selected test results](verification/reliability_tests.json) for coverage.

## Reproduction

Use the same local Python environment and a disposable checkout for the process and socket checks. The live commands use provider credits and require the Docker deployment with a single enabled chat endpoint.

```powershell
venv/Scripts/python.exe -m benchmark.restart_probe
venv/Scripts/python.exe -m benchmark.http_soak
venv/Scripts/python.exe -m benchmark.replay_stress
venv/Scripts/python.exe benchmark/docker_probe.py team --updated
venv/Scripts/python.exe benchmark/docker_probe.py team --updated --holdout
```

For production qualification, test coordinated admission across workers, durable action identities, a multi-hour service soak and a broader blind suite with real repository patches and external citation checks. The workspace changes require a rebuild before serving traffic.
