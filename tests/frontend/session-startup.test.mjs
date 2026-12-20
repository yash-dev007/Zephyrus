import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../../static/js/sessions.js', import.meta.url), 'utf8');
const loadSource = source.match(/export async function loadSessions\(\) \{[\s\S]*?\n\}/)[0].replace('export ', '');
const createSource = source.match(/export function createDirectChat\([^\n]+\{[\s\S]*?\n\}/)[0].replace('export ', '');

function harness({ hash = '', current = null, pending = null, defaultModel = true } = {}) {
  const selected = [], created = [], errors = [];
  const storage = new Map([['lastSessionId', 'old'], ['zephyrus-session-active', '1']]);
  const sessions = [{ id: 'old', model: 'model', message_count: 12 }];
  const element = { classList: { add() {}, remove() {} }, focus() {} };
  const context = vm.createContext({
    console, _loadSessionsPromise: null, _sessionsInitialized: false,
    _sessionNavToken: 0, _suppressNextSessionLoading: false,
    _pendingChat: pending, _autoCreateInProgress: false, currentSessionId: current,
    sessions: [], API_BASE: '',
    window: { location: { hash, pathname: '/' }, innerWidth: 1000, chatModule: { showWelcomeScreen() {} } },
    history: { replaceState() {} },
    document: { getElementById: () => element, querySelectorAll: () => [] },
    Storage: { get: key => storage.get(key), remove: key => storage.delete(key) },
    sessionStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) },
    uiModule: { el: () => element, showError: error => errors.push(error) },
    _cleanupIncognitoSessions: async () => {}, _normalizeSessionsList: value => value,
    _clearPeekState: () => {}, _checkPeekCleanup: () => {},
    renderSessionList() {}, updateModelPicker() {},
    fetch: async url => ({
      ok: true,
      status: 200,
      json: async () => url.endsWith('/api/sessions') ? sessions : defaultModel ? { endpoint_url: 'http://model', model: 'model' } : {},
    }),
    selectSession: async id => { selected.push(id); context.currentSessionId = id; },
  });
  vm.runInContext(createSource + '\n' + loadSource, context);
  const createDirectChat = context.createDirectChat;
  context.createDirectChat = (...args) => { created.push(args); return createDirectChat(...args); };
  return { context, selected, created, errors, load: () => context.loadSessions() };
}

test('fresh launch ignores a saved conversation and prepares a new draft even in a reused tab', async () => {
  const h = harness();
  await h.load();
  assert.deepEqual(h.errors, []);
  assert.deepEqual(h.selected, []);
  assert.equal(h.created.length, 1);
  await h.load();
  assert.equal(h.created.length, 1, 'background refresh must preserve the draft');
});

test('fresh launch without a default model stays on the welcome screen', async () => {
  const h = harness({ defaultModel: false });
  await h.load();
  assert.deepEqual(h.errors, []);
  assert.deepEqual(h.selected, []);
  assert.deepEqual(h.created, []);
});

test('an explicit conversation link opens its history', async () => {
  const h = harness({ hash: '#old' });
  await h.load();
  assert.deepEqual(h.errors, []);
  assert.deepEqual(h.selected, ['old']);
  assert.deepEqual(h.created, []);
});

test('history refresh preserves an active conversation or a pending draft', async () => {
  for (const options of [{ current: 'old' }, { pending: { model: 'model' } }]) {
    const h = harness(options);
    await h.load();
    assert.deepEqual(h.errors, []);
    assert.deepEqual(h.selected, []);
    assert.deepEqual(h.created, []);
  }
});

test('a non-chat deep link does not restore the previous conversation', async () => {
  const h = harness({ hash: '#document-test' });
  await h.load();
  assert.deepEqual(h.errors, []);
  assert.deepEqual(h.selected, []);
  assert.deepEqual(h.created, [], 'new-chat preparation must not clear the resource link');
});

test('choosing history during default-model lookup wins over startup', async () => {
  const h = harness();
  const fetch = h.context.fetch;
  h.context.fetch = async url => {
    if (url.endsWith('/api/default-chat')) h.context.currentSessionId = 'old';
    return fetch(url);
  };
  await h.load();
  assert.deepEqual(h.errors, []);
  assert.deepEqual(h.created, []);
  assert.equal(h.context.currentSessionId, 'old');
});


function agentDraft(pending) {
  const { context } = harness({ pending });
  const requests = [];
  Object.assign(context, {
    FormData, draftScope: {}, getWorkspace: () => '/projects/first task',
    loadSessions: async () => {}, Storage: { set() {} },
    fetch: async (url, options) => {
      requests.push({ url, body: options?.body });
      return { ok: true, json: async () => url.endsWith('/default-chat')
        ? { endpoint_url: 'http://default', model: 'fallback' } : { id: 'created' } };
    },
  });
  for (const name of ['materializePendingSession', 'ensureAgentSession']) {
    const start = source.indexOf('export async function ' + name + '(');
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2).replace('export ', ''), context);
  }
  return { context, requests };
}

test('an agent can start a draft with its selected workspace without a chat message', async () => {
  const { context, requests } = agentDraft({ url: 'http://selected', modelId: 'chosen' });
  const draft = context.draftScope;
  assert.equal(await context.ensureAgentSession(), 'created');
  assert.equal(draft.sessionId, 'created');
  assert.equal(requests[0].body.get('workspace'), '/projects/first task');
  assert.equal(requests[0].body.get('model'), 'chosen');
  assert.equal(await context.ensureAgentSession(), 'created');
  assert.deepEqual(requests.map(r => r.url), ['/api/session']);
});

test('first agent uses default model only for an unconfigured draft', async () => {
  const { context, requests } = agentDraft(null);
  assert.equal(await context.ensureAgentSession(), 'created');
  assert.deepEqual(requests.map(r => r.url), ['/api/default-chat', '/api/session']);
  assert.equal(requests[1].body.get('model'), 'fallback');
});

test('switching chats during model lookup cancels the pending agent start', async () => {
  const { context, requests } = agentDraft(null);
  const starting = context.ensureAgentSession();
  context.currentSessionId = 'different';
  assert.equal(await starting, null);
  assert.equal(requests.length, 1);
});
