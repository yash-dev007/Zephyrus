# Global user skills discovery and cross-platform `.zephyrus`

**Status:** slice 1 implemented
**Scope:** user-global skills only; slice 1 is discover, list, and load on request
**Target platforms:** Windows, macOS, Linux

## Review resolutions

| Raised issue | Resolution in this plan |
| --- | --- |
| `.zephyrus` outranked managed skills and hid curated ones | Managed `data/skills` wins. Precedence is managed → `~/.zephyrus/skills` → `~/.agents/skills`. Lower duplicates are reported as skipped. |
| Adding `SKILL.md` to an existing folder does not change root mtime | Re-list every root on each resolution. The 200-folder cap makes this cheap; no root-mtime dependency. Test covers file added to an existing folder. |
| Symlink containment written two ways; `ZEPHYRUS_HOME` outside home rejected | Root may be anywhere. A skill folder must resolve inside a root or the user's home. Every file under it must resolve inside that skill folder. |
| URL import and extractor create duplicates of external skills | All managed creation paths check the merged registry first: UI add, `manage_skills add`, URL import, extractor, teacher escalation, backup import. |
| Changing packaged-build data folder is not "skills only" | `get_default_data_dir()` is untouched and `ZEPHYRUS_HOME` is dropped. Only skills-folder paths are added. |
| External `requires_toolsets` can unlock tools | External skills can never unlock tools. `requires_toolsets` is filter-only: hide the skill when required tools are off. |
| External skills auto-injected; `.agents` shared with other harnesses | Per-skill enable toggle. `.zephyrus/skills` defaults on; `.agents/skills` defaults off. Auto-injection is deferred to slice 2. |
| 4,000-character body excerpt in prompts | No body excerpt at all. Slice 2 hints use name and description only; bodies load on demand. |
| References/scripts and skill folder path unclear | References walk subdirectories recursively within the skill folder. Load/view returns the absolute folder path and reference list. Scripts run only through normal shell tools. |
| `npx skills` installs project-local by default; `-a` is not a mirror | Document `npx skills add -g <source>` (no `-a`), which writes `~/.agents/skills`. Project installs are not read. `.claude/skills` is not scanned in slice 1. Remove the symlink tip. |
| No visibility into why a skill is missing | Skills panel shows every discovered candidate and every skipped entry with its real folder path and reason. |
| Feature disabled for normal login installs | Enable for zero or one configured account, including a normal single-user install with login. Disable by default only for multi-account deployments. |
| Too much in one change | Slice 1 only discovers, lists, and loads on request. No prompt auto-injection and no tool unlocking. |

## Problem evidence

- Zephyrus reads skills only from `<data_dir>/skills`
  (`services/memory/skills.py`, `services/memory/skill_catalog.py`).
- Agent skill tools and REST routes resolve through that catalog only.
- The only bulk install path is `POST /api/skills/import-from-url`
  (`routes/skills_routes.py`). `import_bundle_from_files` has no other caller.
- Nothing scans `~/.agents/skills` or `~/.zephyrus/skills`.
- Skills installed by `npx skills` stay invisible, so users import copies by
  hand and end up with duplicate names in `data/skills`.
- Reviewer run on Linux with `npx skills` 1.13.1 and a throwaway home:
  - `npx skills add <source>` defaults to the current project, which Zephyrus
    intentionally does not read.
  - `npx skills add -g <source>` with no `-a` writes `~/.agents/skills`.
  - `npx skills add -g -a claude-code <source>` writes only
    `~/.claude/skills`; harness folders are not mirrors of `.agents/skills`.
- Adding `SKILL.md` to an existing skill folder does not change the root
  directory's mtime.

## Goal and success measure

Goal: a skill installed in a user-global folder is usable in Zephyrus without
copying or importing it and without writing anything into project repositories.

Success measure for slice 1:

- After `npx skills add -g <source>`, the skill appears in the Skills panel
  within one refresh, with zero files added under `data/skills`.
- After enabling it, `manage_skills view` / `skill load` and the UI preview
  return its content, and an agent can load it when it chooses to use skills.
- In pilot use, manual imports for skills already present in `~/.agents/skills`
  drop to zero.
- Acceptance is automated in tests and run manually on Windows, macOS, and
  Linux.

Time-box: slice 1 is the bounded deliverable. Slice 2 starts only if slice 1 is
used; if global skill discovery is not on the critical path, stop after slice 1.

