// Agents — a three-pane view over real backend snapshots.
// Left: navigation. Center: dashboard/workspace/activity/sandboxes/history.
// Right: the selected agent inspector. No fabricated progress.

import uiModule from './ui.js';
import sessionModule from './sessions.js';
import { getWorkspace, openWorkspaceBrowser } from './workspace.js';
import { agentDestination, isTerminal, taskStatus, taskSummary } from './agentState.js';
import { buildGraph, renderGraph } from './agentGraph.js';
import * as Modals from './modalManager.js';
import { makeWindowDraggable } from './windowDrag.js';
import { makeWindowResizable } from './windowResize.js';

const API_BASE = window.location.origin;
const VIEWS = [
  ['dashboard', 'This chat'],
  ['workspace', 'Plan & tasks'],
  ['activity', 'Activity'],
  ['sandboxes', 'Sandboxes'],
  ['history', 'History'],
  ['templates', 'Templates'],
];
const TABS = [
  ['overview', 'Overview'],
  ['activity', 'Activity'],
  ['tools', 'Tools'],
  ['files', 'Files'],
  ['sandbox', 'Sandbox'],
  ['output', 'Result'],
];

let _open = false;
let _panelSession = null;
let _panelScope = null;

function _executionOptions() {
  return { workspace: getWorkspace(), incognito: !!_el('incognito-toggle')?.checked };
}

function _syncWorkspace() {
  const path = getWorkspace();
  const project = _el('agents-spawn-project');
  if (project && project.textContent !== path && path) _el('agents-spawn-error').textContent = '';
  for (const button of document.querySelectorAll('#agents-modal .agents-project')) {
    button.textContent = path || 'Choose project folder';
    button.title = path ? `Change project folder: ${path}` : 'Choose a project folder';
  }
}
let _agents = [];
let _overview = null;
let _selectedId = null;
let _view = 'dashboard';
let _tab = 'overview';
let _profiles = [];
let _sandboxEnabled = null;
let _pollTimer = null;
let _eventHandler = null;
let _escHandler = null;
let _streamPaused = false;
let _activityFilter = '';
let _activitySearch = '';
let _inspectorCollapsed = false;
let _plan = null;
let _history = [];
let _historyLoaded = false;
let _historySession = null;
let _historyAgents = [];

function _sessionId() {
  const current = sessionModule.getCurrentSessionId?.() || null;
  if (_open && !_panelSession && current && _panelScope?.sessionId === current) {
    _panelSession = current;
    _panelScope = current;
  }
  if (_open && (_panelSession !== current || sessionModule.getChatScope() !== _panelScope)) {
    closePanel();
    return null;
  }
  return current;
}

function _el(id) {
  return document.getElementById(id);
}

function _agent(id) {
  return _agents.find((agent) => String(agent.agent_id) === String(id)) || null;
}

function _tokens(agent) {
  return (agent.token_usage?.input_tokens || 0) + (agent.token_usage?.output_tokens || 0);
}

function _time(ts) {
  if (!ts) return '';
  try {
    return new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } catch (_) {
    return '';
  }
}

function _duration(agent) {
  if (agent.duration_seconds != null) return `${agent.duration_seconds.toFixed(1)}s`;
  if (agent.started_at) return `${Math.max(0, (Date.now() / 1000 - agent.started_at)).toFixed(0)}s`;
  return '—';
}

let _snapshot = '';
let _requestSeq = 0;
let _lastApplied = 0;
let _pendingSelection = null;

async function _fetchAgents() {
  const seq = ++_requestSeq;
  const sid = _sessionId();
  if (!sid) return;
  try {
    const res = await fetch(`${API_BASE}/api/chat/${encodeURIComponent(sid)}/agents`, {
      credentials: 'same-origin',
    });
    if (!res.ok) throw new Error();
    const data = await res.json();
    if (!_open || sid !== _sessionId() || seq <= _lastApplied) return;
    _lastApplied = seq;
    const agents = Array.isArray(data.agents) ? data.agents : [];
    const snapshot = JSON.stringify(agents);
    if (snapshot === _snapshot) return;
    _snapshot = snapshot;
    const oldAgent = _agent(_selectedId);
    _agents = agents;
    const selecting = !!_pendingSelection;
    if (selecting) {
      _selectedId = _pendingSelection;
      if (!_agent(_selectedId)) {
        uiModule.showToast?.('This agent is no longer available in this chat.', 4000);
        _selectedId = null;
      }
      _tab = agentDestination(_agent(_selectedId) || {}).tab;
      _pendingSelection = null;
    }
    _overview = data.overview || null;
    _renderOverview();
    if (_view !== 'workspace' || !_el('agents-main')?.querySelector('.plan-task')) _renderMain();
    if (selecting || JSON.stringify(oldAgent) !== JSON.stringify(_agent(_selectedId))) {
      _renderInspector();
    }
  } catch (_) {
    if (_open && seq === _requestSeq && !_snapshot) {
      _el('agents-main')?.replaceChildren(_empty('Could not load agents. Retrying...'));
    }
  }
}

async function _fetchPlan() {
  const sid = _sessionId();
  if (!sid) return;
  try {
    const res = await fetch(`${API_BASE}/api/chat/${encodeURIComponent(sid)}/plans/latest`, {
      credentials: 'same-origin',
    });
    if (!res.ok) return;
    const data = await res.json();
    if (!_open || sid !== _sessionId()) return;
    _plan = data.plan || null;
    if ((_view === 'dashboard' && _snapshot) || _view === 'workspace') _renderMain();
  } catch (_) {}
}

async function _fetchHistory() {
  try {
    const res = await fetch(`${API_BASE}/api/subagents/history`, { credentials: 'same-origin' });
    if (!res.ok) return;
    const data = await res.json();
    _history = Array.isArray(data.sessions) ? data.sessions : [];
    _historyLoaded = true;
    _render();
  } catch (_) {}
}

async function _fetchHistorySession(sessionId) {
  try {
    const res = await fetch(`${API_BASE}/api/subagents/history/${encodeURIComponent(sessionId)}`, {
      credentials: 'same-origin',
    });
    if (!res.ok) return;
    const data = await res.json();
    _historySession = sessionId;
    _historyAgents = Array.isArray(data.agents) ? data.agents : [];
    _render();
  } catch (_) {}
}

async function _fetchProfiles() {
  const sid = _sessionId();
  const endpoint = sid ? `/api/chat/${encodeURIComponent(sid)}/agents/profiles` : '/api/subagents/profiles';
  try {
    const res = await fetch(API_BASE + endpoint, {
      credentials: 'same-origin',
    });
    if (!res.ok) return;
    const data = await res.json();
    if (!_open || sid !== _sessionId()) return;
    _sandboxEnabled = data.sandbox_enabled;
    const sandbox = _el('agents-spawn-env').querySelector('[value="sandbox"]');
    sandbox.disabled = _sandboxEnabled == null;
    sandbox.textContent = _sandboxEnabled ? 'Isolated sandbox' : 'Direct workspace access';
    _profiles = Array.isArray(data.profiles) ? data.profiles : [];
    _renderSpawnOptions();
    if (!_el('agents-spawn-modal').classList.contains('hidden')) _syncAccess();
    if (_view === 'templates') _render();
  } catch (_) {}
}

