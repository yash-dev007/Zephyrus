"""Exercise the actual ES modules with a local HTTP fixture and isolated Chromium."""
import os
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import shutil
import subprocess
from threading import Thread

import pytest


CHECKS = """<output id="test-result"></output>
<script type="module">
const result = document.querySelector('#test-result');
try {
  await import('/static/app.js');
  const field = document.querySelector('#message');
  let submits = 0;
  document.querySelector('#chat-form').addEventListener('submit', () => submits++);
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const until = async (fn, message) => {
    for (let i = 0; i < 60; i++) { if (fn()) return; await pause(25); }
    throw Error(message);
  };
  function type(value) {
    field.value = value;
    field.dispatchEvent(new Event('input', {bubbles: true}));
  }
  function key(key) {
    field.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}));
  }
  function check(value, message) { if (!value) throw Error(message); }
  await until(() => field._slashAcWired, 'composer did not initialize');
  type('/har');
  const popup = document.querySelector('#slash-autocomplete');
  check(popup?.offsetWidth > 0 && popup.textContent.includes('/harness'), 'missing suggestion');
  key('Enter');
  const history = document.querySelector('#chat-history');
  await until(() => history.textContent.includes('admin access required'), 'Enter did not run /harness');
  check(submits === 1 && field.value === '', 'command submission count or composer reset');
  check(history.textContent.includes('2 available'), 'lost catalog on partial failure');
  type('/chats');
  key('ArrowDown');
  const selected = popup.querySelector('[aria-selected="true"]').dataset.token;
  key('Tab');
  check(selected.startsWith('/chats ') && field.value === selected + ' ' && submits === 1, 'group selection');
  type('/har');
  key('Escape');
  check(popup.style.display === 'none', 'escape did not dismiss');
  type('/fixture');
  check(popup.textContent.includes('/fixture-skill'), 'missing skill suggestion');
  type('/skill use har');
  check(popup.textContent.includes('/skill use harness'), 'missing colliding skill');
  await pause(320);
  const priorHistory = history.textContent;
  type('/ski');
  key('Enter');
  await until(() => document.querySelector('.skill-picker'), 'missing skill picker');
  const picker = document.querySelector('.skill-picker');
  const anchor = document.querySelector('.chat-input-bar').getBoundingClientRect();
  const bounds = picker.getBoundingClientRect();
  check(bounds.bottom <= anchor.top || bounds.top >= anchor.bottom, 'picker overlaps message bar');
  picker.style.maxWidth = '260px';
  check(picker.querySelectorAll('.skill-picker-row').length === 2 && !picker.closest('pre'), 'catalog layout');
  check(picker.scrollWidth <= picker.clientWidth + 1, 'skill picker overflows horizontally');
  check(getComputedStyle(picker).backgroundColor === 'rgb(0, 0, 0)', 'skill picker surface');
  check([...picker.querySelectorAll('.skill-picker-row')].every(row => row.offsetHeight >= 44 && row.scrollHeight <= row.clientHeight + 1),
        'skill row clips its contents');
  const search = picker.querySelector('input');
  search.value = 'fixture';
  search.dispatchEvent(new Event('input'));
  check(picker.querySelectorAll('.skill-picker-row').length === 1, 'skill search');
  search.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true}));
  check(!picker.isConnected && priorHistory === history.textContent, 'skill picker leaked into history');
  check(field.value === '/fixture-skill ' && document.activeElement === field, 'skill selection');
  await pause(320);
  type('/skills list');
  key('Enter');
  await until(() => document.querySelector('.skill-picker'), 'legacy list alias');
  document.querySelector('.skill-picker input').dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}));
  check(!document.querySelector('.skill-picker') && document.activeElement === field, 'Escape did not restore composer');
  check(priorHistory === history.textContent, 'browsing skills changed history');
  type('/fixture');
  key('Enter');
  check(field.value === '/fixture-skill ', 'skill autocomplete must wait for a request');
  check(submits === 3, 'duplicate or missing command submission');
  await pause(320);
  type('/skill search fixture');
  key('Enter');
  await until(() => document.querySelector('.skill-picker input')?.value === 'fixture', 'search popup');
  check(document.querySelectorAll('.skill-picker-row').length === 1, 'search did not filter');
  field.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true}));
  check(!document.querySelector('.skill-picker') && history.textContent === priorHistory, 'outside dismissal');
  await pause(320);
  type('/mcp');
  key('Enter');
  await until(() => document.querySelectorAll('.mcp-server-row').length === 2, 'MCP popup');
  const mcp = document.querySelector('.mcp-popup');
  check(mcp.getAttribute('role') === 'dialog' && !history.contains(mcp), 'MCP dialog in transcript');
  check(mcp.textContent.includes('Built-in: Browser') && mcp.textContent.includes('31 tools') &&
    mcp.textContent.includes('1/2 connected') && mcp.textContent.includes('Disabled'), 'MCP inventory');
  check(field.value === '' && history.textContent === priorHistory, 'MCP command echoed');
  mcp.querySelector('.skill-dismiss').click();
  check(!mcp.isConnected && document.activeElement === field, 'MCP did not restore composer');
  result.textContent = 'passed';
} catch (error) { result.textContent = String(error.stack || error); }
</script>"""


