import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

from benchmark.docker_probe import build_script

HERE = Path(__file__).parent
LOOP = """
import sys
runner = asyncio.Runner()
for line in sys.stdin:
    try:
        runner.run(answer(**json.loads(line)))
    except Exception as exc:
        known = str(exc).startswith("provider error ") or str(exc) in {
            "generation stopped", "generation length limit"
        }
        print(json.dumps({"error": str(exc) if known else type(exc).__name__}))
    sys.stdout.flush()
"""


@contextmanager
def session(container):
    worker = (HERE / "answer.py").read_text(encoding="utf-8")
    source = build_script("phase3", True, worker + LOOP)
    with subprocess.Popen(
        [
            "docker",
            "exec",
            "-i",
            container,
            "python",
            "-u",
            "-c",
            "import sys,json;exec(json.loads(sys.stdin.readline()))",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:
        proc.stdin.write(json.dumps(source) + "\n")

        def ask(prompt, history=(), files=None):
            turns = [
                {"role": ("user", "assistant")[i % 2], "content": msg}
                for i, msg in enumerate([*history, prompt])
            ]
            ask.retries = 0
            for attempt in range(3):
                proc.stdin.write(json.dumps({"messages": turns, "files": files}) + "\n")
                proc.stdin.flush()
                for line in proc.stdout:
                    if line.startswith('{"error":'):
                        error = json.loads(line)["error"]
                        if attempt < 2 and error in {
                            "provider error 502",
                            "provider error 503",
                            "provider error 504",
                        }:
                            ask.retries += 1
                            break
                        raise RuntimeError(error)
                    if line.startswith('{"model":'):
                        result = json.loads(line)
                        ask.model = result["model"]
                        ask.trace = result["trace"]
                        ask.peak = result["peak"]
                        return result["answer"]
                else:
                    raise RuntimeError("Inference worker stopped")

        try:
            yield ask
        finally:
            proc.stdin.close()
            proc.wait(timeout=90)
