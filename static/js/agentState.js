// Pure state reducer for subagent cards. The DOM renderer lives in
// agentCard.js; this module owns ordering and stale-event rejection so a
// replayed SSE frame updates one card once.

export function createAgentState() {
  return { seq: -1, agents: {} };
}

export function applyAgentEvent(state, event, sessionId) {
  if (!event || !event.agent || !event.agent.agent_id) return state;
  if (sessionId && event.session_id && event.session_id !== sessionId) return state;
  if (typeof event.seq === 'number' && event.seq <= state.seq) return state;
  const id = String(event.agent.agent_id);
  return {
    seq: typeof event.seq === 'number' ? event.seq : state.seq,
    agents: { ...state.agents, [id]: event.agent },
  };
}

export function isTerminal(status) {
  return ['completed', 'failed', 'cancelled', 'interrupted', 'timed_out'].includes(status);
}

export function agentDestination(agent) {
  if (['pending', 'conflict'].includes(agent.integration_status)) {
    return { tab: 'files', label: agent.integration_status === 'conflict' ? 'Review conflicts' : 'Review changes' };
  }
  if (isTerminal(agent.status)) {
    return { tab: 'output', label: agent.status === 'completed' ? 'View result' : 'View details' };
  }
  return { tab: 'overview', label: 'View progress' };
}

export function agentStatusLabel(status) {
  return ({
    pending: 'Queued',
    submitted: 'Submitted',
    initializing: 'Starting',
    running: 'Running',
    blocked: 'Blocked',
    completed: 'Completed',
    failed: 'Failed',
    cancelled: 'Cancelled',
    interrupted: 'Interrupted',
    timed_out: 'Timed out',
  }[status] || status || 'Pending');
}


// Older chat history stores the request and a text result. New receipts carry
// the assigned IDs and final statuses, even when the tool output is truncated.
export function delegatedTasks(event) {
  if (event?.tool !== 'spawn_agent') return [];
  let payload = event.full_command || event.command || {};
  if (typeof payload === 'string') {
    try { payload = JSON.parse(payload); } catch { payload = {}; }
  }
  const input = payload?.agents ?? payload;
  const specs = (Array.isArray(input) ? input : [input]).filter(spec => spec?.task);
  const records = event.agent_receipts?.length ? event.agent_receipts :
    specs.map(({ name, role, profile, task }) => ({ name, role, profile, task }));
  const legacy = Array.from(String(event.output || '').matchAll(
    /^\[(a\d+)\] (.+) \(([^()]*)\) \u2014 (\w+)\s*$/gm
  ));
  const failed = event.exit_code != null && event.exit_code !== 0;
  return (records.length ? records : [{}]).map((record, index) => {
    const old = legacy[index];
    return {
      agent_id: record.agent_id || old?.[1] || '',
      name: String(record.name || old?.[2] || record.role || record.profile || 'Agent'),
      role: String(record.role || old?.[3] || ''),
      task: String(record.task || specs[index]?.task || ''),
      status: failed ? 'failed' : record.status || old?.[4] ||
        (event.type === 'tool_start' ? 'initializing' : 'submitted'),
      integration_status: record.integration_status,
      waiting_on: record.waiting_on,
      pause_requested: record.pause_requested,
    };
  });
}


export function taskStatus(agent) {
  if (agent.integration_status === 'conflict') return 'Conflict';
  if (agent.integration_status === 'pending') return 'Needs review';
  if (!isTerminal(agent.status)) {
    if (agent.pause_requested) return 'Paused';
    if (agent.waiting_on?.length) return 'Waiting';
  }
  return agentStatusLabel(agent.status);
}

export function taskSummary(agents) {
  const counts = new Map();
  for (const agent of agents) {
    const label = taskStatus(agent).toLowerCase();
    counts.set(label, (counts.get(label) || 0) + 1);
  }
  const order = ['running', 'starting', 'queued', 'waiting', 'paused', 'blocked', 'needs review', 'conflict', 'failed', 'timed out', 'interrupted', 'cancelled', 'completed'];
  return Array.from(counts).sort(([a], [b]) => order.indexOf(a) - order.indexOf(b))
    .map(([label, count]) => `${count} ${label}`).join(' / ');
}

// Select by ID once assigned. Before the first event, match the actual task,
// since two specialists can have the same display name.
export function updateDelegation(tasks, agent) {
  if (!agent?.agent_id) return false;
  let slot = tasks.findIndex(task => task.agent_id === agent.agent_id);
  if (slot < 0) {
    const candidates = tasks.filter(task => !task.agent_id && task.task.trim() === agent.task?.trim());
    const match = candidates.find(task => task.name.trim() === agent.name)
      || (candidates.length === 1 && candidates[0].name === candidates[0].role ? candidates[0] : null);
    slot = tasks.indexOf(match);
  }
  if (slot < 0) return false;
  tasks[slot] = agent;
  return true;
}


// Older transcripts may end partway through a batch result. Resolve missing IDs
// only against an unambiguous, exact match in this session's agent records.
export function restoreTeamMembers(tasks, agents) {
  for (const task of tasks) {
    if (task.agent_id || !task.task || task.status !== 'submitted') continue;
    const matches = agents.filter(agent => agent.name === task.name &&
      agent.task?.trim() === task.task.trim() && (!task.role || agent.role === task.role));
    if (matches.length !== 1 || tasks.some(t => t.agent_id === matches[0].agent_id)) continue;
    if (tasks.filter(t => t.name === task.name && t.task === task.task).length !== 1) continue;
    Object.assign(task, matches[0]);
  }
}
