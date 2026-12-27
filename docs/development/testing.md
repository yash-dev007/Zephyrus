# Testing

**What this covers:** how to run the Python and Node test suites, focused test selection, taxonomy markers, order reporting, and live checks.
**Who it is for:** contributors and developers verifying changes.

## Test layout

- `tests/` - pytest configuration, taxonomy, runners, and planning docs.
- `tests/unit/` - pure unit/parsing tests.
- `tests/security/` - auth, owner-scope, SSRF, confinement, and security regression tests.
- `tests/routes/` - route/API integration tests.
- `tests/services/` - service-layer tests.
- `tests/js/` - Python wrappers that drive Node/JS tests.
- `tests/uncategorized/` - tests not yet matched by the filename taxonomy (staging area).
- `tests/cli/` - CLI/script tests.
- `tests/frontend/` - Node `node:test` tests for frontend behavior (plus `bombadil-spec.ts`).
- `tests/streaming/` - Node tests for streaming/markdown invariants (plus the markdown regression script).
- `tests/helpers/` - shared test helpers and helper self-tests.
- `tests/tools/` - test tooling (oversized test split plan builder).
- `tests/conftest.py` - shared configuration, in-memory default database, optional dependency stubs, taxonomy marker registration.
- `tests/_taxonomy.py` - filename-based area/sub-area classification.
- `tests/run_focus.py` - focused test runner.
- `tests/run_order_report.py` - shuffled-order report runner.
- `tests/README.md` - concrete helper reference.
- `tests/TESTING_STANDARD.md` - testing rules and taxonomy.

## Running pytest

Use the project virtual environment:

```bash
./venv/bin/python -m pytest
```

On Windows:

```powershell
venv\Scripts\python.exe -m pytest
```

`tests/conftest.py` defaults `DATABASE_URL` to `sqlite:///:memory:` for collection so tests do not write repo-local artifacts. Tests that need a shared file-backed database must set `DATABASE_URL`.

### Focused runs

Tests are tagged at collection time with `area_*` and `sub_*` markers derived from filenames. Areas: `security`, `routes`, `services`, `cli`, `js`, `helpers`, `unit`, `uncategorized`.

```bash
./venv/bin/python -m pytest -m area_security
./venv/bin/python -m pytest -m "area_services and sub_cookbook"
```

`tests/run_focus.py` validates area/sub-area names and passes extra pytest arguments after `--`:

```bash
./venv/bin/python tests/run_focus.py --area security
./venv/bin/python tests/run_focus.py --area services --sub-area cookbook
./venv/bin/python tests/run_focus.py --sub-area sub_cookbook
./venv/bin/python tests/run_focus.py --keyword taxonomy
./venv/bin/python tests/run_focus.py --last-failed
./venv/bin/python tests/run_focus.py --dry-run --area services --sub-area cookbook
./venv/bin/python tests/run_focus.py --area services -- --maxfail=1 -q
```

### Fast lane and durations

`--fast` selects tests not marked `slow` (`not slow`). The `slow` marker is opt-in and should be applied only with duration evidence from `--durations`. `--durations N` and `--durations-min FLOAT` are reporting only and must be combined with a real selector.

```bash
./venv/bin/python tests/run_focus.py --fast
./venv/bin/python tests/run_focus.py --area services --fast
./venv/bin/python tests/run_focus.py --area services --durations 25
./venv/bin/python tests/run_focus.py --area services --fast --durations 25 --durations-min 0.05
```

`--fast` is for quick feedback and does not replace the full suite before merge.

### Order-sensitivity reporting

`tests/run_order_report.py` runs pytest with a seeded shuffle to surface order-sensitive tests. It is report-only and not a CI gate.

```bash
./venv/bin/python tests/run_order_report.py --seed 123 -- tests/cli/ -q
./venv/bin/python tests/run_order_report.py -- tests/cli/ -q
```

Failures found this way are real isolation bugs; fix them in separate scoped PRs rather than skipping or depending on order.

## Node tests

Frontend and streaming tests use Node's built-in test runner:

```bash
node --test tests/frontend/*.test.mjs tests/streaming/*.test.mjs
```

Individual examples:

```bash
node --test tests/frontend/agent-flow.test.mjs tests/frontend/agent-graph.test.mjs
node --test tests/frontend/chat-experience.test.mjs
node --test tests/streaming/segmenter.test.mjs tests/streaming/invariant.test.mjs
```

Some Python tests wrap Node checks (`*_js.py`). `node --check static/js/<file>.js` is a quick syntax check.

## Live and opt-in checks

Some checks require a running model, search provider, or Docker and are opt-in:

- `ZEPHYRUS_LIVE_SEARCH_TESTS=1` enables live search tests (`tests/uncategorized/test_web_search_live.py`).
- `venv/Scripts/python.exe -m scripts.check_search_answer` runs a live model/search acceptance check (consumes model requests).
- `docker compose exec -T --user zephyrus zephyrus python -m scripts.check_search_runtime` checks browser MCP and embeddings in Compose.
- `scripts/check_agent_docker.py` and `scripts/check_compose_agent.py` check agent container execution.
- `scripts/check-docker-gpu.sh` and `scripts/check-docker-amd-gpu.sh` diagnose GPU passthrough.

See [Search and web](../features/search-and-web.md) for search configuration and manual checks.

## Test standards

- Tests should be deterministic, behavior-first, explicit, isolated from global state, order-independent, environment-independent, informative on failure, and small.
- Do not assert on source text or AST when observable behavior can be tested.
- Use shared helpers only when duplication is proven.
- When changing a permission boundary, include a negative test.
- Run the affected test paths first, then broader focused or full-suite validation before merge.

## Related pages

- [Development guide](README.md)
- [Debugging](debugging.md)
- [Test guide](../../tests/README.md)
- [Testing standard](../../tests/TESTING_STANDARD.md)
