# Zephyrus performance baseline

Measured 19 December 2026 on revision `0f8b1ebbe2882e9b897e1f02212cb7a013700d70`, before product or test edits. [Architecture and findings](ARCHITECTURE_AUDIT.md) · [Raw baseline](../baselines/0f8b1eb/) · [Post-fix checks](../verification/)

**The local scheduler completed 100 of 100 scripted batches.** This establishes mechanical behavior under controlled inputs. Autonomous success on coding, research or long-running user requests remains **NOT INSTRUMENTED**. The fixture supplies decisions and answers. No live inference endpoint was selected or billed by these probes. There was no authenticated browser-to-model run.

## Conditions and scoring

Windows 11 build 26300, 12 logical CPUs, CPython 3.13.13 x64, pytest 9.2.0, SQLAlchemy 2.1.9, FastAPI 0.165.0, httpx 0.28.1, Node 22.22.3. A temporary Git archive excluded the already deleted `specs/architecture-runtime-inventory.md`, local data and .env. Tests used the workspace venv and in-memory SQLite. Some fixture tests stub imports or inspect source. Other tests and host activity overlapped the probes. Timings are indicative, especially at millisecond scale.

[probe.py](../baselines/0f8b1eb/probe.py) runs one process and event loop, one fresh manager per batch, persistence off, single-user mode in the probe process only, real research profile, local temporary workspace and read dispatcher. Only the child model collector is scripted. No network wait except synthetic sleep. Each of 20 trials runs read, recovery, retry, and two four-child batches, alternating serial/parallel order. The five-second watchdog aborts a batch on timeout. The probe would stop on an uncaught exception. The saved run contains all 100 rows.

One task here means one batch, timed with perf_counter from immediately before spawn_many through final wait, including explicit retry. Success requires completed records with the expected summary plus scenario checks. Read requires the marker in the next model input and exit 0. Recovery requires a failed read followed by a successful read and marker. Retry requires an initial failed state and two collector calls. Delay requires four completions after one scripted 25 ms wait per child. Each condition has 20 observations. P95 is sorted rank ceil(0.95 n), median averages the middle pair. All times below are milliseconds.

## A. Task execution

| Scenario | Passed | Mean | Median | P95 | Max |
|---|---:|---:|---:|---:|---:|
| Read marker | 20/20 | 49.92 | 6.41 | 7.96 | 880.30 |
| Missing file then corrected path | 20/20 | 9.30 | 9.01 | 11.56 | 14.97 |
| Inject exception then retry | 20/20 | 2.36 | 2.33 | 3.15 | 3.95 |
| Four waits, concurrency 1 | 20/20 | 128.50 | 125.79 | 138.03 | 138.32 |
| Four waits, concurrency 4 | 20/20 | 32.20 | 31.87 | 36.64 | 43.73 |
| Fixed mix | 100/100 | 44.46 | 9.10 | 134.05 | 880.30 |

Success 100%, failure 0%, watchdog timeouts 0/100, incomplete batches 0/100. The cold first read spent 858.82 ms before the model stub. The remaining 19 reads averaged 6.22 ms. At n=20 the maximum is outside P95. Keep this cold sample when comparing. No specific import or service was isolated as its cause.

Separately, [components.py](../baselines/0f8b1eb/components.py) reused the existing main-loop final-answer fixture. All 20 runs emitted the round cap, made a tool-free final call and returned the requested delta. Mean 18.23 ms, median 10.82, P95 13.15, max 155.37. These include asyncio.run and fixture work with simulated shell execution. They do not enter the batch denominator.

## B. Model efficiency

| Metric | Result |
|---|---|
| LLM requests | 0 live in the scripted probes. 300 child collector invocations, 60 main-loop stream invocations and 21 summary stubs across separate workloads |
| Input tokens, output tokens, total tokens | **NOT INSTRUMENTED** for inference. Child responses carry no usage. All 20 main metrics identify estimates |
| Model response latency | **NOT INSTRUMENTED**. The 25 ms sleep is an input |
| Provider retry frequency | **NOT INSTRUMENTED**. The 20 explicit orchestrator retries are counted below |
| Estimated inference cost | **NOT INSTRUMENTED**. No priced model or provider usage |

The implementation can consume real usage, fall back to character estimates, and report time to first token. Turn-level metrics do not isolate all attempts, fallback overhead or invoice cost.

## C. Tools

[Batch observations](../baselines/0f8b1eb/baseline.json) contain 60 real read_file calls, 40 exit-zero and 20 nonzero on deliberately absent paths. Each of the 20 scripted corrections succeeded. No timeout observed across 60 local reads. Invalid arguments were not injected, and classification of invalid arguments is **NOT INSTRUMENTED**. Model tool selection accuracy and autonomous tool recovery are **NOT INSTRUMENTED**. The 40 simulated main-loop tool events are excluded.

