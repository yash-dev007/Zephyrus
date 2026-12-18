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
    Storage: {get: () => 'previous', set() {}}, KEYS: {},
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
    {ticket: 'abc'}, {state: 'switching'}, null,
    {state: 'selected', path: '/workspace', label: 'My project'},
  ]);
  await context.openWorkspaceBrowser();
  assert.equal(context.getWorkspace(), '/workspace');
  assert.equal(name.textContent, 'My project');
  assert.match(messages.at(-1), /My project/);
});

test('Windows cancellation leaves the original project active', async () => {
  const {context} = picker([{ticket: 'abc'}, {state: 'cancelled'}]);
  await context.openWorkspaceBrowser();
  assert.equal(context.getWorkspace(), 'previous');
});