async function _control(agentId, action, body) {
  const sid = _sessionId();
  if (!sid) return;
  try {
    const res = await fetch(
      `${API_BASE}/api/chat/${encodeURIComponent(sid)}/agents/${encodeURIComponent(agentId)}/${action}`,
      {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(action === 'retry' ? _executionOptions() : (body || {})),
      }
    );
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      uiModule.showToast?.(data.detail || `Agent ${action} failed`, 4000);
      return;
    }
    if (action === 'integrate') {
      const result = await res.json();
      uiModule.showToast?.(result.integration_status === 'approved'
        ? 'Changes applied.' : 'Some changes could not be applied. Review the files below.', 4500);
    }
    await _fetchAgents();
  } catch (_) {
    uiModule.showToast?.(`Agent ${action} failed`, 4000);
  }
}

async function _showDiff(agentId) {
  const sid = _sessionId();
  if (!sid) return;
  try {
    const res = await fetch(
      `${API_BASE}/api/chat/${encodeURIComponent(sid)}/agents/${encodeURIComponent(agentId)}/diff`,
      { credentials: 'same-origin' }
    );
    if (!res.ok) throw new Error();
    const data = await res.json();
    const box = _el('agents-diff');
    if (!box || String(agentId) !== _selectedId) return;
    box.textContent = (data.files || []).map((file) => file.diff).join('\n\n') || 'No diff available.';
  } catch (_) {
    const box = _el('agents-diff');
    if (box && _selectedId === String(agentId)) box.textContent = 'Could not load changes. Try again.';
  }
}

async function _showUsage(agentId) {
  const sid = _sessionId();
  if (!sid) return;
  try {
    const res = await fetch(
      `${API_BASE}/api/chat/${encodeURIComponent(sid)}/agents/${encodeURIComponent(agentId)}/sandbox`,
      { credentials: 'same-origin' }
    );
    if (!res.ok) return;
    const data = await res.json();
    const box = _el('agents-usage');
    if (!box || String(agentId) !== _selectedId) return;
    box.textContent = data.usage?.available
      ? `CPU ${data.usage.cpu || '?'} · memory ${data.usage.memory || '?'} · block ${data.usage.block_io || '?'} · network ${data.usage.network || '?'}`
      : `Usage unavailable: ${data.usage?.reason || 'sandbox not running'}`;
  } catch (_) {}
}

function _button(label, onClick, className = 'agents-action-btn') {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = className;
  button.textContent = label;
  button.addEventListener('click', onClick);
  return button;
}

function _section(label, text) {
  if (!text) return document.createDocumentFragment();
  const wrap = document.createElement('div');
  const head = document.createElement('div');
  head.className = 'agents-details-label';
  head.textContent = label;
  const body = document.createElement('div');
  body.className = 'agents-details-text';
  body.textContent = String(text);
  wrap.append(head, body);
  return wrap;
}

function _empty(text) {
  const box = document.createElement('div');
  box.className = 'agents-empty';
  box.textContent = text;
  return box;
}

// ── Overview ────────────────────────────────────────────────────────────

function _renderOverview() {
  const box = _el('agents-overview');
  if (!box) return;
  box.textContent = taskSummary(_agents.filter(agent => !isTerminal(agent.status)));
}

function _displayName(agent) {
  const name = String(agent.name || agent.role || 'Agent');
  return _agents.some(other => other.agent_id !== agent.agent_id && other.name === agent.name)
    ? name + ' #' + agent.agent_id : name;
}

function _agentRow(agent) {
  const row = document.createElement('button');
  row.type = 'button';
  row.className = 'agents-exec-row';
  row.dataset.status = String(agent.status || '');
  if (String(agent.agent_id) === String(_selectedId)) row.classList.add('selected');

  const dot = document.createElement('span');
  dot.className = 'agents-exec-dot';
  dot.setAttribute('aria-hidden', 'true');

  const body = document.createElement('span');
  body.className = 'agents-exec-body';
  const head = document.createElement('span');
  head.className = 'agents-exec-head';
  const name = document.createElement('span');
  name.className = 'agents-exec-name';
  name.textContent = _displayName(agent);
  const status = document.createElement('span');
  status.className = 'agents-exec-status';
  status.textContent = taskStatus(agent);
  head.append(name, status);
  const task = document.createElement('span');
  task.className = 'agents-exec-task';
  task.textContent = String(agent.task || '');
  const meta = document.createElement('span');
  meta.className = 'agents-exec-meta';
  meta.textContent = [agent.name !== agent.role && agent.role, _duration(agent)].filter(Boolean).join(' / ');
  const next = document.createElement('span');
  next.className = 'agents-next';
  next.textContent = agentDestination(agent).label;
  body.append(head, task, meta);
  const problem = agent.errors?.at(-1) || agent.blockers?.at(-1);
  if (problem && isTerminal(agent.status)) {
    const reason = document.createElement('span');
    reason.className = 'agent-task-error';
    reason.textContent = problem;
    body.appendChild(reason);
  }
  row.append(dot, body, next);
  row.addEventListener('click', () => _select(agent.agent_id));
  return row;
}

function _renderDashboard(main) {
  if (_plan?.status === 'proposed') {
    main.appendChild(_button('Review proposed plan', () => { _view = 'workspace'; _render(); }));
  }
  if (!_agents.length && _plan?.status !== 'proposed') {
    const intro = document.createElement('div');
    intro.className = 'agents-intro';
    const title = document.createElement('h3');
    title.textContent = 'Give an agent a task';
    const hint = document.createElement('p');
    hint.textContent = 'An agent can work while you keep chatting. Start with a specific question or choose an example to edit.';
    intro.append(title, hint);
    for (const task of ['Explain how this project is organized.', 'Find gaps in the tests and suggest what to cover.']) {
      intro.appendChild(_button(task, () => _openSpawn('research', task), 'agents-example'));
    }
    main.appendChild(intro);
    return;
  }
  const groups = new Map();
  for (const agent of _agents) {
    const group = agentDestination(agent).tab === 'files' ? 'Needs review'
      : isTerminal(agent.status) ? 'Finished'
      : agent.status === 'pending' || agent.waiting_on?.length ? 'Waiting to start' : 'In progress';
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group).push(agent);
  }
  for (const group of ['Needs review', 'In progress', 'Waiting to start', 'Finished']) {
    if (!groups.has(group)) continue;
    const title = document.createElement('h3');
    title.className = 'agents-section-title';
    title.textContent = group;
    const list = document.createElement('div');
    list.className = 'agents-exec-list';
    for (const agent of groups.get(group)) list.appendChild(_agentRow(agent));
    main.append(title, list);
  }
}

async function _savePlan(tasks) {
  if (!_plan) return;
  const sid = _sessionId();
  if (!sid) return;
  try {
    const res = await fetch(
      `${API_BASE}/api/chat/${encodeURIComponent(sid)}/plans/${encodeURIComponent(_plan.plan_id)}`,
      {
        method: 'PUT',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: _plan.title, tasks }),
      }
    );
    if (!res.ok) {
      uiModule.showToast?.(await res.text().catch(() => 'Could not save the plan.'), 4000);
      return;
    }
    const saved = await res.json();
    if (sid !== _sessionId() || saved.plan_id !== _plan?.plan_id) return false;
    _plan = saved;
    return true;
  } catch (_) {
    uiModule.showToast?.('Could not save the plan. Try again.', 4000);
    return false;
  }
}

