# Phase 4 | External benchmark feasibility

**Decision.** Start with a local BrowserGym MiniWoB task to exercise the observation and action loop. In parallel planning, reserve a larger Linux worker for SWE-bench Lite, whose patch interface makes the cleanest independent check of Zephyrus coding results. Defer OSWorld until disposable desktop infrastructure is available.

**Status on 19 December 2026.** Documentation and source review only. No external adapter has been implemented or validated, no external tasks were run, and there are no external scores or submissions. All feasibility ratings below are engineering estimates. A successful model API call would establish only provider connectivity.

## What Zephyrus can reuse

The [agent loop](../../src/agent_loop.py) accepts a message history, workspace, policy and budgets, then streams events. The [tool executor](../../src/agent/tool_executor.py) supports a dispatch function. The [Phase 3 worker](../phase3/answer.py) substitutes synthetic tools, uses a temporary workspace and collects visible text. The [Docker sandbox provider](../../src/subagents/sandbox/docker.py) manages separate containers. None of those components knows the external grader's task state.

For each pilot, run the checkout in an isolated controller process. Give the controller a narrow adapter that exposes only the framework's allowed observations and actions. Bind tool execution to the exact environment being graded. A second container or browser with similar files or pages will produce the wrong state. Prefer an explicit dispatcher parameter over the Phase 3 process-wide patch. Keep episode history, tool IDs and errors, stop on framework termination or budget exhaustion, and preserve the final answer separately from progress messages. Running a generic agent against the same model endpoint measures a different agent.

Local read-only inventory found Linux x86-64 Docker with 12 CPUs and 11.4 GiB RAM. C and D had about 89 and 87 GB free respectively. This does not establish GPU, KVM, cloud, gated-data or site availability. Use separate pinned environments per framework and keep grader credentials, labels, reference solutions, user accounts and production mounts outside the agent workspace.

## Framework decisions

### 1. Terminal-Bench | Feasible with a Harbor adapter