PLAN_CHECKS = r"""<output id="test-result"></output>
<script type="module">
const result = document.querySelector('#test-result');
try {
  await import('/static/app.js');
  const { default: sessions } = await import('/static/js/sessions.js');
  const { handleChatSubmit } = await import('/static/js/chat.js');
  const requests = [];
  let shellRequests = 0;
  const slashHistory = [];
  const checklist = '- [ ] Inspect the change\n- [ ] Run tests';
  const originalFetch = window.fetch;
  window.fetch = async (url, options) => {
    const path = new URL(url, location.href).pathname;
    if (path === '/api/shell/exec') shellRequests++;
    if (path === '/api/workspace/git') {
      return Response.json({branch:'main', original:'/demo', plus:0, minus:0, count:0, files:[]});
    }
    if (path.endsWith('/message') && options?.method === 'POST') {
      slashHistory.push(JSON.parse(options.body));
    }
    if (path === '/api/skills/fixture-skill/invoke') {
      return Response.json({message: 'Prepared fixture procedure'});
    }
    if (path === '/api/session' && options?.method === 'POST') {
      return Response.json({id: 'proposal-chat'});
    }
    if (path === '/api/chat_stream') {
      const fields = Object.fromEntries(options.body);
      requests.push(fields);
      if (fields.workspace === '/missing') {
        return Response.json({detail: 'This workspace is unavailable.'}, {status: 409});
      }
      const delta = fields.plan_mode ? 'Proposed changes\n' + checklist : 'Done.';
      return new Response('data: ' + JSON.stringify({delta}) + '\n\n' +
                          (fields.plan_mode ? 'data: {"type":"plan_generated"}\n\n' : '') + 'data: [DONE]\n\n',
                          {headers: {'Content-Type': 'text/event-stream'}});
    }
    if (options?.method === 'POST') return Response.json({});
    return originalFetch(url, options);
  };
  function check(value, message) { if (!value) throw Error(message); }
  const field = document.querySelector('#message');
  async function submit(text) {
    field.value = text;
    await handleChatSubmit(new Event('submit'));
  }
  sessions.createDirectChat('http://fixture.test', 'fixture-model', 'fixture');
  await submit('/plan on');
  await submit('Propose a change');
  check(requests[0]?.plan_mode === 'true' && requests[0].mode === 'agent', 'missing planning request');
  await submit('/plan status');
  check(document.querySelector('#chat-history').lastElementChild.textContent.includes(checklist),
        'completed checklist missing from status');
  await submit('/plan approve');
  check(requests[1]?.approved_plan === checklist && !requests[1].plan_mode, 'approval request mismatch');
  check(requests[1].session === 'proposal-chat' && requests[1].use_research === 'false', 'approval target');
  check(!document.querySelector('#chat-history').textContent.includes('Execute the approved plan above'),
        'composed approval prompt leaked into the transcript');
  await submit('Next message');
  check(requests.length === 3 && !requests[2].approved_plan && !requests[2].plan_mode, 'approval reused');
  for (const [alias, target] of [['!rm', '/chats delete'], ['!mv', '/chats rename']]) {
    await submit(alias + ' --help');
    check(document.querySelector('#chat-history').lastElementChild.textContent.includes(target), alias);
  }
  check(shellRequests === 0, 'legacy chat alias went to the shell');
  const { setWorkspace } = await import('/static/js/workspace.js');
  setWorkspace('/fixture');
  for (const command of ['/review', '/init']) {
    document.getElementById('research-toggle').checked = true;
    await submit(command);
    const request = requests.at(-1);
    check(request.display_command === command, 'missing saved command text');
    check(request.mode === 'agent' && request.use_research === 'false' && request.workspace === '/fixture',
          command + ' sent in the wrong mode');
  }
  await submit('/fixture-skill summarize this note');
  check(requests.length === 6, 'composed requests missing or duplicated');
  check(requests.at(-1).invoked_skill === 'fixture-skill', 'missing skill receipt');
  check(requests.at(-1).mode === 'agent' && requests.at(-1).display_command === '/fixture-skill summarize this note',
        'explicit skill was not submitted as one agent request');
  check(!slashHistory.some(row => row.role === 'user' &&
          requests.some(turn => turn.display_command === row.content)), 'duplicate persisted command');
  document.querySelector('#research-toggle').checked = false;
  const web = document.querySelector('#web-toggle');
  web.checked = false;
  await submit('/search hummingbirds');
  check(requests.at(-1).allow_web_search === 'true' && requests.at(-1).message === 'Search the web for hummingbirds',
        'one-shot search missing');
  check(!web.checked, 'search command left web enabled');
  await import('/static/js/topbar.js');
  const ws = await import('/static/js/workspace.js');
  ws.setWorkspace('/demo');
  document.getElementById('mode-chat-btn').click();
  const changes = document.querySelector('#git-panel');
  await submit('');
  check(changes.hidden, 'empty send opened Changes');
  await submit('Hi');
  check(requests.at(-1).mode === 'chat' && !('workspace' in requests.at(-1)),
        'plain chat submitted the selected folder');
  check(ws.getWorkspace() === '/demo', 'chat cleared the selected folder');
  check(!changes.hidden, 'ordinary message did not open Changes');
  document.querySelector('#project-changes').click();
  check(requests.at(-1).allow_web_search === 'false', 'search leaked to following turn');
  web.checked = true;
  await submit('Hello');
  check(changes.hidden, 'another message reopened manually hidden Changes');
  check(requests.at(-1).allow_web_search === 'true' && !requests.at(-1).use_web, 'toggle forced pre-search');
  check(!document.querySelector('#chat-history').textContent.includes('Prepared fixture procedure'),
        'prepared skill prompt leaked into the transcript');
  document.getElementById('mode-agent-btn').click();
  ws.setWorkspace('/missing');
  await submit('Check this folder');
  const transcript = document.querySelector('#chat-history').textContent;
  check(transcript.includes('This workspace is unavailable.') && !transcript.includes('"detail"'),
        'workspace error missing or rendered as JSON');
  check(!document.querySelector('#chat-history').textContent.includes('Inspect the repository read-only first'),
        'composed /init prompt leaked into the transcript');
  result.textContent = 'passed';
} catch (error) { result.textContent = String(error.stack || error); }
</script>"""


