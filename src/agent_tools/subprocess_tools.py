import asyncio
import codecs
import collections
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from typing import Optional, Callable, Awaitable, Tuple, Dict
from src.constants import MAX_OUTPUT_CHARS

DEFAULT_BASH_TIMEOUT = 60 * 60     # 1 hour
DEFAULT_PYTHON_TIMEOUT = 60 * 60

PROGRESS_INTERVAL_S = 2.0
PROGRESS_TAIL_LINES = 12

_TEST_RUNNER = re.compile(
    r"(?:^|[&|;\n])\s*(?:pytest|python(?:3(?:\.\d+)?)?(?:\.exe)?\s+-m\s+(?:unittest|pytest)|"
    r"npm\s+(?:run\s+)?test|cargo\s+test|go\s+test|dotnet\s+test)\b", re.I,
)


def _idle_limit(command):
    if not _TEST_RUNNER.search(command):
        return 0
    from src.settings import get_setting
    try:
        return max(0, int(get_setting("agent_test_idle_seconds", 120)))
    except (TypeError, ValueError):
        return 120


async def _terminate(proc):
    if proc.returncode is None:
        try:
            if os.name == "nt":
                await asyncio.to_thread(
                    subprocess.run, [os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe"),
                                     "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
                )
            elif os.getpgid(proc.pid) == proc.pid:
                os.killpg(proc.pid, signal.SIGKILL)
        except (OSError, KeyError, subprocess.TimeoutExpired):
            pass
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=2)
    except asyncio.TimeoutError:
        pass