## Scope

### Slice 1 (ship)

- Cross-platform user-global path helpers and best-effort creation of
  `~/.zephyrus/skills`.
- Read-only discovery of `~/.zephyrus/skills` and `~/.agents/skills`.
- Merged read access for list, search, view, references, markdown preview, and
  load-on-request through existing skill tools and API routes.
- Per-skill enable toggle, off by default for `~/.agents/skills`.
- Skills panel section listing discovered skills, toggle state, real folder
  path, and skipped entries with reasons.
- Read-only enforcement on writes, audits, tests, backup, usage counters.
- Collision checks on every managed creation path.
- Symlink-safe reads, bounded sizes, untrusted-content handling preserved.

### Slice 2 (later, only if slice 1 is used)

- Prompt hints for enabled external skills: name and description only. No full
  body in the prompt; the agent loads the skill on demand.
- Optional `.claude/skills` root with the same off-by-default toggle, if users
  ask for it.
- Copy-to-managed-library action.

### Non-goals

- Reading or writing `<workspace>/.zephyrus`, `<workspace>/.agents`, or any
  project-local skill directory.
- Writing into `~/.zephyrus/skills` from Zephyrus; the managed library remains
  the write target.
- Making external skills unlock tools or inject their body automatically.
- Creating symlinks or changing `npx skills` behavior.
- Moving or renaming the data directory in any build.

## Precedence and collisions

Resolution order by slugified skill name, first wins:

1. Managed `<data_dir>/skills` (writable, owner-scoped).
2. `~/.zephyrus/skills` (read-only).
3. `~/.agents/skills` (read-only).

Managed always wins, so a curated skill can never be hidden by an external
file. Any external entry with the same slug as a higher-priority entry is not
loaded and is reported in the skipped list with the winning source path.

All managed creation paths check the merged set before writing:

- UI `POST /api/skills/add`
- Agent `manage_skills action=add`
- URL import (`POST /api/skills/import-from-url`, `import_bundle_from_files`)
- Skill extractor duplicate check
- Teacher-escalation skill writes
- Backup import/restore

If the slug matches an existing external skill, the write is refused (or
skipped for background extractor/restore) with a message naming the external
origin path. A managed override requires removing or renaming the external
file first.

## Enablement and multi-account behavior

Do not gate on `SkillCatalog.requires_owner()`; normal single-user installs with
login have an `auth.json` containing one user, so that gate would turn the
feature off for the main audience.

Rule, evaluated at request time:

1. `ZEPHYRUS_GLOBAL_SKILLS=0|false|off` forces off.
2. `ZEPHYRUS_GLOBAL_SKILLS=1|true|on` forces on (operator override).
3. Otherwise:
   - `AUTH_ENABLED=false`, missing auth file, or auth file with zero or one
     account: on.
   - Auth file with more than one account: off.
   - Unreadable or malformed auth file: off.

In the zero-or-one account case, enabled external rows are visible to that lone
account (and to local/anonymous callers as today). In multi-account deployments
the server user's home is shared, so the feature fails closed; setting
`ZEPHYRUS_GLOBAL_SKILLS=1` exposes the server-installed skills to all accounts
by explicit operator choice. There are no per-account home mappings.

## Cross-platform paths

| OS | Zephyrus home | Zephyrus skills | npx global skills |
| --- | --- | --- | --- |
| Linux | `$HOME/.zephyrus` | `$HOME/.zephyrus/skills` | `$HOME/.agents/skills` |
| macOS | `/Users/<user>/.zephyrus` | `/Users/<user>/.zephyrus/skills` | `/Users/<user>/.agents/skills` |
| Windows | `%USERPROFILE%\.zephyrus` | `%USERPROFILE%\.zephyrus\skills` | `%USERPROFILE%\.agents\skills` |

Rules:

- Resolve home with `Path.home()` / `os.path.expanduser("~")`. On Windows this
  uses `USERPROFILE`; on macOS and Linux it uses `HOME`.
- Use the same dot-folder layout on all three OSes, like `.claude` and `.codex`.
- Do not introduce `ZEPHYRUS_HOME` and do not modify the frozen-build
  `~/.zephyrus/data` logic in `src/runtime_paths.py` (except reusing a helper
  for the shared home calculation if desired, with identical behavior).