SKILL_CHECKS = r"""<output id="test-result"></output>
<script type="module">
import '/static/app.js';
import '/static/js/skills.js';
import sessions from '/static/js/sessions.js';
import { handleChatSubmit } from '/static/js/chat.js';
const result = document.querySelector('#test-result');
const el = selector => document.querySelector(selector);
const rows = [];
const sent = [];
let invoked;
const original = window.fetch;
window.fetch = async (url, options = {}) => {
  const path = new URL(url, location.href).pathname;
  if (path === '/api/session' && options.method === 'POST') return Response.json({id:'skill-session'});
  if (path === '/api/skills/harness/invoke') {
    invoked = JSON.parse(options.body).request;
    return Response.json({message: 'Prepared skill instructions'});
  }
  if (path === '/api/chat_stream') {
    sent.push(Object.fromEntries(options.body));
    return new Response('data: {"delta":"Done"}\n\ndata: [DONE]\n\n',
                        {headers: {'Content-Type': 'text/event-stream'}});
  }
  if (path === '/api/skills') return Response.json({skills: rows});
  if (path === '/api/skills/add') {
    const skill = JSON.parse(options.body);
    rows.push(skill);
    return Response.json({skill});
  }
  if (path === '/api/skills/harness/markdown') return Response.json({markdown: 'Review decisions'});
  if (path === '/api/skills/harness' && options.method === 'PUT') {
    rows[0].status = JSON.parse(options.body).status;
    return Response.json({ok: true});
  }
  if (path === '/api/skills/slash-catalog') {
    return Response.json({skills: rows.filter(s => s.status === 'published')});
  }
  return original(url, options);
};
async function waitFor(fn, reason) {
  for (let i = 0; i < 80; i++) {
    if (fn()) return;
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  throw Error(reason);
}
try {
  await waitFor(() => document.readyState === 'complete', 'startup');
  sessions.createDirectChat('http://fixture.test', 'fixture-model', 'fixture');
  el('#overflow-plus-btn').click();
  if (!el('#overflow-skills-btn').offsetWidth) throw Error('missing Skills in More tools');
  el('#overflow-skills-btn').click();
  await waitFor(() => el('.skill-picker .skill-manage'), 'temporary picker');
  el('.skill-manage').click();
  await waitFor(() => el('.skill-notice button'), 'empty state');
  const modal = el('.memory-modal-content');
  modal.style.setProperty('width', '320px', 'important');
  const checkWidth = selector => {
    const node = el(selector);
    if (!node.clientWidth || node.scrollWidth > node.clientWidth + 1)
      throw Error(selector + ' overflow ' + node.scrollWidth + '/' + node.clientWidth);
  };
  checkWidth('[data-memory-panel="skills"] .memory-toolbar-row');
  el('#skills-new').click();
  checkWidth('#skill-create');
  if (document.activeElement !== el('#new-skill-title')) throw Error('missing name focus');
  el('#new-skill-title').value = 'harness';
  el('#new-skill-problem').value = 'Summarize a meeting';
  el('#new-skill-solution').value = '1. List decisions\n2. List owners';
  el('#add-skill-btn').click();
  await waitFor(() => el('.skill-card.doclib-card-expanded'), 'draft review');
  if (!el('.skill-use').hidden || rows[0].procedure[1] !== 'List owners' ||
      rows[0].description !== 'Summarize a meeting') throw Error('wrong draft');
  el('[data-act="publish"]').click();
  await waitFor(() => el('.doclib-card-expanded .skill-use:not([hidden])'), 'publish to chat');
  checkWidth('.skill-card-header');
  modal.style.removeProperty('width');
  const card = el('.skill-card');
  const edit = [...card.querySelectorAll('button')].find(button => button.textContent === 'Edit');
  edit.click();
  await waitFor(() => el('.skill-md-editor'), 'editor');
  el('.skill-md-editor').value = 'Unsaved edits';
  card.click();
  el('[data-memory-tab="settings"]').click();
  el('[data-memory-tab="skills"]').click();
  await new Promise(resolve => setTimeout(resolve, 100));
  if (!card.classList.contains('doclib-card-expanded') || el('.skill-md-editor')?.value !== 'Unsaved edits')
    throw Error('lost unsaved edits');
  if (el('[data-act="publish"]').offsetWidth) throw Error('can publish unsaved edits');
  el('[data-act="cancel"]').click();
  if (el('.skill-md-editor') || !el('.skill-md-pre').offsetWidth) throw Error('cancel did not restore preview');
  edit.click();
  await waitFor(() => el('.skill-md-editor'), 'reopen editor');
  edit.click();
  await waitFor(() => !el('.skill-md-editor'), 'save');
  if (el('.doclib-card-expanded')) el('.skill-card-textcol').dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}));
  el('#skills-search').value = 'unmatched';
  el('#skills-search').dispatchEvent(new Event('input'));
  if (el('.skill-notice button').textContent !== 'Clear filters') throw Error('filtered state');
  el('.skill-notice button').click();
  el('#message').value = 'My existing question';
  if (!el('.skill-use').offsetWidth) throw Error('hidden chat action');
  el('.skill-use').click();
  if (el('#message').value !== '/skill use harness My existing question' ||
      document.activeElement !== el('#message')) throw Error('draft or focus lost');
  await handleChatSubmit(new Event('submit'));
  if (invoked !== 'My existing question' || sent.length !== 1 ||
      sent[0].display_command !== '/skill use harness My existing question' ||
      sent[0].mode !== 'agent' || el('#chat-history').textContent.includes('Prepared skill instructions'))
    throw Error('skill submission ' + JSON.stringify({invoked, sent}));
  rows.push({...rows[0], name:'harness-2', status:'draft'});
  el('#tool-memory-btn').click();
  el('[data-memory-tab="skills"]').click();
  await waitFor(() => el('.skill-duplicate-keep'), 'duplicate recommendation');
  el('#skills-select-btn').click();
  el('[data-skill-name="harness"] .skill-select-cb').click();
  if (!el('#skills-bulk-delete-nonpassing').disabled) throw Error('recommended skill queued for cleanup');
  result.textContent = 'passed';
} catch (error) { result.textContent = String(error.stack || error); }
</script>"""