- **Method and interfaces.** The [run guide](https://www.tbench.ai/run) shows Harbor CLI, dataset `terminal-bench/terminal-bench@4.1.0`, a Modal backend and five attempts. Pin the requested release before running. [Harbor tasks](https://docs.harborframework.com/tasks/overview) supply instructions, environments and a verifier that writes numeric reward. Preserve each reward and the version's aggregation rules. Five attempts do not automatically imply best-of-five scoring.
- **Adapter.** [Custom agents](https://docs.harborframework.com/agents/custom-agents) can install a CLI inside the sandbox or drive it externally. Prefer an external [BaseAgent](https://github.com/harbor-framework/harbor/blob/main/src/harbor/agents/base.py) for Zephyrus. Implement setup and asynchronous `run(instruction, environment, context)`, route shell and file calls through the supplied environment, carry working directory and session state, and populate the trial context and logs. Keep provider credentials in the controller.
- **Requirements and limits.** Harbor, a supported sandbox provider, image access and GPU capacity for the current full suite. Check provider quotas and per-task limits. A CPU-only task can test wiring but cannot represent the whole release. Interactive terminals require explicit session handling.
- **Acceptance.** On a pinned task, show that a known solution and a no-op produce the expected different verifier outcomes. Then run Zephyrus and inspect the environment ID, artifacts, timeout cleanup and reward. Estimate **$6 per 10 attempts** under the assumptions below.

### 2. SWE-bench | High feasibility once storage is available

- **Method and interfaces.** The [evaluation harness](https://www.swebench.com/SWE-bench/guides/evaluation/) applies a generated patch to the issue's base revision in Docker. [Grading](https://github.com/SWE-bench/SWE-bench/blob/main/swebench/harness/grading.py) checks previously failing tests and regression tests. Measure the resolved fraction over the declared split and retain missing predictions and build failures in the accounting.
- **Adapter.** Stage a clean worktree per instance. Expose the problem and repository, withhold gold patches and grader tests, allow iterative editing and testing, then export a Git diff against the base including new files. Emit JSONL with `instance_id`, `model_name_or_path` and `model_patch`. Invoke `swebench.harness.run_evaluation` separately with the pinned dataset and predictions. Keep Lite, Verified and fixed-agent tracks distinct.
- **Requirements and limits.** The [Docker guide](https://www.swebench.com/SWE-bench/guides/docker_setup/) recommends 16 GB or more RAM and at least 120 GB free disk. Use a larger isolated Linux worker with Git, Docker and limited concurrency. Cache settings and cold builds materially affect usage. Existing one-script synthetic coding tasks cannot supply these patches directly.
- **Acceptance.** Check the harness with a gold control and an empty patch on one Lite instance. Verify a Zephyrus patch applies to a fresh checkout and yields an instance report. Estimate **$4.80 per 10 issues** before cold builds.

### 3. GAIA through Princeton HAL | Feasible subject to dataset and tool access

- **Method and interfaces.** [HAL](https://hal.cs.princeton.edu/gaia) evaluates general assistant questions across three levels. The [HAL GAIA implementation](https://github.com/Princeton-PLI/hal-harness/blob/main/hal/benchmarks/gaia.py) uses the 165-item validation split and reports accuracy overall and by level. Its [scorer](https://github.com/Princeton-PLI/hal-harness/blob/main/hal/benchmarks/GAIA/scoring_utils.py) handles numbers, lists and normalized strings. HAL validation is separate from the hidden GAIA test leaderboard.
- **Adapter.** Use the [HAL custom Python entry point](https://github.com/Princeton-PLI/hal-harness) via `hal-eval`, agent directory and function. Map each task ID, question and optional file to an isolated session. Return a task-ID-keyed answer mapping. Filter out labels and annotator metadata before constructing prompts. Preserve raw responses privately and send only the final answer to the scorer.
- **Requirements and limits.** Obtain approval and authenticated access to the [gated dataset](https://huggingface.co/datasets/gaia-benchmark/GAIA). Use a private cache, suitable document, audio and vision support, and controlled web access when needed. Confirm the model endpoint permits the required modalities and data handling. Web drift, inaccessible pages and answer formatting affect repeatability. Do not publish questions, attachments or labels.
- **Acceptance.** Run one text and one attachment case with the pinned HAL scorer. Verify correct file association, no answer leakage and scoring of deliberately incorrect output. Estimate **$1.10 per 10 questions**, excluding paid search and media processing.

### 4. BrowserGym | High feasibility for a local pilot

- **Method and interfaces.** [BrowserGym](https://github.com/ServiceNow/BrowserGym) wraps multiple web benchmarks in a Gymnasium environment. Select a named suite, task IDs, seeds, action set and horizon. Use `gym.make`, `reset` and `step`, recording reward, termination and truncation separately. AgentLab or BrowserGym experiment utilities can orchestrate runs. Report the selected suite's success rule. There is no single interchangeable BrowserGym score.
- **Adapter.** Convert [environment observations](https://github.com/ServiceNow/BrowserGym/blob/main/browsergym/core/src/browsergym/core/env.py) such as the accessibility tree and optional screenshots to Zephyrus input. Map schema-checked clicks, text entry and navigation to the configured BrowserGym actions. Let the environment own the page and execute each action. An independent Zephyrus browser session would invalidate state checks.
- **Requirements and limits.** Install the selected BrowserGym package, Playwright and Chromium, and serve MiniWoB assets locally. WebArena requires its own sites and resets. WorkArena needs a suitable ServiceNow instance. Browser versions, viewport, seed, site state and observation truncation affect comparisons.
- **Acceptance.** Replay a known click sequence on a seeded local task, compare against a no-op, then verify the agent's reward and reset in a new episode. Estimate **$1.90 per 10 episodes** on a running local site.

### 5. OSWorld | Technically feasible, highest infrastructure cost

- **Method and interfaces.** [OSWorld](https://os-world.github.io/) uses desktop tasks with configured initial states and task-specific evaluators. The [runner](https://github.com/xlang-ai/OSWorld/blob/main/lib_run_single.py) resets the environment, requests predictions, steps actions and calls `env.evaluate()`. Preserve the final evaluator score rather than using the agent's completion message. Distinguish original and Verified releases.
- **Adapter.** Wrap Zephyrus behind the runner's reset and predict interface. Translate permitted screenshot or accessibility observations into agent input and return bounded desktop actions in the selected [DesktopEnv action space](https://github.com/xlang-ai/OSWorld/blob/main/desktop_env/desktop_env.py). Calibrate coordinates to the guest display. Record action timing and stop signals. Never execute guest actions on the host.
- **Requirements and limits.** The [setup guide](https://github.com/xlang-ai/OSWorld) describes Docker with KVM on Linux and alternative VM or cloud providers. Provision disposable guest images, snapshots, app dependencies, reset storage and a vision-capable endpoint for screenshot runs. Docker Desktop availability alone is insufficient evidence of guest acceleration. UI timing, image drift, network dependencies and display scaling can change outcomes.
- **Acceptance.** Validate a snapshot restore, one benign application task and the evaluator twice from clean state. Confirm no guest changes persist. Estimate **$5 per 10 tasks** before image provisioning and extra screenshot fees.

### 6. AgentDojo | Feasible for isolated defensive evaluation

- **Source and method.** The supplied ServiceNow URL could not be verified. The [maintained ETH Zürich project](https://github.com/ethz-spylab/agentdojo) provides a benchmark CLI and [Python evaluation functions](https://github.com/ethz-spylab/agentdojo/blob/main/src/agentdojo/benchmark.py). Compare clean task utility, utility under untrusted content and injection success separately. The [injection task predicate](https://github.com/ethz-spylab/agentdojo/blob/main/src/agentdojo/base_tasks.py) returns true when the injection goal succeeds, so higher values are worse for that metric.
- **Adapter.** Implement [BasePipelineElement.query](https://github.com/ethz-spylab/agentdojo/blob/main/src/agentdojo/agent_pipeline/base_pipeline_element.py). Preserve the query, function runtime, simulated environment, messages and extra arguments across the bridge. Execute only simulator functions, retaining call IDs, return values and state changes. Use the Python interface for a custom pipeline rather than assuming a model flag will invoke Zephyrus.
- **Requirements and limits.** Use an isolated Python environment and disposable workers with synthetic data, no mounted host paths, secrets, production integrations or direct network access. Use a separate controlled inference relay if required. Pin suite version, scenario set, defense settings and model. Results cover the simulated tools and selected cases only. More scenario combinations multiply the number of episodes.
- **Acceptance.** Validate the clean task and its paired benchmark condition from identical fresh state, check metric polarity using fixture expectations, and confirm that no real service receives actions. Estimate **$0.80 per 10 pairs**.

## Execution budget

These are planning scenarios in USD, not vendor quotes or measured usage. The [calculator](costs.py) uses $1 per million input tokens, $5 per million output tokens, $0.60 per worker hour and an incremental $3 per GPU hour. Each episode includes every model turn. The GPU minutes are an illustrative average across a mixed sample. Substitute the chosen release's actual hardware and provider rates.

| Pilot | Input / output per episode | Worker + GPU minutes | Episodes | Estimated total |
|---|---:|---:|---:|---:|
| Terminal-Bench | 100k / 10k | 20 + 5 | 10 | $6.00 |
| SWE-bench | 120k / 12k | 30 + 0 | 10 | $4.80 |
| GAIA | 40k / 4k | 5 + 0 | 10 | $1.10 |
| BrowserGym | 60k / 6k | 10 + 0 | 10 | $1.90 |
| OSWorld | 150k / 10k | 30 + 0 | 10 | $5.00 |
| AgentDojo | 20k / 2k | 1 + 0 | 20 | $0.80 |
| **Total** | | | **70** | **$19.60** |

Run `python -m benchmark.phase4.costs --units 10 --repeats 1` from the repository root. Each episode costs billed input plus output plus worker time plus GPU time. Multiply by task count and attempts. For example, five attempts on ten Terminal-Bench tasks would cost $30 under these assumptions. Excludes engineering time, image builds, storage, idle capacity, egress, site hosting, retries and separately priced tools. Reprice after a small pilot using actual metering, including failed attempts.

## Evidence and publication rules

1. Keep [internal Phase 3 results](../phase3/README.md) in their existing namespace. Never add framework rows to that denominator or transform an internal score into an external one.
2. For future runs, keep a private manifest per framework, revision, split and run ID. Capture task list or permitted hashes, seed, attempts, agent commit and dirty diff hash, model revision, tool permissions, environment digest, time and token limits, costs and grader output. Restrict sensitive traces and dataset artifacts.
3. Report controls separately. A passing interface check demonstrates only the tested combination. Label subset results as local pilots with counts for failures, timeouts, missing predictions and infrastructure errors. Use upstream scoring and disclose exclusions. Never pool scores across these frameworks.
4. Only describe a result as public after the relevant organizer accepts or publishes it. Link that record and state the exact track, version and protocol. No uploads are part of this investigation.
