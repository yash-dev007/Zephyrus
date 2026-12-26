# Development guide

**What this covers:** how to set up a development environment, run checks, and contribute changes.
**Who it is for:** contributors and developers working on Zephyrus.

## Setup

Docker is the recommended path for normal testing:

```bash
git clone https://github.com/yash-dev007/zephyrus.git
cd zephyrus
cp .env.example .env
docker compose up -d --build
```

Manual development uses Python 3.11+:

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 7000
```

On Windows, use `venv\Scripts\Activate.ps1` and `venv\Scripts\python.exe`. See [Getting started](../setup.md) for full install options.

## Running checks

Run the smallest relevant checks for your change:

```bash
python -m pytest
python -m py_compile app.py routes/*.py src/*.py
node --check static/js/<file-you-changed>.js
```

For Docker-related changes:

```bash
docker compose config
docker compose up -d --build
docker compose logs --tail=120 zephyrus
```

For frontend/streaming tests:

```bash
node --test tests/frontend/*.test.mjs tests/streaming/*.test.mjs
```

See [Testing](testing.md) for focused pytest runs, taxonomy markers, order reporting, and live checks.

## Contribution process

- Search existing issues and pull requests before opening a new one.
- Prefer one bug fix or feature per pull request.
- Avoid broad rewrites, formatting-only changes, or moving many files unless the issue is specifically about structure.
- For a large feature, open an issue first and describe the approach.
- Create a feature branch and open your pull request against the default branch.
- Include a short explanation, files/areas changed, manual test steps or automated results, screenshots/recordings for UI changes, and links to related issues.
- Mention what you ran. If you could not run a check, say so.
- Do not post secrets, API keys, private logs, personal documents, or public IPs in issues or pull requests.
- For security reports, follow [SECURITY.md](../../SECURITY.md).

The full contributor guide is [CONTRIBUTING.md](../../CONTRIBUTING.md). Agent-specific instructions are in [AGENTS.md](../../AGENTS.md).

## Visual changes

Zephyrus has one intentional visual style (Ice / Arctic). Before submitting any change that affects buttons, icons, fonts, colors, spacing, layout, CSS, HTML, SVG, or DOM-drawing JS:

1. Run the app locally and view the change in a browser.
2. Attach a screenshot or short clip at wide and narrow desktop widths.
3. Reuse existing CSS variables and components; do not introduce new color values, font sizes, spacing units, or radii.
4. Do not use Unicode emoji in UI or code; use inline SVG or plain text.
5. Respect the surface ladder, `--border-control`, text scale, font roles, spacing/radius scales, two-layer shadows, and reduced-motion gates described in `CONTRIBUTING.md`.
6. Do not add parallel components when a similar widget already exists.

## Where to look next

- [Testing](testing.md)
- [Debugging](debugging.md)
- [Conventions](conventions.md)
- [Codebase guide](../codebase/README.md)
- [Architecture overview](../architecture/overview.md)