WINDOW_CHECKS = r"""<output id="test-result"></output>
<style>* {animation: none !important; transition: none !important}</style>
<script>Object.defineProperty(navigator, 'maxTouchPoints', {value: 1});</script>
<script type="module">
import '/static/app.js';
const result = document.querySelector('#test-result');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
// Synthetic pointer events have no OS pointer for setPointerCapture.
const mouse = (target, type, x, y) => target.dispatchEvent(new PointerEvent(type.replace('mouse', 'pointer'), {
  pointerId: 1, pointerType: 'mouse', isPrimary: true,
  bubbles:true, cancelable:true, clientX:x, clientY:y, buttons:type === 'mouseup' ? 0 : 1
}));
const failures = [];
try {
  const windows = await import('/static/js/modalManager.js');
  await pause(400);
  document.querySelector('#app-loader')?.remove();
  for (const [tool,id] of Object.entries({
    memory:'memory-modal', calendar:'calendar-modal', cookbook:'cookbook-modal', research:'research-overlay',
    gallery:'gallery-modal', library:'doclib-modal', tasks:'tasks-modal'
  })) {
    document.querySelector('#tool-' + tool + '-btn').click();
    await pause(400);
    const modal = document.getElementById(id);
    const content = modal?.querySelector('.modal-content');
    const header = content?.querySelector('.modal-header, [style*="cursor: move"]');
    if (!header || !content.offsetWidth) {
      failures.push(tool + ' missing ' + [...document.querySelectorAll('.modal:not(.hidden)')].map(m=>m.id));
      continue;
    }
    for (const name of ['Minimize','Close']) {
      const controls = header.querySelectorAll('[data-window-icon="' + name + '"]');
      const button = controls[0];
      if (controls.length !== 1 || !button.getAttribute('aria-label') || !button.querySelector('svg') ||
          button.offsetWidth < 30 || getComputedStyle(button).borderTopWidth !== '0px')
        failures.push(tool + ' ' + name + ' controls ' + controls.length + ' width ' + button?.offsetWidth);
    }
    header.setPointerCapture = () => {};
    const rect = () => content.getBoundingClientRect();
    const before = rect();
    const cx = before.left + before.width / 2, cy = before.top + before.height / 2;
    for (const [ex,ey] of [[before.left+4,cy],[before.right-4,cy],[cx,before.top+4],[cx,before.bottom-4]]) {
      const edge = document.elementFromPoint(ex,ey);
      if (!edge?.closest('.window-resize-grips') || getComputedStyle(edge).touchAction !== 'none')
        failures.push(tool + ' unprotected resize edge at ' + [ex,ey]);
    }
    if (document.elementFromPoint(cx,cy)?.closest('.window-resize-grips'))
      failures.push(tool + ' resize grips block the window body');
    const dx = before.right + 17 <= innerWidth ? 17 : -17;
    const x = Math.round(before.left + before.width/2), y = Math.round(header.getBoundingClientRect().top + 16);
    function check(dx,dy,label) {
      const r = rect();
      if (Math.abs(r.left-before.left-dx) > 1 || Math.abs(r.top-before.top-dy) > 1 ||
          Math.abs(r.width-before.width) > 1 || Math.abs(r.height-before.height) > 1)
        failures.push(tool + ' ' + label + ' ' + [r.left-before.left,r.top-before.top,r.width-before.width,r.height-before.height]);
    }
    for (const [target,cx,cy] of [[content,x,y+70],[header,x,y],[content,before.right-1,y+60]]) {
      mouse(target,'mousedown',cx,cy);
      mouse(document,'mousemove',cx+2,cy+1);
      mouse(document,'mouseup',cx+2,cy+1);
      check(0,0,'click');
    }
    mouse(header,'mousedown',x,y);
    mouse(document,'mousemove',x+dx,y+12);
    mouse(document,'mouseup',x+dx,y+12);
    check(dx,12,'drag');
    mouse(header,'mousedown',x+dx,y+12);
    mouse(document,'mouseup',x+dx,y+12);
    check(dx,12,'second click');
    if (tool === 'memory') {
      if (getComputedStyle(content).backgroundColor !== 'rgb(0, 0, 0)') failures.push('Brain background');
      content.querySelector('[data-memory-tab="settings"]').click();
      const settings = content.querySelector('.brain-settings');
      if (settings.scrollHeight > settings.clientHeight + 1) failures.push('unnecessary desktop scrollbar');
      content.style.height = '310px';
      const tabs = content.querySelector('.memory-tabs');
      const top = tabs.getBoundingClientRect().top;
      settings.scrollTop = settings.scrollHeight;
      if (!settings.scrollTop || tabs.getBoundingClientRect().top !== top ||
          settings.querySelector('#skill-max-input').getBoundingClientRect().bottom > settings.getBoundingClientRect().bottom + 1)
        failures.push('settings scrolling');
      content.querySelector('[data-memory-tab="browse"]').click();
      content.querySelector('.memory-empty button').click();
      if (document.activeElement.id !== 'new-memory-input') failures.push('memory action');
    }
    if (tool === 'research') {
      if (getComputedStyle(content, '::after').backgroundImage !== 'none' ||
          content.style.getPropertyValue('--research-orbit-angle')) failures.push('animated research border');
      const options = content.querySelector('#research-settings-toggle');
      const settings = content.querySelector('#research-settings-body');
      if (settings.offsetWidth || options.getAttribute('aria-expanded') !== 'false') failures.push('research defaults');
      options.click();
      if (!settings.offsetWidth || options.getAttribute('aria-expanded') !== 'true') failures.push('research options');
      options.click();
    }
    if (tool === 'library') {
      content.querySelector('[data-doclib-tab="chats"]').click();
      if (header.querySelector('h4').textContent.trim() !== 'Library') failures.push('library title');
    }
    if (tool === 'tasks') {
      content.querySelector('.tool-empty button').click();
      if (!content.querySelector('.tasks-tab.active[data-tab="new"]')) failures.push('new task');
    }
    header.querySelector('[data-window-icon="Minimize"]').click();
    if (content.offsetWidth) failures.push(tool + ' minimize');
    if (tool === 'research') document.querySelector('#tool-research-btn').click();
    else windows.restore(id);
    if (windows.isMinimized(id) || !content.offsetWidth) failures.push(tool + ' restore');
    header.querySelector('[data-window-icon="Close"]').click();
    await pause(340);
    if (content.isConnected && content.offsetWidth) failures.push(tool + ' close');
  }
  const original = window.fetch;
  let attempts = 0;
  window.addEventListener('error', e => failures.push(e.error?.stack || e.message));
  window.addEventListener('unhandledrejection', e => failures.push(e.reason?.stack || String(e.reason)));
  window.fetch = (url, options) => String(url).endsWith('/api/notes')
    ? Promise.resolve(Response.json(++attempts === 1 ? {} : {notes: []})) : original(url, options);
  document.querySelector('#tool-notes-btn').click();
  await pause(500);
  const retry = document.querySelector('#notes-pane .notes-empty-msg button');
  if (!retry) failures.push('notes retry missing ' + attempts + ' ' + document.querySelector('#notes-pane')?.textContent.trim().slice(-160));
  else {
    retry.click();
    await pause(250);
    if (document.querySelector('#notes-pane .notes-empty-msg')?.textContent !== 'No notes yet.')
      failures.push('notes retry result');
  }
  window.fetch = original;
  result.textContent = failures.join(' | ') || 'passed';
} catch(error) { result.textContent=String(error.stack || error); }
</script>"""


