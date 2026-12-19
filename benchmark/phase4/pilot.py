"""Local external pilots. Keep upstream metrics independent of internal scores."""
import json
import time
from pathlib import Path
from benchmark.phase3.live import session

ROOT = Path(__file__).resolve().parents[2]
CONTAINER = "zephyrus-zephyrus-1"


def run(name, cases, episode, **metadata):
    path = ROOT / "benchmark" / "external" / f"{name}.json"
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        raise FileExistsError(f"Choose a new run name to preserve {path}")
    rows = []
    report = {"scope": "local subset, unofficial", **metadata, "episodes": rows}
    with session(CONTAINER) as ask:
        for case in cases:
            row = {"case": case}
            start = time.monotonic()
            try:
                row.update(episode(ask, case))
            except Exception as exc:
                row["error"] = type(exc).__name__
                print(str(exc)[:260], flush=True)
            row["seconds"] = round(time.monotonic()-start, 2)
            if hasattr(ask, "model"):
                report["model"] = ask.model
            rows.append(row)
            print(json.dumps(row), flush=True)
            report["graded"] = sum("reward" in r for r in rows)
            report["successes"] = sum(r.get("reward")==1 for r in rows)
            path.write_text(json.dumps(report, indent=2)+"\n",encoding="utf8")
    if report["graded"] != len(rows):
        raise SystemExit("Incomplete run")

