import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import {
  createAgentState,
  applyAgentEvent,
  isTerminal,
  agentStatusLabel,
  agentDestination,
  delegatedTasks, taskSummary, updateDelegation, restoreTeamMembers,
} from '../../static/js/agentState.js';

const chat = readFileSync(new URL('../../static/js/chat.js', import.meta.url), 'utf8');
const card = readFileSync(new URL('../../static/js/agentCard.js', import.meta.url), 'utf8');
const panel = readFileSync(new URL('../../static/js/agentsPanel.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('../../static/index.html', import.meta.url), 'utf8');
const app = readFileSync(new URL('../../static/app.js', import.meta.url), 'utf8');

test('agent links prioritize pending changes and distinguish finished runs', () => {
  for (const status of ['interrupted', 'timed_out']) {
    assert.equal(isTerminal(status), true);
    assert.equal(agentDestination({ status }).tab, 'output');
  }
  assert.equal(agentStatusLabel('timed_out'), 'Timed out');
  assert.equal(agentDestination({ status: 'running' }).tab, 'overview');
  assert.equal(agentDestination({ status: 'completed' }).label, 'View result');
  for (const integration_status of ['pending', 'conflict']) {
    assert.equal(agentDestination({ status: 'completed', integration_status }).tab, 'files');
  }
});

function event(seq, status, extra = {}) {
  return {
    type: 'subagent_updated',
    seq,
    agent: { agent_id: 'a1', name: 'Security Agent', role: 'security', status, ...extra },
  };
}

test('a replayed agent event updates one card once', () => {
  let state = createAgentState();
  state = applyAgentEvent(state, event(1, 'running'));
  const once = state;
  state = applyAgentEvent(state, event(1, 'running'));
  assert.equal(state, once, 'duplicate seq must be ignored');
  assert.equal(state.agents.a1.status, 'running');
});

test('a newer event replaces the agent snapshot', () => {
  let state = createAgentState();
  state = applyAgentEvent(state, event(1, 'running'));
  state = applyAgentEvent(state, event(2, 'completed', { summary: 'found it' }));
  assert.equal(state.agents.a1.status, 'completed');
  assert.equal(state.agents.a1.summary, 'found it');
});

test('status helpers cover the lifecycle', () => {
  assert.equal(isTerminal('completed'), true);
  assert.equal(isTerminal('failed'), true);
  assert.equal(isTerminal('cancelled'), true);
  assert.equal(isTerminal('running'), false);
  assert.equal(agentStatusLabel('running'), 'Running');
  assert.equal(agentStatusLabel('blocked'), 'Blocked');
});

test('the composer/chat wires the subagent SSE events', () => {
  assert.match(chat, /subagent_spawned\(json\)/);
  assert.match(chat, /subagent_updated\(json\)/);
  assert.match(chat, /subagent_finished\(json\)/);
  assert.match(chat, /recordAgentEvent/);
  assert.match(chat, /zephyrus:agent-event/);
});

test('the inline card renders model values as text, not HTML', () => {
  assert.match(card, /textContent = String\(agent\.summary/);
  assert.match(card, /textContent = String\(agent\.task/);
  assert.doesNotMatch(card, /innerHTML\s*=\s*[^;]*agent\./);
  assert.match(card, /aria-live', 'polite'/);
});

test('the agents panel uses real backend snapshots and controls', () => {
  assert.match(panel, /\/agents`/);
  assert.match(panel, /\/agents\/spawn`/);
  assert.match(panel, /_control\(agent\.agent_id, 'cancel'\)/);
  assert.match(panel, /_control\(agent\.agent_id, 'retry'\)/);
  assert.match(panel, /_control\(agent\.agent_id, 'message'/);
  assert.match(panel, /_control\(agent\.agent_id, 'pause'\)/);
  assert.match(panel, /_control\(agent\.agent_id, 'resume'\)/);
  assert.match(panel, /_control\(agent\.agent_id, 'approve'\)/);
  assert.match(panel, /agent\.sandbox_provider/);
  assert.match(panel, /agent\.messages/);
  assert.match(panel, /agent\.max_tokens/);
  assert.match(panel, /agent\.artifacts/);
  assert.match(panel, /buildGraph/);
  assert.match(panel, /renderGraph/);
  assert.match(panel, /agents-graph/);
  assert.match(panel, /agents-nav/);
  assert.match(panel, /agents-inspector/);
  assert.match(panel, /agents-spawn-modal/);
  assert.match(panel, /setInterval\(/);
  assert.match(panel, /_fetchAgents\(\)/);
  assert.match(panel, /zephyrus:agent-event/);
  assert.match(panel, /_fetchPlan/);
  assert.match(panel, /_planCard/);
  assert.match(panel, /_approvePlan/);
  assert.match(panel, /_rejectPlan/);
  assert.match(panel, /_savePlan/);
  assert.match(panel, /_fetchHistory/);
  assert.match(panel, /_fetchHistorySession/);
  assert.match(panel, /\/api\/subagents\/history/);
  assert.match(panel, /_showUsage/);
  assert.match(panel, /\/sandbox/);
});

test('the rail and sidebar expose the agents panel behind the feature flag', () => {
  assert.match(html, /id="rail-agents"/);
  assert.match(html, /id="tool-agents-btn"/);
  assert.match(app, /subagents:\s*\['rail-agents', 'tool-agents-btn'\]/);
  assert.match(app, /window\._subagentsEnabled = features\.subagents !== false/);
});

test('out-of-order and duplicate agent events are ignored', () => {
  let state = createAgentState();
  state = applyAgentEvent(state, event(5, 'completed', { summary: 'final' }));
  const after = state;
  state = applyAgentEvent(state, event(4, 'running'));
  assert.equal(state, after);
  state = applyAgentEvent(state, event(5, 'completed', { summary: 'duplicate' }));
  assert.equal(state, after);
});

test('malformed agent events are ignored', () => {
  let state = createAgentState();
  const after = applyAgentEvent(state, { type: 'subagent_updated', seq: 1 });
  assert.equal(after, state);
  const after2 = applyAgentEvent(state, { type: 'subagent_updated', seq: 1, agent: {} });
  assert.equal(after2, state);
});

test('events for another session are ignored', () => {
  let state = createAgentState();
  const after = applyAgentEvent(state, {
    type: 'subagent_updated', seq: 1, session_id: 'other',
    agent: { agent_id: 'a1', name: 'A', status: 'running' },
  }, 'mine');
  assert.equal(after, state);
});

test('finding: an unknown agent id in the same session is accepted', () => {
  let state = createAgentState();
  state = applyAgentEvent(state, {
    type: 'subagent_updated', seq: 1, session_id: 'mine',
    agent: { agent_id: 'ghost', name: 'Ghost', status: 'running' },
  }, 'mine');
  assert.ok(state.agents.ghost, 'the reducer renders any agent id it receives');
});


test('delegation shows each named task while running and after history reload', () => {
  const command = JSON.stringify({ agents: [
    { name: 'Project Guide', role: 'research', task: 'Describe the project' },
    { name: 'Test Reviewer', role: 'testing', task: 'Check coverage' },
  ] });
  const start = { type: 'tool_start', tool: 'spawn_agent', command };
  assert.deepEqual(delegatedTasks(start).map(a => [a.name, a.task, a.status]), [
    ['Project Guide', 'Describe the project', 'initializing'],
    ['Test Reviewer', 'Check coverage', 'initializing'],
  ]);
  const output = '[a1] Project Guide (research) \u2014 completed\n[a2] Test Reviewer (testing) \u2014 failed';
  const restored = delegatedTasks({ tool: 'spawn_agent', command, output });
  assert.deepEqual(restored.map(a => [a.agent_id, a.status]), [['a1', 'completed'], ['a2', 'failed']]);
  const receipt = { ...restored[0], integration_status: 'pending' };
  assert.equal(agentDestination(delegatedTasks({ ...start, agent_receipts: [receipt] })[0]).tab, 'files');
});

test('agent cards never trust requested status or IDs and handle broken requests', () => {
  const [agent] = delegatedTasks({ tool: 'spawn_agent', type: 'tool_start',
    command: { task: 'Check project', role: 'research', agent_id: 'a77', status: 'completed' } });
  assert.equal(agent.name, 'research');
  assert.equal(agent.status, 'initializing');
  assert.equal(agent.agent_id, '');
  assert.equal(delegatedTasks({ tool: 'spawn_agent', command: '{', exit_code: 1 })[0].status, 'failed');
  assert.deepEqual(delegatedTasks({ tool: 'bash' }), []);
});

test('four simultaneous tasks keep separate identities and counts through out-of-order updates', () => {
  const tasks = ['Docs', 'Tests', 'Build', 'Folders'].map(task => ({ name: 'Reviewer', task, status: 'initializing' }));
  for (const index of [2, 1, 3, 0]) {
    assert.ok(updateDelegation(tasks, { ...tasks[index], agent_id: 'a' + index, status: index === 3 ? 'pending' : 'running' }));
  }
  assert.equal(taskSummary(tasks), '3 running / 1 queued');
  assert.equal(updateDelegation(tasks, { name: 'Reviewer', agent_id: 'a9', task: 'Tests' }), false);
  assert.equal(updateDelegation(tasks, { task: 'Tests' }), false);
  assert.ok(updateDelegation(tasks, { ...tasks[1], status: 'timed_out' }));
  assert.ok(updateDelegation(tasks, { ...tasks[3], waiting_on: ['a1'] }));
  assert.equal(taskSummary(tasks), '2 running / 1 waiting / 1 timed out');
  assert.deepEqual(tasks.map(t => t.agent_id), ['a0', 'a1', 'a2', 'a3']);
});

test('review, pause, cancellation and failure remain distinguishable', () => {
  assert.equal(taskSummary([
    { status: 'completed', integration_status: 'conflict' },
    { status: 'running', pause_requested: true },
    { status: 'cancelled', waiting_on: ['a2'] },
    { status: 'failed' }
  ]), '1 paused / 1 conflict / 1 failed / 1 cancelled');
});

test('truncated team results restore missing members only from unique session matches', () => {
  const names = ['Event Manager', 'Jury', 'Student'];
  const agents = names.map((name, i) => ({
    name, role: 'reviewer', task: 'Review as ' + name, status: 'completed', agent_id: 'a' + (i + 1),
  }));
  const tasks = delegatedTasks({
    tool: 'spawn_agent', command: JSON.stringify({ agents }),
    output: '[a1] Event Manager (reviewer) \u2014 completed\n[a2] Jury (reviewer) \u2014 completed\n[truncated]',
  });
  assert.equal(tasks[2].status, 'submitted');
  restoreTeamMembers(tasks, [...agents, { ...agents[2], agent_id: 'a4' }]);
  assert.equal(tasks[2].agent_id, '');
  restoreTeamMembers(tasks, agents);
  assert.equal(taskSummary(tasks), '3 completed');
  assert.deepEqual(tasks.map(t => t.agent_id), ['a1', 'a2', 'a3']);
});