- Add helpers in `src/runtime_paths.py`:
  - `get_zephyrus_home()` → `<user-home>/.zephyrus`.
  - `get_user_skills_dir()` → `<zephyrus-home>/skills`.
  - `get_agents_skills_dir()` → `<user-home>/.agents/skills`.
- Create only `get_user_skills_dir()` best-effort at startup. Never create
  `~/.agents/skills`. An unwritable home logs at debug and never fails startup.
- Use `pathlib`/`os.path.join`; match `SKILL.md` case-insensitively
  (`skill.md`, `SKILL.MD`) on Windows/macOS and store canonical `SKILL.md`.
- Decode with `utf-8-sig` and replace invalid bytes.
- Tests pass explicit temporary roots to discovery; runtime-path tests mock
  home per OS (`HOME` / `USERPROFILE`). For Docker, document mounting the two
  directories into the container user's home; no data path changes.

## Discovery

New read-only source in `services/memory/skill_discovery.py`:

- Roots in order: `~/.zephyrus/skills` (origin `zephyrus`),
  `~/.agents/skills` (origin `agents`).
- Scan direct child directories only. A skill is a folder containing
  `SKILL.md` (case-insensitive).
- Re-list root directory entries on every resolution. Do not cache root
  listings by directory mtime. The cap is 200 candidate folders per root,
  which keeps or list scanning cheap.
- Parse caching is allowed only keyed by `(realpath, st_mtime_ns, st_size)` so
  unchanged files are not reparsed; new or changed files are always noticed.
- Limits: 200 folders per root, 400 KB per `SKILL.md`, skip hidden
  non-skill entries and non-regular files. Reading content respects the
  existing reader bounds (default cap and pagination).
- Normalize in memory using `Skill.from_markdown` / `parse_body`:
  - `name`: frontmatter `name` slugified, falling back to the directory name
    slugified. Directory names with spaces are allowed.
  - `description`: frontmatter value, falling back to the first non-empty body
    line.
  - `category`: frontmatter category if present, else `global`.
  - `status`: treated as published-equivalent for eligibility only when the
    skill is enabled; never trust external `status`, `owner`, or `confidence`.
  - `source="external"`, `read_only=True`, `origin`, `origin_path` (absolute
    skill folder), `scope="global"`.
  - Preserve `platforms`, `requires_toolsets`, `fallback_for_toolsets` from
    frontmatter for filtering only.
  - Preserve the full raw markdown; generic bodies stay free-form, not forced
    into Zephyrus section fields.
- Skip entries are collected, never silently dropped. Each skip carries the
  origin, absolute folder path (or candidate path), and reason:
  - disabled by default or user toggle
  - shadowed by managed skill (with path)
  - shadowed by higher-priority external root (with path)
  - missing, empty, or unreadable `SKILL.md`
  - malformed frontmatter or missing usable name/description
  - path escapes allowed folder (symlink/junction)
  - over file or count cap
  - platform or toolset ineligible

### Symlink and path containment rule

One rule for every OS:

