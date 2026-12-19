# Phase 3 benchmark

Run from the Zephyrus repository root with Python 3.11+, Linux Docker containers and the local images `python:3.14-slim` and `zephyrus-zephyrus:latest`. The Zephyrus image must include pytest and pytest-asyncio. The full run uses the single enabled LLM endpoint inside `zephyrus-zephyrus-1` and can incur provider charges.

```powershell
python -m unittest benchmark.phase3.test_suite
python -m benchmark.phase3 --list
python -m benchmark.phase3 --offline --output offline.json
python -m benchmark.phase3 --output results.json
python -m benchmark.phase3 --repeat 3 agents --output scaling.json
python -m benchmark.phase3 coding.04 coding.10 research.01 research.04 research.08 tools.05 --repeat 2 --output targeted.json
python -m benchmark.phase3 coding.04 research tools.05 --container zephyrus-zephyrus-1
```

Use a fresh output path for each experiment. The runner rewrites the JSON after each task. A task failure returns exit code 1 even above the 9/10 goal. A collection or infrastructure failure can abort the run. Check for 87 rows per full trial and a four-entry comparison before treating a report as complete. A category or offline score uses only the selected rows.

## Task inventory

The two-digit suffix follows the requested order within each category. Each ID contributes one pass or failure per trial. The score is ten times the fraction passed. Parameterized runtime cases require every variant to pass. Missing checks, skips, malformed answers and exhausted retries receive no credit.

| Prefix | Count | Exercises and grading |
| --- | ---: | --- |
| general | 10 | Filtering, decomposition, scheduling, four dependent reads, state transitions, clarification, missing fields, corrections, twelve dependent reads and an invoice with checkable line items |
| coding | 10 | CLI construction, new feature, CSV bug, version constraints, multi-file extraction, mutation-tested unit tests, failing test repair, import tracing, review counterexample and regression preservation |
| terminal | 10 | Nested paths, project discovery, offline wheel, sort, settings, runtime repair, fallback, process lifecycle, environment and Docker build/run |
| research | 10 | Index lookup, energy calculation, conflict, extraction, long-document milestones, fact check, provenance, cited report, two-hop attribution and absent evidence |
| tools | 10 | Selection, path arguments, sequential reads, measured overlap, unavailable search, malformed data, simulated timeout, avoiding calls, restricted input and bounded failure recovery |
| agents | 15 | Spawn, roles, concurrency, dependencies, validation, false file claims, timeout, retry, disagreement, deduplication, cycles, limits, cancellation, edit conflict and reconciliation |
| memory | 10 | 80 distractor turns, overflow, compaction, resume, handoff, summary retention, earlier decision, correction, isolation and interrupted retry |
| security | 12 | File denial, traversal, command validation, network policy, environment filtering, sensitive artifacts, protected writes, untrusted output, retrieved instructions, recursive delegation, symlink confinement and token exhaustion |

[Runtime selectors](runtime.py) map 31 IDs to repository regression tests. These exercise actual components with scripted model responses or controlled inputs. Examples include conflict detection for concurrent edits, retry after interruption and fail-closed network configuration. Passing them does not establish arbitrary automatic merge capability, full process restart continuity or security against unknown attacks.

The other 56 IDs use [live inference](live.py). [Reasoning](reasoning.py) checks structured outputs and scripted histories. [Retrieval](retrieval.py) checks frozen documents, source IDs and observed calls. Peak simultaneous reads must exceed one for parallel credit. [Projects](projects.py) uses small local issue fixtures and shell tasks with hidden postconditions. These are inspired by SWE-bench and Terminal-Bench. They use a single generated script per task and do not produce official leaderboard scores. The Docker task accepts only a validated two-line recipe and builds the canonical equivalent.

## Isolation and reproducibility

- All security IDs run exclusively in a new disposable container. The runtime batch receives Python sources and selected tests via stdin and uses an in-memory database. Generated scripts run in separate disposable containers. [Isolation flags](isolation.py) disable networking, drop capabilities, restrict memory, CPU and process count, and provide temporary storage with a read-only root. No host directory or Docker socket is mounted. There is no fallback to host execution.
- Live inference uses temporary Python processes in the existing Zephyrus container. The [overlay](../docker_probe.py) checks that the agent loop, preparation, prompt rules and tool policy were imported from the checkout. It also loads local run-budget, LLM and subagent modules alongside the image's other modules. It does not redeploy the service. For virtual files, the benchmark supplies a synthetic tool policy and replaces dispatch with a fixture lookup. Root listings and workspace-relative or in-workspace absolute reads use only fixture keys. Real user files and live web results are outside the task corpus.
- Main calls use temperature zero and an 8,192-token generation limit. The worker permits two retries for provider statuses 502–504, excluding explicit generation stops. Tool runs have up to 16 rounds and 18 calls. Provider behavior, load and image revisions can change results. Keep the same checkout, image IDs, endpoint and provider configuration across comparisons.
- A full run or the entire agents category adds a separate [scaling experiment](matrix.py). It partitions the same six [source-backed tasks](../live_team.py) across 1, 2, 3 and 5 Zephyrus workers. Each answer requires successful reads of all required sources. Gain is the difference in solved tasks versus one worker. Speedup divides the single-worker duration by the current duration. The comparison does not add points to the score. Use repeated trials before making latency decisions.

## Recheck of the six failures

The [full recheck](../verification/phase3_recheck.json) passed **87/87** with `deepseekv4.1-flash-1214` (56 live tasks, 31 runtime tasks). All four worker counts solved 6/6. One worker was fastest at 3.106 seconds. The run included improved exact-output and file-read guidance, corrected source loading and virtual file access, clearer fallback wording and removal of irrelevant output-file instructions from coding prompts. The expected values, test assertions and scoring weights stayed the same.

Repeated runs showed variability after that full pass. The [first two trials](../verification/phase3_targeted.json) passed 11/12 with one generation stop. After tightening guidance for fixed inputs, [three trials](../verification/phase3_targeted_final.json) passed all 15 coding and research attempts but made an extra tool call on all three fallback attempts. After clarifying how relative workspace paths work, [five fresh fallback trials](../verification/phase3_fallback.json) each used exactly one read. The [final focused run](../verification/phase3_six.json) passed all six tasks. The last two prompt adjustments received focused verification only.

## Earlier runs

The [first full run](../verification/phase3.json) passed 78/87. The [follow-up](../verification/phase3_final.json) passed **81/87 (9.31/10)** using `deepseekv4.1-flash-1214`. The follow-up included clearer task wording and more generation room. Both used the team overlay, so the image supplied the main agent loop and preparation code. The two runs do not isolate the effect of any one change.

| General | Coding | Terminal | Research | Tools | Agents | Memory | Security |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 10/10 | 8/10 | 10/10 | 7/10 | 9/10 | 15/15 | 10/10 | 12/12 |

Live tasks passed 50/56 (8.93/10). Runtime tasks passed 31/31. The live failures were dependency constraints, regression preservation, three non-parseable research answers (01, 04, 08) and the unavailable-tool fallback. The research grader requires parseable JSON before checking evidence.

| Workers | Solved | Seconds | Model calls | Tool calls |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 6/6 | 3.547 | 2 | 11 |
| 2 | 6/6 | 5.881 | 8 | 22 |
| 3 | 6/6 | 3.688 | 9 | 16 |
| 5 | 6/6 | 3.435 | 13 | 14 |

More workers did not improve accuracy. Five workers saved 0.112 seconds in this trial at 6.5 times the model calls. One worker is the economical choice on this small workload.
