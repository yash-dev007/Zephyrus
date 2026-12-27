"""Open the actual application toolbar in a disposable Chromium profile."""
import pytest

from tests.uncategorized.test_slash_composer_browser import ComposerFixture, run_browser_checks


@pytest.mark.parametrize("width", [1366, 1920])
def test_changes_drawer(tmp_path, width):
    class Fixture(ComposerFixture):
        def do_GET(self):
            if self.path != "/screen":
                return super().do_GET()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(f'<output id="test-result"></output><iframe src="/" width="{width}" height="760"></iframe>'.encode())

        custom_checks = r"""<output id="test-result"></output>
<script type="module">
const result = parent.document.querySelector('#test-result');
const check = (ok, name) => { if (!ok) throw Error(name); };
const find = async selector => {
  for (let i = 0; i < 80; i++) {
    const el = document.querySelector(selector);
    if (el && el.offsetWidth) return el;
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  throw Error('Missing ' + selector);
};
try {
  const original = window.fetch;
  window.fetch = (url, options) => {
    if (!String(url).endsWith('/api/workspace/git')) return original(url, options);
    const q = JSON.parse(options.body);
    if (q.action === 'create') return Promise.resolve(Response.json({path:'/linked',branch:q.branch}));
    if (q.file_id === 0) return Promise.resolve(Response.json({patch:'+<script id="injected">'}));
    return Promise.resolve(Response.json({branch:'main', head:'abc', revision:'rev', original:'/demo',
      linked:q.path==='/linked', trees:[], can_create:q.path==='/demo', plus:3, minus:1, count:1,
      files:[{name:'readme.txt',kind:'Edited',preview:true,plus:3,minus:1}]}));
  };
  const ws = await import('/static/js/workspace.js');
  await import('/static/js/topbar.js');
  (await import('/static/js/workbench.js')).initWorkbench(ws);
  ws.setWorkspace('/demo');
  const toggle = await find('#project-changes');
  check(toggle.getBoundingClientRect().right <= innerWidth, 'toolbar overflow');
  const input = document.querySelector('#message');
  input.focus();
  const tool = () => window.dispatchEvent(new CustomEvent('zephyrus:workspace-tool', {detail:{workspace:'/demo'}}));
  window.dispatchEvent(new CustomEvent('zephyrus:chat-busy-change', {detail:{active:true}}));
  check(document.querySelector('#git-panel').hidden, 'opened before send validation');
  const send = () => window.dispatchEvent(new CustomEvent('zephyrus:chat-busy-change', {detail:{active:true, streaming:true}}));
  send();
  const row = await find('.git-row');
  check(row.textContent.includes('main') && row.textContent.includes('+3'), 'summary');
  const panel = document.querySelector('#git-panel');
  check(document.activeElement===input && !document.querySelector('dialog[open]'), 'stole focus');
  const bounds = panel.getBoundingClientRect();
  check(bounds.top >= toggle.getBoundingClientRect().bottom && bounds.right <= innerWidth + 1, 'panel placement');
  const composer = document.querySelector('.chat-input-bar').getBoundingClientRect();
  check(bounds.left >= composer.right - 1 || bounds.bottom <= composer.top, 'panel covers input');
  window.dispatchEvent(new CustomEvent('zephyrus:chat-busy-change', {detail:{active:false}}));
  (await find('.git-row:not([aria-expanded])')).click();
  const preview = await find('.git-content pre');
  check(preview.textContent.includes('<script') && !preview.querySelector('script'), 'unsafe preview');
  input.focus();
  input.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  check(!panel.hidden && toggle.getAttribute('aria-expanded')==='true', 'unexpected dismissal');
  toggle.click();
  send();
  tool();
  check(panel.hidden, 'manual hide overridden');
  window.dispatchEvent(new CustomEvent('zephyrus:chat-busy-change', {detail:{active:false}}));
  toggle.click();
  await find('#git-panel .git-row');
  (await find('#topbar-project-btn')).click();
  (await find('dialog .git-content > div button')).click();
  (await find('.git-primary')).click();
  await new Promise(resolve => setTimeout(resolve, 100));
  check(ws.getWorkspace()==='/linked','activation');
  check(ws.getWorkspaceLabel().startsWith('codex/'), 'branch label');
  (await find('#topbar-project-btn')).click();
  (await find('dialog .git-content > div button')).click();
  await new Promise(resolve => setTimeout(resolve, 100));
  check(ws.getWorkspace()==='/demo','return');
  const renderer = await import('/static/js/chatRenderer.js');
  const history = document.querySelector('#chat-history');
  window.sessionModule = {getCurrentSessionId: () => 'fixture'};
  const api = window.fetch;
  window.fetch = (url,opts) => String(url).endsWith('/background-jobs')
    ? Promise.resolve(Response.json([{id:'job',status:'running'}])) : api(url,opts);
  const posted = document.createElement('div');
  posted.className = 'msg-user';
  posted.append(renderer.buildAttachCards(['one','two'].map(id => ({id,name:id+'.png',mime:'image/png'}))));
  history.append(posted);
  const toolCall = (tool, command='', extra={}) => {
    const el = document.createElement('div');
    el.className='agent-thread-node';
    renderer.default.recordToolSource(el, {tool,command,...extra});
    history.append(el);
  };
  toolCall('mcp__codegraph__context');
  toolCall('mcp__codegraph__context');
  toolCall('mcp__codegraph__explore');
  toolCall('skill', JSON.stringify({action:'load',name:'review'}));
  toolCall('skill', JSON.stringify({action:'search',name:'unused'}));
  toolCall('bash','',{bg_job_id:'job'});
  await find('.chat-sources .sources-all');
  await find('.chat-sources section .source-row');
  check(panel.querySelectorAll('.source-row img').length===2, 'attachment thumbnails');
  check(panel.querySelectorAll('.source-row').length===5, 'deduplicate tools and skip search');
  panel.querySelector('.sources-all').click();
  check(panel.textContent.includes('context 2 times') && panel.textContent.includes('explore once'), 'MCP counts');
  check(panel.textContent.includes('review') && !panel.textContent.includes('unused'), 'skill usage');
  check(panel.textContent.includes('Attached to this conversation'), 'file details');
  for (const row of panel.querySelectorAll('.source-row')) {
    check(row.scrollHeight <= row.clientHeight + 1, 'source details overflow');
  }
  panel.querySelector('.sources-back').click();
  history.replaceChildren();
  await new Promise(resolve => setTimeout(resolve, 100));
  check(!panel.querySelector('.source-row'), 'stale sources after session change');
  const ui = await import('/static/js/ui.js');
  const chat = document.querySelector('#chat-container');
  chat.classList.remove('welcome-active');
  ui.bindTranscriptScroll();
  const jump = document.querySelector('#scroll-bottom-btn');
  check(jump.tabIndex === -1, 'jump available without scrollable chat');
  const longMessage = document.createElement('div');
  longMessage.style.minHeight = '2000px';
  history.append(longMessage);
  ui.scrollHistoryInstant();
  history.dispatchEvent(new Event('scroll'));
  history.scrollTop = 0;
  history.dispatchEvent(new Event('scroll'));
  await find('#scroll-bottom-btn.show');
  const edge = chat.classList.contains('git-wide') ? panel.getBoundingClientRect().left : chat.getBoundingClientRect().right;
  check(Math.abs(edge - jump.getBoundingClientRect().right - 12) < 1, 'jump misaligned with Changes');
  check(getComputedStyle(history).scrollbarWidth !== 'none', 'scrollbar hidden with Changes open');
  if (chat.classList.contains('git-wide')) {
    check(Math.abs(history.getBoundingClientRect().right - edge) < 1, 'chat scrollbar away from divider');
  }
  toggle.click();
  check(getComputedStyle(history).scrollbarWidth === 'none', 'scrollbar visible with Changes closed');
  check(jump.getClientRects().length && jump.tabIndex === 0, 'jump unavailable with Changes closed');
  const messageEdge = history.getBoundingClientRect().right - parseFloat(getComputedStyle(history).paddingRight);
  check(Math.abs(messageEdge - jump.getBoundingClientRect().right) < 1, 'jump outside chat column with Changes closed');
  jump.click();
  check(history.scrollHeight - history.scrollTop - history.clientHeight <= 2, 'jump failed with Changes closed');
  history.dispatchEvent(new Event('scroll'));
  history.scrollTop = 0;
  history.dispatchEvent(new Event('scroll'));
  toggle.click();
  jump.click();
  check(history.scrollHeight - history.scrollTop - history.clientHeight <= 2 && jump.tabIndex === -1, 'jump missed latest message');
  const activity = document.querySelector('#topbar-activity-btn');
  const changesWidth = panel.offsetWidth;
  activity.click();
  const sidebar = await find('#activity-panel');
  check(panel.hidden && sidebar.offsetWidth === changesWidth, 'Activity must use the Changes slot');
  check(!document.querySelector('dialog[open]') && !input.closest('[inert]'), 'Activity blocked chat');
  check(sidebar.contains(document.activeElement), 'Activity did not receive focus');
  document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape', bubbles:true}));
  check(sidebar.hidden && document.activeElement === activity && activity.getAttribute('aria-expanded') === 'false',
    'Escape did not close Activity and restore focus');
  activity.click();
  send();
  check(panel.hidden && !sidebar.hidden, 'stream displaced Activity');
  toggle.click();
  check(!panel.hidden && sidebar.hidden, 'Changes did not replace Activity');
  activity.click();
  sidebar.querySelector('.workbench-close').click();
  check(sidebar.hidden && !chat.classList.contains('review-open'), 'sidebar left space behind');
  result.textContent='passed';
} catch (e) { result.textContent=String(e.stack || e); }
</script>"""

    run_browser_checks(tmp_path, path="/screen", fixture=Fixture)

