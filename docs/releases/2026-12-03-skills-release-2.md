# Skills release 2 — read-only loading and bounded suggestions

**Date:** 2026-12-03

## Behavior changes

- Automatic skill discovery now sends at most **six** descriptions and caps the
  rendered suggestion block at **2 KiB UTF-8**. The full catalogue is no longer
  pasted into the prompt when the reader rollout switch is enabled.
- The agent loop selects and counts suggestions after it resolves the turn’s permissions and preferences.
  On a ranking miss the block is omitted, but the `skill` search tool remains
  callable when the turn permits skill reads.
- Loading a skill through `skill` unlocks its permitted `requires_toolsets` for
  the next round's schemas, matching the existing `manage_skills` behavior.
- The new read-only `skill` tool supports `search`, `load`, and `reference`.
  Loads are bounded; callers continue with `offset=next_offset` when
  `truncated` is true.
- Teacher-escalation drafts are labelled as drafts and described as
  **unverified guidance**, not authoritative or proven procedures.
- Legacy `manage_skills` read actions (`view`, `view_ref`, `search`) now go
  through the same eligibility, ownership, and toolset checks as the reader.
- Disabling skills in preferences suppresses suggestions and match accounting
  even when the reader rollout switch is on.
- Plan mode may use `skill` for read-only discovery. Authoring remains behind
  `manage_skills` and stays blocked in plan mode.
- An absent owner now fails closed when the data root is an authenticated
  deployment. Single-user mode (`AUTH_ENABLED=false`) and data roots without an
  auth file keep the explicit local-context behavior.

## UI

- The read-only `skill` tool appears in the admin built-in-tools list, the crew
  tool selector, and chat tool labels/status text.
- The Skills panel copy no longer describes confidence as proving a skill.
- The existing “Max skills per request” preference now also caps reader
  suggestions (0 still disables automatic injection).

## Rollout

The reader and bounded rendering remain behind `ZEPHYRUS_SKILL_READER` /
`skill_reader_enabled` and default to **off** until the paired task evaluation
passes. The catalog cache, owner checks, policy enforcement, and SQLite usage
accounting are independent of the switch.