## D. Agent orchestration

- Spawned 220 child records. First attempts completed 200/220 (90.91%), with 20 deliberate exceptions. Final completion 220/220, including 20/20 successful caller-initiated retries on the same records. No autonomous retry decision was scored.
- Median spawn_many return time 0.254 ms per batch, P95 0.879 ms. Median time to first collector entry 0.980 ms, P95 1.842 ms. Both start at spawn, so they overlap. These are initialization proxies.
- Median paired serial/parallel elapsed ratio was 4.06× for the 20 four-child pairs. OS timer granularity and noise affect this ratio. The workload tests overlapping waits, with no bound on real provider throughput inferred.
- Parent-child communication overhead, duplicate work and conflicting outputs are **NOT INSTRUMENTED**. Event delivery and persistence were not separately timed. Identical summaries were intentional.

## E. Context management

[Component observations](../baselines/0f8b1eb/components.json) use eight long messages, one system instruction, a forced 4,096-token window, and a constant fake summary. In all 20 leading-system cases the local estimator gave 5,568 before (135.94%) and 2,810 after (68.60%). All 20 deliberately exceeded the window and compacted. Real overflow frequency and provider-side context utilization are **NOT INSTRUMENTED**.

- Local compaction overhead including estimation and in-memory history replacement averaged 0.206 ms, median 0.208 ms, P95 0.289 ms. Live summarization latency is **NOT INSTRUMENTED**.
- Recent marker retention was 80/80 in those histories. A separate interleaved-system case retained 4/4 in the returned prompt and only 3/4 in session history. The fixture's older suffix marker beyond 2,000 characters never reached the summarizer in 21/21 inputs. This is a truncation observation.
- Semantic summarization accuracy, long-horizon information retention and memory retrieval accuracy are **NOT INSTRUMENTED**.

## F. Runtime reliability

The batch process used 1.297 CPU seconds in 4.465 wall seconds, 29.04% of one logical CPU by process_time / wall. Windows working set was 83.46 MiB after imports and 100.39 MiB at the end, also the process lifetime peak at sampling. The separate race and component probes are outside this interval. No process crash in this one completed batch run, no loop exception-handler events, and no uncaught exception interrupted the probe. Whole-service crashes and unhandled exception rates, deadlocks, infinite loops and resource leaks are **NOT INSTRUMENTED**. Two memory samples cannot establish a leak. A separate deterministic stream race reproduced outside the timed batches.

## Correctness controls and verification

The first sandboxed pytest attempt had 428 passes, 2 failures, 2 skips and 178 setup errors, all 178 from access denied on pytest's temp root. The comparable pre-fix run used an isolated temp root with Docker available. [610 selected tests](../baselines/0f8b1eb/tests.json) produced 603 passes, 7 failures, zero skips in 138.96 s by pytest. The 21 Node agent flow and graph tests passed in 339.58 ms. These are regression checks, excluded from task success.

After fixes the same 610 cases passed in 88.46 s with one warning. Different cache state and host load preclude a speedup claim. Seven new regression cases failed on the original source and passed on the updated source. The [final combined run](../verification/final.json) passed all 632 cases in 69.58 s with one warning. It included the original 610, the seven regressions and 15 checks covering compaction failure, compare disconnects and history. Both Node files passed again (21/21). The repeated [100 batches](../verification/post.json) passed. The [component rerun](../verification/after.json) preserved all four recent markers and 20/20 final answers. The replacement stream stayed blocked until release. See the audit for details.

## Reproduce on Windows

Use a disposable archive of the revision above and the recorded Python environment. Copy both Python probes and [files.txt](../baselines/0f8b1eb/files.txt) into its root. Use a fresh directory for pytest each time. Preserve the baseline directory unchanged and direct subsequent JSON to a new location. The supplied probe handles a blocked third stream by sampling after one second then releasing the gate. The original race check awaited completion for up to one second and completed immediately. This adjustment is outside batch timing.

```powershell
$env:DATABASE_URL = 'sqlite:///:memory:'
$env:PYTHONUTF8 = '1'
$files = Get-Content files.txt
python -m pytest -q --tb=short --disable-warnings -rs --basetemp=isolated-run --junitxml=results.xml @files
node --test tests/frontend/agent-flow.test.mjs tests/frontend/agent-graph.test.mjs
python probe.py | Set-Content baseline.json -Encoding ascii
python components.py | Set-Content components.json -Encoding ascii
```

Use an environment where Docker is available and the configured test image exists to compare Docker cases. Pin the model, sampling settings, tool permissions and a scored task set before interpreting future live results. Compare by scenario, with a separate cold-start measurement.

