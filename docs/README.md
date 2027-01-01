# Zephyrus documentation

This index links every guide in the documentation set. Start with [Getting started](setup.md) if you are new to Zephyrus.

## Getting started

- [Install Zephyrus, configure providers, and troubleshoot startup](setup.md) - prerequisites, Docker and native installs, environment variables, first run, and configuration.

## Architecture

- [Architecture overview](architecture/overview.md) - components, how they interact, and the main data flow.
- [Backend architecture](architecture/backend.md) - `app.py`, middleware, routes, `core/`, `src/`, and `services/`.
- [Frontend architecture](architecture/frontend.md) - the no-build ES-module frontend and streaming UI.
- [Data model](architecture/data-model.md) - database tables, JSON state files, and the `data/` directory.
- [Agent runtime](architecture/agent-runtime.md) - chat and agent loops, tools, subagents, sandboxing, and research.
- [Design decisions](architecture/design-decisions.md) - why the code is structured this way.

## Codebase guide

- [Codebase guide](codebase/README.md) - folder map and where to make common changes.
- [Module reference](codebase/modules.md) - routes, core modules, `src/` modules, services, scripts, and MCP servers.

## Features and workflows

- [Feature index](features/README.md)
- [Chat](features/chat.md) - chat modes, streaming, incognito, plan mode, attachments, slash commands, and exports.
- [Agent mode](features/agent-mode.md) - workspace, tools, shell/Python, Git changes/worktrees, background jobs, and recovery.
- [Subagents](features/subagents.md) - dynamic subagent orchestration, profiles, plans, and limits.
- [Subagents UI](features/subagents-ui.md) - Agents panel views, task graph, and inspector tabs.
- [Subagent sandbox](features/subagents-sandbox.md) - Docker and local sandbox boundaries.
- [Deep Research](features/deep-research.md) - planning, search, extraction, synthesis, reports, and Library.
- [Memory and skills](features/memory-and-skills.md) - persistent memories, vector search, `SKILL.md` skills, import, audit, and testing.
- [Documents and Library](features/documents-and-library.md) - document editor, versions, PDF tools, Library tabs, and personal-docs RAG.
- [Gallery and editor](features/gallery-and-editor.md) - image library, albums, tags, AI transforms, and the canvas editor.
- [Notes, tasks, calendar, contacts](features/notes-tasks-calendar-contacts.md) - notes/reminders, scheduled tasks, calendars, and contacts.
- [Cookbook](features/cookbook.md) - hardware fit, model discovery, downloads, serving, dependencies, and remote servers.
- [Models and providers](features/models-and-providers.md) - endpoints, probing, fallbacks, embeddings, vision/image models, and provider auth.
- [Search and web](features/search-and-web.md) - search providers, ranking, caching, web fetch, and browser MCP.
- [Integrations, MCP, and tokens](features/integrations-mcp.md) - MCP servers, webhooks, API tokens, Codex/Claude, and generic integrations.
- [Vault](features/vault.md) - Bitwarden/Vaultwarden CLI integration.

## API and data reference

- [API reference](api/README.md) - authentication, conventions, errors, streaming, and OpenAPI.
- [Endpoint reference](api/endpoints.md) - all HTTP routes grouped by domain.
- [Data reference](api/data-reference.md) - database tables, JSON state files, and data directory layout.
- [Streaming events](api/streaming.md) - SSE event contracts for chat, agent, research, and shell.

## Development

- [Development guide](development/README.md) - contribution process, setup, and checks.
- [Testing](development/testing.md) - pytest taxonomy, focused runs, Node tests, and order reporting.
- [Debugging](development/debugging.md) - logs, diagnostics, and common failure paths.
- [Conventions](development/conventions.md) - code style, paths/constants, frontend rules, and commits.

## Operations

- [Deployment](operations/deployment.md) - Compose, overlays, systemd, native launchers, and portable builds.
- [Configuration](operations/configuration.md) - environment variables, `settings.json`, `features.json`, and data paths.
- [Monitoring](operations/monitoring.md) - health/readiness, diagnostics, logs, and service health.
- [Backup and restore](operations/backup-restore.md) - `zephyrus-backup`, export/import, and Docker caveats.

## Security

- [Security guide](security/README.md) - access control, roles, tokens, secrets, prompt-injection hardening, and known risks.
- [Threat model](security/threat-model.md) and [security policy](../SECURITY.md).

## Reference

- [Troubleshooting](reference/troubleshooting.md)
- [FAQ](reference/faq.md)
- [Glossary](reference/glossary.md)
- [Known limitations](reference/known-limitations.md)

## Plans

- [Global user skills discovery and cross-platform `.zephyrus`](plans/global-user-skills.md) - read-only discovery of `~/.zephyrus/skills` and `~/.agents/skills` across Windows, macOS, and Linux.

## Project-level documents

- [Contributing](../CONTRIBUTING.md)
- [Security policy](../SECURITY.md)
- [Threat model](security/threat-model.md)
- [Acknowledgments](../ACKNOWLEDGMENTS.md)
- [Agent instructions](../AGENTS.md)
- [Test guide](../tests/README.md)
