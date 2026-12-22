"""Exercise QA workflows against local fixtures without touching the user's data."""
import pytest

from tests.test_slash_composer_browser import ComposerFixture, run_browser_checks


@pytest.mark.parametrize("size", ["390,844", "1366,860"])
def test_edit_and_notification_workflows(tmp_path, size):
    class Fixture(ComposerFixture):
        def do_GET(self):
            if self.path != "/screen":
                return super().do_GET()
            width, height = size.split(",")
            page = (f'<output id="test-result"></output>'
                    f'<iframe src="/" width="{width}" height="{height}"></iframe>')
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(page.encode())


        custom_checks = r"""<output id="test-result"></output>
<script type="module">
const result = parent.document.querySelector('#test-result');
const check = (value, message) => { if (!value) throw Error(message); };
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const find = async selector => {
  for (let i = 0; i < 60; i++) {
    const el = document.querySelector(selector);
    if (el) return el;
    await wait(25);
  }
  throw Error(selector + ' missing');
};
try {
  check(innerWidth === Number(frameElement.width), 'unexpected viewport width');
  const task = {id:'local', task_type:'action', action:'run_local', prompt:'echo test',
                name:'Test', status:'active', trigger_type:'schedule', schedule:'daily'};
  const original = window.fetch;
  const tokenUpdates = [];
  const replies = [null, {success:true, message:'Already exists'}, {success:true}];
  let saved, retry;
  window.fetch = async (url, options) => {
    const path = new URL(url, location.href).pathname;
    if (path === '/api/tokens') return Response.json(options?.method === 'POST'
      ? {id:'3', token:'fixture'}
      : ['Codex', 'Claude'].map((agent, i) => ({
          id:String(i+1), name:agent+' Agent', scopes:['chat', 'todos:read', 'memory:write']
        })));
    if (path.startsWith('/api/tokens/') && options?.method === 'PATCH') {
      tokenUpdates.push({path, ...JSON.parse(options.body)});
      return Response.json({ok:true});
    }
    if (path === '/api/research/library') return Response.json({research:[
      {id:'report', status:'incomplete', query:'Under 500 words', source_count:4, rounds:8}
    ]});
    if (path === '/api/research/start') {
      retry = JSON.parse(options.body);
      return Response.json({detail:'Fixture stopped before provider call'}, {status:503});
    }
    if (path === '/api/tasks') return Response.json({tasks:[task]});
    if (path === '/api/tasks/meta/actions') return Response.json({actions:[{name:'tidy_sessions'}]});
    if (path === '/api/tasks/local' && options.method === 'PUT') {
      saved = JSON.parse(options.body);
      return Response.json({ok:true});
    }
    if (path === '/api/contacts/config') return Response.json({});
    if (path === '/api/contacts/list') return Response.json({count:1, contacts:[]});
    if (path === '/api/contacts/add') {
      const reply = replies.shift();
      if (!reply) throw TypeError('Offline');
      return Response.json(reply);
    }
    if (path === '/api/workspace/browse') return Response.json({
      path:'/workspace', docker_workspace:true, selectable:true, dirs:[], label:'Example'
    });
    if (path === '/api/workspace/vet') return Response.json({ok:true, path:'/workspace'});
    return original(url, options);
  };
  await import('/static/app.js');
  await import('/static/js/a11y.js');
  document.querySelector('#app-loader')?.remove();
  const {openTasks, closeTasks} = await import('/static/js/tasks.js');
  openTasks();
  (await find('.task-detail-edit-btn')).click();
  await find('#task-form-action option[value="run_local"]');
  check((await find('#task-form-action')).value === 'run_local', 'action changed');
  (await find('#task-form-save')).click();
  await wait(100);
  check(saved?.action === task.action && (saved.prompt ?? task.prompt) === task.prompt, 'wrong task payload');
  closeTasks();
  const settings = (await import('/static/js/settings.js')).default;
  await settings.open('services');
  const modelType = await find('#adm-epLocalType');
  const urlField = await find('#adm-epLocalUrl');
  const typeRect = modelType.getBoundingClientRect();
  const urlRect = urlField.getBoundingClientRect();
  check(typeRect.height > 0 && typeRect.height === urlRect.height && typeRect.top === urlRect.top, 'model type misaligned');
  if (CSS.supports('appearance: base-select') && CSS.supports('selector(select::picker(select))')) {
    check(getComputedStyle(modelType).alignItems === 'center', 'model type label not centered');
    check(getComputedStyle(modelType, '::picker(select)').appearance === 'base-select', 'unstyled model picker');
  }
  (await find('[data-settings-tab="integrations"]')).click();
  await settings.initUnifiedIntegrations();
  const addIntegration = await find('#unified-intg-add-btn');
  addIntegration.click();
  const menu = await find('.uf-add-menu');
  const panels = await find('.settings-panels');
  check(menu.getBoundingClientRect().right <= panels.getBoundingClientRect().right, 'integration menu clipped');
  addIntegration.click();
  check(!menu.isConnected && addIntegration.getAttribute('aria-expanded') === 'false', 'integration menu stayed open');
  for (const [kind, id] of [['codex', 1], ['claude', 2]]) {
    (await find('.intg-card[data-intg-type="'+kind+'"]')).click();
    await find('#uf-codex-existing-rename[data-token-id="'+id+'"]');
    const save = await find('#uf-codex-save');
    check(getComputedStyle(save).display === 'none', kind+' edit exposes Save');
    save.click();
    check(!tokenUpdates.length, kind+' edit overwrote permissions');
    (await find('#uf-codex-cancel')).click();
  }
  addIntegration.click();
  (await find('.uf-type-option[data-value="codex"]')).click();
  await find('#unified-intg-form:not(:has(#uf-codex-existing-rename)) #uf-codex-create-btn');
  const save = await find('#uf-codex-save');
  check(getComputedStyle(save).display === 'none', 'Save visible before creation');
  save.click();
  check(!tokenUpdates.length, 'new form updated previous token');
  (await find('#uf-codex-create-btn')).click();
  await find('#uf-codex-inline-scopes .uf-codex-scope');
  check(save.getClientRects().length, 'Save hidden after creation');
  save.click();
  check(tokenUpdates.length === 1 && tokenUpdates[0].path === '/api/tokens/3'
        && tokenUpdates[0].scopes.includes('todos:read'), 'wrong token or permissions');
  await wait(400);
  (await find('.intg-card[data-intg-type="contacts"]')).click();
  await find('#cm-list');
  check(!addIntegration.getClientRects().length, 'add action visible while editing contacts');
  check(panels.scrollWidth <= panels.clientWidth, 'contacts overflow');
  for (let i = 0; i < 60 && (await find('#cm-list')).textContent.includes('Loading'); i++) await wait(25);
  (await find('#cm-add-toggle')).click();
  const email = await find('#cm-add-email');
  email.value = 'test@example.org';
  for (const expected of ['connection', 'already exists', '']) {
    (await find('#cm-add-save')).click();
    await wait(50);
    check(email.value === (expected ? 'test@example.org' : ''), 'lost contact draft');
    check((await find('#toast')).textContent.includes(expected), 'contact feedback ' + expected + ': ' + document.querySelector('#toast').textContent);
  }
  const {showToast} = await import('/static/js/ui.js');
  let calls = 0;
  showToast('Archived', {action:'Undo', duration:200, onAction(){calls++;}});
  const undo = await find('#toast .toast-action');
  undo.focus();
  await wait(310);
  check(document.activeElement === undo && undo.getBoundingClientRect().width, 'modal stole focus');
  for (const shiftKey of [false, true]) {
    document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key:'Tab', shiftKey, bubbles:true}));
    check(document.activeElement.matches(shiftKey ? '.toast-action' : '.toast-close-btn'), 'modal tab order');
  }
  undo.click();
  check(calls === 1, 'Undo action count');
  settings.close();
  const workspace = await import('/static/js/workspace.js');
  await workspace.openWorkspaceBrowser();
  check(!(await find('#workspace-switch')).hidden, 'missing folder switch');
  (await find('#workspace-use')).click();
  await wait(50);
  check(workspace.getWorkspace() === '/workspace', 'mount not selected');
  const panel = await import('/static/js/research/panel.js');
  panel.openPanel();
  const button = await find('.research-job-card.incomplete [data-action="continue"]');
  check(button.textContent.includes('Retry (1 round)'), 'missing retry label');
  button.click();
  await wait(50);
  check(retry?.max_rounds === 1 && retry.query === 'Under 500 words', 'retry lost word or round limit');
  result.textContent = 'passed';
} catch (error) { result.textContent = String(error.stack || error); }
</script>"""

    run_browser_checks(tmp_path, path="/screen", fixture=Fixture)
