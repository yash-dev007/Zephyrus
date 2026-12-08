import Storage from './storage.js';

// A draft has a tab-local object identity until the server assigns a session ID.
// Only a real session ID can own a stored checklist.
const tabPlans = new Map();
const privateSessions = new Set();

function read(scope) {
  if (typeof scope !== 'string' || !scope) return {};
  const cached = tabPlans.get(scope);
  if (privateSessions.has(scope) || cached?.localOnly) return cached?.state || {};
  try {
    const state = JSON.parse(localStorage.getItem('chat-plan:' + scope)) || {};
    tabPlans.set(scope, { state });
    return state;
  } catch {
    return cached?.state || {};
  }
}

export function markPrivatePlan(sessionId) {
  if (!sessionId || privateSessions.has(sessionId)) return;
  privateSessions.add(sessionId);
  tabPlans.delete(sessionId);
  Storage.remove('chat-plan:' + sessionId);
}

export function discardPrivatePlan(sessionId) {
  if (privateSessions.delete(sessionId)) tabPlans.delete(sessionId);
}

function write(sessionId, state) {
  let localOnly = privateSessions.has(sessionId);
  if (!localOnly) {
    try {
      localStorage.setItem('chat-plan:' + sessionId, JSON.stringify(state));
    } catch {
      localOnly = true;
    }
  }
  tabPlans.set(sessionId, { state, localOnly });
}

export function planModeOn(scope) {
  return typeof scope === 'object' && scope ? !!scope.planning : !!read(scope).planning;
}

export function setPlanMode(scope, planning) {
  if (!scope) return;
  if (typeof scope === 'object') {
    scope.planning = planning;
  } else {
    // Starting a proposal invalidates any earlier checklist or in-flight turn.
    write(scope, planning ? { planning } : { ...read(scope), planning });
  }
}

export function clearPlan(scope) {
  if (typeof scope === 'string' && scope) {
    try {
      localStorage.removeItem('chat-plan:' + scope);
      tabPlans.delete(scope);
    } catch {
      tabPlans.set(scope, { state: {}, localOnly: true });
    }
  } else if (scope) scope.planning = false;
}

export function storedPlan(sessionId) {
  const state = read(sessionId);
  return state.plan ? { sessionId, turn: state.turn, workspace: state.workspace, plan: state.plan } : null;
}

function beginProposal(sessionId, workspace) {
  const turn = crypto.randomUUID?.() || `${Date.now()}-${Math.random()}`;
  write(sessionId, { planning: true, turn, workspace });
  return turn;
}

export function saveChecklist(sessionId, turn, plan) {
  const state = read(sessionId);
  if (!turn || state.turn !== turn || !plan) return;
  write(sessionId, { ...state, plan });
}

export function approvalMatches(sessionId, approval, workspace) {
  const proposal = storedPlan(sessionId);
  return !!proposal && proposal.sessionId === approval.sessionId
    && proposal.workspace === workspace && approval.workspace === workspace
    && proposal.turn === approval.turn && proposal.plan === approval.plan;
}

// Keep the whole proposal from its first task onward, including continuation
// lines and headings between tasks. Ignore examples inside fenced code.
function proposedChecklist(answer) {
  const visible = answer.replace(/<think(?:ing)?>[\s\S]*?(?:<\/think(?:ing)?>|$)/gi, '').trimEnd();
  const lines = visible.split(/\r?\n/);
  let fence = '';
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trimStart();
    if (fence) {
      if (line.startsWith(fence) && /^(?:`+|~+)\s*$/.test(line)) fence = '';
      continue;
    }
    fence = line.match(/^(?:`{3,}|~{3,})/)?.[0] || '';
    if (/^[-*+]\s+\[[ xX]\]\s+\S/.test(line)) return lines.slice(i).join('\n').trim();
  }
  return '';
}

// The returned listener belongs to this request. A failed or interrupted stream
// cannot publish a partial proposal, even if another chat is now on screen.
export function preparePlanRequest(form, planning, approval) {
  const sid = form.get('session');
  const workspace = form.get('workspace') || '';
  if (form.get('incognito') === 'true') markPrivatePlan(sid);
  if (approval) {
    if (!approvalMatches(sid, approval, workspace)) {
      throw new Error('The workspace or checklist changed. Request a new plan here before approving.');
    }
    form.set('approved_plan', approval.plan);
  } else if (planning) {
    form.set('plan_mode', 'true');
    const turn = beginProposal(sid, workspace);
    let answer = '';
    let generated = false;
    let rejectedWorkspace = false;
    return event => {
      if (event === '[DONE]') {
        if (generated && !rejectedWorkspace) saveChecklist(sid, turn, proposedChecklist(answer));
      } else if (event.type === 'plan_generated') generated = true;
      else if (event.type === 'workspace_rejected') rejectedWorkspace = true;
      else if (['agent_step', 'teacher_takeover', 'escalation_failed'].includes(event.type)) {
        generated = false;
        answer = '';
      }
      else if (event.delta && !event.thinking) answer += event.delta;
    };
  }
  return null;
}
