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
  type('/ski');
  key('Enter');
  await until(() => history.querySelector('.skill-picker'), 'missing skill picker');
  const picker = history.querySelector('.skill-picker');
  picker.style.maxWidth = '260px';
  check(picker.querySelectorAll('button').length === 2 && !picker.closest('pre'), 'catalog layout');
  check(picker.scrollWidth <= picker.clientWidth + 1, 'skill picker overflows horizontally');
  check(getComputedStyle(picker).backgroundColor === 'rgb(0, 0, 0)', 'skill picker surface');
  check([...picker.querySelectorAll('button')].every(row => row.offsetHeight >= 44 && row.scrollHeight <= row.clientHeight + 1),
        'skill row clips its contents');
  const search = picker.querySelector('input');
  search.value = 'fixture';
  search.dispatchEvent(new Event('input'));
  check(picker.querySelectorAll('button').length === 1, 'skill search');
  search.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', bubbles:true}));
  check(field.value === '/fixture-skill ' && document.activeElement === field, 'skill selection');
  await pause(320);
  type('/skills list');
  key('Enter');
  await until(() => history.querySelectorAll('.skill-picker').length === 2, 'legacy list alias');
  check(submits === 3, 'duplicate or missing command submission');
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
  const { default: compare } = await import('/static/js/compare/index.js');
  const requests = [];
  let shellRequests = 0;
  const slashHistory = [];
  const checklist = '- [ ] Inspect the change\n- [ ] Run tests';
  const originalFetch = window.fetch;
  window.fetch = async (url, options) => {
    const path = new URL(url, location.href).pathname;
    if (path === '/api/shell/exec') shellRequests++;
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
  check(await compare.toggleMode() === false && !compare.isActive(), 'compare opened while planning');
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
  localStorage.setItem('zephyrus-workspace', '/fixture');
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
  check(requests.at(-1).mode === 'agent' && requests.at(-1).display_command === '/fixture-skill summarize this note',
        'explicit skill was not submitted as one agent request');
  check(!slashHistory.some(row => row.role === 'user' &&
          requests.some(turn => turn.display_command === row.content)), 'duplicate persisted command');
  check(!document.querySelector('#chat-history').textContent.includes('Prepared fixture procedure'),
        'prepared skill prompt leaked into the transcript');
  check(!document.querySelector('#chat-history').textContent.includes('Inspect the repository read-only first'),
        'composed /init prompt leaked into the transcript');
  result.textContent = 'passed';
} catch (error) { result.textContent = String(error.stack || error); }
</script>"""


class ComposerFixture(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/plan-flow"):
            page = (Path(self.directory) / "index.html").read_text(encoding="utf-8")
            page = re.sub(r"<script\b[^>]*>.*?</script>", "", page, flags=re.S)
            page = re.sub(r'<link[^>]*href="https?://[^>]+>', "", page)
            checks = PLAN_CHECKS if self.path == "/plan-flow" else CHECKS
            body = page.replace("</body>", checks + "</body>").encode()
            kind = "text/html"
        elif self.path == "/api/skills/slash-catalog":
            body = b'{"skills":[{"name":"fixture-skill","help":"Review the layout and keyboard interactions of the current page.","uses":2},{"name":"harness"}]}'
            kind = "application/json"
        elif self.path == "/api/harness/runtime":
            return self.send_error(403)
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


@pytest.mark.parametrize("path", ["/", "/plan-flow"], ids=["keyboard-and-catalog", "plan-flow"])
def test_slash_composer_browser(tmp_path, path):
    browser = os.getenv("CHROMIUM_BINARY") or shutil.which("chromium") or shutil.which("google-chrome")
    if not browser and os.name == "nt":
        edge = Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            browser = str(edge)
    if not browser:
        pytest.skip("Set CHROMIUM_BINARY to run the browser regression")
    static = Path(__file__).resolve().parents[1] / "static"
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(ComposerFixture, directory=static)) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            run = subprocess.run([
                browser, "--headless", "--disable-gpu", "--disable-background-networking",
                "--no-first-run", f"--user-data-dir={tmp_path / 'profile'}",
                "--dump-dom", "--virtual-time-budget=7000", f"http://127.0.0.1:{server.server_port}{path}",
            ], capture_output=True, encoding="utf-8", errors="replace", timeout=45)
            marker = '<output id="test-result">'
            assert marker + "passed</output>" in run.stdout, run.stdout.partition(marker)[2][:900] or run.stderr[-900:]
        finally:
            server.shutdown()
            worker.join()
