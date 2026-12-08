# Skills and agents architecture plan

**Decision · 3 December 2026.** Build a reliable skill read path for the existing agent. A user who selects a skill should get that exact procedure immediately. On an ordinary turn, the model should see a small set of eligible descriptions and be able to open the right procedure with one call. Ship this before introducing another kind of agent.

**Implementation order.** Ship the metadata cache independently after proving catalog parity and owner isolation. Trial bounded suggestions and the read-only loader in a second release. Enable them by default only after the target local model passes the task gates below. Move usage accounting to SQLite separately. The measurements below describe the current code.

## What the current harness tells us

| Observation | Engineering consequence |
| --- | --- |
| On a temporary library of 500 published skills for one owner, two consecutive calls to `index_for` on the **same** manager returned 500 entries and called `_read_skill` 500 times **each**. Names and descriptions alone contained 14,390 characters per result. This measured one catalog operation, without a model call. | Reusing a manager instance alone saves zero bundle reads on that path. Caching metadata fixes disk work. Bounding the rendered list fixes prompt growth. Each needs its own test. |
| The agent loop can load the library for tool selection, the base index, and relevant-skill injection. The latter pastes descriptions, procedures, and pitfalls. The full Markdown already loads on demand. The chat processor uses an injected manager and gates the index on agent mode, skills settings, and privacy. | Compute a turn's selection once and reuse it for tool schemas and prompt rendering. Measure the paths independently. Plain chat and every agent turn do not incur the same cost. |
| `index_for` includes published entries, legacy entries with missing status, and teacher-escalation drafts. Matched procedures use different draft/confidence rules. `manage_skills list` lists the owner's drafts, and `view` looks up Markdown by owner. Slash invocation checks the index, returns a prepared message, and records a use. | An editor, a model discovering skills, and a user explicitly selecting one have different needs. Make those contracts explicit before changing retrieval. |
| `ToolPolicy.blocks(tool_name)` works at tool-name granularity. Today `manage_skills` combines reading a reference with publishing or deleting a skill. | A read-only turn needs a separately callable read tool. A path-glob permission language in frontmatter would promise enforcement the dispatcher cannot supply today. |

Implementation references are [skill storage and indexing](../../services/memory/skills.py), [agent prompt and tool selection](../../src/agent_loop.py), [chat preface](../../src/chat_processor.py), [skill tool](../../src/tools/system.py), [slash invocation and manual tests](../../routes/skills_routes.py), and [effective tool policy](../../src/tool_policy.py).

## Release 1 · Cache the existing catalog

Keep the current `data/skills/<category>/<name>/SKILL.md` bundles, external names, frontmatter parser, and `SkillsManager` facade. Put an immutable snapshot of parsed catalog metadata behind the facade, shared per process and data root. Build it on first use. Keep the legacy JSON reader for existing libraries. A category change must preserve the user's slash command and usage key.

Have the agent loop, chat preface, slash routes, and tool handler use the same service. Filter by authenticated owner before ranking or formatting anything for a caller. An absent identity in an authenticated deployment must fail closed. Preserve the existing single-user behavior through an explicit local context. Keep missing-owner records out of authenticated users' catalogs.

For app-managed writes, publish the updated catalog revision before acknowledging success. Each worker checks the shared revision before serving a catalog request. Once an ownership change or deletion is acknowledged, any new request from the former owner must omit the name and description and deny body and reference reads. Keep usage counters outside the metadata cache.

For direct edits on disk, refresh the snapshot on the first request after 30 seconds have elapsed since the last check. During that window the former owner can still see the previously cached name and description. Check both the caller's catalog eligibility and current bundle ownership before returning a body or reference. Publish changed metadata and ownership together. Use the app-managed path when revocation must take effect immediately.

**Acceptance.** Compare the cold and warm index with the existing implementation for contents, order, and visibility. On the 500-bundle fixture, two warm reads inside the refresh interval must perform zero directory walks and zero Markdown parses. A one-file edit refreshes only that entry. Using two workers and a controlled clock, test app-managed revocation immediately after acknowledgement and manual reassignment before and after refresh. Assert visibility of names, descriptions, bodies, and references for both owners. Cover create, rename, delete, legacy entries, and the same requested name under two owners. Ship this release with the existing prompt and tool behavior.

