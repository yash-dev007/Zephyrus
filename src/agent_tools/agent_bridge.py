"""Private Unix socket transport for the networkless Compose coding service.

Only the two native command kinds are accepted. Requests cannot choose a
mount, executable, environment, user or Docker option. No Docker API access.
"""
import asyncio
import os
from pathlib import Path
import signal
import struct
import sys

SOCKET = os.environ.get("ZEPHYRUS_AGENT_SOCKET", "/run/agent/exec.sock")
HEADER = struct.Struct("!cI")
MAX_COMMAND = 128 * 1024


async def _send(writer, channel, data):
    writer.write(HEADER.pack(channel, len(data)) + data)
    await writer.drain()


async def _receive(reader, limit):
    channel, size = HEADER.unpack(await reader.readexactly(HEADER.size))
    if size > limit:
        raise ValueError("Oversized agent frame")
    return channel, await reader.readexactly(size)


async def _pump(stream, writer, channel):
    while data := await stream.read(16384):
        await _send(writer, channel, data)


async def _handle(reader, writer):
    proc = None
    tasks = []
    try:
        kind, data = await asyncio.wait_for(_receive(reader, MAX_COMMAND), 10)
        if kind not in (b"p", b"s"):
            return
        command = ["python3", "-I", "-X", "utf8", "-c"] if kind == b"p" else ["sh", "-c"]
        proc = await asyncio.create_subprocess_exec(
            *command, data.decode("utf8"), cwd="/workspace", start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        # Closing the client on cancellation or timeout must also stop children.
        closed = asyncio.create_task(reader.read(1))
        finished = asyncio.create_task(proc.wait())
        tasks = [closed, finished,
                 asyncio.create_task(_pump(proc.stdout, writer, b"o")),
                 asyncio.create_task(_pump(proc.stderr, writer, b"e"))]
        done, _ = await asyncio.wait([closed, finished], timeout=3600,
                                     return_when=asyncio.FIRST_COMPLETED)
        if finished not in done:
            return
        # A detached descendant can keep a pipe open after its parent exits.
        await asyncio.wait(tasks[2:], timeout=1)
        await _send(writer, b"x", str(finished.result()).encode())
    except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.TimeoutError):
        pass
    finally:
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()


async def main(mode, *args):
    if mode == "serve":
        if os.getuid() == 0:
            raise SystemExit("Agent service requires a non-root UID")
        os.umask(0o077)
        Path(SOCKET).unlink(missing_ok=True)
        server = await asyncio.start_unix_server(_handle, path=SOCKET)
        async with server:
            await server.serve_forever()
    reader, writer = await asyncio.open_unix_connection(SOCKET)
    try:
        if mode == "check":
            return 0
        channel = {"python": b"p", "bash": b"s"}[mode]
        await _send(writer, channel, args[0].encode())
        while True:
            kind, data = await _receive(reader, 16384)
            if kind == b"x":
                code = int(data)
                return code if 0 <= code <= 255 else 125
            stream = {b"o": sys.stdout.buffer, b"e": sys.stderr.buffer}[kind]
            stream.write(data)
            stream.flush()
    finally:
        writer.close()


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main(*sys.argv[1:])))
    except (OSError, asyncio.IncompleteReadError, ValueError, KeyError) as exc:
        print(f"Agent service unavailable: {exc}", file=sys.stderr)
        sys.exit(125)