class ComposerServer(ThreadingHTTPServer):
    # The app imports many modules concurrently on a cold start.
    request_queue_size = 64


class ComposerFixture(SimpleHTTPRequestHandler):
    custom_checks = None
    def do_GET(self):
        if self.path in ("/", "/plan-flow", "/skills-flow", "/window-flow"):
            page = (Path(self.directory) / "index.html").read_text(encoding="utf-8")
            page = re.sub(r"<script\b[^>]*>.*?</script>", "", page, flags=re.S)
            page = re.sub(r'<link[^>]*href="https?://[^>]+>', "", page)
            checks = self.custom_checks or {"/plan-flow": PLAN_CHECKS, "/skills-flow": SKILL_CHECKS, "/window-flow": WINDOW_CHECKS}.get(self.path, CHECKS)
            body = page.replace("</body>", checks + "</body>").encode()
            kind = "text/html"
        elif self.path == "/api/skills/slash-catalog":
            body = b'{"skills":[{"name":"fixture-skill","help":"Review the layout and keyboard interactions of the current page.","uses":2},{"name":"harness"}]}'
            kind = "application/json"
        elif self.path == "/api/harness/runtime":
            return self.send_error(403)
        elif self.path == "/api/mcp/servers":
            body = (b'[{"name":"Built-in: Browser","is_builtin":true,"status":"connected","tool_count":31},'
                    b'{"name":"Custom","is_enabled":false,"status":"disconnected"}]')
            kind = "application/json"
        elif self.path.startswith("/api/"):
            body = b'{}'
            kind = "application/json"
        elif self.path.startswith("/static/"):
            self.path = self.path[len("/static"):]
            return super().do_GET()
        else:
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)


