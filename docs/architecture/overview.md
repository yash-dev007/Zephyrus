# Architecture overview

**What this covers:** the main components of Zephyrus, how they interact, and the path a request takes from the browser to storage and back.
**Who it is for:** new developers and operators who need the big picture before reading the backend, frontend, or feature pages.

## System at a glance

Zephyrus is a single FastAPI application that serves both the HTTP API and the browser UI. The browser loads static files directly from `static/`; there is no frontend build step. Application state lives in SQLite (through SQLAlchemy) and JSON files under `data/`. Optional services provide vector search (ChromaDB), web search (SearXNG or hosted providers), and browser automation (Playwright MCP).

```mermaid
flowchart LR
    subgraph Browser["Browser (static/)"]
        UI["index.html + app.js + js/*.js"]
        SW["Service worker sw.js"]
    end

    subgraph App["Zephyrus FastAPI process"]
        MW["Middleware: auth, CORS, security headers, timeout, gzip"]
        Routes["routes/*.py"]
        Core["core/: auth, database, session manager, constants"]
        Src["src/: LLM, agent loop, tools, research, memory, settings"]
        Services["services/: search, memory, docs, shell, hwfit, workspace git"]
        MCP["mcp_servers/: image_gen, memory, rag"]
    end

    subgraph Data["Local state (data/)"]
        DB[("SQLite app.db")]
        JSON["JSON state files"]
        Files["uploads, documents, gallery, skills, research"]
        Chroma[("ChromaDB / FastEmbed")]
    end

    subgraph External["Optional services"]
        LLM["LLM endpoints: Ollama, vLLM, LM Studio, hosted APIs"]
        Search["SearXNG / Brave / DuckDuckGo / Google PSE / Tavily / Serper"]
        BrowserSvc["Playwright MCP browser"]
        Remote["Remote Cookbook servers over SSH"]
    end

    UI -->|HTTP + SSE| MW
    SW -.-> UI
    MW --> Routes
    Routes --> Core
    Routes --> Src
    Routes --> Services
    Src --> Core
    Src --> Services
    Src --> MCP
    Core --> DB
    Core --> JSON
    Src --> Files
    Services --> Chroma
    Src -->|OpenAI-compatible HTTP| LLM
    Services -->|search HTTP| Search
    Src -->|MCP| BrowserSvc
    Services -->|SSH| Remote
```

**What to take from this diagram:** the FastAPI process is the only public entrypoint. Everything else - databases, vector store, search, model servers, browser automation, and remote servers - is reached from inside the process or from a private Compose network.

## Main components

| Component | Location | Responsibility |
| --- | --- | --- |
| Application entrypoint | `app.py` | Creates the FastAPI app, registers middleware, mounts `static/`, includes all routers, runs startup/shutdown tasks. |
| HTTP routes | `routes/` | Request validation, auth/owner checks, and calls into `core/`, `src/`, and `services/`. |
| Core infrastructure | `core/` | Database models and session factory, auth manager, middleware, constants re-export, atomic file writes, platform helpers. |
| Application logic | `src/` | LLM calls, agent loop, tools, chat processing, research, memory, skills, settings, MCP manager, task scheduler, and more. |
| Service layer | `services/` | Search, memory, research, docs, shell, hardware fit, and workspace Git helpers. |
| Built-in MCP servers | `mcp_servers/` | Stdio MCP servers for image generation, memory, and RAG. |
| Frontend | `static/` | `index.html`, `login.html`, `app.js`, `js/*.js`, `style.css`, `sw.js`, and assets. |
| CLI tools | `scripts/` | `zephyrus` dispatcher, `zephyrus-backup`, feature CLIs, maintenance scripts. |
| Tests | `tests/` | Python pytest suite, Node frontend/streaming tests, helpers, and test tooling. |

## Request lifecycle