def test_pasted_and_restored_sources(tmp_path):
    class Fixture(ComposerFixture):
        custom_checks = r"""<output id="test-result"></output>
<script type="module">
const result = document.querySelector('#test-result');
async function until(check, message) {
  for (let n=0; n<60; n++) {
    if (check()) return;
    await new Promise(resolve => setTimeout(resolve, 40));
  }
  throw Error(message);
}
try {
  await import('/static/app.js');
  await import('/static/js/topbar.js');
  const {addMessage} = await import('/static/js/chatRenderer.js');
  document.querySelector('#app-loader')?.remove();
  const data = new DataTransfer();
  const png = await new Promise(resolve => document.createElement('canvas').toBlob(resolve));
  for (const name of ['first.png','second.png']) data.items.add(new File([png],name,{type:'image/png'}));
  window.dispatchEvent(new ClipboardEvent('paste',{clipboardData:data}));
  const panel = document.querySelector('#git-panel');
  await until(()=>{
    document.querySelector('.attach-crop-overlay [data-action="original"]')?.click();
    return !panel.hidden && panel.querySelectorAll('.source-row img').length===2;
  },'two pasted images');
  panel.querySelector('.sources-all').click();
  await until(()=>panel.textContent.includes('Ready to send'),'draft label');
  panel.querySelector('.sources-back').click();
  (await import('/static/js/fileHandler.js')).clearPending();
  await until(()=>!panel.querySelector('.source-row img'), 'removed attachments');
  const log = document.querySelector('#chat-history');
  log.replaceChildren();
  addMessage('user','/reviewer',null,{invoked_skill:'reviewer',_fromHistory:true});
  addMessage('assistant','Complete','Model',{_fromHistory:true,tool_events:[
    {tool:'mcp__codegraph__explore',command:'{}',exit_code:0,round:1},
    {tool:'skill',command:'{"action":"load","name":"style-check"}',exit_code:0,round:1}
  ]});
  await until(()=>['reviewer','codegraph','style-check'].every(s=>panel.textContent.includes(s)),'restored sources');
  log.replaceChildren();
  const steps = ['read_file','edit_file','bash','bash','read_file'];
  addMessage('assistant','Done','Model',{_fromHistory:true,
    round_texts:['<think>Read first</think>','<think>Update</think>','','','Checking again','Done'],
    tool_events:steps.map((tool,i)=>({tool,round:i+1,command:'sample.py',exit_code:i===2?1:0,output:'result'}))});
  const summary=log.querySelector('.step-summary');
  if (!summary?.textContent.includes('2 commands') || !summary.textContent.includes('1 failed') ||
      log.querySelectorAll('.step-folded').length!==4 || log.querySelectorAll('.msg-ai').length!==2)
    throw Error('group crossed a reply or missed a reasoning-only round');
  summary.click();
  const first=log.querySelector('.step-member');
  first.querySelector('.agent-thread-header').click();
  if (!first.querySelector('.agent-thread-content .thinking-section') ||
      !first.classList.contains('open') || log.querySelector('.step-folded')) throw Error('step details unavailable');
  summary.click();
  if (summary.getAttribute('aria-expanded')!=='false') throw Error('collapse failed');
  result.textContent='passed';
} catch(e) { result.textContent=String(e.stack || e); }
</script>"""

    run_browser_checks(tmp_path, fixture=Fixture)
