import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

import * as plans from '../../static/js/planState.js';

const slash = readFileSync(new URL('../../static/js/slashCommands.js', import.meta.url), 'utf8');
const handler = name => slash.match(new RegExp(`(?:async )?function ${name}\\([^\\n]+\\{[\\s\\S]*?\\n\\}`))[0];

function chat(scope) {
  const replies = [];
  const ctx = {
    ...plans, sessionModule: { getChatScope: () => scope },
    _ensureAgentMode() {}, slashReply: text => replies.push(text), typewriterReply() {},
  };
  vm.runInNewContext(handler('_cmdPlan') + '\n' + handler('_composeAgentPrompt'), ctx);
  return {
    replies,
    plan: sub => ctx._cmdPlan([sub], { sid: typeof scope === 'string' ? scope : null, esc: s => s }),
    request(submission) {
      const fd = new FormData();
      fd.set('session', scope);
      const capture = plans.preparePlanRequest(fd, plans.planModeOn(scope), submission?.approval);
      return { fd, capture };
    },
  };
}

test.beforeEach(() => {
  const values = new Map();
  globalThis.localStorage = {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
});

test('a completed Markdown proposal is approved only on its originating submission', async () => {
  const a = chat('a'), b = chat('b'), draft = chat({});
  await a.plan('on');
  await b.plan('on');
  const { fd, capture } = a.request();
  assert.equal(fd.get('plan_mode'), 'true');
  capture({ delta: '- [ ] earlier round' });
  capture({ type: 'agent_step' });
  capture({ delta: '- [ ] internal reasoning', thinking: true });
  capture({ delta: 'Proposed changes\n- [ ] inspect\n' });
  capture({ delta: '- [ ] test' });
  assert.equal(await a.plan('approve'), true);
  capture({ type: 'plan_generated' });
  capture('[DONE]');
  const execution = await a.plan('approve');
  assert.ok(execution.agentPrompt);
  await b.plan('status');
  await draft.plan('status');
  assert.doesNotMatch(b.replies.at(-1) + draft.replies.at(-1), /inspect/);
  assert.equal(await draft.plan('approve'), true);
  assert.throws(() => b.request(execution), /checklist changed/);
  assert.equal(b.request().fd.has('approved_plan'), false);
  const approved = a.request(execution).fd;
  assert.equal(approved.get('approved_plan'), '- [ ] inspect\n- [ ] test');
  assert.equal(approved.has('plan_mode'), false);
  await a.plan('off');
  assert.equal(a.request().fd.has('approved_plan'), false);
  assert.equal(b.request().fd.get('plan_mode'), 'true');
});

test('replaced, cleared and incomplete proposals cannot supply a checklist', async () => {
  const a = chat('a');
  await a.plan('on');
  const first = a.request().capture;
  first({ delta: '- [ ] obsolete' });
  const second = a.request().capture;
  first('[DONE]');
  second({ delta: 'I need more details.' });
  second('[DONE]');
  assert.equal(plans.storedPlan('a'), null);
  const third = a.request().capture;
  third({ delta: '- [ ] cleared' });
  await a.plan('clear');
  third('[DONE]');
  assert.equal(plans.storedPlan('a'), null);
});

test('pending chats have independent planning state before the first send', async () => {
  const first = {}, second = {};
  await chat(first).plan('on');
  assert.equal(plans.planModeOn(first), true);
  assert.equal(plans.planModeOn(second), false);
  assert.equal(plans.storedPlan(first), null);
});

test('private checklists stay in this tab and disappear with the session', () => {
  const fd = new FormData();
  fd.set('session', 'private');
  fd.set('incognito', 'true');
  const capture = plans.preparePlanRequest(fd, true, null);
  capture({ delta: '- [ ] Private task' });
  capture({ type: 'plan_generated' });
  capture('[DONE]');
  assert.equal(plans.storedPlan('private').plan, '- [ ] Private task');
  assert.equal(localStorage.getItem('chat-plan:private'), null);
  plans.discardPrivatePlan('private');
  capture('[DONE]');
  assert.equal(plans.storedPlan('private'), null);
});

test('storage failure keeps planning active for the next submission', () => {
  localStorage.setItem = () => { throw new Error('quota'); };
  plans.setPlanMode('quota', true);
  assert.equal(chat('quota').request().fd.get('plan_mode'), 'true');
});

test('approval needs successful generation and the same workspace', () => {
  const fd = new FormData();
  fd.set('session', 'project');
  fd.set('workspace', '/one');
  const failed = plans.preparePlanRequest(fd, true, null);
  failed({ delta: '- [ ] Partial' });
  failed('[DONE]');
  assert.equal(plans.storedPlan('project'), null);

  const finished = plans.preparePlanRequest(fd, true, null);
  finished({ delta: '- [ ] Finished plan' });
  finished({ type: 'plan_generated' });
  finished('[DONE]');
  const approval = plans.storedPlan('project');
  fd.set('workspace', '/two');
  assert.throws(() => plans.preparePlanRequest(fd, false, approval), /workspace/);
});

test('a later storage read error keeps an acknowledged plan active', () => {
  plans.setPlanMode('access', true);
  localStorage.getItem = () => { throw new Error('access denied'); };
  assert.equal(plans.planModeOn('access'), true);
});
