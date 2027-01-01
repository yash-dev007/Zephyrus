# Memory and skills

**What this covers:** persistent memories, vector search, memory extraction/audit/import, and the skills system (`SKILL.md` procedures, import, testing, auditing, and suggestion).
**Who it is for:** users managing what Zephyrus remembers and developers changing memory or skills.

## Memory

Memory stores facts and preferences about the user across chats. Memories are owner-scoped and stored in `data/memory.json` and the `memories` table, with vector search through `src/memory_vector.py` (ChromaDB/FastEmbed when available, keyword fallback otherwise).

### What memory is used for

- User identity, preferences, goals, projects, and facts.
- Relevant memories are selected for a chat turn and injected as context.
- The agent can add, edit, delete, search, or list memories through `manage_memory`.
- Contacts belong in contacts (`manage_contact`), not memory.

### Memory endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/memory` | List the caller's memories. |
| `POST /api/memory/add` | Add a memory (deduplicated). |
| `POST /api/memory/search` | Search memories with optional session/category filters. |
| `GET /api/memory/timeline` | Chronological memories with source session names. |
| `GET /api/memory/by-session/{session_id}` | Memories linked to a session. |
| `POST /api/memory/extract` | Extract memories from a session. |
| `POST /api/memory/audit` | Audit memories with the model. |
| `POST /api/memory/import` | Import memories from a file or text. |
| `POST /api/memory/{memory_id}/pin` | Pin a memory. |
| `GET/PUT/DELETE /api/memory/{memory_id}` | Read, update, or delete a memory. |
| `POST /api/memory/debug` | Show which memories would trigger for a query. |

Memory management requires the `can_manage_memory` privilege. The Memory panel supports search, categories, pinning, bulk selection, delete, tidy, and audit. The admin danger zone can wipe all memory (database, `memory.json`, and vector store).

### Memory settings

- `memory` feature flag in `data/features.json`.
- `memory` toggle in the chat header controls whether memories are included in context.
- Memory extraction runs after responses when enabled; the agent can also manage memories explicitly.

## Skills

Skills are reusable procedures stored as `SKILL.md` files under `data/skills/<category>/<name>/`. Each skill has frontmatter metadata and a structured body (when to use, procedure, pitfalls, verification). The parser/writer lives in `services/memory/skill_format.py`; the manager lives in `services/memory/skills.py`.

Zephyrus also reads two **user-global** read-only folders without copying or importing their files. Managed skills always win by slug; the first match resolves in this order:

1. `data/skills` — managed library (writable, owner-scoped).
2. `~/.zephyrus/skills` — origin `zephyrus`, enabled by default.
3. `~/.agents/skills` — origin `agents`, disabled by default (where `npx skills add -g` installs).