1. A root directory may live anywhere (symlink, Windows junction, or Docker
   mount outside the user's home).
2. A direct child skill folder may be a real directory or a symlink/junction
   whose resolved target lies inside that root or inside the user's home
   directory. Otherwise it is skipped.
3. Every file read inside that skill folder, including `SKILL.md`, references,
   and listed script/asset files, must resolve inside the resolved skill
   folder. Any link resolving outside it is skipped, even if the skill folder
   itself is valid. This prevents a file link from reaching `~/.ssh`.
4. Symlinks/junctions are resolved with `Path.resolve()`; nothing is written or
   followed outside the contained directory.

Zephyrus does not require or create symlinks. No "symlink `.zephyrus/skills` to
`.agents/skills`" tip: startup creates `~/.zephyrus/skills` first, so such a
link would land inside it as `skills/skills` and show nothing.

### Per-skill enable toggle

- Persist in a small JSON state file with a named constant in
  `src/constants.py` (for example `GLOBAL_SKILL_STATE_FILE` under `DATA_DIR`),
  keyed by `origin:slug`, deployment-wide.
- Defaults: `zephyrus` origin enabled unless toggled off; `agents` origin
  disabled unless toggled on.
- Only enabled external skills are visible to agent tools and (later) prompt
  hints. Disabled entries still appear in the Skills panel discovery list with
  an enable toggle and read-only preview.
- If a skill folder disappears, its stale toggle is ignored.
- In multi-account mode the feature is off by default; with the explicit
  override, toggles are server-wide.

## Read surfaces (slice 1)

Use a thin resolver in `services/memory/skill_registry.py` that merges managed
rows with enabled external rows in the precedence order above. Existing
ranking, eligibility, bounds, and pagination are reused; do not duplicate
scoring logic.

- `src/tools/system.py`
  - `manage_skills` read actions (`list`, `index`, `search`, `view`,
    `view_ref`) resolve via the registry and include enabled external skills.
  - Write actions (`add`, `edit`, `patch`, `publish`, `delete`) target managed
    only. Targeting an external name returns a read-only error naming its
    folder path.
  - `do_skill` (`search`, `load`, `reference`) resolves via the registry when
    the reader flag is enabled. External loads never write usage records.
  - `_read_skill_page` skips usage accounting for external rows.
- Tool schema availability: include `manage_skills` (and `skill` when the
  reader flag is on) when either managed skills or enabled external skills
  exist. This is only so the agent can call the tool on request; do not add
  external skills to prompt indexes or suggestions in slice 1.
- `routes/skills_routes.py`
  - `GET /api/skills` and `GET /{skill_id}` merge enabled external rows and add
    `read_only`, `source`, `origin`, `origin_path`.
  - `GET /{skill_id}/markdown` serves read-only external markdown.
  - New discovery endpoints:
    - `GET /api/skills/discovered` returns roots, all discovered candidates
      (enabled and disabled), and skipped entries with paths and reasons.
    - `POST /api/skills/discovered/toggle` sets enabled state for
      `{origin, name, enabled}` (server-level; admin/owner authorization).
  - `PUT`, `DELETE`, markdown save, test, audit, and publish/delete actions
    reject external targets with a read-only message naming the folder path.
  - `/slash-catalog` and `/invoke` include enabled external skills; invoke does
    not record usage for them.
- `static/js/skills.js`
  - Render enabled external entries as read-only with a "Global" badge and
    source path; write controls disabled.
  - Add a "Discovered global skills" panel showing all candidates, toggle,
    folder path, and the skipped-and-why list. Preview disabled entries
    read-only.
- Out of slice 1: `src/agent/prompt_builder.py`, `src/agent_loop.py` skill
  matching/indexing, and external auto-injection. No external row is pasted
  into prompts.
- Backups, audits (`audit-all`, scheduled audits), tests, extractor dedupe,
  `backfill_owner`, usage/necessity counters, and admin wipes remain managed
  only. External skills are excluded.

## References, scripts, and folder path

- Reference listing walks subdirectories recursively inside the skill folder,
  matching the managed reference reader, bounded to 20 entries.
- Paths are shown relative to the skill folder with `/` separators. Skip
  symlinks and any path resolving outside the skill folder.
- `view`/`load` responses include the absolute skill folder path (`folder`) and
  the reference list so the model knows where `scripts/`, `references/`, and
  `assets/` live.
- Zephyrus never auto-runs scripts. An agent that wants a script runs it using
  its normal shell tool with the returned folder path, under the existing tool
  policy and permissions. External skills cannot grant new tools.

## Toolset and prompt policy

Slice 1:

- `requires_toolsets` and `fallback_for_toolsets` on external skills only
  filter visibility: a skill is hidden when a required toolset is inactive or
  a fallback toolset is active.
- External skills never contribute to allowed or relevant tools. Ensure the
  existing toolset-unlock paths in `src/agent/tool_selection.py` and
  `src/agent/tool_executor.py` ignore external rows.
- No external body or description is injected into prompts.

Slice 2 (when added):

- Enabled external skills may appear in prompt hints as name and description
  only. The body is loaded on demand.
- No 4,000-character body excerpt.
- External `requires_toolsets` still filters only; it never unlocks tools, even
  after a load.

## Security and safety

- External skill text stays untrusted user data and uses the existing
  untrusted-context wrapping if it ever reaches the prompt in slice 2.
- Reads use existing bounds: 16,000-character pages, bounded search results,
  bounded suggestions, 20 references.
- Reference and file reads apply the containment rule above.
- Authenticated multi-account deployments fail closed unless explicitly
  overridden.
- No project/workspace scanning; no writes into external roots.
- Managed ownership and permission checks remain unchanged.

## Testing and verification

New and extended tests:

- `tests/uncategorized/test_runtime_paths.py`: macOS/Linux/Windows home
  resolution via patched home; `get_user_skills_dir()` and
  `get_agents_skills_dir()`; frozen `get_default_data_dir()` unchanged.
- Discovery:
  - generic `SKILL.md` with only name/description and free-form body
  - missing frontmatter, name fallback from directory with spaces
  - uppercase `SKILL.md`, Windows BOM
  - new folder plus file visible; `SKILL.md` added to an existing folder
    visible (no mtime reliance)
  - removed/changed files reflected; parse cache refreshes on stat change
  - precedence: managed wins over `.zephyrus`; `.zephyrus` wins over `.agents`;
    skipped entries list winning path
  - symlink folder inside root or home accepted; link outside both rejected;
    link inside a skill folder reaching outside that folder rejected (for
    `SKILL.md` and references); mapped mount root outside home works
  - toggle defaults: `.zephyrus` on, `.agents` off; disabled not visible to
    agent tools; disabled listed in discovery with reason
  - caps enforced; skipped entries include real paths and reasons
  - enablement rule: single-account login enabled, multi-account disabled,
    env override respected
- Tools and routes:
  - `manage_skills list/search/view/view_ref` includes enabled external skills
  - `do_skill` reader paths include them and write no usage rows
  - `/api/skills` read fields, markdown preview, discovery endpoints, toggle,
    slash catalog/invoke with no usage increment
  - every write/audit/test/backup path rejects or skips external names
  - every managed creation path rejects or skips name collisions with external
    skills, including URL import and extractor/backup paths
  - toolset filter-only: external `requires_toolsets` hides when inactive and
    never unlocks tools through view/load
  - no prompt injection in slice 1 (prompt output unchanged when only external
    skills exist, other than tool schema availability)
- Regression: existing skill tests, owner isolation, catalog cache, usage
  SQLite, importer, backup, and extractor tests stay green.

Commands:

```bash
python -m pytest tests/uncategorized/test_runtime_paths.py tests/uncategorized/test_skill_*
python -m pytest tests/routes/test_skills_routes*.py tests/routes/test_skills_global*.py
node --check static/js/skills.js
git diff --check
```

Cross-platform verification:

- Run runtime-path and discovery tests with temporary home directories on
  Linux, macOS, and Windows (no multi-OS CI matrix exists today; Windows/macOS
  runs are manual until one is added).
- Manual smoke on each OS:
  - `npx skills add -g <source>` writes `~/.agents/skills`; open Skills panel
    and see the skill listed disabled with its folder path; enable it; preview
    and load it; confirm `data/skills` is unchanged.
  - Create `~/.zephyrus/skills/<name>/SKILL.md`; confirm it is enabled by
    default, visible, and loadable.
  - Add `SKILL.md` to an existing folder while Zephyrus is running; confirm it
    appears on the next list without restart.
  - Confirm a skipped entry (outside-folder symlink, invalid file, shadowed
    duplicate) shows its reason and path.
  - Confirm project-local `npx skills add` (no `-g`) is not discovered, and
    `npx skills add -g -a claude-code` is not discovered in slice 1.

## Documentation updates

- `docs/features/memory-and-skills.md`: global folders, precedence, per-skill
  toggle, read-only rules, skipped list, references/scripts path, no project
  scanning.
- `docs/setup.md`: exact npx command `npx skills add -g <source>` (no `-a`),
  where files live on each OS, that project-local installs and
  `-g -a <harness>` are not read, and where to place files manually under
  `~/.zephyrus/skills`.
- `docs/operations/configuration.md`: `ZEPHYRUS_GLOBAL_SKILLS` kill switch and
  multi-account behavior; no `ZEPHYRUS_HOME` path relocation.
- Link this plan from `docs/README.md`.

## Risks and assumptions

- `npx skills` global path was verified on Linux 1.13.1. Confirm `-g` behavior
  on Windows and macOS before release; only the root mapping changes if it
  differs.
- Existing manually imported duplicates in `data/skills` are untouched. Managed
  copies keep winning, and users can delete them later.
- Multi-account deployments do not get external skills by default; this is
  intentional fail-closed behavior, not a bug.
- Windows and macOS behavior is covered by path-agnostic code and tests, but
  needs one real run on each OS before calling it verified.
