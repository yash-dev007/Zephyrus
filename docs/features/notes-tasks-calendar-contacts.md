# Notes, tasks, calendar, and contacts

**What this covers:** notes and reminders, scheduled tasks and triggers, local and CalDAV calendars, and CardDAV/local contacts.
**Who it is for:** users organizing their work and developers changing these features.

## Notes and reminders

Notes are Google Keep-style notes and checklists stored in the `notes` table. They support title, content, checklist items, type, color, label, pin, archive, due date, repeat, image URL, source, session link, sort order, and AI classification.

### Notes endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET/POST /api/notes` | List notes or create a note. |
| `GET /api/notes/{note_id}` | Read a note. |
| `PUT /api/notes/{note_id}` | Update a note. |
| `DELETE /api/notes/{note_id}` | Delete a note. |
| `POST /api/notes/{note_id}/pin` | Pin or unpin. |
| `POST /api/notes/{note_id}/archive` | Archive or unarchive. |
| `POST /api/notes/{note_id}/items/{index}/toggle` | Toggle a checklist item. |
| `POST /api/notes/fire-reminder` | Fire a reminder for a note. |
| `POST /api/notes/reorder` | Reorder notes. |

Note creation/listing is also handled through the notes UI and the agent's `manage_notes` tool. A `due_date` is the reminder; the note scheduler fires it through the configured reminder channel.

### Reminder channels

Settings control reminder delivery:

- **browser** - in-app notification queue polled by the frontend.
- **webhook** - POST to a saved integration using a JSON payload template.

Optional LLM synthesis (`reminder_llm_synthesis`) and persona (`reminder_llm_persona`) can rewrite reminder text. The legacy `email` channel is migrated to `browser`.

## Scheduled tasks

Scheduled tasks are stored in `scheduled_tasks` with run history in `task_runs`. They can be:

- **LLM tasks** - run a prompt on a schedule or event.
- **Action tasks** - run a built-in action (for example housekeeping or Cookbook serve).
- **Research tasks** - run a research job.

Triggers include `schedule` (`once`, `daily`, `weekly`, `monthly`, `cron`), `event` (for example `session_created`, `message_sent`), and `webhook` (per-task token URL). Tasks can chain with `then_task_id`, target an output, choose a model/endpoint, and enable notifications.

### Task endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET/POST /api/tasks/onboarding` | Onboarding state. |
| `GET /api/tasks/notifications` | Task notifications. |
| `GET/PUT/DELETE /api/tasks/{task_id}` | Read, update, or delete a task. |
| `POST /api/tasks/{task_id}/pause` | Pause. |
| `POST /api/tasks/{task_id}/resume` | Resume. |
| `POST /api/tasks/{task_id}/revert` | Revert. |
| `POST /api/tasks/{task_id}/run` | Run now. |
| `POST /api/tasks/{task_id}/stop` | Stop. |
| `GET /api/tasks/runs/recent` | Recent runs. |
| `GET /api/tasks/{task_id}/runs` | Runs for a task. |
| `GET /api/tasks/meta/output-targets` | Output targets. |
| `GET /api/tasks/meta/actions` | Built-in actions. |
| `GET /api/tasks/meta/events` | Event names. |
| `POST /api/tasks/{task_id}/webhook/{token}` | Trigger by webhook token. |
| `POST /api/tasks/{task_id}/webhook-regenerate` | Regenerate webhook token. |
| `POST /api/tasks/parse` | Parse natural-language task text. |

The in-process scheduler runs when `ZEPHYRUS_INPROCESS_TASKS` is not `0`. Set it to `0` to drive tasks externally (for example cron). The personal assistant is a special `CrewMember` with a pinned session and three daily check-in tasks; its routes are under `/api/assistant/*`.

## Calendar

Calendars and events are stored in `calendars`, `calendar_events`, and `caldav_deleted_events`. The calendar supports local CRUD, CalDAV accounts and sync, ICS import/export, recurrence rules, all-day events, colors, importance, event types, and quick parsing.

### Calendar endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET/POST /api/calendar/config` | Calendar config. |
| `GET/POST /api/calendar/config/accounts` | List or add CalDAV accounts. |
| `PUT/DELETE /api/calendar/config/accounts/{account_id}` | Update or delete an account. |
| `POST /api/calendar/test` | Test CalDAV connection. |
| `POST /api/calendar/sync` | Sync CalDAV. |
| `GET/POST /api/calendar/calendars` | List or create calendars. |
| `PUT/DELETE /api/calendar/calendars/{cal_id}` | Update or delete a calendar. |
| `GET/POST /api/calendar/events` | List or create events. |
| `PUT/DELETE /api/calendar/events/{uid}` | Update or delete an event. |
| `POST /api/calendar/import` | Import ICS. |
| `GET /api/calendar/export/{cal_id}` | Export ICS. |
| `POST /api/calendar/quick-parse` | Parse natural-language event text. |

CalDAV write-through is best-effort: local writes stay authoritative if the remote server is unreachable, and pending flags let `/sync` retry later. Calendar reminders are frontend-driven by polling notes; the agent's `manage_calendar` tool can create events and reminders.

## Contacts

Contacts use CardDAV when configured, otherwise a local JSON store (`data/contacts.json`). The route module is `routes/contacts/contacts_routes.py`.

### Contacts endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /api/contacts/list` | List contacts. |
| `GET /api/contacts/search` | Search contacts. |
| `POST /api/contacts/add` | Add a contact. |
| `POST /api/contacts/import` | Import vCards. |
| `GET /api/contacts/export` | Export vCards. |
| `GET/PUT /api/contacts/config` | Read or save CardDAV config. |
| `DELETE /api/contacts/clear` | Clear contacts. |
| `PUT/DELETE /api/contacts/{uid}` | Update or delete a contact. |

CardDAV config can come from settings or `CARDDAV_URL`, `CARDDAV_USERNAME`, `CARDDAV_PASSWORD`. Outbound CardDAV URLs are checked; `CARDDAV_BLOCK_PRIVATE_IPS` controls private-IP blocking. The agent can look up and manage contacts with `resolve_contact` and `manage_contact`.

## Related pages

- [Chat](chat.md)
- [Agent mode](agent-mode.md)
- [Data reference](../api/data-reference.md)
- [Endpoint reference](../api/endpoints.md)
