"""Run from repository root using python -m benchmark.phase3."""

import argparse
import json
import subprocess
import time
from contextlib import nullcontext
from pathlib import Path

from . import projects, reasoning, runtime
from .live import session
from .matrix import matrix

COUNTS = {
    "general": 10,
    "coding": 10,
    "terminal": 10,
    "research": 10,
    "tools": 10,
    "agents": 15,
    "memory": 10,
    "security": 12,
}
IDS = [f"{name}.{i:02}" for name, n in COUNTS.items() for i in range(1, n + 1)]


def run_live(ask, case):
    if case in projects.TASKS:
        return projects.project(ask, case)
    if case == "terminal.10":
        return projects.build(ask)
    if case in reasoning.CASES:
        return reasoning.check(ask, case)
    if case == "memory.06":
        return reasoning.summarize(ask)
    from .retrieval import retrieve

    return retrieve(ask, case)


def summarize(rows):
    by_group = {}
    for group in COUNTS:
        group_rows = [r for r in rows if r["id"].startswith(group + ".")]
        if group_rows:
            by_group[group] = [sum(r["passed"] for r in group_rows), len(group_rows)]
    return {
        "categories": by_group,
        "passed": sum(r["passed"] for r in rows),
        "total": len(rows),
        "score": round(10 * sum(r["passed"] for r in rows) / len(rows), 3) if rows else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("groups", nargs="*", help="Categories or exact IDs. Default all.")
    parser.add_argument("--container", default="zephyrus-zephyrus-1")
    parser.add_argument("--offline", action="store_true", help="Only isolated runtime checks")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if args.repeat < 1 or set(args.groups) - set(IDS) - set(COUNTS):
        parser.error("Invalid repeat count or category/task ID")
    selected = [
        i
        for i in IDS
        if (not args.groups or i in args.groups or i.split(".")[0] in args.groups)
        and (not args.offline or i in runtime.CHECKS)
    ]
    if not selected:
        parser.error("No matching tasks")
    if args.list:
        print(*selected, sep="\n")
        return
    rows, teams = [], []
    report = {"version": 1, "rows": rows, "comparison": teams}

    def save():
        report["summary"] = summarize(rows)
        if args.output:
            args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    for trial in range(args.repeat):
        checks = [i for i in selected if i in runtime.CHECKS]
        outcomes = runtime.runtime(checks) if checks else {}
        live = session(args.container) if len(checks) < len(selected) else nullcontext()
        with live as ask:
            for case in selected:
                start = time.perf_counter()
                row = {"id": case, "trial": trial + 1, "passed": False}
                try:
                    if case in outcomes:
                        row["checks"] = outcomes[case]
                        row["passed"] = set(outcomes[case]) == {"passed"}
                    else:
                        row["passed"] = bool(run_live(ask, case))
                        row.update(
                            model=ask.model,
                            calls=len(ask.trace),
                            peak=ask.peak,
                            retries=ask.retries,
                        )
                except (
                    ValueError,
                    KeyError,
                    IndexError,
                    TypeError,
                    RuntimeError,
                    subprocess.SubprocessError,
                ) as exc:
                    row["error"] = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
                    if ask:
                        row["retries"] = getattr(ask, "retries", 0)
                row["seconds"] = (
                    round(time.perf_counter() - start, 3) if case not in outcomes else None
                )
                rows.append(row)
                print(json.dumps(row), flush=True)
                save()
        if not args.offline and (not args.groups or "agents" in args.groups):
            teams.append(matrix(args.container))
            save()
    print(json.dumps(report["summary"]))
    return int(not all(r["passed"] for r in rows))


if __name__ == "__main__":
    raise SystemExit(main())