async function _approvePlan() {
  if (!_plan) return;
  const sid = _sessionId();
  if (!sid) return;
  try {
    const res = await fetch(
      `${API_BASE}/api/chat/${encodeURIComponent(sid)}/plans/${encodeURIComponent(_plan.plan_id)}/approve`,
      {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(_executionOptions()),
      },
    );
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      uiModule.showToast?.(data.detail || 'Could not approve the plan.', 4000);
      return;
    }
    const data = await res.json();
    _plan = data.plan || _plan;
    _view = 'dashboard';
    _render();
    await _fetchAgents();
  } catch (_) {}
}

async function _rejectPlan() {
  if (!_plan) return;
  const sid = _sessionId();
  if (!sid) return;
  try {
    const res = await fetch(
      `${API_BASE}/api/chat/${encodeURIComponent(sid)}/plans/${encodeURIComponent(_plan.plan_id)}/reject`,
      { method: 'POST', credentials: 'same-origin' },
    );
    if (!res.ok) return;
    _plan = await res.json();
    _render();
  } catch (_) {}
}

function _planCard() {
  const card = document.createElement('div');
  card.className = 'agents-plan-card';
  const head = document.createElement('div');
  head.className = 'agents-plan-head';
  const title = document.createElement('span');
  title.className = 'agents-plan-title';
  title.textContent = _plan.title || 'Task plan';
  const status = document.createElement('span');
  status.className = 'agents-plan-status';
  status.textContent = _plan.status;
  head.append(title, status);
  card.appendChild(head);

  const list = document.createElement('div');
  list.className = 'agents-plan-list';
  for (const task of _plan.tasks || []) {
    const row = document.createElement('div');
    row.className = 'agents-plan-task';
    row.dataset.taskId = task.id;
    if (_plan.status === 'proposed') {
      const titleInput = document.createElement('input');
      titleInput.className = 'memory-search-input plan-title';
      titleInput.value = task.title || '';
      titleInput.setAttribute('aria-label', 'Task title');
      const roleInput = document.createElement('input');
      roleInput.className = 'memory-search-input plan-role';
      roleInput.value = task.role || 'research';
      roleInput.setAttribute('aria-label', 'Task role');
      const taskInput = document.createElement('input');
      taskInput.className = 'memory-search-input plan-task';
      taskInput.value = task.task || '';
      taskInput.setAttribute('aria-label', 'Task description');
      const dependsInput = document.createElement('input');
      dependsInput.className = 'memory-search-input plan-depends';
      dependsInput.value = (task.depends_on || []).join(', ');
      dependsInput.setAttribute('aria-label', 'Task dependencies');
      for (const input of [titleInput, roleInput, taskInput, dependsInput]) {
        const field = document.createElement('label');
        field.className = 'agents-field';
        field.append(input.getAttribute('aria-label'), input);
        row.appendChild(field);
      }
    } else {
      const label = document.createElement('span');
      label.className = 'agents-plan-task-label';
      label.textContent = `${task.id} · ${task.title} · ${task.role} · ${task.status}${task.agent_id ? ` · ${task.agent_id}` : ''}`;
      row.appendChild(label);
    }
    list.appendChild(row);
  }
  card.appendChild(list);

  const actions = document.createElement('div');
  actions.className = 'agents-details-actions';
  if (_plan.status === 'proposed') {
    const readTasks = () => Array.from(card.querySelectorAll('.agents-plan-task')).map((row, index) => ({
        ..._plan.tasks[index],
        id: row.dataset.taskId,
        title: row.querySelector('.plan-title')?.value || '',
        role: row.querySelector('.plan-role')?.value || 'research',
        task: row.querySelector('.plan-task')?.value || '',
        depends_on: (row.querySelector('.plan-depends')?.value || '')
          .split(',').map((value) => value.trim()).filter(Boolean),
      }));
    actions.appendChild(_button('Save', async () => {
      if (await _savePlan(readTasks())) uiModule.showToast?.('Plan saved.', 2000);
    }));
    actions.appendChild(_button('Approve & start', async () => {
      card.inert = true;
      try {
        if (await _savePlan(readTasks())) await _approvePlan();
      } finally {
        card.inert = false;
      }
    }));
    actions.appendChild(_button('Reject', _rejectPlan));
  }
  card.appendChild(actions);
  return card;
}

function _renderWorkspace(main) {
  if (_plan) main.appendChild(_planCard());
  if (!_agents.length) {
    if (!_plan) main.appendChild(_empty('Ask in chat for a plan to split a task between agents.'));
    return;
  }

  const graph = buildGraph(_agents);
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.id = 'agents-graph';
  svg.setAttribute('class', 'agents-graph');
  svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', 'Task dependency graph');
  renderGraph(svg, graph, {
    selectedId: _selectedId,
    onSelect: (id) => _select(id === 'orchestrator' ? null : id),
  });
  main.appendChild(svg);

  const legend = document.createElement('div');
  legend.className = 'agents-graph-legend';
  for (const [status, label] of [
    ['running', 'Running'], ['completed', 'Completed'], ['failed', 'Failed'],
    ['blocked', 'Blocked'], ['queued', 'Queued'], ['cancelled', 'Cancelled'],
  ]) {
    const item = document.createElement('span');
    item.className = `agents-legend-item status-${status}`;
    item.textContent = label;
    legend.appendChild(item);
  }
  main.appendChild(legend);
}

// ── Activity feed ───────────────────────────────────────────────────────

function _events() {
  const events = [];
  for (const agent of _agents) {
    for (const log of agent.logs || []) {
      events.push({
        at: log.at || 0,
        agent,
        kind: log.kind || 'log',
        text: log.text || '',
      });
    }
    for (const msg of agent.messages || []) {
      events.push({
        at: msg.timestamp || 0,
        agent,
        kind: msg.type || 'message',
        text: `${msg.sender} → ${msg.recipient}: ${msg.payload}`,
      });
    }
  }
  events.sort((a, b) => (b.at || 0) - (a.at || 0));
  return events;
}

function _activityList(events, withControls = true) {
  const wrap = document.createElement('div');
  wrap.className = 'agents-activity';
  if (!events.length) {
    wrap.appendChild(_empty('No activity yet.'));
    return wrap;
  }
  for (const event of events) {
    const row = document.createElement('div');
    row.className = 'agents-event';
    const time = document.createElement('span');
    time.className = 'agents-event-time';
    time.textContent = _time(event.at);
    const kind = document.createElement('span');
    kind.className = 'agents-event-kind';
    kind.textContent = event.kind;
    const text = document.createElement('span');
    text.className = 'agents-event-text';
    text.textContent = `${event.agent.name || event.agent.role || event.agent.agent_id}: ${event.text}`;
    row.append(time, kind, text);
    wrap.appendChild(row);
  }
  return wrap;
}

