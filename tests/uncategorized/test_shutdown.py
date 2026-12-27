"""Exercise the actual Uvicorn shutdown path in a disposable process."""

import os
import subprocess
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest


@pytest.mark.parametrize("auth,public_url", [
    ("true", ""), ("true", "https://zephyrus.example:8443/"), ("false", "https://zephyrus.example"),
])
def test_shutdown_permissions_and_clean_exit(tmp_path, auth, public_url):
    script = """
import socket, uvicorn
from fastapi import FastAPI
from routes.auth_routes import setup_auth_routes
from types import SimpleNamespace

app = FastAPI()
app.include_router(setup_auth_routes(SimpleNamespace(
    get_username_for_token=lambda token: token,
    is_admin=lambda user: user == 'admin',
)))
with socket.socket() as sock:
    sock.bind(('127.0.0.1', 0))
    sock.listen()
    print(sock.getsockname()[1], flush=True)
    uvicorn.Server(uvicorn.Config(app, proxy_headers=False)).run(sockets=[sock])
"""
    env = dict(os.environ, DATA_DIR=str(tmp_path), DATABASE_URL="sqlite:///:memory:",
               AUTH_ENABLED=auth, APP_PUBLIC_URL=public_url)
    proc = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True, env=env)
    try:
        origin = "http://127.0.0.1:" + proc.stdout.readline().strip()
        external = public_url.rstrip("/") if auth == "true" and public_url else origin

        def stop(user="", **headers):
            request = Request(origin + "/api/auth/shutdown", method="POST", headers={
                "Origin": external, "Cookie": f"zephyrus_session={user}", "X-Zephyrus-Action": "shutdown", **headers,
            })
            with urlopen(request, timeout=5) as response:
                return response.status

        for invalid in ("null", "https://other.example", "https://zephyrus.example:8444"):
            with pytest.raises(HTTPError) as error:
                stop("admin", Origin=invalid, **{"X-Forwarded-Host": "other.example", "X-Forwarded-Proto": "https"})
            assert error.value.code == 403
        with pytest.raises(HTTPError) as error:
            if auth == "true":
                stop("member")
            else:
                stop(**{"X-Forwarded-Host": "other.example"})
        assert error.value.code == 403
        assert stop("admin" if auth == "true" else "") == 202
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_exit_preserves_browser_origin(tmp_path):
    from tests.uncategorized.test_slash_composer_browser import ComposerFixture, run_browser_checks

    class Fixture(ComposerFixture):
        custom_checks = """<output id="test-result"></output>
        <script type="module">
          const { COMMANDS } = await import('/static/js/slashCommands.js');
          window.close = () => document.querySelector('#test-result').textContent = 'passed';
          await COMMANDS.exit.handler([], {});
        </script>"""

        def end_headers(self):
            self.send_header("Referrer-Policy", "no-referrer")
            super().end_headers()

        def do_POST(self):
            if (self.path != "/api/auth/shutdown"
                    or self.headers.get("Origin") != f"http://127.0.0.1:{self.server.server_port}"
                    or self.headers.get("X-Zephyrus-Action") != "shutdown"):
                return self.send_error(403)
            self.send_response(202)
            self.end_headers()

    run_browser_checks(tmp_path, fixture=Fixture)
