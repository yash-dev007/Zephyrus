# Working on Zephyrus

## Before editing

- Check `git status --short` and preserve unrelated work. Keep credentials, user data, logs, and local environments out of changes.
- Use CodeGraph for structural questions. Start with `codegraph_context`, then use `codegraph_explore` for related sources. Check callers and impact before changing shared code. Use text search for strings, documentation, and dynamic references.
- If the CodeGraph index is missing, ask before running `codegraph init -i`. Answer architecture questions directly without delegating exploration.

## Project conventions

- Use Zephyrus in product copy. Describe storage, remote providers, and permissions accurately. Keep third-party notices intact.
- Follow the existing boundaries in `app.py`, `routes/`, `core/`, `src/`, and `services/`. Reuse path constants and `internal_api_base()` for internal requests.
- Preserve authentication, owner scoping, workspace confinement, and outbound URL checks. Include a negative test when changing a permission boundary.
- The browser loads files from `static/` directly. Update the service worker cache version when changing cached assets.
- Save review screenshots under `screenshots/<feature>/`. Keep earlier iterations in a subfolder there.
- Keep setup instructions in [docs/setup.md](docs/setup.md). Link new guides from [docs/README.md](docs/README.md).

## Verify

Use the project virtual environment and a disposable test database. Run `python -m pytest` with the affected test paths first. See [tests/README.md](tests/README.md) for suite selection. For browser changes, run the relevant Node tests and check desktop and mobile layouts. Run `git diff --check` and review the final diff. Report failed or skipped checks.
