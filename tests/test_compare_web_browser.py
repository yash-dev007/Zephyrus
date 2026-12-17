"""Compare agents must opt into web search separately from the normal composer."""
from tests.test_slash_composer_browser import ComposerFixture, run_browser_checks


class CompareWebFixture(ComposerFixture):
    custom_checks = r"""<output id="test-result"></output>
<script type="module">
const result = document.querySelector('#test-result');
try {
  await import('/static/app.js');
  const {default: state} = await import('/static/js/compare/state.js');
  const {streamToPane} = await import('/static/js/compare/stream.js');
  const {disableToolToggles, restoreToolToggles} = await import('/static/js/compare/selector.js');
  const web = document.getElementById('web-toggle');
  web.checked = true;
  disableToolToggles();
  const toggle = document.createElement('input');
  toggle.type = 'checkbox';
  toggle.id = 'compare-web-toggle';
  document.body.appendChild(toggle);
  const requests = [];
  const original = window.fetch;
  window.fetch = async (url, init) => {
    if (!String(url).endsWith('/api/chat_stream')) return original(url, init);
    requests.push(Object.fromEntries(init.body));
    return new Response('data: {"delta":"Done"}\n\ndata: [DONE]\n\n');
  };
  async function send(mode, opts = {}) {
    state._compareMode = mode;
    const bubble = document.createElement('div');
    bubble.innerHTML = '<div class="body"></div>';
    await streamToPane(0, 'fixture', 'Latest news', bubble, {skipBadge: true, ...opts});
    return requests.at(-1);
  }
  if ((await send('agent')).allow_web_search !== 'false') throw Error('default agent opt-in');
  toggle.checked = true;
  if ((await send('agent')).allow_web_search !== 'true') throw Error('retry lost consent');
  if ((await send('agent', {allowWeb:false})).allow_web_search !== 'false') throw Error('pane drift');
  const chat = await send('chat');
  if (chat.use_web || chat.allow_web_search || chat.mode !== 'chat') throw Error('chat leaked opt-in');
  if ((await send('research')).use_research !== 'true') throw Error('research disabled');
  restoreToolToggles();
  if (!web.checked || requests.length !== 5) throw Error('composer state or request count');
  result.textContent = 'passed';
} catch (e) { result.textContent = String(e.stack || e); }
</script>"""


def test_compare_web_consent(tmp_path):
    run_browser_checks(tmp_path, fixture=CompareWebFixture)
