"""Check actual toast hit testing and dismissal in the browser."""
from tests.test_slash_composer_browser import ComposerFixture, run_browser_checks


class ToastFixture(ComposerFixture):
    custom_checks = """<output id="test-result"></output>
<script type="module">
const result = document.querySelector('#test-result');
try {
  await import('/static/app.js');
  document.querySelector('#app-loader')?.remove();
  const {showToast, showError} = await import('/static/js/ui.js');
  const el = document.querySelector('#toast');
  el.style.transitionDuration = '0s';
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  function check(ok, label) { if (!ok) throw Error(label); }
  function hits(node) {
    const r = node.getBoundingClientRect();
    return el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
  }
  function hidden() {
    check(!el.classList.contains('show') && !hits(el), 'hidden overlay blocked clicks');
    for (const button of el.querySelectorAll('button')) {
      button.focus();
      check(!hits(button) && document.activeElement !== button, 'hidden button interactive');
    }
  }
  let calls = 0;
  const action = {action:'Undo', onAction() { calls++; }};
  for (const show of [() => showToast('Copied'), () => showError('Failed'),
                      () => showToast('Archived', action)]) {
    show();
    const close = el.querySelector('.toast-close-btn');
    check(hits(close) && close.getAttribute('aria-label').includes('Dismiss'), 'dismiss unreachable');
    close.click();
    hidden();
  }
  check(!calls, 'dismiss triggered Undo');
  showToast('Archived', action);
  const undo = el.querySelector('.toast-action');
  check(hits(undo), 'Undo unreachable');
  undo.click();
  check(calls === 1, 'Undo failed');
  hidden();
  showToast('Archived', {...action, duration: 200});
  const button = el.querySelector('.toast-action');
  button.focus();
  check(document.activeElement === button, 'Undo did not receive focus');
  await wait(300);
  check(document.activeElement === button, 'Focus moved to ' + document.activeElement.id);
  check(el.classList.contains('show'), 'expired during keyboard navigation');
  button.blur();
  await wait(300);
  hidden();
  showToast('Archived', action);
  showToast('Copied', 100);
  check(!el.querySelector('.toast-action'), 'stale action');
  await wait(220);
  hidden();
  function touch(type, clientX) {
    const event = new Event(type);
    event.touches = [{clientX}];
    el.dispatchEvent(event);
  }
  showToast('First');
  touch('touchstart', 50);
  touch('touchmove', 150);
  touch('touchend', 150);
  hidden();
  showError('x'.repeat(200));
  await wait(300);
  check(el.classList.contains('show') && el.scrollWidth <= el.clientWidth, 'replacement lost or overflowing');
  result.textContent = 'passed';
} catch (error) { result.textContent = String(error.stack || error); }
</script>"""


def test_toast_dismissal(tmp_path):
    run_browser_checks(tmp_path, fixture=ToastFixture)
