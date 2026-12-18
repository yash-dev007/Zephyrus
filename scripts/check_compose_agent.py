"""Run inside the Compose app as its non-root user with python -m scripts.check_compose_agent."""
import asyncio
import os
from pathlib import Path
import tempfile

from src.agent_tools.subprocess_tools import BashTool, PythonTool
from src.tool_execution import _active_workspace, vet_workspace


async def main():
    if not os.getenv("ZEPHYRUS_AGENT_SOCKET") or os.getuid() == 0:
        raise SystemExit("Use the Compose app's non-root account with docker/agent.yml enabled")
    assert vet_workspace("/workspace") == "/workspace"
    assert vet_workspace("/app") is None
    token = _active_workspace.set("/workspace")
    try:
        with tempfile.TemporaryDirectory(dir="/workspace", prefix="zephyrus-check-") as folder:
            root = Path(folder)
            (root / "test_sum.py").write_text("def test_sum():\n    assert sum([1,2,3]) == 6\n")
            probe = f"""
import os, socket, pathlib
assert os.getcwd() == '/workspace'
assert os.getuid() != 0 and os.statvfs('/').f_flag & os.ST_RDONLY
assert not os.path.exists('/app/data') and not os.path.exists('/var/run/docker.sock')
assert {{name for _, name in socket.if_nameindex()}} == {{'lo'}}
pathlib.Path('{folder}/result').write_text('shared')
print('runner', socket.gethostname(), os.getuid(), 'loopback only')
"""
            result = await PythonTool().execute(probe, {})
            assert result.get("exit_code") == 0, result
            print(result["output"])
            assert (root / "result").read_text() == "shared"
            result = await BashTool().execute(f"cd {folder} && pytest -q", {})
            assert result.get("exit_code") == 0 and "1 passed" in result["output"], result
            print(result["output"])
            result = await BashTool().execute("echo error >&2; exit 7", {})
            assert result["exit_code"] == 7 and "error" in result["output"], result
            task = asyncio.create_task(BashTool().execute(
                f"touch {folder}/starting; sleep 2; touch {folder}/unexpected", {}))
            for _ in range(50):
                if (root / "starting").exists():
                    break
                await asyncio.sleep(0.1)
            assert (root / "starting").exists()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(2.2)
            assert task.cancelled() and not (root / "unexpected").exists()
            print("Shared files, exit status, stderr and cancellation passed")
    finally:
        _active_workspace.reset(token)


if __name__ == "__main__":
    asyncio.run(main())
