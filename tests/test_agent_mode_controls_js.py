"""Check the submitted tool flags in the same event as the mode change."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node.js")
def test_mode_switch_synchronizes_permissions_before_submit():
    app = (Path(__file__).resolve().parents[1] / "static/app.js").read_text(encoding="utf-8")
    start = app.index("  function loadToggleState()")
    end = app.index("  const SPLASH_COUNT_KEY", start)
    harness = """
        const assert = require('node:assert/strict');
        const window = {}, elements = {};
        const prefs = {mode: 'chat'};
        const Storage = {
          loadToggleState: () => ({...prefs}),
          saveToggleState: state => Object.assign(prefs, state)
        };
        function el(id) {
          return elements[id] ??= {
            style: {}, classList: {toggle() {}}, closest() {return null},
            setAttribute(k, v) {this[k] = v},
            addEventListener(k, fn) {this[k] = fn}
          };
        }
        const workspaceModule = {applyMode() {}};
        function check(tool, enabled) {
          assert.equal(el(tool + '-toggle').checked, enabled);
          assert.equal(el(tool + '-toggle-btn')['aria-pressed'], String(enabled));
        }
    """
    assertions = """
        el('mode-agent-btn').click();
        check('bash', true);
        check('web', true);
        el('mode-chat-btn').click();
        check('bash', false);
        check('web', false);
        prefs.bash_agent = false;
        el('mode-agent-btn').click();
        check('bash', false);
        prefs.bash_agent = true;
        window._userPrivileges = {can_use_bash: false};
        el('mode-agent-btn').click();
        check('bash', false);
        assert.equal(el('bash-toggle-btn').style.display, 'none');
        prefs.web_chat = true;
        el('incognito-toggle').checked = true;
        el('mode-chat-btn').click();
        check('web', false);
        assert.equal(prefs.web_chat, true);
    """
    subprocess.run(["node", "-"], input=harness + app[start:end] + assertions,
                   encoding="utf-8", check=True, timeout=10)
