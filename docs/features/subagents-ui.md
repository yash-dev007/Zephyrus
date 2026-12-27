# Agents panel

**What this covers:** the Agents panel views, task graph, inspector tabs, real-time updates, responsive behavior, and the backend APIs it uses.
**Who it is for:** users reviewing subagent work and developers changing the Agents UI.

Open **Agents** in a new or existing chat. Select **New agent** or choose
an example to edit. Check **Project folder** or select it to change the
workspace. You can start an agent before sending a message. Zephyrus uses
the selected model or the default chat model.

Local desktop sessions use the Windows or macOS folder dialog, or Zenity
or KDialog on Linux. Remote sessions and servers without a desktop picker
use the server folder browser. Cancelling keeps your current folder.

Describe the task, review the role and access summary,
then select **Start agent**. Examples never start work automatically.

**Advanced settings** lets you add instructions, limit permissions, set a
budget, or choose tasks that must finish first. The agent uses the chat model.

Return to **This chat** to check progress. Select a task or follow its link
from a chat card. The details pane opens to progress, the result, or files
that need review. Use **Hide details** to return to the full list.

## Views

| View | Content |
| --- | --- |
| This chat | Proposed plan, tasks needing review, in-progress tasks, and finished tasks |
| Plan & tasks | Plan card (edit/approve/reject), interactive task graph (pan/zoom/select), status legend |
| Activity | Filter by agent, search, pause/resume polling, chronological events from logs and messages |
| Sandboxes | Provider, sandbox id, workspace, limits, network policy; inspect/pause/resume/terminate |
| History | Cross-session list from `/api/subagents/history`, per-session agents, plus this session’s terminal agents; inspect, re-run, resume |
| Templates | Profiles with role, access, description, tools; use a template to set up a new agent |

## Task graph

`static/js/agentGraph.js` builds a deterministic layered graph:

- The orchestrator is the root.
- Agents with no dependencies connect from the root.
- Dependency edges connect `depends_on` agents.
- Depth is the longest dependency path; parallel agents share a column.
- SVG nodes are clickable and keyboard-focusable; wheel zooms, drag pans.
- Node states: running (accent), completed (success), failed (danger),
  blocked (warning), queued/cancelled (muted).

The layout is pure and tested in `tests/frontend/agent-graph.test.mjs`.

## Inspector tabs

- **Overview:** task, role, status, model, parent, task/trace ids, runtime,
  token/round/tool budget, cost, instructions.
- **Activity:** the agent's logs and structured messages in time order.
- **Tools:** tool name, command, output, exit code.
- **Files:** integration status, staged files (not integrated), claimed
  (unverified) files, artifact manifest (files/skipped/conflicts/bytes), diff
  viewer, and Apply changes / Discard changes controls.
- **Sandbox:** provider, sandbox id, status, workspace, limits, network policy,
  and a Refresh usage action that reads live Docker stats (or process metrics
  when available). Terminal sandboxes report “usage unavailable”.
- **Result:** summary, work completed, findings, recommendations, errors,
  blockers, remaining work, validation.

## Real-time behavior

- Inline chat cards update from `subagent_spawned`, `subagent_updated`, and
  `subagent_finished` SSE events.
- The panel listens for `zephyrus:agent-event` and also polls
  `GET /api/chat/{session_id}/agents` every 2 seconds.
- The Activity view can pause/resume polling.
- A session-id guard drops events from another session.

## Backend APIs used

```
GET  /api/chat/{session_id}/agents
GET  /api/chat/{session_id}/agents/profiles
GET  /api/chat/{session_id}/agents/{agent_id}
GET  /api/chat/{session_id}/agents/health
POST /api/chat/{session_id}/agents/spawn
POST /api/chat/{session_id}/agents/{agent_id}/cancel
POST /api/chat/{session_id}/agents/{agent_id}/retry
POST /api/chat/{session_id}/agents/{agent_id}/message
POST /api/chat/{session_id}/agents/{agent_id}/pause
POST /api/chat/{session_id}/agents/{agent_id}/resume
POST /api/chat/{session_id}/agents/{agent_id}/approve
POST /api/chat/{session_id}/agents/{agent_id}/reject_approval
GET  /api/chat/{session_id}/agents/{agent_id}/artifacts
GET  /api/chat/{session_id}/agents/{agent_id}/diff
POST /api/chat/{session_id}/agents/{agent_id}/integrate
POST /api/chat/{session_id}/agents/{agent_id}/reject
GET  /api/chat/{session_id}/agents/{agent_id}/sandbox
GET  /api/chat/{session_id}/plans/latest
GET  /api/chat/{session_id}/plans/{plan_id}
PUT  /api/chat/{session_id}/plans/{plan_id}
POST /api/chat/{session_id}/plans/{plan_id}/approve
POST /api/chat/{session_id}/plans/{plan_id}/reject
GET  /api/subagents/history
GET  /api/subagents/history/{session_id}
```

## Responsive behavior

- Desktop: three panes.
- Small windows (≤900px): narrower nav/inspector, 3-column stats.

## Missing backend capabilities (frontend is honest about them)

- **Cross-agent approval inbox:** approvals are per-agent; there is no global
  pending-approval queue across agents.
- **Multi-agent batch integration:** staged artifacts are reviewed and
  approved/rejected per agent; there is no batch integrate.
- **Browser E2E:** `tests/uncategorized/test_agents_browser.py` exists but skips when
  Chromium is unavailable. The panel is also covered by source/reducer/graph
  tests.

## Tests

```bash
node --test tests/frontend/agent-flow.test.mjs tests/frontend/agent-graph.test.mjs
```