function _renderActivity(main) {
  const bar = document.createElement('div');
  bar.className = 'agents-filter-bar';
  const agentSelect = document.createElement('select');
  agentSelect.className = 'agents-select';
  agentSelect.setAttribute('aria-label', 'Filter by agent');
  const all = document.createElement('option');
  all.value = '';
  all.textContent = 'All agents';
  agentSelect.appendChild(all);
  for (const agent of _agents) {
    const option = document.createElement('option');
    option.value = String(agent.agent_id);
    option.textContent = String(agent.name || agent.agent_id);
    agentSelect.appendChild(option);
  }
  agentSelect.value = _activityFilter;
  agentSelect.addEventListener('change', () => { _activityFilter = agentSelect.value; _render(); });
  const search = document.createElement('input');
  search.type = 'search';
  search.className = 'memory-search-input';
  search.placeholder = 'Search activity…';
  search.value = _activitySearch;
  search.setAttribute('aria-label', 'Search activity');
  search.id = 'agents-activity-search';
  search.addEventListener('input', () => {
    _activitySearch = search.value;
    _renderMain();
  });
  const pause = _button(_streamPaused ? 'Resume stream' : 'Pause stream', () => {
    _streamPaused = !_streamPaused;
    _render();
  });
  bar.append(agentSelect, search, pause);
  main.appendChild(bar);

  let events = _events();
  if (_activityFilter) events = events.filter((event) => String(event.agent.agent_id) === _activityFilter);
  if (_activitySearch) {
    const needle = _activitySearch.toLowerCase();
    events = events.filter((event) => `${event.kind} ${event.text}`.toLowerCase().includes(needle));
  }
  main.appendChild(_activityList(events));
}

// ── Sandboxes ───────────────────────────────────────────────────────────

function _renderSandboxes(main) {
  const sandboxed = _agents.filter((agent) => agent.sandbox_provider);
  if (!sandboxed.length) {
    main.appendChild(_empty('No sandboxes. Coding, testing, and debugging agents create one automatically.'));
    return;
  }
  const list = document.createElement('div');
  list.className = 'agents-sandbox-list';
  for (const agent of sandboxed) {
    const card = document.createElement('div');
    card.className = 'agents-sandbox-card';
    const head = document.createElement('div');
    head.className = 'agents-sandbox-head';
    const name = document.createElement('span');
    name.className = 'agents-sandbox-name';
    name.textContent = `${agent.name || agent.agent_id} · ${agent.sandbox_provider}`;
    const status = document.createElement('span');
    status.className = 'agents-sandbox-status';
    status.textContent = agent.sandbox_status || 'unknown';
    head.append(name, status);
    const meta = document.createElement('div');
    meta.className = 'agents-sandbox-meta';
    const limits = agent.sandbox_limits || {};
    meta.textContent = [
      agent.sandbox_id || 'no id',
      agent.sandbox_workspace || 'workspace hidden',
      limits.memory_mb ? `${limits.memory_mb} MB` : '',
      limits.cpus ? `${limits.cpus} CPU` : '',
      limits.pids ? `${limits.pids} pids` : '',
      limits.network ? `network ${limits.network}` : '',
    ].filter(Boolean).join(' · ');
    const actions = document.createElement('div');
    actions.className = 'agents-details-actions';
    actions.appendChild(_button('Inspect', () => _select(agent.agent_id)));
    if (!isTerminal(agent.status)) {
      actions.appendChild(_button('Pause', () => _control(agent.agent_id, 'pause')));
      actions.appendChild(_button('Resume', () => _control(agent.agent_id, 'resume')));
      actions.appendChild(_button('Terminate', () => {
        if (window.confirm('Terminate this sandbox and cancel the agent?')) {
          _control(agent.agent_id, 'cancel');
        }
      }));
    }
    card.append(head, meta, actions);
    list.appendChild(card);
  }
  main.appendChild(list);
}

// ── History ─────────────────────────────────────────────────────────────

function _renderHistory(main) {
  if (!_historyLoaded) _fetchHistory();

  const allTitle = document.createElement('div');
  allTitle.className = 'agents-section-title';
  allTitle.textContent = 'All sessions';
  main.appendChild(allTitle);
  if (!_history.length) {
    main.appendChild(_empty('No persisted sessions yet.'));
  } else {
    const list = document.createElement('div');
    list.className = 'agents-history-list';
    for (const session of _history) {
      const row = document.createElement('div');
      row.className = 'agents-history-row';
      const head = document.createElement('div');
      head.className = 'agents-history-head';
      const name = document.createElement('span');
      name.className = 'agents-history-name';
      name.textContent = String(session.session_id);
      const status = document.createElement('span');
      status.className = 'agents-history-status';
      status.textContent = `${session.agents} agents`;
      head.append(name, status);
      const meta = document.createElement('div');
      meta.className = 'agents-history-meta';
      meta.textContent = [
        `${session.completed} completed`,
        `${session.failed} failed`,
        `${(session.tokens || 0).toLocaleString()} tokens`,
        (session.titles || []).join(' / '),
      ].filter(Boolean).join(' · ');
      const actions = document.createElement('div');
      actions.className = 'agents-details-actions';
      actions.appendChild(_button('Open', () => _fetchHistorySession(session.session_id)));
      row.append(head, meta, actions);
      list.appendChild(row);
    }
    main.appendChild(list);
  }

  if (_historySession) {
    const title = document.createElement('div');
    title.className = 'agents-section-title';
    title.textContent = `Session ${_historySession}`;
    main.appendChild(title);
    if (!_historyAgents.length) {
      main.appendChild(_empty('No agents in this session.'));
    } else {
      const list = document.createElement('div');
      list.className = 'agents-history-list';
      for (const agent of _historyAgents) {
        const row = document.createElement('div');
        row.className = 'agents-history-row';
        const head = document.createElement('div');
        head.className = 'agents-history-head';
        const name = document.createElement('span');
        name.className = 'agents-history-name';
        name.textContent = String(agent.name || agent.role || agent.agent_id);
        const status = document.createElement('span');
        status.className = 'agents-history-status';
        status.textContent = taskStatus(agent);
        head.append(name, status);
        const meta = document.createElement('div');
        meta.className = 'agents-history-meta';
        meta.textContent = [
          agent.task || '',
          _duration(agent),
          `${_tokens(agent).toLocaleString()} tok`,
        ].filter(Boolean).join(' · ');
        row.append(head, meta);
        list.appendChild(row);
      }
      main.appendChild(list);
    }
  }

  const currentTitle = document.createElement('div');
  currentTitle.className = 'agents-section-title';
  currentTitle.textContent = 'This session';
  main.appendChild(currentTitle);
  const history = _agents.filter((agent) => isTerminal(agent.status));
  if (!history.length) {
    main.appendChild(_empty('No completed executions in this session yet.'));
    return;
  }
  const list = document.createElement('div');
  list.className = 'agents-history-list';
  for (const agent of history) {
    const row = document.createElement('div');
    row.className = 'agents-history-row';
    const head = document.createElement('div');
    head.className = 'agents-history-head';
    const name = document.createElement('span');
    name.className = 'agents-history-name';
    name.textContent = String(agent.name || agent.role || agent.agent_id);
    const status = document.createElement('span');
    status.className = 'agents-history-status';
    status.textContent = taskStatus(agent);
    head.append(name, status);
    const meta = document.createElement('div');
    meta.className = 'agents-history-meta';
    meta.textContent = [
      agent.task || '',
      _duration(agent),
      `${_tokens(agent).toLocaleString()} tok`,
      agent.cost_usd ? `$${agent.cost_usd.toFixed(4)}` : '',
      agent.created_at ? new Date(agent.created_at * 1000).toLocaleString() : '',
    ].filter(Boolean).join(' · ');
    const actions = document.createElement('div');
    actions.className = 'agents-details-actions';
    actions.appendChild(_button('Inspect', () => _select(agent.agent_id)));
    actions.appendChild(_button('Use task again', () => _openSpawn(agent.role, agent.task)));
    row.append(head, meta, actions);
    list.appendChild(row);
  }
  main.appendChild(list);
}

