"""Illustrative Phase 4 budgets in USD. No model, cloud or benchmark calls."""

import argparse
from math import isfinite

# Framework, thousands of input/output tokens, CPU/VM minutes, GPU minutes, episodes per unit
ASSUMPTIONS = [
    ("Terminal-Bench", 100, 10, 20, 5, 1),
    ("SWE-bench", 120, 12, 30, 0, 1),
    ("GAIA", 40, 4, 5, 0, 1),
    ("BrowserGym", 60, 6, 10, 0, 1),
    ("OSWorld", 150, 10, 30, 0, 1),
    ("AgentDojo", 20, 2, 1, 0, 2),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--units", type=int, default=10, help="Tasks or AgentDojo pairs")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--input", type=float, default=1, help="USD per million input tokens")
    parser.add_argument("--output", type=float, default=5, help="USD per million output tokens")
    parser.add_argument("--cpu", type=float, default=0.60, help="USD per worker hour")
    parser.add_argument("--gpu", type=float, default=3, help="USD per additional GPU hour")
    args = parser.parse_args()
    if min(args.units, args.repeats) < 1 or any(
        not isfinite(rate) or rate < 0 for rate in (args.input, args.output, args.cpu, args.gpu)
    ):
        parser.error("Counts must be positive and rates finite and nonnegative.")
    total = 0
    for name, prompt, completion, cpu, gpu, factor in ASSUMPTIONS:
        runs = args.units * args.repeats * factor
        model = (prompt * args.input + completion * args.output) / 1000
        worker = (cpu * args.cpu + gpu * args.gpu) / 60
        cost = runs * (model + worker)
        total += cost
        print(f"{name:16} {runs:5} episodes   {runs * cpu / 60:6.2f} worker hours   ${cost:.2f}")
    print(f"Illustrative total ${total:.2f}")


if __name__ == "__main__":
    main()