@pytest.mark.parametrize("path", ["/", "/plan-flow", "/skills-flow", "/window-flow"], ids=["keyboard-and-catalog", "plan-flow", "skills-flow", "window-flow"])
def test_slash_composer_browser(tmp_path, path):
    run_browser_checks(tmp_path, path)


def run_browser_checks(tmp_path, path="/", fixture=ComposerFixture, width=None):
    browser = os.getenv("CHROMIUM_BINARY") or shutil.which("chromium") or shutil.which("google-chrome")
    if not browser and os.name == "nt":
        edge = Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            browser = str(edge)
    if not browser:
        pytest.skip("Set CHROMIUM_BINARY to run the browser regression")
    static = Path(__file__).resolve().parents[1] / "static"
    with ComposerServer(("127.0.0.1", 0), partial(fixture, directory=static)) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            run = subprocess.run([
                browser, "--headless", "--disable-gpu", "--disable-background-networking",
                *([f"--window-size={width or 1366},860"] if width or path == "/window-flow" else []),
                "--no-first-run", f"--user-data-dir={tmp_path / 'profile'}",
                "--dump-dom", "--virtual-time-budget=12000" if path == "/window-flow" else "--virtual-time-budget=7000", f"http://127.0.0.1:{server.server_port}{path}",
            ], capture_output=True, encoding="utf-8", errors="replace", timeout=45)
            marker = '<output id="test-result">'
            assert marker + "passed</output>" in run.stdout, run.stdout.partition(marker)[2][:900] or run.stderr[-900:]
        finally:
            server.shutdown()
            worker.join()
