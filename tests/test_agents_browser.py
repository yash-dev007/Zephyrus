"""Browser smoke test for the Agent Control Center.

Runs the real ES modules in headless Chromium against a local fixture API.
Skips when no Chromium binary is available (the current CI host has none).
"""

import json
import os
import re
import shutil
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

AGENT = {
    "agent_id": "a1",
    "task_id": "research",
    "parent_agent_id": "orchestrator",
    "trace_id": "trace-1",
    "name": "Research Agent",
    "role": "research",
    "task": "Research authentication strategies",
    "status": "running",
    "model": "fixture-model",
    "model_used": "fixture-model",
    "token_usage": {"input_tokens": 800, "output_tokens": 200},
    "token_units": 1200,
    "max_tokens": 24000,
    "max_rounds": 6,
    "max_tool_calls": 12,
    "max_seconds": 180,
    "duration_seconds": 12.4,
    "depends_on": [],
    "waiting_on": [],
    "sandbox_provider": "docker",
    "sandbox_id": "zephyrus-sandbox-fixture",
    "sandbox_status": "running",
    "sandbox_workspace": "/tmp/fixture",
    "sandbox_limits": {"memory_mb": 512, "cpus": 1, "pids": 128, "disk_mb": 512, "network": "none"},
    "integration_status": "not_applicable",
    "approvals": [],
    "logs": [{"at": 1, "kind": "status", "text": "running"}],
    "messages": [{"sender": "orchestrator", "recipient": "a1", "task_id": "research", "type": "task_assigned", "timestamp": 1, "payload": "Research authentication strategies", "correlation_id": ""}],
    "tool_calls": [],
    "findings": [],
    "files_modified": [],
    "claimed_files": [],
    "recommendations": [],
    "errors": [],
    "blockers": [],
    "remaining_work": [],
    "artifacts": {},
    "validation": {},
    "cost_usd": 0.01,
}

PLAN = {
    "plan_id": "plan-1",
    "session_id": "fixture-session",
    "owner": "alice",
    "title": "Authentication plan",
    "status": "proposed",
    "created_at": 1,
    "updated_at": 1,
    "tasks": [
        {"id": "research", "title": "Research auth", "role": "research", "task": "Research", "depends_on": [], "status": "pending", "agent_id": ""},
        {"id": "backend", "title": "Backend auth", "role": "backend", "task": "Implement", "depends_on": ["research"], "status": "pending", "agent_id": ""},
    ],
}

CHECKS = r"""<output id="test-result"></output>
<script type="module">
const result = document.querySelector('#test-result');
try {
  await import('/static/app.js');
  const sessions = (await import('/static/js/sessions.js')).default;
  const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
  const until = async (fn, message) => {
    for (let i = 0; i < 120; i++) { if (fn()) return; await pause(25); }
    throw Error(message);
  };
  const check = (value, message) => { if (!value) throw Error(message); };
  sessions.setCurrentSessionId('fixture-session');
  await until(() => document.querySelector('#rail-agents'), 'agents rail missing');
  document.querySelector('#rail-agents').click();
  await until(() => document.querySelector('#agents-modal'), 'agents panel did not open');
  await until(() => document.querySelector('.agents-exec-row'), 'no agent row');
  document.querySelector('.agents-exec-row').click();
  await until(() => document.querySelector('.agents-inspector-content'), 'empty inspector');
  [...document.querySelectorAll('.agents-nav-btn')].find(b => b.textContent.includes('Plan & tasks')).click();
  await until(() => document.querySelector('#agents-graph g'), 'task graph missing');
  await until(() => document.querySelector('.agents-plan-card'), 'plan card missing');
  check(document.querySelector('.agents-nav'), 'navigation missing');
  check(document.querySelector('.agents-inspector'), 'inspector missing');
  document.querySelector('#agents-spawn-btn').click();
  check(!document.querySelector('#agents-spawn-modal').classList.contains('hidden'), 'spawn modal did not open');
  result.textContent = 'passed';
} catch (error) { result.textContent = String(error.stack || error); }
</script>"""


class AgentsFixture(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path in ("/", "/agents-flow"):
            page = (Path(self.directory) / "index.html").read_text(encoding="utf-8")
            page = re.sub(r"<script\b[^>]*>.*?</script>", "", page, flags=re.S)
            page = re.sub(r'<link[^>]*href="https?://[^>]+>', "", page)
            body = page.replace("</body>", CHECKS + "</body>").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/auth/features":
            return self._json({"subagents": True, "web_search": True, "deep_research": True})
        if self.path == "/api/auth/settings":
            return self._json({})
        if self.path == "/api/sessions":
            return self._json([])
        if re.match(r"^/api/chat/[^/]+/agents$", self.path):
            return self._json({"agents": [AGENT], "overview": {
                "total": 1, "running": 1, "queued": 0, "waiting": 0,
                "completed": 0, "failed": 0, "total_tokens": 1000, "total_tool_calls": 0,
            }})
        if re.match(r"^/api/chat/[^/]+/agents/profiles$", self.path):
            return self._json({"profiles": [
                {"name": "Research Agent", "role": "research", "description": "Research", "read_only": True, "tools": ["read_file"]},
                {"name": "Coding Agent", "role": "coding", "description": "Code", "read_only": False, "tools": ["bash"]},
            ]})
        if re.match(r"^/api/chat/[^/]+/plans/latest$", self.path):
            return self._json({"plan": PLAN})
        if re.match(r"^/api/chat/[^/]+/agents/[^/]+$", self.path):
            return self._json(AGENT)
        if self.path.startswith("/static/"):
            self.path = self.path[len("/static"):]
        elif self.path.startswith("/api/"):
            return self._json({})
        return super().do_GET()

    def _json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_agents_control_center_browser(tmp_path):
    browser = os.getenv("CHROMIUM_BINARY") or shutil.which("chromium") or shutil.which("google-chrome")
    if not browser:
        pytest.skip("Set CHROMIUM_BINARY to run the Agents browser regression")
    static = Path(__file__).resolve().parents[1] / "static"
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(AgentsFixture, directory=static)) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            run = subprocess.run([
                browser, "--headless", "--disable-gpu", "--disable-background-networking",
                "--no-first-run", f"--user-data-dir={tmp_path / 'profile'}",
                "--dump-dom", "--virtual-time-budget=8000",
                f"http://127.0.0.1:{server.server_port}/agents-flow",
            ], capture_output=True, encoding="utf-8", errors="replace", timeout=60)
            marker = '<output id="test-result">'
            assert marker + "passed</output>" in run.stdout, run.stdout.partition(marker)[2][:900] or run.stderr[-900:]
        finally:
            server.shutdown()
            worker.join()