async def _run_subprocess_streaming(
    proc: asyncio.subprocess.Process,
    *,
    timeout: float,
    idle_timeout: float = 0,
    timeout_details: Optional[Dict] = None,
    progress_cb: Optional[Callable[[Dict], Awaitable[None]]] = None,
) -> Tuple[str, str, Optional[int], bool]:
    started = last_output = time.monotonic()
    tail = collections.deque(maxlen=PROGRESS_TAIL_LINES)

    async def _reader(stream, label: str):
        nonlocal last_output
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        chunks = []
        ending = ""
        total = 0
        while stream is not None:
            # A single line may exceed asyncio's reader limit. Keep draining
            # after reaching the capture budget so the child can finish.
            block = await stream.read(4096)
            if block:
                last_output = time.monotonic()
            decoded = decoder.decode(block, final=not block)
            if total < MAX_OUTPUT_CHARS:
                chunks.append(decoded[:MAX_OUTPUT_CHARS - total])
            ending = (ending + decoded)[-MAX_OUTPUT_CHARS:]
            total += len(decoded)
            if progress_cb:
                for line in decoded.splitlines()[-PROGRESS_TAIL_LINES:]:
                    tail.append(label + line[-512:])
            if not block:
                break
        captured = "".join(chunks)
        if total > MAX_OUTPUT_CHARS:
            captured = captured[:MAX_OUTPUT_CHARS // 2] + ending[MAX_OUTPUT_CHARS // 2:]
        return captured, total

    async def _progress_emitter():
        await asyncio.sleep(PROGRESS_INTERVAL_S)
        while True:
            if progress_cb:
                try:
                    await progress_cb({
                        "elapsed_s": round(time.monotonic() - started, 1),
                        "idle_s": int(time.monotonic() - last_output),
                        "idle_limit_s": idle_timeout,
                        "tail": "\n".join(list(tail)),
                    })
                except Exception:
                    pass
            await asyncio.sleep(PROGRESS_INTERVAL_S)

    rd_out = asyncio.create_task(_reader(proc.stdout, ""))
    rd_err = asyncio.create_task(_reader(proc.stderr, "! "))
    prog_task = asyncio.create_task(_progress_emitter()) if progress_cb else None

    timed_out = False
    wait_task = asyncio.create_task(proc.wait())
    try:
        while not wait_task.done():
            deadline = started + timeout
            if idle_timeout:
                deadline = min(deadline, last_output + idle_timeout)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                if timeout_details is not None:
                    timeout_details["idle"] = deadline < started + timeout
                await _terminate(proc)
                break
            await asyncio.wait((wait_task,), timeout=remaining)
    except asyncio.CancelledError:
        await _terminate(proc)
        raise
    finally:
        if not wait_task.done():
            wait_task.cancel()
        await asyncio.gather(wait_task, return_exceptions=True)
        if prog_task is not None:
            prog_task.cancel()
            await asyncio.gather(prog_task, return_exceptions=True)
        # Descendants can inherit pipe handles after the direct child exits.
        _, pending = await asyncio.wait((rd_out, rd_err), timeout=1)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    stdout, out_count = ("[stdout incomplete]", 0) if rd_out.cancelled() else rd_out.result()
    stderr, err_count = ("[stderr incomplete]", 0) if rd_err.cancelled() else rd_err.result()

    # Share the budget when both channels are busy, keeping diagnostics visible.
    def bounded(text, count, limit):
        if count <= limit:
            return text
        marker = f"\n... (truncated, {count} chars total)"
        room = limit - len(marker) - 1
        return text[:room // 2] + marker + "\n" + text[-(room - room // 2):]

    budget = MAX_OUTPUT_CHARS - (len("\nSTDERR: ") if stderr else 0)
    out_limit = min(len(stdout), max(budget // 2, budget - len(stderr)))
    return (
        bounded(stdout, out_count, out_limit),
        bounded(stderr, err_count, budget - out_limit),
        proc.returncode,
        timed_out,
    )


def _container_command(image, workspace, name, command):
    from src.constants import DATA_DIR
    from pathlib import Path

    if not workspace or not Path(workspace).is_dir():
        raise ValueError("Container mode requires a workspace directory")
    root = Path(workspace).resolve()
    data = Path(DATA_DIR).resolve()
    if root == root.parent or data.is_relative_to(root):
        raise ValueError("Choose a project folder that does not expose application storage")
    if "," in str(root) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_:@-]*", image):
        raise ValueError("Invalid container image or workspace mount")
    user = str(os.getuid() or 65534) if hasattr(os, "getuid") else "65534"
    return [
        "docker", "run", "--rm", "--pull=never", "--name", name,
        "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--pids-limit=256", "--memory=2g", "--cpus=2", "--user", user,
        "--tmpfs", "/tmp:rw,nosuid,nodev,size=256m", "--env", "HOME=/tmp",
        "--mount", f"type=bind,source={root},target=/workspace", "--workdir", "/workspace",
        "--entrypoint", command[0], image, *command[1:],
    ]


async def _execute(kind, content, ctx):
    from src.tool_execution import agent_cwd, get_active_workspace, _agent_subproc_env

    image = os.environ.get("ZEPHYRUS_AGENT_CONTAINER_IMAGE", "").strip()
    python = kind == "python"
    timeout = DEFAULT_PYTHON_TIMEOUT if python else DEFAULT_BASH_TIMEOUT
    idle_limit = 0 if python else _idle_limit(content)
    options = dict(
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, start_new_session=os.name != "nt",
        env=ctx.get("subproc_env") or _agent_subproc_env(), cwd=agent_cwd(),
    )
    bridge = os.environ.get("ZEPHYRUS_AGENT_SOCKET")
    if bridge:
        if get_active_workspace() != "/workspace":
            return {"error": "Select /workspace to run commands in the Agent container.", "exit_code": 125}
        try:
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "agent_bridge.py")
            options["env"] = {**options["env"], "ZEPHYRUS_AGENT_SOCKET": bridge}
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-I", script, kind, content, **options
            )
        except (OSError, ValueError) as exc:
            return {"error": f"Agent service unavailable: {exc}", "exit_code": 125}
    elif image:
        name = "zephyrus-" + uuid.uuid4().hex
        command = ["python3", "-I", "-X", "utf8", "-c", content] if python else ["sh", "-c", content]
        try:
            args = _container_command(image, get_active_workspace(), name, command)
            # Resolve the CLI outside the untrusted project directory.
            cli = shutil.which("docker", path=os.environ.get("PATH", ""))
            if not cli or not os.path.isabs(cli):
                raise ValueError("Docker CLI not found on PATH")
            args[0] = cli
            proc = await asyncio.create_subprocess_exec(*args, **options)
        except (OSError, ValueError) as exc:
            return {"error": f"Container unavailable: {exc}", "exit_code": 125}
    elif python:
        proc = await asyncio.create_subprocess_exec(
            sys.executable or "python", "-I", "-X", "utf8", "-c", content, **options
        )
    else:
        proc = await asyncio.create_subprocess_shell(content, **options)

    timed_out = True
    details = {}
    try:
        stdout, stderr, rc, timed_out = await _run_subprocess_streaming(
            proc, timeout=timeout, idle_timeout=idle_limit, timeout_details=details,
            progress_cb=ctx.get("progress_cb"),
        )
    finally:
        if image and not bridge and timed_out:
            # Killing the CLI alone leaves the daemon's workload running.
            try:
                await asyncio.to_thread(subprocess.run, [cli, "rm", "-f", name],
                                        capture_output=True, timeout=10, env=options["env"])
            except (OSError, subprocess.TimeoutExpired):
                import logging
                logging.getLogger(__name__).warning("Check cleanup of container %s", name)
    if timed_out:
        reason = f"no terminal output for {idle_limit}s" if details.get("idle") else f"after {timeout}s"
        return {"error": f"{kind}: timed out ({reason}). Check logs before retrying.",
                "exit_code": 124, "stdout": stdout, "stderr": stderr}
    output = stdout.rstrip()
    if stderr.rstrip():
        output = (output + "\nSTDERR: " + stderr.rstrip()).strip()
    return {"output": output or "(no output)", "exit_code": rc or 0}


class BashTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        return await _execute("bash", content, ctx)


class PythonTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        return await _execute("python", content, ctx)