## Release 2 · Trial read-only skill loading

### Give explicit selection and automatic discovery different paths

| User action | Required behavior |
| --- | --- |
| Select `/<skill>` | Keep the existing invoke route and response shape. Resolve the exact eligible name server-side, deliver the selected procedure as untrusted reference material, and count the successful invocation once. Ranking, prompt limits on suggestions, and a second model lookup must never displace an explicit selection. |
| Ask an ordinary agent question | Filter by owner, skills preference, publication eligibility, platform, and effective tool availability. Rank metadata using the existing lexical approach, with deterministic ties. Send up to **six descriptions** and cap the entire rendered skill block at **2 KiB UTF-8**, including labels and delimiters. Omit the block on a miss. These are initial budgets to test. |
| Open a suggested skill or find one outside the six | Expose one read-only `skill` tool with search, load-by-name, and relative-reference operations. Search the whole eligible catalog, with bounded results. Return the procedure and a bounded list of relative reference names. Reuse the existing reference reader with bundle confinement and an explicit response size limit. Over-limit loads must report truncation and allow the remaining text to be read. |
| Edit or manually test a draft | Preserve the owner's existing editor, admin APIs, Markdown view, and manual Test workflow. Draft inspection belongs here even if the skill is ineligible for automatic discovery. |
| Start plain chat, opt out of skills, or use a privacy mode that suppresses local context | Omit automatic suggestions and model-driven skill reads. Preserve the user's explicit selection path wherever the existing mode permits it. |

For model discovery, use the index's existing published, pre-status, and teacher-draft rules. Label teacher drafts as drafts and remove prompt language declaring them proven. Other unpublished drafts cease to qualify through a confidence score alone. Record this behavior change in release notes. Keep platform and required/fallback toolset checks on search, load, and reference access. Slash discovery outside a turn can lack tool context. When selected content reaches a turn, apply that turn's tool restrictions before execution.

Use one selection result for the prompt and tool schema selection. On a ranking miss, keep search callable when the turn permits skill reads. Include the permitted tools required by selected skills, and update the next round's schemas if an on-demand load introduces another permitted requirement. Keep editable names, descriptions, and procedures in the existing untrusted context or tool-result boundary.

### Enforce read-only behavior where calls execute

Extend the existing policy used by the loop. Global and owner restrictions set the ceiling. Plan mode, guide-only mode, privacy settings, and request restrictions can narrow it. A selected skill, a crew member, or a suggested tool cannot restore a denied capability. Apply the same effective decision to the advertised schemas and the actual dispatcher, including alternate tool-call formats.

Allow the new read tool in eligible plan turns. Keep authoring behind `manage_skills` and its current permission. Honor an existing user or administrator setting disabling `manage_skills` for the new reader during rollout. Distinguish that explicit denial from plan mode's restriction on the mixed read/write tool. In normal turns, keep legacy read actions as aliases to the checked reader. Owner draft inspection remains available through the editor. In guide-only turns, preserve the existing block on all tool calls.

**Acceptance.** Drive a fake model through the normal agent entry point. A plan turn can open an eligible skill and read its reference. A direct publish or edit call is denied before its handler runs, including when the call was absent from the advertised schemas. A disabled reader, an ineligible draft, another owner's skill, and a reference resolving outside its bundle all return no content. Keep the existing plan-mode, chat-route policy, and slash tests passing.

### Decide rollout on completed tasks

Capture the current baseline before enabling the new prompt path. Replay a fixed set covering explicit selection, a relevant skill, an irrelevant high-overlap skill, a paraphrase, a no-skill request, a teacher draft, a skill requiring an available tool, and one requiring a disabled tool. Include a long procedure with an essential final step. Give each task an observable outcome such as the expected artifact, tool result, or absence of a forbidden action. A model calling the loader earns no credit by itself.

