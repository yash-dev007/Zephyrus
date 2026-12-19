"""No host mounts, Docker socket, network or host environment forwarding."""

import subprocess
import uuid


def isolated(program, payload, image="python:3.14-slim", timeout=20):
    name = "phase3-" + uuid.uuid4().hex
    flags = [
        "--rm",
        "-i",
        "--name",
        name,
        "--pull=never",
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=768m",
        "--cpus=1",
        "--pids-limit=64",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=128m,mode=1777",
        "-w",
        "/tmp",
        "-e",
        "HOME=/tmp",
        "-e",
        "DATABASE_URL=sqlite:///:memory:",
        "--entrypoint=python",
    ]
    try:
        return subprocess.run(
            ["docker", "run", *flags, image, "-B", "-c", program],
            input=payload,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15, check=False)
        raise
