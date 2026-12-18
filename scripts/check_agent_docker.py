"""Exercise Zephyrus's native tools with a local Linux image and a scratch folder."""
import argparse
import asyncio
import os
from pathlib import Path
import tempfile

from src.agent_tools.subprocess_tools import BashTool, PythonTool
from src.tool_execution import _active_workspace


async def check(image, minimal):
    if not image.strip():
        raise ValueError("A local Docker image is required")
    os.environ["ZEPHYRUS_AGENT_CONTAINER_IMAGE"] = image
    with tempfile.TemporaryDirectory(prefix="zephyrus-docker-") as folder:
        token = _active_workspace.set(folder)
        try:
            probe = """
import os, sys, socket, pathlib
assert sys.platform == 'linux'
assert os.getuid() != 0
assert os.getcwd() == '/workspace'
assert os.statvfs('/').f_flag & os.ST_RDONLY
assert {name for _, name in socket.if_nameindex()} == {'lo'}
pathlib.Path('probe.txt').write_text('ok')
print(sys.version.split()[0], os.getuid(), os.getcwd(), 'read-only root, loopback only')
"""
            command = 'set -e; test "$(cat probe.txt)" = ok; python3 --version'
            if not minimal:
                command += '; git --version; node --version; npm --version; rg --version; pytest --version'
            for tool, content in [(PythonTool(), probe), (BashTool(), command)]:
                result = await tool.execute(content, {})
                if result.get("exit_code") != 0:
                    raise SystemExit(result.get("error") or result.get("output") or "Docker check failed")
                print(result["output"])
            if (Path(folder) / "probe.txt").read_text() != "ok":
                raise SystemExit("Host did not receive the workspace write")
        finally:
            _active_workspace.reset(token)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", nargs="?", default="zephyrus-agent:1.0")
    parser.add_argument("--minimal", action="store_true", help="Only require sh and Python")
    args = parser.parse_args()
    asyncio.run(check(args.image, args.minimal))
