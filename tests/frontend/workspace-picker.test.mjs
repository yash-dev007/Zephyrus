import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../../static/js/workspace.js', import.meta.url), 'utf8')
  .replace(/^import .*;$/gm, '').replace(/^export default .*;$/gm, '').replace(/^export /gm, '');

function picker(states) {
  const name = {};
  const messages = [];
  const context = vm.createContext({
    window: {location: {origin: 'http://localhost:7000'}},
    document: {getElementById: id => id === 'workspace-indicator-name' ? name : null},
    Storage: {
      _store: {},
      get(k, f) { return k === undefined ? 'previous' : (this._store[k] ?? f); },
      set(k, v) { this._store[k] = v; },
      remove(k) { delete this._store[k]; },
      getJSON(k, f) { return this._store[k] == null ? f : JSON.parse(this._store[k]); },
      setJSON(k, v) { this._store[k] = JSON.stringify(v); },
    }, KEYS: {},
    uiModule: {showToast: text => messages.push(text), showError: assert.fail},
    AbortSignal, setTimeout: fn => fn(),
    fetch: async () => {
      const value = states.shift();
      if (value === null) throw Error('restart');
      assert.ok(value);
      return {ok: true, json: async () => value};
    },
  });
  vm.runInContext(source, context);
  return {context, name, messages};
}

test('Windows selection survives connection loss during Compose restart', async () => {
  const {context, name, messages} = picker([
    {}, {ticket: 'abc'}, {state: 'switching'}, null,
    {state: 'selected', path: '/workspace', label: 'My project'},
  ]);
  await context.openWorkspaceBrowser();
  assert.equal(context.getWorkspace(), '/workspace');
  assert.equal(name.textContent, 'My project');
  assert.match(messages.at(-1), /My project/);
});

test('Windows cancellation leaves the original project active', async () => {
  const {context} = picker([{}, {ticket: 'abc'}, {state: 'cancelled'}]);
  await context.openWorkspaceBrowser();
  assert.equal(context.getWorkspace(), 'previous');
});

function folderBrowser() {
  const {context} = picker([]);
  const handlers = {};
  const row = {
    dataset: {path: encodeURIComponent('/project/a b')},
    addEventListener(type, fn) { handlers[type] = fn; },
  };
  const body = {querySelectorAll: () => [row]};
  const note = {};
  const timers = new Set();
  const opened = [], selected = [];
  context.uiModule.esc = s => s;
  context.setTimeout = fn => { timers.add(fn); return fn; };
  context.clearTimeout = fn => timers.delete(fn);
  context.modal = {
    style: {},
    querySelector: id => ({'#workspace-body': body, '.workspace-note': note})[id],
  };
  vm.runInContext('_modal = modal', context);
  context._navigate = path => opened.push(path);
  context._useFolder = async path => { selected.push(path); return true; };
  context._render({dirs: [{name: 'a b', path: '/project/a b'}]});
  return {handlers, opened, selected, context, body, flush: () => {
    for (const fn of timers) fn();
    timers.clear();
  }};
}

test('double-click selects the original row before any navigation', async () => {
  const {handlers, opened, selected, flush} = folderBrowser();
  handlers.click();
  handlers.click();
  await handlers.dblclick();
  flush();
  assert.deepEqual(opened, []);
  assert.deepEqual(selected, ['/project/a b']);
});

test('single click opens once and closing cancels pending navigation', () => {
  const {handlers, opened, context, flush} = folderBrowser();
  handlers.click();
  assert.deepEqual(opened, []);
  flush();
  assert.deepEqual(opened, ['/project/a b']);
  handlers.click();
  context.closeWorkspaceBrowser();
  flush();
  assert.equal(opened.length, 1);
});

test('Docker browser fallback does not prescribe starting a Windows helper', () => {
  const {context, body} = folderBrowser();
  context._render({dirs: [], docker_workspace: true, selectable: true});
  assert.doesNotMatch(body.innerHTML, /Start Workspace Picker/);
});

test('recently used folders are remembered once, newest first', async () => {
  const {context} = picker([]);
  context.setWorkspace('D:/Projects/demo');
  context.setWorkspace('D:/Projects/other');
  context.setWorkspace('D:/Projects/demo');
  assert.deepEqual(context._getRecents(), ['D:/Projects/demo', 'D:/Projects/other']);
  // The Docker mount alias is not a real path and must never become a recent.
  context.setWorkspace('/workspace');
  assert.deepEqual(context._getRecents(), ['D:/Projects/demo', 'D:/Projects/other']);
});

test('workspace label never renders the bare Docker alias', async () => {
  const {context} = picker([]);
  assert.equal(context.getWorkspaceLabel(''), 'Select workspace');
  assert.equal(context.getWorkspaceLabel('/workspace'), 'Select workspace');
  assert.equal(context.getWorkspaceLabel('D:/Projects/demo'), 'demo');
  assert.equal(context.getWorkspaceLabel('D:\\Projects\\demo'), 'demo');
});

test('breadcrumb trail builds clickable prefixes', async () => {
  const {context} = picker([]);
  const paths = p => JSON.stringify(context._crumbTrail(p).map(c => c.path));
  assert.equal(paths('C:\\Users\\yash\\proj'),
    JSON.stringify(['C:\\', 'C:\\Users', 'C:\\Users\\yash', 'C:\\Users\\yash\\proj']));
  assert.equal(paths('/home/yash/proj'),
    JSON.stringify(['/home', '/home/yash', '/home/yash/proj']));
  assert.equal(paths('/workspace'), '[]');
});
