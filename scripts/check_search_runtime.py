"""Run inside the default Compose app with python -m scripts.check_search_runtime."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import threading


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(
            b'<title>Browser test</title>'
            b'<button onclick="this.textContent=\'Confirmed\'">Test button</button>'
        )


async def check_browser():
    from src.mcp_manager import McpManager

    manager = McpManager()

    async def call(name, **args):
        result = await manager.call_tool("mcp__builtin_browser__browser_" + name, args)
        if result.get("exit_code") != 0:
            raise RuntimeError(str(result.get("error") or result.get("stderr"))[:600])
        return result["stdout"]

    try:
        connected = await manager.connect_server(
            "builtin_browser", "Built-in: Browser", "http", url=os.environ["ZEPHYRUS_BROWSER_MCP_URL"]
        )
        assert connected, "Browser MCP discovery failed"
        # A temporary page on an unpublished port. No public site or user data.
        with ThreadingHTTPServer(("0.0.0.0", 0), Fixture) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                await call("navigate", url=f"http://zephyrus:{server.server_port}/")
                snapshot = await call("snapshot")
                match = re.search(r'button "Test button" \[ref=(\w+)\]', snapshot)
                assert match, snapshot[:300]
                await call("click", element="Test button", target=match[1])
                assert 'button "Confirmed"' in await call("snapshot")
                print("Browser passed navigation, snapshot and click checks")
            finally:
                server.shutdown()
    finally:
        await manager.disconnect_all()


def check_embeddings():
    from src.embeddings import get_embedding_client
    from src.embedding_lanes import _build_fastembed_client

    local = _build_fastembed_client()
    vectors = local.encode(["Mumbai weather", "Weather forecast Mumbai", "Chocolate cake recipe"])
    close, far = vectors[1:] @ vectors[0]
    assert close > far
    print(f"FastEmbed {vectors.shape} related={close:.3f} unrelated={far:.3f}")
    client = get_embedding_client()
    if client.url == "local://fastembed":
        assert client is local
        print("Search and memory share the local embedding client")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(check_browser(), timeout=60))
    check_embeddings()