// ── Templates ───────────────────────────────────────────────────────────

function _renderTemplates(main) {
  if (!_profiles.length) {
    main.appendChild(_empty('No profiles available.'));
    return;
  }
  const list = document.createElement('div');
  list.className = 'agents-template-list';
  for (const profile of _profiles) {
    const card = document.createElement('div');
    card.className = 'agents-template-card';
    const head = document.createElement('div');
    head.className = 'agents-template-head';
    const name = document.createElement('span');
    name.className = 'agents-template-name';
    name.textContent = String(profile.name || profile.role);
    const access = document.createElement('span');
    access.className = 'agents-template-access';
    access.textContent = profile.read_only ? 'read-only' : 'write';
    head.append(name, access);
    const desc = document.createElement('div');
    desc.className = 'agents-template-desc';
    desc.textContent = String(profile.description || '');
    const tools = document.createElement('div');
    tools.className = 'agents-template-tools';
    tools.textContent = (profile.tools || []).join(' · ');
    const actions = document.createElement('div');
    actions.className = 'agents-details-actions';
    actions.appendChild(_button('Use template', () => _openSpawn(profile.role || profile.name)));
    card.append(head, desc, tools, actions);
    list.appendChild(card);
  }
  main.appendChild(list);
}

// ── Inspector ───────────────────────────────────────────────────────────

function _renderInspector() {
  const box = _el('agents-inspector');
  if (!box) return;
  const agent = _agent(_selectedId);
  const collapsed = !agent || _inspectorCollapsed;
  box.classList.toggle('collapsed', collapsed);
  const toggle = _el('agents-inspector-btn');
  toggle.hidden = !agent;
  toggle.textContent = collapsed ? 'Details' : 'Hide details';
  toggle.setAttribute('aria-expanded', String(!collapsed));
  box.replaceChildren();
  if (collapsed) return;
  const head = document.createElement('div');
  head.className = 'agents-inspector-head';
  const title = document.createElement('div');
  title.className = 'agents-inspector-title';
  title.textContent = _displayName(agent);
  const status = document.createElement('span');
  status.className = 'agents-inspector-status';
  status.textContent = taskStatus(agent);
  head.append(title, status);
  box.appendChild(head);

  const tabs = document.createElement('div');
  tabs.className = 'agents-tabs';
  for (const [key, label] of TABS) {
    const tab = _button(label, () => { _tab = key; _renderInspector(); }, 'agents-tab');
    if (_tab === key) tab.classList.add('active');
    tabs.appendChild(tab);
  }
  box.appendChild(tabs);

  const content = document.createElement('div');
  content.className = 'agents-inspector-content';
  if (_tab === 'overview') {
    content.append(
      _section('Task', agent.task),
      _section('Role', agent.role),
      _section('Waiting for', (agent.waiting_on || []).map(id => _agent(id)?.name || id).join(', ')),
      _section('Model', agent.model_used || agent.model),
      _section('Runtime', _duration(agent)),
      _section('Budget', [
        `tokens ${agent.token_units || 0}/${agent.max_tokens || '?'}`,
        `rounds ${agent.rounds_used || 0}/${agent.max_rounds || '?'}`,
        `tools ${agent.tool_calls_used || 0}/${agent.max_tool_calls || '?'}`,
        `${agent.max_seconds || '?'}s`,
      ].join(' · ')),
      _section('Cost', agent.cost_usd ? `$${agent.cost_usd.toFixed(4)}` : ''),
      _section('Changes', agent.integration_status === 'not_applicable' ? '' : agent.integration_status),
      _section('Approvals', (agent.approvals || [])
        .map((approval) => `${approval.status}: ${approval.action}`)
        .join('\n')),
      _section('Instructions', agent.instructions),
    );
  } else if (_tab === 'activity') {
    const events = [];
    for (const log of agent.logs || []) events.push({ at: log.at, agent, kind: log.kind, text: log.text });
    for (const msg of agent.messages || []) {
      events.push({ at: msg.timestamp, agent, kind: msg.type, text: `${msg.sender} → ${msg.recipient}: ${msg.payload}` });
    }
    events.sort((a, b) => (a.at || 0) - (b.at || 0));
    content.appendChild(_activityList(events));
  } else if (_tab === 'tools') {
    if (!(agent.tool_calls || []).length) {
      content.appendChild(_empty('No tool calls.'));
    } else {
      const table = document.createElement('div');
      table.className = 'agents-table';
      for (const call of agent.tool_calls) {
        const row = document.createElement('div');
        row.className = 'agents-table-row';
        const tool = document.createElement('span');
        tool.className = 'agents-table-tool';
        tool.textContent = call.tool;
        const cmd = document.createElement('span');
        cmd.className = 'agents-table-cmd';
        cmd.textContent = call.command || '';
        const out = document.createElement('span');
        out.className = 'agents-table-out';
        out.textContent = call.output || '';
        const code = document.createElement('span');
        code.className = 'agents-table-code';
        code.textContent = String(call.exit_code ?? '');
        row.append(tool, cmd, out, code);
        table.appendChild(row);
      }
      content.appendChild(table);
    }
  } else if (_tab === 'files') {
    content.append(
      _section('Project', agent.project_workspace),
      _section('Changes', agent.integration_status),
      _section('Could not apply', agent.artifacts?.error),
      _section('Skipped files', agent.artifacts?.skipped?.join('\n')),
      _section('Conflicting files', agent.artifacts?.conflicts?.join('\n')),
      _section(agent.integration_status === 'approved' ? 'Applied files' : 'Staged files', (agent.files_modified || []).join('\n')),
      _section('Claimed files (unverified)', (agent.claimed_files || []).join('\n')),
      _section('Artifacts', agent.artifacts
        ? `files ${(agent.artifacts.files || []).length} · skipped ${(agent.artifacts.skipped || []).length} · conflicts ${(agent.artifacts.conflicts || []).length} · ${agent.artifacts.bytes_copied || 0} bytes`
        : ''),
    );
    if (['pending', 'conflict'].includes(agent.integration_status)) {
      const diffBox = document.createElement('pre');
      diffBox.className = 'agents-diff';
      diffBox.id = 'agents-diff';
      diffBox.textContent = 'Loading changes...';
      _showDiff(agent.agent_id);
      content.appendChild(diffBox);
      const row = document.createElement('div');
      row.className = 'agents-details-actions';
      row.appendChild(_button('Refresh changes', () => _showDiff(agent.agent_id)));
      row.appendChild(_button('Apply changes', () => _control(agent.agent_id, 'integrate')));
      row.appendChild(_button('Discard changes', () => {
        if (window.confirm('Discard the staged changes for this agent?')) {
          _control(agent.agent_id, 'reject');
        }
      }));
      content.appendChild(row);
    }
  } else if (_tab === 'sandbox') {
    content.append(
      _section('Provider', agent.sandbox_provider || 'none'),
      _section('Sandbox ID', agent.sandbox_id),
      _section('Status', agent.sandbox_status),
      _section('Plan & tasks', agent.sandbox_workspace),
      _section('Limits', agent.sandbox_limits
        ? `memory ${agent.sandbox_limits.memory_mb || '?'} MB · cpus ${agent.sandbox_limits.cpus || '?'} · pids ${agent.sandbox_limits.pids || '?'} · disk ${agent.sandbox_limits.disk_mb || '?'} MB · network ${agent.sandbox_limits.network || '?'}`
        : ''),
      _section('Network policy', agent.network || 'default'),
    );
    const usageBox = document.createElement('pre');
    usageBox.className = 'agents-diff';
    usageBox.id = 'agents-usage';
    usageBox.textContent = '';
    content.appendChild(usageBox);
    const usageRow = document.createElement('div');
    usageRow.className = 'agents-details-actions';
    usageRow.appendChild(_button('Refresh usage', () => _showUsage(agent.agent_id)));
    content.appendChild(usageRow);
  } else if (_tab === 'output') {
    content.append(
      _section('Task', agent.task),
      _section('Summary', agent.summary),
      _section('Work completed', agent.work_completed),
      _section('Findings', (agent.findings || []).join('\n')),
      _section('Recommendations', (agent.recommendations || []).join('\n')),
      _section('Errors', (agent.errors || []).join('\n')),
      _section('Blockers', (agent.blockers || []).join('\n')),
      _section('Remaining work', (agent.remaining_work || []).join('\n')),
      _section('Validation', agent.validation?.command
        ? `${agent.validation.command} → ${agent.validation.passed ? 'passed' : 'failed'} (exit ${agent.validation.exit_code})`
        : ''),
    );
  }
  box.appendChild(content);

  const actions = document.createElement('div');
  actions.className = 'agents-details-actions';
  if (!isTerminal(agent.status)) {
    actions.appendChild(_button('Cancel', () => _control(agent.agent_id, 'cancel')));
  }
  if (agent.status === 'running' || agent.status === 'initializing') {
    actions.appendChild(_button('Pause', () => _control(agent.agent_id, 'pause')));
  }
  if (agent.status === 'blocked' && agent.pause_requested) {
    actions.appendChild(_button('Resume', () => _control(agent.agent_id, 'resume')));
  }
  if (!isTerminal(agent.status) && agent.approvals?.some(a => a.status === 'pending')) {
    if (!agent.allow_destructive) {
      actions.appendChild(_button('Approve destructive action', () => _control(agent.agent_id, 'approve')));
    }
    actions.appendChild(_button('Reject approval', () => _control(agent.agent_id, 'reject_approval')));
  }
  if (!agent.staging_workspace && ['failed', 'cancelled', 'interrupted', 'timed_out'].includes(agent.status)) {
    actions.appendChild(_button('Retry', () => _control(agent.agent_id, 'retry')));
  }
  if (!isTerminal(agent.status)) {
    actions.appendChild(_button('Send instruction', () => {
      const text = window.prompt('Instruction for this agent:');
      if (text && text.trim()) _control(agent.agent_id, 'message', { instruction: text.trim() });
    }));
  }
  box.appendChild(actions);
}

