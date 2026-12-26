# FAQ

**What this covers:** short answers to common questions about running and using Zephyrus.
**Who it is for:** new users and operators.

## Is Zephyrus a cloud service?

No. It is a self-hosted application. You run it on your machine or a private server and connect it to model endpoints you choose.

## Does it require a GPU?

No. The app itself is lightweight. Local model serving (Cookbook) depends on the model, runtime, GPU, and VRAM. You can connect to hosted APIs or remote model servers instead.

## Which model providers work?

Any OpenAI-compatible endpoint, including Ollama, LM Studio, vLLM, llama.cpp, and hosted APIs. Provider-specific helpers exist for Anthropic, Gemini, Groq, xAI, OpenRouter, OpenAI, DeepSeek, Copilot, and ChatGPT subscription flows.

## Where is my data stored?

By default under `data/`: SQLite (`app.db`), JSON state files, uploads, personal documents, generated images, research reports, skills, and caches. `ZEPHYRUS_DATA_DIR` moves the data root. See [Data reference](../api/data-reference.md).

## How do I back up?

Run `./scripts/zephyrus-backup snapshot` from the repo root. It snapshots `data/` into a gzip tarball using SQLite's backup API. Restore with `restore <path> --yes`. Docker's ChromaDB volume is outside `./data` and must be backed up separately. See [Backup and restore](../operations/backup-restore.md).

## Can I expose Zephyrus to the internet?

It is designed for trusted users on a private network. If you need remote access, keep `AUTH_ENABLED=true`, use HTTPS, and put it behind a trusted reverse proxy or private access layer (Cloudflare Access, Tailscale, VPN). Do not expose raw service ports. See [Security](../security/README.md).

## How do I add a model?

Open **Settings -> Services/Added models**, add an endpoint URL and optional API key, then select a model in the composer. For local models, use Cookbook or connect to an existing Ollama/vLLM/LM Studio endpoint.

## Why is the agent not using tools?

Check the mode (Chat vs Agent), the tool toggles in the composer, the user's privileges, and the workspace selection. Non-admin users do not get shell/Python/file tools by default.

## How do subagents work?

Enable **Dynamic Subagents** in Admin -> Features. The main agent can then call `spawn_agent` and `manage_agents`; coding/testing/debugging agents use a Docker sandbox by default. See [Subagents](../features/subagents.md).

## How does Deep Research work?

It runs a multi-round plan/search/extract/synthesize loop in the background, saves a JSON report under `data/deep_research/`, renders an HTML report, and lists it in the Library. See [Deep Research](../features/deep-research.md).

## Where are skills stored?

As `SKILL.md` files under `data/skills/<category>/<name>/`. See [Memory and skills](../features/memory-and-skills.md).

## How do I run tests?

Use the project venv: `./venv/bin/python -m pytest` (or `venv\Scripts\python.exe -m pytest` on Windows). Focused runs use `tests/run_focus.py`. Node tests use `node --test tests/frontend/*.test.mjs tests/streaming/*.test.mjs`. See [Testing](../development/testing.md).

## Why does macOS use port 7860?

AirPlay Receiver usually holds port 7000. `start-macos.sh` defaults to 7860. Set `APP_PORT=7000` after freeing the port if you prefer 7000.

## Is there an email client?

The current tree has contacts, calendar, and vault integrations, but no `routes/email*` or `src/*email*` modules. Older docs and data directories mention email; treat email as removed or legacy unless you add it. See [Known limitations](known-limitations.md).

## Related pages

- [Getting started](../setup.md)
- [Troubleshooting](troubleshooting.md)
- [Glossary](glossary.md)
- [Known limitations](known-limitations.md)