1. The browser sends a request to the FastAPI app. Static assets are served from `static/`; API calls go to `/api/*`.
2. Middleware runs in order: client-disconnect handling, authentication, slow-request logging, interactive-activity tracking, request timeout, security headers, SSE-safe gzip, and CORS.
3. The route handler validates input, checks authentication and owner scope, and calls into `src/` or `services/`.
4. Domain code reads or writes SQLite through `core.database`, JSON state files through `src.constants` paths, and files under `data/`.
5. For chat and research, the route streams Server-Sent Events (SSE) back to the browser while the agent loop or research engine runs.
6. Background work (scheduled tasks, memory extraction, webhooks, MCP connections, cleanup) runs in asyncio tasks started during the app lifespan.

See [Backend architecture](backend.md) for the middleware and startup details.

## Data flow for a chat turn

```mermaid
sequenceDiagram
    participant U as User browser
    participant R as FastAPI route
    participant A as Auth and owner checks
    participant C as Chat and agent loop
    participant L as LLM endpoint
    participant T as Tools
    participant D as SQLite and data files

    U->>R: POST /api/chat_stream (message, session, mode, toggles)
    R->>A: Verify session cookie or bearer token, owner, privileges
    A-->>R: Allowed
    R->>D: Load session, messages, settings, attachments
    R->>C: Build context and run chat or agent loop
    C->>L: Stream completion request
    L-->>C: Text deltas and/or tool calls
    alt Tool call
        C->>T: Policy check, workspace confinement, execute
        T-->>C: Tool output
        C->>L: Next round with tool result
    end
    C-->>U: SSE events (delta, tool_start, tool_output, metrics, ...)
    C->>D: Save messages, usage, memory/webhook side effects
```

**What to take from this diagram:** the route is a thin HTTP boundary. The chat/agent loop owns model calls, tool execution, and SSE events; persistence happens through the session manager and database helpers.

## Storage and external dependencies

- **SQLite (`data/app.db`)** is the default relational store. `DATABASE_URL` can point at another SQLAlchemy-supported database.
- **JSON state files** under `data/` hold settings, feature flags, auth users/sessions, presets, integrations, contacts, cookbook state, subagent state, vault config, and similar small state.
- **Files under `data/`** hold uploads, personal documents, generated images, gallery images, skills (`SKILL.md` trees), deep-research reports, and sandbox workspaces.
- **ChromaDB + FastEmbed** provide vector storage and local embeddings for RAG, semantic memory, and tool selection. The app degrades to keyword fallback if vector services are unavailable.
- **LLM endpoints** are OpenAI-compatible HTTP services (Ollama, vLLM, LM Studio, hosted APIs) configured in Settings or seeded through environment variables.
- **Search providers** are called through `services/search/`; SearXNG is the default self-hosted option.
- **MCP servers** can be built-in stdio servers, user-configured stdio/SSE/HTTP servers, or the Compose browser service.

## Deployment shape

```mermaid
flowchart TB
    subgraph Host["Host machine"]
        subgraph Compose["Docker Compose project"]
            Z["zephyrus :7000"]
            B["browser (no published port)"]
            C["chromadb :8100"]
            S["searxng :8080"]
            Z --- B
            Z --- C
            Z --- S
        end
        Vol["Host ./data and ./logs bind mounts"]
        GPU["Optional GPU devices"]
        DockerSock["Optional host Docker socket"]
    end

    User["Browser on localhost or trusted LAN/VPN"] -->|HTTP/SSE| Z
    Z --> Vol
    Z -.-> GPU
    Z -.-> DockerSock
```

**What to take from this diagram:** the default Compose stack keeps the app and bundled services on loopback. GPU, host-Docker, and agent overlays are explicit opt-ins. See [Deployment](../operations/deployment.md) for the full overlay matrix.

## Where to go next

- [Backend architecture](backend.md)
- [Frontend architecture](frontend.md)
- [Data model](data-model.md)
- [Agent runtime](agent-runtime.md)
- [Design decisions](design-decisions.md)
- [Codebase guide](../codebase/README.md)