// ── Shell / views ───────────────────────────────────────────────────────

function _select(agentId) {
  _selectedId = agentId ? String(agentId) : null;
  _inspectorCollapsed = false;
  _tab = agentDestination(_agent(_selectedId) || {}).tab;
  _render();
}

function _renderNav() {
  const nav = _el('agents-nav');
  if (!nav) return;
  nav.replaceChildren();
  for (const [key, label] of VIEWS) {
    const button = _button(label, () => { _view = key; _render(); }, 'agents-nav-btn');
    if (_view === key) button.classList.add('active');
    nav.appendChild(button);
  }
}

function _renderMain() {
  const main = _el('agents-main');
  if (!main) return;
  const search = _el('agents-activity-search');
  const focused = search && search === document.activeElement;
  main.replaceChildren();
  if (_view === 'dashboard') _renderDashboard(main);
  else if (_view === 'workspace') _renderWorkspace(main);
  else if (_view === 'activity') _renderActivity(main);
  else if (_view === 'sandboxes') _renderSandboxes(main);
  else if (_view === 'history') _renderHistory(main);
  else if (_view === 'templates') _renderTemplates(main);
  if (focused && _view === 'activity') {
    const next = _el('agents-activity-search');
    next.focus({ preventScroll: true });
    next.setSelectionRange(search.selectionStart, search.selectionEnd);
  }
}

function _render() {
  _renderOverview();
  _renderNav();
  _renderMain();
  _renderInspector();
}

// ── Spawn modal ─────────────────────────────────────────────────────────

function _renderSpawnOptions() {
  const select = _el('agents-spawn-role');
  if (!select) return;
  const current = select.value || 'research';
  select.replaceChildren();
  const roles = _profiles.length
    ? _profiles
    : [{ name: 'Research', role: 'research' }];
  for (const profile of roles) {
    const option = document.createElement('option');
    option.value = profile.role || profile.name;
    option.textContent = profile.name || profile.role;
    select.appendChild(option);
  }
  select.value = current;
}

function _applyProfile() {
  const role = _el('agents-spawn-role').value;
  const profile = _profiles.find(item => item.role === role);
  const tools = profile?.tools || ['read_file'];
  _el('agents-spawn-env').value = profile?.read_only === false ? 'sandbox' : 'read-only';
  _el('agents-perm-read').checked = tools.includes('read_file');
  _el('agents-perm-web').checked = tools.includes('web_search');
  _el('agents-perm-write').checked = tools.includes('write_file');
  _el('agents-perm-terminal').checked = tools.includes('bash');
  _el('agents-role-help').textContent = profile?.description || 'Read and summarize workspace files.';
  _syncAccess();
}

function _syncAccess() {
  const readOnly = _el('agents-spawn-env').value === 'read-only';
  for (const key of ['write', 'terminal']) {
    const input = _el('agents-perm-' + key);
    input.disabled = readOnly;
    if (readOnly) input.checked = false;
  }
  const access = [];
  if (_el('agents-perm-read').checked) access.push('read files');
  if (_el('agents-perm-write').checked) access.push(_sandboxEnabled ? 'edit isolated copies' : 'edit project files directly');
  if (_el('agents-perm-terminal').checked) access.push('run commands');
  if (_el('agents-perm-web').checked) access.push('search the web');
  _el('agents-access').textContent = access.length
    ? 'Can ' + access.join(', ') + '.' : 'Select a permission in Advanced settings.';
  const canChangeFiles = _el('agents-perm-write').checked || _el('agents-perm-terminal').checked;
  if (canChangeFiles) {
    _el('agents-access').textContent += _sandboxEnabled
      ? ' Review changes before applying them to your project.'
      : ' Commands and edits can affect your project immediately.';
  }
  _el('agents-spawn-submit').disabled = !access.length || (canChangeFiles && _sandboxEnabled == null);
}

