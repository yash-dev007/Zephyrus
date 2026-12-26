# Frontend architecture

**What this covers:** how the browser UI is structured, how modules are loaded, and how streaming events are rendered.
**Who it is for:** developers changing `static/` files or debugging UI behavior.

## No-build ES modules

The frontend is a collection of native ES modules loaded directly from `static/`. There is no bundler, transpiler, or package build step for the app itself. `static/index.html` loads `app.js` and `bgEffect.js` as modules and contains the DOM skeleton (chat history, composer, sidebar, icon rail, modals, settings panels).

`static/app.js` is the top-level orchestrator. It imports feature modules, exposes a few modules on `window` for legacy inter-module reachability (`sessionModule`, `uiModule`, `adminModule`, `cookbookModule`), patches `fetch` so a `401` redirects to `/login`, loads default chat configuration, handles deep-link routes (`/notes`, `/calendar`, `/memory`, `/gallery`, `/cookbook`, `/library`, `/tasks`), and wires global listeners.

`static/js/package.json` marks the directory as ES modules (`"type": "module"`). `static/sw.js` is the service worker; update its cache version when changing cached assets (see [Conventions](../development/conventions.md)).

## Module map

```mermaid
flowchart TB
    App["static/app.js"] --> Core["Core helpers: ui, storage, markdown, spinner, keyboard, layout"]
    App --> Chat["Chat: chat.js, chatStream.js, chatRenderer.js, streamingRenderer.js, streamingSegmenter.js"]
    App --> Sessions["Sessions and sidebar: sessions.js, search-chat.js, sidebar-layout.js"]
    App --> Models["Models and settings: models.js, modelPicker.js, settings.js, admin.js, providers.js"]
    App --> Knowledge["Knowledge: memory.js, skills.js, rag.js, group.js"]
    App --> Docs["Documents and editor: document.js, documentLibrary.js, editor/*"]
    App --> Research["Research: research/panel.js, research/jobs.js, researchSynapse.js"]
    App --> Tools["Feature panels: gallery.js, calendar.js, tasks.js, notes.js, cookbook*.js, agentsPanel.js"]
    Chat --> API["/api/chat_stream SSE"]
    Sessions --> API2["/api/sessions, /api/history"]
    Models --> API3["/api/models, /api/model-endpoints, /api/auth"]
    Knowledge --> API4["/api/memory, /api/skills, /api/personal"]
    Docs --> API5["/api/document, /api/documents, /api/gallery"]
    Research --> API6["/api/research"]
    Tools --> API7["Feature routes"]
```

**What to take from this diagram:** `app.js` composes independent feature modules. Each feature module owns its DOM and calls the matching `/api/*` routes; shared helpers live in the core modules.

### Core foundation modules

| Module | Responsibility |
| --- | --- |
| `ui.js` | Toasts, errors, element access, clipboard, scrolling, debounce, escaping. |
| `storage.js` | LocalStorage helpers and toggle state persistence. |
| `markdown.js` | Markdown to HTML, thinking/reasoning blocks, code-block normalization. |
| `spinner.js` | Loading and streaming spinner factories. |
| `keyboard-shortcuts.js` | Global keyboard shortcut wiring. |
| `sidebar-layout.js`, `section-management.js` | Sidebar collapse, icon-rail layout, section collapse/drag. |
| `modalManager.js`, `tileManager.js`, `windowDrag.js`, `windowPointer.js`, `modalSnap.js`, `toolWindowZOrder.js`, `windowResize.js` | Floating panel minimize/restore, tiling, drag, pointer capture, snap, z-order, and resize. |
| `escMenuStack.js`, `dragSort.js`, `a11y.js`, `platform.js` | Dismissible popup stack, drag sorting, accessibility helpers, platform detection. |
| `censor.js`, `bgEffect.js` | Sensitive-text blur and background effect. |

### Chat pipeline

| Module | Responsibility |
| --- | --- |
| `chat.js` | Main chat controller: builds `FormData`, posts to `/api/chat_stream`, reads SSE, dispatches events, tracks background streams and stalls. |
| `chatStream.js` | Shared streaming helpers, browser notifications, background completion toasts, `ui_control` handling. |
| `chatRenderer.js` | Message DOM, role labels, model route labels, code blocks, sources boxes, findings, images, report links, ask-user cards, welcome screen. |
| `chatSources.js` | Sources panel and attachment/MCP/skill usage details. |
| `streamingRenderer.js` | Incremental renderer that freezes finalized blocks and re-renders only the growing tail. |
| `streamingSegmenter.js` | Splits token streams into text and code-fence display units. |
| `slashCommands.js`, `slashAutocomplete.js` | Slash-command registry, parsing, dispatch, and composer autocomplete. |
| `composerArrowUpRecall.js`, `composerPopup.js` | Composer recall and popup behavior. |
| `fileHandler.js` | Attachment picker, paste/drop, upload, attachment strip. |
| `codeRunner.js` | Client-side execution affordances for code blocks. |
| `assistant.js` | Assistant/persona message styling helpers. |