| Gate | Release decision |
| --- | --- |
| Deterministic behavior | Every explicit selection delivers the requested eligible procedure once. All isolation and policy cases pass. Both the 6-entry and 2 KiB limits hold with 5, 50, and 500 skills, including long Unicode descriptions. Warm reads meet the cache gate above. |
| Critical outcomes | On the target local model, the explicit `/release` fixture must deliver the exact selected procedure once. The implicit long-procedure fixture must produce the artifact specified by its final step. The unrelated request must finish with zero skill calls. All three must pass on every scheduled repeat, even if the baseline fails. |
| Task completion | Fix the repeat count before running either version. Run baseline and candidate with identical fixtures, model version, and settings. Record pass counts by task. Require every previously passing explicit-selection and required-skill case to keep passing across the paired runs. Investigate additional failures before rollout. |
| Cost to the user | Report input tokens across **all rounds**, tool calls, and median and p95 end-to-end time, with sample counts. Ordinary no-skill turns should add zero skill tool calls and reduce skill prompt bytes wherever the old index appeared. Inspect the extra round on relevant-skill tasks and any latency regression before enabling the default. |

Ship the catalog behind the current facade first. Then enable the reader and bounded rendering together behind one temporary rollout switch. On a task-quality regression, restore the previous rendering and tool selection together while keeping owner checks, policy enforcement, and the catalog cache. Remove the switch after the paired evaluation passes and the new default has been exercised in normal use.

## Independent release · Make usage counts reliable

`_usage.json` currently holds match/use counts, timestamps, audit provenance, and necessity results. Atomic file replacement protects the file contents during a write. Two workers can still read the same count and each write back the same incremented value. This justifies a storage change independently of prompt performance.

Move these sidecar fields to the existing SQLite database, keyed by owner scope and existing skill name. Increment counters atomically. Preserve the distinction between a suggestion (`matched`) and consumption (`uses`, including existing reference reads). Retain historical verdicts and timestamps. Keep ownership and publication metadata in their current location for this release. Moving files and redefining IDs would make a counter migration harder to verify.

Cut over with writers stopped. Back up the sidecar, import its bare single-user and `owner::name` keys, and commit the rows and migration marker in one transaction. Report malformed or ambiguous entries and stop before switching readers. Compare every imported field with the backup. Start all readers and writers on the database together. For rollback after new writes, stop writers and export the current rows back to the sidecar before restarting the old version. Test restart after interruption, a second migration run, two simultaneous increments, and preservation of historical audit fields.

## Features to cut or defer

| Proposal | Decision and reason |
| --- | --- |
| Shared content engine, nine source tiers, path-derived IDs, global and workspace shadowing | **Cut from this roadmap.** One existing library already demonstrates the performance issue. Multiple roots introduce precedence, ownership, and rename problems. Revisit one explicit workspace root when users need to share a versioned procedure in a repository. |
| File-defined agents, six built-ins, selector, new session identity, preset and crew migration | **Defer.** Build and plan already exercise the policy distinction this release needs. Crew records carry real scheduler, endpoint, and persona state. Revisit profiles when a second user-selectable workflow needs a distinct, enforceable capability set. Keep presets and crew records in their current roles. |
| Background subagents, child sessions, completion notifications, run-tree UI | **Defer.** Detached streaming solves delivery to a subscriber. It leaves parent cancellation, cost attribution, and recovery to be built. Require a paired task where a specialist improves completion over the existing loop or verifier. First trial one synchronous, read-only child with inherited restrictions and a shared budget. |
| Ordered allow/ask/deny rules over resource and command globs | **Reject for this design.** The current policy checks tool names. Add a resource-specific check at the relevant handler when a concrete workflow requires it. Keep plan and guide restrictions under runtime control. |
| More LLM judges, automatic rewrites, and publication based on a judge score | **Cut new investment.** Manual Test and a saved transcript help a user inspect a failure. Preserve existing configured audit jobs during this rollout. Default new installations to manual testing and explicit publication. Revisit automation only if human-reviewed outcomes show it catches failures the fixed replay set misses. |
| HTTP catalogs, lockfiles for remote updates, zip import, executable skill scripts | **Defer distribution.** Keep the existing GitHub import and passive bundle assets. This plan adds no execution path for bundled scripts. Revisit distribution when a team needs reproducible installation across machines. |
| New YAML dialect, route/JS reorganization, vector retrieval, broad prompt refactor | **Cut from this release.** None is necessary to bound prompt bytes or load an authorized procedure. Revisit retrieval against documented misses on the replay set. Split a module only when a specific implementation change needs that boundary. |

**First implementation change.** Capture the catalog read-count fixture and the current slash-invocation contract, then put the metadata cache behind `SkillsManager.index_for`. That delivers a measurable improvement without changing what any model sees.