Project/workspace skill folders (`.zephyrus`, `.agents`, `.claude`) are not scanned, and Slice 1 does not scan `~/.claude/skills`. See [Global user skills](#global-user-skills) below.

### Skill lifecycle

1. **Create** manually in the Skills panel, through `/api/skills/add`, or let the agent/teacher draft a skill.
2. **Import** a public GitHub or skills.sh bundle through `POST /api/skills/import-from-url`.
3. **Test** a skill with `POST /api/skills/{skill_id}/test`; an LLM judge grades the transcript and metadata.
4. **Audit** one skill or the whole library with `POST /api/skills/audit-all`; the nightly audit tests a rotating batch and auto-fixes or escalates weak skills without deleting them.
5. **Publish** drafts; published skills qualify for prompt injection.
6. **Use** skills through automatic suggestions (bounded) or the read-only `skill` tool (`search`, `load`, `reference`).

### Global user skills

Slice 1 discovers, lists, toggles, and loads user-global skills on request. It never copies external skills into `data/skills`, never edits external folders, and never injects them into prompts.

- **Discovery:** each resolution re-lists the direct child folders of both global roots (no root-mtime cache; 200 folders per root, 400 KB per `SKILL.md`). `SKILL.md` is matched case-insensitively and decoded as UTF-8 with BOM support. Names fall back to the folder name slug; descriptions fall back to the first non-empty body line.
- **Precedence and skipped entries:** managed `data/skills` wins over `~/.zephyrus/skills`, which wins over `~/.agents/skills`. Shadowed, disabled, malformed, over-cap, platform/toolset-ineligible, and escaping entries are listed in the Skills panel's **Discovered global skills** panel with their real paths and reasons.
- **Per-skill toggle:** persisted in `data/global_skill_state.json` (constant `GLOBAL_SKILL_STATE_FILE`), keyed by `origin:slug`. `~/.zephyrus/skills` defaults on; `~/.agents/skills` defaults off. Stale toggles for missing folders are ignored. Disabled entries remain previewable read-only.
- **Read-only contract:** global skills can be discovered, listed, searched, previewed, loaded on request, and slash-invoked (no usage counter). Edits, deletes, markdown saves, tests, audits, backups, restore, and usage/necessity counters stay managed-only. Managed creation paths (UI add, `manage_skills add`, URL import, extractor, teacher escalation, backup restore) refuse or skip a slug that collides with an enabled global skill and name its path.
- **References and scripts:** reference listing walks subdirectories recursively inside the skill folder (bounded to 20 entries, `/` separators, symlinks/escapes skipped). `view`/`load` return the absolute skill folder path (`folder`) and the reference list. Scripts are never auto-run; the agent can run them only through its normal shell tools.
- **Containment:** a root may live anywhere (including a Docker mount). A skill folder link must resolve inside its root or the user's home; every file read (`SKILL.md`, references, assets) must resolve inside its own skill folder. Startup creates only `~/.zephyrus/skills`, best-effort; never symlink it to `~/.agents/skills`.
- **Toolset policy:** external `requires_toolsets` / `fallback_for_toolsets` filter visibility only. External skills never unlock tools and are never added to prompts in Slice 1; `manage_skills` (and `skill` when the reader flag is on) become available when managed or enabled global skills exist.
- **Enablement:** evaluated per request. `ZEPHYRUS_GLOBAL_SKILLS=0|false|off` forces off; `1|true|on` forces on. Otherwise enabled when `AUTH_ENABLED=false`, the auth file is missing, or it has zero/one account; disabled for multi-account deployments or an unreadable/malformed auth file. With an explicit override in multi-account mode, toggles are server-wide.
- **No `ZEPHYRUS_HOME`:** home resolves from `Path.home()`; `get_default_data_dir()` is unchanged. `~/.zephyrus/data` remains the frozen-build data location.

### Skill endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/skills` | List managed skills plus enabled global skills (`read_only`, `source`, `origin`, `origin_path`). |
| `GET /api/skills/index` | Managed skill index (prompt-visible skills; external rows are not injected in Slice 1). |
| `GET /api/skills/discovered` | Global roots, all discovered candidates (enabled and disabled), and skipped entries with paths/reasons. |
| `POST /api/skills/discovered/toggle` | Enable/disable a global skill for `{origin, name, enabled}` (server-wide; admin or single-owner authorization). |
| `GET /api/skills/slash-catalog` | Slash-command catalog. |
| `GET /api/skills/builtin` | Built-in skills. |
| `GET/PUT/DELETE /api/skills/builtin/{name}` | Read, update, or delete a built-in skill. |
| `POST /api/skills/import-from-url` | Import a skill bundle from a URL. |
| `POST /api/skills/add` | Add a skill. |
| `POST /api/skills/{skill_id}/invoke` | Invoke a skill. |
| `GET /api/skills/{skill_id}` | Read a skill. |
| `GET/POST /api/skills/{skill_id}/markdown` | Read (including read-only preview of a disabled global skill) or write the `SKILL.md` content. Writes reject global skills. |
| `POST /api/skills/{skill_id}/test` | Test a skill. |
| `GET /api/skills/{skill_id}/test-status` | Test status. |
| `POST /api/skills/audit-all` | Audit all skills. |
| `GET /api/skills/audit-all/status` | Audit status. |
| `POST /api/skills/audit-all/cancel` | Cancel an audit. |
| `PUT/DELETE /api/skills/{skill_id}` | Update or delete a skill. |
| `POST /api/skills/search` | Search skills. |

### Skill safety and limits

- Skills are treated as untrusted content when injected; `src/prompt_security.py` wraps them.
- Automatic suggestions send at most six descriptions and cap the rendered block at 2 KiB UTF-8.
- `skill_max_injected` (default 3) caps suggestions; `0` disables automatic injection.
- `skill_autosave_min_confidence` (default 0.85) gates auto-written draft skills.
- The read-only `skill` tool and bounded rendering are behind `ZEPHYRUS_SKILL_READER` / `skill_reader_enabled` and default to off until the paired task evaluation passes.
- Skill usage is accounted in SQLite and mirrored to JSON.

### Skills panel

The Brain/Skills panel supports search, sort/filter, new skill, import URL, audit, bulk publish/audit/delete, duplicate detection, and markdown editing. Enabled global skills appear read-only with a **Global** badge and source path; write controls are disabled. The **Discovered global skills** panel lists every candidate with its origin, folder path, toggle, read-only preview, and the skipped-and-why list. The admin danger zone can wipe all managed skills; global folders are untouched.

## Related pages

- [Chat](chat.md)
- [Agent mode](agent-mode.md)
- [Data reference](../api/data-reference.md)
