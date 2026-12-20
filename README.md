<p align="center"><img alt="Zephyrus" src="static/icons/Zephyrus-Logo.png" width="360"></p>

# Zephyrus

Zephyrus is a self-hosted AI workspace for chat, research, and coding. Connect a model server or a hosted API, search your documents, and give an agent access to a project directory.

[Installation](docs/setup.md) ? [User guides](docs/README.md) ? [Backups](docs/backup-restore.md) ? [Security](SECURITY.md)

![Zephyrus chat workspace](docs/Zephyrus-Chat.png)

## Start with Docker Compose

Install Git and Docker with Compose, then run the following commands.

```sh
git clone https://github.com/yash-dev007/Zephyrus.git
cd Zephyrus
docker compose up -d --build
docker compose logs zephyrus
```

1. Open [Zephyrus](http://localhost:7000). On first launch, sign in as `admin` with the temporary password printed in the logs, unless you configured your own credentials.
2. Change the password in **Settings**. Keep the logs private.
3. Configure a model endpoint in **Settings**. You can use Ollama, LM Studio, vLLM, or a hosted provider. The endpoint must be reachable from the Zephyrus container.
4. Select a model and send a message. If the UI is unavailable, check `docker compose ps` and [server readiness](http://localhost:7000/api/ready).

For Windows, macOS, Linux, GPU support, or a different port, see the [setup guide](docs/setup.md). Deployment settings are listed in [`.env.example`](.env.example).

## What you can do

| Task | Where to start |
| --- | --- |
| Work on a codebase | Choose a workspace, review an agent plan, and follow tool calls in [Agent mode](docs/guides/agent-execution.md). |
| Research a question | Use [Deep Research](docs/guides/research.md) to search, compare sources, and generate a report. |
| Search your files | Add files or directories to personal documents for retrieval in chat. |
| Run a model | Use Cookbook to check hardware fit and manage model downloads and serving. |
| Coordinate agents | Review [subagent permissions and execution](docs/subagents.md) before delegating work. |

## Data and permissions

The default SQLite installation stores conversations, settings, uploads, and indexes under `data/`. A deployment can use an external database or vector store. [Back up the application data](docs/backup-restore.md) and any external stores before upgrading.

Model providers can receive prompts, conversation context, document excerpts, and tool results. Web search and integrations can send queries and files to other services. Review your endpoints and tool permissions before working with sensitive material.

Keep authentication enabled. Compose binds the UI to loopback by default. Review the [threat model](THREAT_MODEL.md) before enabling remote access or granting shell and filesystem permissions.

## Development

FastAPI serves the browser UI directly from `static/`. Start with `app.py` for server wiring, `routes/` for HTTP handlers, `core/` for shared infrastructure, and `src/` and `services/` for application logic.

In a Python 3.11+ virtual environment, install the dependencies and run the tests. Some tests also use Node.js and Bash.

```sh
python -m pip install -r requirements.txt
python -m pytest
```

See the [test guide](tests/README.md), [contributing guidelines](CONTRIBUTING.md), and [agent instructions](AGENTS.md).

## License

Original Zephyrus code is available under the [MIT License](LICENSE). Third-party code and dependencies retain their [respective licenses and notices](ACKNOWLEDGMENTS.md).
