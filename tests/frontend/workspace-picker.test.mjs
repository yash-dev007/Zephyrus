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

test('folders open immediately without selecting, even on repeated clicks', () => {
  const {context} = picker([]);
  const opened = [];
  const row = {
    dataset: {path: encodeURIComponent('/project/a b')},
    addEventListener(type, fn) { this[type] = fn; },
  };
  context.uiModule.esc = s => s;
  context.modal = {querySelector: () => ({querySelectorAll: () => [row]})};
  vm.runInContext('_modal = modal', context);
  context._navigate = path => opened.push(path);
  context._render({path: '/project', dirs: [{name: 'a b', path: '/project/a b'}]});
  row.click();
  assert.deepEqual(opened, ['/project/a b']);
  assert.equal(row.dblclick, undefined);
  assert.equal(context.getWorkspace(), 'previous');
});

test('closing while validation is pending keeps the original workspace', async () => {
  const {context} = picker([{ok:true, path:'/new'}]);
  context.modal = {style: {}, querySelector: () => ({value: '/new'})};
  vm.runInContext('_modal = modal', context);
  const pending = context._useFolder();
  context.closeWorkspaceBrowser();
  await pending;
  assert.equal(context.getWorkspace(), 'previous');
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
  assert.equal(context.getWorkspaceLabel('/workspace'), 'Mounted folder');
  assert.equal(context.getWorkspaceLabel('D:/Projects/demo'), 'demo');
  assert.equal(context.getWorkspaceLabel('D:\\Projects\\demo'), 'demo');
});
