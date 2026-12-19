import json
import subprocess
from pathlib import Path

from benchmark.docker_probe import build_script

HERE = Path(__file__).parent


def invoke(container, source, timeout=200):
    script = build_script("phase3", True, source)
    result = subprocess.run(
        ["docker", "exec", "-i", container, "python", "-"],
        input=script.encode(),
        stdout=subprocess.PIPE,
        timeout=timeout,
        check=True,
    )
    return json.loads(result.stdout.splitlines()[-1])


def matrix(container):
    fixtures = (HERE.parent / "live_team.py").read_text(encoding="utf-8")
    worker = (HERE / "team.py").read_text(encoding="utf-8")
    source = f"fixtures = {{'__name__': 'live_team'}}\nexec({fixtures!r}, fixtures)\n" + worker
    rows = []
    for size in (1, 2, 3, 5):
        row = invoke(container, source + f"\nasyncio.run(compare({size}, fixtures['CASES']))")
        rows.append(row)
        row["gain"] = row["passed"] - rows[0]["passed"]
        row["speedup"] = round(rows[0]["seconds"] / max(0.001, row["seconds"]), 3)
        print(json.dumps(row), flush=True)
    return rows


if __name__ == "__main__":
    matrix("zephyrus-zephyrus-1")
