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

### Skill lifecycle

1. **Create** manually in the Skills panel, through `/api/skills/add`, or let the agent/teacher draft a skill.
2. **Import** a public GitHub or skills.sh bundle through `POST /api/skills/import-from-url`.
3. **Test** a skill with `POST /api/skills/{skill_id}/test`; an LLM judge grades the transcript and metadata.
4. **Audit** one skill or the whole library with `POST /api/skills/audit-all`; the nightly audit tests a rotating batch and auto-fixes or escalates weak skills without deleting them.
5. **Publish** drafts; published skills qualify for prompt injection.
6. **Use** skills through automatic suggestions (bounded) or the read-only `skill` tool (`search`, `load`, `reference`).

### Skill endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/skills` | List skills. |
| `GET /api/skills/index` | Skill index. |
| `GET /api/skills/slash-catalog` | Slash-command catalog. |
| `GET /api/skills/builtin` | Built-in skills. |
| `GET/PUT/DELETE /api/skills/builtin/{name}` | Read, update, or delete a built-in skill. |
| `POST /api/skills/import-from-url` | Import a skill bundle from a URL. |
| `POST /api/skills/add` | Add a skill. |
| `POST /api/skills/{skill_id}/invoke` | Invoke a skill. |
| `GET /api/skills/{skill_id}` | Read a skill. |
| `GET/POST /api/skills/{skill_id}/markdown` | Read or write the `SKILL.md` content. |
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

The Brain/Skills panel supports search, sort/filter, new skill, import URL, audit, bulk publish/audit/delete, duplicate detection, and markdown editing. The admin danger zone can wipe all skills.

## Related pages

- [Chat](chat.md)
- [Agent mode](agent-mode.md)
- [Data reference](../api/data-reference.md)
