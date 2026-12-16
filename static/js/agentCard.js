// Inline subagent cards shared by the live stream, resume, and background
// replay paths. Model-produced values are written with textContent; summaries
// never become HTML.

import uiModule from './ui.js';
import { agentDestination, agentStatusLabel, isTerminal } from './agentState.js';

function ensureAgentCard(holderEl) {
  if (!holderEl) return null;
  let card = holderEl.querySelector('.agent-task-list');
  if (!card) {
    card = document.createElement('div');
    card.className = 'agent-task-list';
    card.setAttribute('role', 'list');
    card.setAttribute('aria-live', 'polite');
    card.setAttribute('aria-busy', 'true');
    const body = holderEl.querySelector('.body');
    if (body) holderEl.insertBefore(card, body);
    else holderEl.appendChild(card);
  }
  return card;
}

function _meta(agent) {
  const parts = [];
  if (agent.duration_seconds != null) parts.push(`${agent.duration_seconds.toFixed(1)}s`);
  if (agent.validation?.command) {
    parts.push(agent.validation.passed ? 'validation passed' : 'validation failed');
  }
  if (Array.isArray(agent.waiting_on) && agent.waiting_on.length) {
    parts.push(`waiting on ${agent.waiting_on.join(', ')}`);
  }
  return parts.join(' · ');
}

function _list(label, values) {
  if (!Array.isArray(values) || !values.length) return '';
  return `${label}: ${values.join(' · ')}`;
}

function renderAgent(holderEl, agent, { onCancel, onRetry, onInspect } = {}) {
  if (!holderEl || !agent || !agent.agent_id) return;
  const card = ensureAgentCard(holderEl);
  if (!card) return;
  const id = String(agent.agent_id);
  let item = Array.from(card.querySelectorAll('.agent-task'))
    .find((node) => node.dataset.agentId === id);
  if (!item) {
    item = document.createElement('div');
    item.className = 'agent-task';
    item.dataset.agentId = id;
    item.setAttribute('role', 'listitem');
    card.appendChild(item);
  }
  item.dataset.status = String(agent.status || 'pending');

  const head = document.createElement('div');
  head.className = 'agent-task-head';
  const roleWrap = document.createElement('span');
  roleWrap.className = 'agent-task-role-wrap';
  const dot = document.createElement('span');
  dot.className = 'agent-task-dot';
  dot.setAttribute('aria-hidden', 'true');
  const role = document.createElement('span');
  role.className = 'agent-task-role';
  role.textContent = String(agent.name || agent.role || 'Agent');
  roleWrap.append(dot, role);
  const status = document.createElement('span');
  status.className = 'agent-task-status';
  status.textContent = agentStatusLabel(agent.status);
  head.append(roleWrap, status);

  const objective = document.createElement('div');
  objective.className = 'agent-task-objective';
  objective.textContent = String(agent.task || '');

  const meta = document.createElement('div');
  meta.className = 'agent-task-meta';
  meta.textContent = _meta(agent);

  const summary = document.createElement('div');
  summary.className = 'agent-task-summary';
  summary.textContent = String(agent.summary || agent.work_completed || '');

  const findings = document.createElement('div');
  findings.className = 'agent-task-findings';
  findings.textContent = _list('Findings', agent.findings);

  const files = document.createElement('div');
  files.className = 'agent-task-files';
  files.textContent = _list('Files', agent.files_modified);

  const claimed = document.createElement('div');
  claimed.className = 'agent-task-files';
  claimed.textContent = _list('Claimed (unverified)', agent.claimed_files);

  const error = document.createElement('div');
  error.className = 'agent-task-error';
  const problems = [...(agent.errors || []), ...(agent.blockers || [])];
  error.textContent = problems.length ? `Error: ${problems.join(' · ')}` : '';

  const actions = document.createElement('div');
  actions.className = 'agent-task-actions';
  if (onInspect) {
    const inspect = document.createElement('button');
    inspect.type = 'button';
    inspect.className = 'agent-task-btn';
    inspect.textContent = agentDestination(agent).label;
    inspect.addEventListener('click', () => onInspect(id));
    actions.appendChild(inspect);
  }
  if (!isTerminal(agent.status) && onCancel) {
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'agent-task-btn';
    cancel.textContent = 'Cancel';
    cancel.addEventListener('click', () => {
      cancel.disabled = true;
      cancel.textContent = 'Stopping…';
      onCancel(id);
    });
    actions.appendChild(cancel);
  }
  if (!agent.staging_workspace && isTerminal(agent.status) && agent.status !== 'completed' && onRetry) {
    const retry = document.createElement('button');
    retry.type = 'button';
    retry.className = 'agent-task-btn';
    retry.textContent = 'Retry';
    retry.addEventListener('click', () => {
      retry.disabled = true;
      retry.textContent = 'Retrying…';
      onRetry(id);
    });
    actions.appendChild(retry);
  }

  const details = document.createElement('details');
  details.open = !!item.querySelector('details')?.open;
  const label = document.createElement('summary');
  label.textContent = 'Findings and files';
  details.append(label, findings, files, claimed);
  details.hidden = !findings.textContent && !files.textContent && !claimed.textContent;
  item.replaceChildren(head, objective, summary, error, details, meta, actions);
  item.dataset.terminal = String(isTerminal(agent.status));
  card.setAttribute('aria-busy', String(!!card.querySelector('.agent-task[data-terminal="false"]')));
  uiModule.scrollHistory();
}

export function renderAgentEvent(holderEl, event, opts = {}) {
  if (!event || !event.agent) return;
  renderAgent(holderEl, event.agent, opts);
}
