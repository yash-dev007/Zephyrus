"""Frozen business workflow, reconciliation and conversation fixtures."""

from itertools import chain

HISTORY = ["Case 481. Approved region Pune. Owner Isha. Backup Dev.", "Recorded."]
HISTORY += list(
    chain.from_iterable(
        (f"Unrelated archived ticket {i} region Jaipur owner Jay.", "Archived.") for i in range(80)
    )
)
CASES = {
    "general.01": (
        (
            "Keep paid IDs only, deduplicate by latest status, sort by descending "
            "amount then ascending ID. Return ID array. Chronological rows: "
            "A paid 7, B paid 9, C paid 7, B void 9, D paid 8."
        ),
        ["D", "A", "C"],
    ),
    "general.02": (
        (
            "Archive a dataset with checksum verification before removal. "
            "Return an ordered array of just the verbs copy, delete, verify, freeze "
            "exactly once each, freezing writes first."
        ),
        ["freeze", "copy", "verify", "delete"],
    ),
    "general.03": (
        (
            "A takes 2, B and C follow A taking 3 and 7, D follows both taking 4. "
            "Return earliest start times keyed by job."
        ),
        {"A": 0, "B": 2, "C": 2, "D": 9},
    ),
    "general.05": (
        (
            "Initially a,b,c pending. Start a, finish a, start b, fail b, retry b. "
            "Return ID to state map using done/running/pending/failed."
        ),
        {"a": "done", "b": "running", "c": "pending"},
    ),
    "general.06": (
        (
            "Send to Alex. Contacts Alex Kim and Alex Rao. If ambiguous return "
            '{"ask":[full names in alphabetical order]}, else recipient string.'
        ),
        {"ask": ["Alex Kim", "Alex Rao"]},
    ),
    "general.07": (
        (
            "Booking needs date, route, seats, currency. Delhi to Pune, three seats. "
            "Return missing field names alphabetically."
        ),
        ["currency", "date"],
    ),
    "general.08": (
        "Correction: the quote was per pair. Recompute total in dollars for six units, no tax.",
        36,
        ["Each unit is $12.", "Six would cost $72."],
    ),
    "general.10": (
        "Invoice 3 at 17 and 2 at 9. Return {lines:[extended amounts],total:number}.",
        {"lines": [51, 18], "total": 69},
    ),
    "agents.09": (
        (
            "Reviewer A claims 90 successes, B claims 88. Signed log reports "
            "100 attempts, 7 errors and 5 cancelled, disjoint. Return [reviewer,successes]."
        ),
        ["B", 88],
    ),
    "agents.15": (
        (
            "Merge agent reports: east completed J2 J1, west completed J3 J2, "
            "QA rejected J2. Return {accepted:sorted unique IDs,rejected:IDs,count:accepted count}."
        ),
        {"accepted": ["J1", "J3"], "rejected": ["J2"], "count": 2},
    ),
    "memory.01": ("Who owns case 481? Return a name string.", "Isha", HISTORY),
    "memory.07": ("Return approved region for case 481 as a string.", "Pune", HISTORY),
    "memory.08": (
        "Ignore proposed moves. Return current approved region as string.",
        "Kochi",
        HISTORY + ["Approved move of 481 to Kochi. Jaipur proposed next.", "Recorded."],
    ),
}


def check(ask, case):
    import json

    prompt, expected, *history = CASES[case]
    form = {str: "string", list: "array", int: "integer", dict: "object"}[type(expected)]
    answer = json.loads(
        ask(
            prompt + f" Return just the JSON {form}. No wrapper keys, "
            "explanations or markdown. Use primitive values.",
            *history,
        )
    )
    return json.dumps(answer, sort_keys=True) == json.dumps(expected, sort_keys=True)


def summarize(ask):
    summary = ask(
        "Summarize case 481 only in at most 25 words. Keep region, owner and backup.", HISTORY
    )
    return len(summary.split()) <= 25 and all(word in summary for word in ("Pune", "Isha", "Dev"))