### Models, settings, and sessions

| Module | Responsibility |
| --- | --- |
| `models.js`, `modelPicker.js`, `modelSort.js`, `model/matchKey.js` | Model discovery, endpoint selection, model picker, sorting, matching. |
| `providers.js`, `providerDeviceFlow.js` | Provider metadata, account management, OAuth device flow. |
| `settings.js` | Settings panel: services, added models, AI, search, integrations, reminders, appearance, shortcuts, account, admin tools/users/system. |
| `admin.js` | Admin panel and privileged user/endpoint configuration. |
| `sessions.js` | Session list, creation, switching, rename, archive, library modal, streaming indicators. |
| `search-chat.js` | In-chat history search. |
| `workspace.js` | Workspace folder selection and state. |
| `presets.js` | Character/preset selection and custom presets. |
| `search.js` | Web-search settings and provider keys. |

### Feature panels

| Module | Responsibility |
| --- | --- |
| `memory.js`, `skills.js`, `rag.js`, `group.js` | Memory CRUD/search, skill library, personal-doc RAG, group chat. |
| `document.js`, `documentLibrary.js`, `editor/*` | Document editor, Library modal (Chats/Documents/Research/Archive), image editor canvas, layers, tools, filters, AI inpaint/rembg runners. |
| `research/panel.js`, `research/jobs.js`, `researchSynapse.js` | Research panel, job polling, progress visualization. |
| `gallery.js`, `galleryEditor.js` | Gallery library and canvas editor entry points. |
| `calendar.js`, `calendar/utils.js` | Calendar views and event forms. |
| `tasks.js` | Scheduled task UI. |
| `notes.js` | Notes, checklists, reminders, pinboard. |
| `cookbook.js` and `cookbook-*.js` | Hardware fit, diagnosis, dependency recipes, downloads, serving, running jobs, scheduling, ports, progress. |
| `agentsPanel.js`, `agentCard.js`, `agentGraph.js`, `agentState.js`, `planState.js` | Subagent panel, inline cards, task graph, state reducers. |
| `gitChanges.js`, `workbench.js` | Git changes drawer and workbench integration. |
| `focusMode.js`, `topbar.js`, `tileManager.js` | Focus mode, top bar, window tiling. |

## Streaming flow

```mermaid
sequenceDiagram
    participant U as User
    participant C as chat.js
    participant S as /api/chat_stream
    participant R as streamingRenderer
    participant D as DOM

    U->>C: Submit composer
    C->>C: Build FormData, upload attachments
    C->>S: POST /api/chat_stream
    S-->>C: SSE stream
    loop Each event
        C->>C: Parse data: JSON and dispatch by type
        alt delta
            C->>R: Append text
            R->>D: Update live reply
        else tool_start / tool_progress / tool_output
            C->>D: Update tool thread
        else doc_stream_open / doc_stream_delta
            C->>D: Update document panel
        else research_progress / research_sources / research_done
            C->>D: Update research visualization and sources
        else metrics / model_info / fallback / message_saved
            C->>D: Update footer, labels, and saved id
        end
    end
```

**What to take from this diagram:** the browser is a stream consumer. It does not compute model output; it renders typed events and updates the matching panel.

### SSE event types

The chat stream emits events such as `delta`, `agent_prep`, `tool_start`, `tool_progress`, `tool_output`, `agent_step`, `doc_stream_open`, `doc_stream_delta`, `research_progress`, `research_sources`, `research_done`, `web_sources`, `model_info`, `fallback`, `metrics`, `message_saved`, `budget_exceeded`, `rounds_exhausted`, `teacher_takeover`, `skill_saved`, `plan_generated`, `rag_sources`, `memories_used`, `context_trimmed`, `compacted`, `user_message_saved`, `error`, `loop_breaker_triggered`, and `intent_nudge_exhausted`.

See [Streaming events](../api/streaming.md) for the event contract.

### Background streams

If the user switches sessions while a stream is running, `chat.js` pauses DOM updates and stores state in `_backgroundStreams`. Completion is signaled with a sidebar dot or notification, and history is reloaded when the user returns.

## Settings panel sections

The Settings modal has these tabs:

- **Services** - model endpoints and service configuration.
- **Added models** - configured model endpoints.
- **AI** - default, utility, research, task, teacher, vision, and image models; agent limits; skills; reminders.
- **Search** - provider, keys, result count, SafeSearch.
- **Integrations** - generic API integrations and Codex/Claude agent setup.
- **Reminders** - browser or webhook delivery.
- **Appearance** - font, density, text size, sidebar/chat visibility.
- **Shortcuts** - keybindings.
- **Account** - password, 2FA, signup, contacts, vault.
- **Admin: Tools** - built-in tool toggles and MCP servers.
- **Admin: Users** - users, privileges, admin flags.
- **Admin: System** - feature flags, danger-zone wipes, diagnostics, logs, backup/export.

## Related pages

- [Backend architecture](backend.md)
- [Chat feature](../features/chat.md)
- [Agent mode](../features/agent-mode.md)
- [Conventions](../development/conventions.md)
