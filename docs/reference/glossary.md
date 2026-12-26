# Glossary

**What this covers:** terms used across the Zephyrus codebase and documentation.
**Who it is for:** new developers and users.

| Term | Meaning |
| --- | --- |
| **Agent mode** | A chat turn that runs the multi-round tool loop in `src/agent_loop.py`, allowing the model to call tools. |
| **API token** | A `zep_`-prefixed bearer credential with scopes, stored hashed in `api_tokens`. |
| **Artifact** | A changed file produced by a subagent sandbox and staged for review/integration. |
| **CalDAV** | A protocol for syncing calendars; Zephyrus supports local calendars and CalDAV accounts. |
| **CardDAV** | A protocol for syncing contacts; Zephyrus uses CardDAV when configured, otherwise local JSON contacts. |
| **Chat mode** | A direct model conversation without the multi-round agent tool loop. |
| **Checkpoint** | A saved run/research snapshot used to recover or continue work. |
| **Cookbook** | Zephyrus's model management feature: hardware fit, downloads, serving, dependencies, and remote servers. |
| **Crew member** | A persona/assistant record in `crew_members`; the default assistant is a special crew member. |
| **Deep Research** | The multi-round research pipeline in `src/deep_research.py` that produces a cited report. |
| **Document** | A living text/code/Markdown/HTML/CSV file in the editor with version history. |
| **Embedding** | A vector representation of text used for RAG, semantic memory, and tool selection. |
| **Endpoint** | A saved model API base URL (OpenAI-compatible) in `model_endpoints`. |
| **Feature flag** | A boolean in `data/features.json` that enables/disables a feature. |
| **FastEmbed** | Local ONNX embedding library used when no HTTP embedding endpoint is configured. |
| **Incognito** | A chat mode where turns stay in memory and are not persisted. |
| **Library** | The modal with Chats, Documents, Research, and Archive tabs. |
| **MCP** | Model Context Protocol; servers expose tools to the agent. |
| **Memory** | Persistent user facts/preferences stored in `memory.json` and `memories`. |
| **Owner scoping** | Filtering data by the authenticated user's `owner` field. |
| **Plan mode** | A read-only modifier on agent mode where the model proposes a checklist for approval. |
| **Preset** | A named system prompt/temperature/max-token configuration. |
| **RAG** | Retrieval-Augmented Generation; personal-document retrieval injected into chat. |
| **Sandbox** | A disposable isolated environment for coding/testing/debugging subagents (Docker by default). |
| **Session** | A chat conversation row in `sessions` with messages in `chat_messages`. |
| **Skill** | A reusable procedure stored as `SKILL.md` under `data/skills/`. |
| **SSE** | Server-Sent Events; the streaming format used by chat, research, and shell. |
| **Subagent** | A specialized agent spawned by the main agent with its own context, tools, and lifecycle. |
| **Task** | A scheduled, event-triggered, or webhook-triggered job in `scheduled_tasks`. |
| **Vault** | The Bitwarden/Vaultwarden CLI integration. |
| **Webhook** | An outgoing HTTP POST fired on events, stored in `webhooks`. |
| **Workspace** | The selected project folder that confines file tools and is the shell's starting directory. |
| **Worktree** | A native Git linked checkout created by Zephyrus for a project. |

## Related pages

- [Architecture overview](../architecture/overview.md)
- [Data reference](../api/data-reference.md)
- [FAQ](faq.md)