function _openSpawn(role = 'research', task = '') {
  const modal = _el('agents-spawn-modal');
  modal.querySelector('form').reset();
  modal.querySelector('details').open = false;
  _el('agents-spawn-error').textContent = '';
  const select = _el('agents-spawn-role');
  select.value = Array.from(select.options).some(option => option.value === role) ? role : 'research';
  _el('agents-spawn-env').querySelector('[value="sandbox"]').disabled = _sandboxEnabled == null;
  _el('agents-spawn-task').value = task;
  const dependencies = _el('agents-spawn-depends');
  dependencies.replaceChildren();
  dependencies.hidden = !_agents.length;
  if (_agents.length) {
    const legend = document.createElement('legend');
    legend.textContent = 'Wait for these tasks to finish';
    dependencies.appendChild(legend);
    for (const agent of _agents) {
      const label = document.createElement('label');
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.value = agent.agent_id;
      label.append(checkbox, _displayName(agent) + ' - ' + agent.task);
      dependencies.appendChild(label);
    }
  }
  _applyProfile();
  modal.classList.remove('hidden');
  _el('agents-modal').querySelector('.modal-content').inert = true;
  _el('agents-spawn-task').focus();
}

function _closeSpawn() {
  _el('agents-spawn-modal').classList.add('hidden');
  _el('agents-modal').querySelector('.modal-content').inert = false;
  _el('agents-spawn-btn').focus();
}

function _selectedTools() {
  const tools = [];
  const read = _el('agents-perm-read');
  const write = _el('agents-perm-write');
  const terminal = _el('agents-perm-terminal');
  const web = _el('agents-perm-web');
  if (read?.checked) tools.push('read_file', 'grep', 'glob', 'ls', 'get_workspace');
  if (write?.checked) tools.push('write_file', 'edit_file');
  if (terminal?.checked) tools.push('bash', 'python');
  if (web?.checked) tools.push('web_search', 'web_fetch');
  return tools;
}

async function _spawn() {
  let sid = _sessionId();
  if (!_open) return;
  const name = _el('agents-spawn-name')?.value?.trim() || '';
  const role = _el('agents-spawn-role')?.value || 'research';
  const task = _el('agents-spawn-task')?.value?.trim() || '';
  const instructions = _el('agents-spawn-instructions')?.value?.trim() || '';
  const context = _el('agents-spawn-context')?.value?.trim() || '';
  const environment = _el('agents-spawn-env')?.value || 'sandbox';
  const network = _el('agents-spawn-network')?.value || 'none';
  const validation = _el('agents-spawn-validation')?.value?.trim() || '';
  const dependsOn = Array.from(_el('agents-spawn-depends').querySelectorAll(':checked'), input => input.value);
  const dedupe = !!_el('agents-spawn-dedupe')?.checked;
  const maxTokens = parseInt(_el('agents-spawn-tokens')?.value || '', 10);
  const maxSeconds = parseFloat(_el('agents-spawn-seconds')?.value || '');
  const error = _el('agents-spawn-error');
  const submit = _el('agents-spawn-submit');
  if (submit.disabled) return;
  if (!task) {
    error.textContent = 'Describe the task first.';
    _el('agents-spawn-task').focus();
    return;
  }
  if (!getWorkspace()) {
    error.textContent = 'Choose the project folder for this task.';
    _el('agents-spawn-project').focus();
    return;
  }
  const tools = _selectedTools();
  const payload = {
    ..._executionOptions(),
    agents: [{
      name: name || _el('agents-spawn-role').selectedOptions[0]?.textContent || role,
      role,
      task,
      instructions,
      context,
      model: 'inherit',
      read_only: environment === 'read-only',
      tools: tools.length ? tools : undefined,
      network,
      validation_command: validation,
      depends_on: dependsOn,
      dedupe,
      max_tokens: Number.isFinite(maxTokens) ? maxTokens : undefined,
      max_seconds: Number.isFinite(maxSeconds) ? maxSeconds : undefined,
    }],
  };
  error.textContent = '';
  submit.disabled = true;
  submit.textContent = 'Starting...';
  const form = submit.closest('form');
  form.inert = true;
  try {
    if (!sid) {
      sid = await sessionModule.ensureAgentSession();
      if (!sid) {
        error.textContent = 'Select a model in the chat composer, then start the agent.';
        return;
      }
      if (!form.isConnected || sid !== _sessionId()) return;
    }
    if (getWorkspace() !== payload.workspace) {
      error.textContent = 'The project folder changed. Check the folder and start again.';
      return;
    }
    const res = await fetch(`${API_BASE}/api/chat/${encodeURIComponent(sid)}/agents/spawn`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!form.isConnected || sid !== _sessionId()) return;
    if (!res.ok || !data.agents?.length) {
      error.textContent = data.detail || 'Could not start the agent. Check your workspace and try again.';
      return;
    }
    sessionModule.setSessionWorkspace(sid, data.agents[0].project_workspace || payload.workspace);
    _view = 'dashboard';
    _selectedId = String(data.agents[0].agent_id);
    _inspectorCollapsed = true;
    _tab = 'overview';
    _lastApplied = ++_requestSeq;
    _snapshot = '';
    _agents = [data.agents[0], ..._agents.filter(agent => String(agent.agent_id) !== _selectedId)];
    _closeSpawn();
    _render();
    await _fetchAgents();
  } catch (_) {
    error.textContent = 'Could not confirm the start. Check the task list before trying again.';
  } finally {
    form.inert = false;
    submit.disabled = false;
    submit.textContent = 'Start agent';
  }
}

// ── Panel lifecycle ─────────────────────────────────────────────────────

