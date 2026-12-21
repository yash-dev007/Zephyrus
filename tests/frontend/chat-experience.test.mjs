import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import { splitTableRow } from '../../static/js/markdown/tableRow.js';

function loadFunctions(file, names) {
  const source = readFileSync(new URL('../../static/js/' + file, import.meta.url), 'utf8');
  const context = vm.createContext({});
  for (const name of names) {
    const match = source.match(new RegExp('function ' + name + '\\([^\\n]+\\{[\\s\\S]*?\\n\\}'));
    assert.ok(match, name);
    vm.runInContext(match[0], context);
  }
  return context;
}

const { streamPreview } = loadFunctions('markdown.js', ['protectCode', 'streamPreview']);
const { toolTarget } = loadFunctions('chatRenderer.js', ['toolTarget']);

test('section jumps follow the current answer after a variant replaces its headings', () => {
  const ctx = loadFunctions('chatRenderer.js', ['decorateAnswer']);
  const menu = {
    setAttribute() {},
    replaceChildren(...options) { this.options = options; this.length = options.length; },
  };
  ctx.document = { createElement: () => menu };
  ctx.Option = class { constructor(text) { this.text = text; } };
  ctx.uiModule = { setAutoScroll: enabled => assert.equal(enabled, false) };
  const body = { textContent: 'x'.repeat(900), before() {} };
  let frame;
  ctx.requestAnimationFrame = fn => { frame = fn; };
  const heading = textContent => ({ textContent, isConnected: true, closest: () => null });
  let nodes = ['One', 'Two', 'Three'].map(heading);
  ctx.decorateAnswer({
    classList: { contains: () => true },
    querySelector: selector => selector === '.body' ? body : null,
    querySelectorAll: () => nodes,
  });
  nodes = ['Start', 'Details', 'End'].map(heading);
  menu.onfocus();
  assert.equal(menu.options[2].text, 'Details');
  let jumped = false;
  nodes[1].focus = () => {};
  nodes[1].scrollIntoView = () => { jumped = true; };
  menu.selectedIndex = 2;
  menu.onchange();
  assert.equal(jumped, false);
  frame();
  assert.ok(jumped);
  assert.equal(menu.selectedIndex, 0);
});

test('partial control markers stay out of streaming prose and examples survive', () => {
  for (const marker of ['<think>', '</thinking>', '<tool_call>', '[TOOL_CALL]', '<|channel>thought']) {
    for (let i = 1; i < marker.length; i++) {
      assert.equal(streamPreview('hello ' + marker.slice(0, i)), 'hello ');
    }
  }
  for (const text of ['x < y', 'Inline `<think>`', '~~~html\n<tool_call>example', '2 < 3 and [a link](url)']) {
    assert.equal(streamPreview(text), text);
  }
  assert.equal(streamPreview('Ready. <tool_call>{"name":"bash"'), 'Ready. ');
  assert.equal(streamPreview('Ready. [TOOL_CALL]{"name":'), 'Ready. ');
});

test('tool previews use paths and leave raw commands inside details', () => {
  assert.equal(toolTarget({ tool: 'read_file', command: '{"file_path":"src/a b.js"}' }), 'src/a b.js');
  assert.equal(toolTarget({ tool: 'edit_file', diff: { file: 'a.js' }, command: '{"content":"secret"}' }), 'a.js');
  assert.equal(toolTarget({ tool: 'write_file', command: '{"content":"secret"' }), '');
  assert.equal(toolTarget({ tool: 'bash', command: 'echo secret' }), '');
  assert.equal(toolTarget({ tool: 'web_search', command: 'private search' }), '');
});

test('escaped pipes and empty interior cells keep markdown table columns aligned', () => {
  assert.deepEqual(splitTableRow('| A\\|B | | C |'), ['A|B', '', 'C']);
  assert.deepEqual(splitTableRow('A | B\\|'), ['A', 'B|']);
  assert.deepEqual(splitTableRow('A\\\\| B'), ['A\\\\', 'B']);
});
