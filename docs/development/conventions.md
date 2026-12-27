# Conventions

**What this covers:** coding conventions, path/constant rules, frontend rules, commit style, and security expectations.
**Who it is for:** contributors changing code or docs.

## General coding standards

- Prefer small, focused functions and files. The project guideline is 200-400 lines typical, 800 max; split when a file grows beyond that.
- Return new objects instead of mutating in place where practical.
- Handle errors explicitly at boundaries; do not swallow errors silently.
- Validate at system boundaries (user input, external APIs).
- Do not add speculative features or abstractions for things that do not exist yet.
- Delete unused code instead of commenting it out.
- Keep changes consistent with the surrounding code style.

## Paths and constants

- Use `src/constants.py` as the single source of truth for paths, version, limits, and `internal_api_base()`. `core/constants.py` only re-exports it.
- Do not hardcode writable paths from `Path(__file__)`, `/app/...`, or relative `"data/..."` strings. Import the named constant (for example `AUTH_FILE`, `SETTINGS_FILE`, `PERSONAL_DIR`, `CHROMA_DIR`).
- `DATA_DIR` is the only place that reads `ZEPHYRUS_DATA_DIR`. Use it directly only for dynamic paths with no fixed name (for example per-owner files).
- If a data file or directory has no constant yet, add one to `src/constants.py`.
- Do not hardcode `http://localhost:7000`; use `internal_api_base()` (it honors `ZEPHYRUS_INTERNAL_BASE` and `APP_PORT`).
- Reuse existing constants for ports, limits, and model lists; add a constant if a value is used in more than one place.

## Backend conventions

- Follow the existing boundaries: `app.py` wires the app, `routes/` handles HTTP, `core/` holds shared infrastructure, `src/` holds application logic, and `services/` holds service-layer code.
- Preserve authentication, owner scoping, workspace confinement, and outbound URL checks. Include a negative test when changing a permission boundary.
- Use `require_admin`, `require_user`, `get_current_user`, `effective_user`, `owner_filter`, and `require_privilege` consistently.
- Use `core/atomic_io.py` for atomic JSON/text writes.
- Use `src/prompt_security.py` for untrusted content that reaches the model.
- Use `src/url_safety.py` / `src/url_security.py` for outbound URLs.
- Keep `src/constants.py` and `core/constants.py` in sync (the latter re-exports).
- The app is single-process by convention; subagents and some caches are not multi-worker safe.

## Frontend conventions

- The browser loads files from `static/` directly; there is no build step.
- Update `static/sw.js` cache version when changing cached assets.
- Use existing CSS variables and components; do not introduce new color values, font sizes, spacing units, or radii.
- Use inline SVG or plain text, not Unicode emoji, in UI or code.
- Respect the surface ladder, `--border-control`, text scale, font roles, spacing/radius scales, two-layer shadows, and reduced-motion gates described in `CONTRIBUTING.md`.
- Do not add parallel components when a similar widget exists.
- Run `node --check static/js/<file>.js` and the relevant Node tests for frontend changes.
- Check wide and narrow desktop layouts for visual changes.

## Product copy and notices

- Use Zephyrus in product copy.
- Describe storage, remote providers, and permissions accurately.
- Keep third-party notices intact (`ACKNOWLEDGMENTS.md`, `licenses/`).

## Commits and pull requests

- Use Conventional Commits: `type(scope): summary` (for example `fix(search): ...`, `feat(notes): ...`, `docs(contributing): ...`).
- Common types: `fix`, `feat`, `refactor`, `docs`, `test`, `chore`, `ci`.
- Keep the subject short and imperative; put the "why" in the body when it is not obvious.
- Keep PRs small and focused; one bug fix or feature per PR.
- Include manual test steps or automated results, and screenshots/recordings for UI changes.
- Report failed or skipped checks honestly.

## Security

- Never commit real passwords, keys, tokens, `.env` values, `data/` contents, logs, backups, or personal documents.
- Keep authentication enabled for network-accessible deployments.
- Review the [threat model](../security/threat-model.md) and `SECURITY.md` before changing auth, permissions, tools, or outbound requests.
- Rotate any secret that appears in logs, screenshots, demos, or shared chats.

## Documentation

- Keep setup instructions in `docs/setup.md`.
- Link new guides from `docs/README.md`.
- Start each page with what it covers and who it is for.
- Keep each fact in one place and link to it elsewhere.
- Mark unconfirmed behavior as "Needs verification".
- Save review screenshots under `screenshots/<feature>/`.

## Related pages

- [Development guide](README.md)
- [Testing](testing.md)
- [Contributing](../../CONTRIBUTING.md)
- [Agent instructions](../../AGENTS.md)
- [Security](../security/README.md)