export function openPanel(agentId = null) {
  const current = sessionModule.getCurrentSessionId?.();
  if (_open && current !== _panelSession) closePanel();
  if (_open && sessionModule.getChatScope() !== _panelScope) closePanel();
  if (agentId) {
    _lastApplied = ++_requestSeq;
    _view = 'dashboard';
    _pendingSelection = String(agentId);
    _inspectorCollapsed = false;
    _snapshot = '';
  }
  if (_open) {
    // Already built (possibly minimized) — surface it instead of no-op.
    if (agentId) { _renderNav(); _fetchAgents(); }
    try { Modals.restore('agents-modal'); } catch (_) {}
    return;
  }
  _panelSession = current;
  _panelScope = sessionModule.getChatScope();
  _open = true;
  _view = 'dashboard';
  _agents = [];
  _overview = _plan = _selectedId = _historySession = null;
  _profiles = [];
  _sandboxEnabled = null;
  _history = [];
  _historyAgents = [];
  _historyLoaded = _streamPaused = false;
  _activityFilter = _activitySearch = _snapshot = '';
  const modal = document.createElement('div');
  modal.className = 'modal';
  modal.id = 'agents-modal';
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  modal.setAttribute('aria-label', 'Agents');
  modal.innerHTML = `
    <div class="modal-content agents-modal-content">
      <div class="modal-header agents-topbar">
        <h4 class="agents-pane-title">Agents</h4>
        <button type="button" class="agents-project" aria-label="Choose project folder"></button>
        <span class="agents-overview" id="agents-overview"></span>
        <span class="agents-topbar-spacer"></span>
        <button type="button" class="agents-header-btn" id="agents-spawn-btn">New agent</button>
        <button type="button" class="agents-header-btn" id="agents-inspector-btn" title="Show or hide agent details">Inspector</button>
        <button type="button" class="close-btn" id="agents-close-btn" title="Close" aria-label="Close agents">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/></svg>
        </button>
      </div>
      <div class="agents-body">
        <nav class="agents-nav" id="agents-nav" aria-label="Agent views"></nav>
        <main class="agents-main" id="agents-main"></main>
        <aside class="agents-inspector" id="agents-inspector" aria-label="Agent inspector"></aside>
      </div>
    </div>
    <div class="agents-spawn-modal hidden" id="agents-spawn-modal" role="dialog" aria-modal="true" aria-label="New agent">
      <form class="agents-spawn-card">
        <div class="agents-spawn-head">
          <h5>New agent</h5>
          <button type="button" class="close-btn" id="agents-spawn-close" aria-label="Close new agent form">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/></svg>
          </button>
        </div>
        <div class="agents-field"><span>Project folder</span>
          <button type="button" id="agents-spawn-project" class="agents-project"></button>
        </div>
        <label class="agents-field"><span>Task</span><textarea id="agents-spawn-task" class="agents-textarea" rows="4" required placeholder="For example, explain how sign-in works and list the relevant files."></textarea></label>
        <label class="agents-field"><span>Role</span><select id="agents-spawn-role" class="agents-select"></select></label>
        <div id="agents-role-help"></div>
        <label class="agents-field"><span>Agent name (optional)</span><input type="text" id="agents-spawn-name" class="memory-search-input" placeholder="For example, Test Scout" autocomplete="off" /></label>
        <div id="agents-access" aria-live="polite"></div>
        <details class="agents-advanced">
          <summary>Advanced settings</summary>
          <label class="agents-field"><span>Instructions</span><textarea id="agents-spawn-instructions" class="agents-textarea" rows="2" placeholder="Optional constraints"></textarea></label>
          <label class="agents-field"><span>Context</span><textarea id="agents-spawn-context" class="agents-textarea" rows="2" placeholder="Relevant files or facts"></textarea></label>
          <label class="agents-field"><span>Environment</span><select id="agents-spawn-env" class="agents-select"><option value="sandbox">Isolated sandbox</option><option value="read-only">Read-only workspace</option></select></label>
          <fieldset class="agents-field agents-perms"><legend>Permissions</legend>
            <label><input type="checkbox" id="agents-perm-read" checked /> Read files</label>
            <label><input type="checkbox" id="agents-perm-write" /> Write files</label>
            <label><input type="checkbox" id="agents-perm-terminal" /> Terminal</label>
            <label><input type="checkbox" id="agents-perm-web" /> Web</label>
          </fieldset>
          <div class="agents-field-row">
            <label class="agents-field"><span>Token limit</span><input type="number" id="agents-spawn-tokens" class="agents-select" min="1000" step="1000" placeholder="Default" /></label>
            <label class="agents-field"><span>Time limit (s)</span><input type="number" id="agents-spawn-seconds" class="agents-select" min="5" step="5" placeholder="Default" /></label>
          </div>
          <label class="agents-field"><span>Network</span><select id="agents-spawn-network" class="agents-select"><option value="none">None (recommended)</option><option value="egress">Egress (unrestricted)</option></select></label>
          <label class="agents-field"><span>Validation command</span><input type="text" id="agents-spawn-validation" class="memory-search-input" placeholder="e.g. python -m pytest -q" /></label>
          <fieldset class="agents-field agents-perms" id="agents-spawn-depends"></fieldset>
          <label class="agents-checkbox"><input type="checkbox" id="agents-spawn-dedupe" /> Reuse an existing agent with the same task</label>
        </details>
        <div id="agents-spawn-error" role="alert"></div>
        <div class="agents-spawn-actions">
          <button type="submit" class="agents-action-btn" id="agents-spawn-submit">Start agent</button>
          <button type="button" class="agents-action-btn" id="agents-spawn-cancel">Cancel</button>
        </div>
      </form>
    </div>
  `;
  document.body.appendChild(modal);

  const content = modal.querySelector('.modal-content');
  const header = modal.querySelector('.modal-header');
  if (content && header) {
    makeWindowDraggable(modal, { content, header });
    makeWindowResizable(content, { modal, storageKey: 'zephyrus-agents-size' });
  }
  Modals.register('agents-modal', {
    railBtnId: 'rail-agents',
    sidebarBtnId: 'tool-agents-btn',
    closeFn: closePanel,
    restoreFn: () => {},
  });
  Modals.injectMinimizeButton(modal, 'agents-modal');

  for (const button of modal.querySelectorAll('.agents-project')) {
    button.addEventListener('click', openWorkspaceBrowser);
  }
  document.addEventListener('overflow-state-change', _syncWorkspace);
  _syncWorkspace();
  _el('agents-close-btn')?.addEventListener('click', closePanel);
  _el('agents-spawn-btn')?.addEventListener('click', () => _openSpawn());
  _el('agents-inspector-btn')?.addEventListener('click', () => {
    _inspectorCollapsed = !_inspectorCollapsed;
    _renderInspector();
  });
  _el('agents-spawn-close')?.addEventListener('click', _closeSpawn);
  _el('agents-spawn-cancel')?.addEventListener('click', _closeSpawn);
  // This dialog is a sibling of .modal-content. Keep the global backdrop
  // handler from treating clicks on its form as dismissals of the panel.
  _el('agents-spawn-modal').addEventListener('click', event => event.stopPropagation());
  const form = modal.querySelector('.agents-spawn-card');
  form.addEventListener('submit', (event) => { event.preventDefault(); _spawn(); });
  _el('agents-spawn-role').addEventListener('change', _applyProfile);
  _el('agents-spawn-env').addEventListener('change', _syncAccess);
  form.querySelector('.agents-perms').addEventListener('change', _syncAccess);
  form.addEventListener('invalid', (event) => {
    if (event.target.closest('details')) form.querySelector('details').open = true;
  }, true);

  // A popup closes on backdrop click and Escape, like every other window.
  modal.addEventListener('click', (e) => { if (e.target === modal) closePanel(); });
  _escHandler = (e) => {
    if (e.key !== 'Escape' || form.inert || _el('workspace-modal')?.style.display === 'flex') return;
    if (!_el('agents-spawn-modal')?.classList.contains('hidden')) { _closeSpawn(); return; }
    closePanel();
  };
  document.addEventListener('keydown', _escHandler);

  _eventHandler = () => { if (!_streamPaused) _fetchAgents(); };
  document.addEventListener('zephyrus:agent-event', _eventHandler);
  _renderNav();
  _renderInspector();
  if (current) _el('agents-main').appendChild(_empty('Loading agents...'));
  else _renderMain();
  _renderSpawnOptions();
  _fetchProfiles();
  _fetchPlan();
  _fetchAgents();
  _pollTimer = setInterval(() => {
    if (_sessionId() && !_streamPaused) _fetchAgents();
  }, 2000);
}

export function closePanel() {
  _open = false;
  _panelSession = null;
  _panelScope = null;
  document.removeEventListener('overflow-state-change', _syncWorkspace);
  _pendingSelection = null;
  _lastApplied = ++_requestSeq;
  if (_pollTimer) {
    clearInterval(_pollTimer);
    _pollTimer = null;
  }
  if (_eventHandler) {
    document.removeEventListener('zephyrus:agent-event', _eventHandler);
    _eventHandler = null;
  }
  if (_escHandler) {
    document.removeEventListener('keydown', _escHandler);
    _escHandler = null;
  }
  try { Modals.unregister('agents-modal'); } catch (_) {}
  _el('agents-modal')?.remove();
}

export function togglePanel() {
  if (_open) closePanel();
  else openPanel();
}

export function isPanelOpen() {
  return _open;
}

const agentsModule = { openPanel, closePanel, togglePanel, isPanelOpen };
export default agentsModule;
