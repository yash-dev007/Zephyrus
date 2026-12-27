import pytest

from tests.uncategorized.test_slash_composer_browser import ComposerFixture, run_browser_checks


class WipeFixture(ComposerFixture):
    custom_checks = """<output id="test-result"></output>
<script type="module">
const result = document.querySelector('#test-result');
try {
  const {default: sm} = await import('/static/js/sessions.js');
  const {default: ui} = await import('/static/js/ui.js');
  const admin = await import('/static/js/admin.js');
  window.sessionModule = sm;
  ui.styledConfirm = async () => true;
  const rows = [{id: 'old', name: 'Deleted chat', message_count: 1}];
  let fail = true, release;
  const originalFetch = window.fetch;
  window.fetch = async (url, opts) => {
    if (String(url).endsWith('/api/sessions')) {
      if (!fail) await new Promise(resolve => { release = resolve; });
      return Response.json(rows);
    }
    if (String(url).startsWith('/api/admin/wipe/')) {
      if (fail || url.endsWith('/notes')) return Response.json({}, {status: 500});
      return Response.json({status: 'deleted', count: 1});
    }
    return originalFetch(url, opts);
  };
  admin._initData();
  window.requestAnimationFrame = fn => setTimeout(fn, 1);
  window.cancelAnimationFrame = clearTimeout;
  const settle = () => new Promise(resolve => setTimeout(resolve, 30));
  const row = () => document.querySelector('#session-list [data-session-id="old"]');
  async function wipe(kind) {
    const button = document.querySelector('[data-wipe-kind="' + kind + '"]');
    button.click();
    await settle();
    if (button.disabled) throw Error('Wipe did not finish');
  }
  for (const kind of ['chats', '__all__']) {
    fail = true;
    sm.setCurrentSessionId('old');
    await sm.loadSessions();
    const chat = document.querySelector('#chat-history');
    chat.textContent = 'Old message';
    await settle();
    if (!row()) throw Error('Missing initial chat');
    await wipe(kind);
    if (!row() || !sm.getCurrentSessionId() || chat.textContent !== 'Old message')
      throw Error('Failed wipe cleared chat');
    fail = false;
    const stale = sm.loadSessions();
    await settle();
    await wipe(kind);
    release();
    await stale;
    await settle();
    if (row() || sm.getSessions().length || sm.getCurrentSessionId() || chat.textContent.includes('Old message'))
      throw Error('Stale chat after ' + kind);
  }
  result.textContent = 'passed';
} catch (error) { result.textContent = String(error.stack || error); }
</script>"""


@pytest.mark.parametrize("width", [375, 1366])
def test_chat_wipe_updates_sidebar(tmp_path, width):
    run_browser_checks(tmp_path, fixture=WipeFixture, width=width)
