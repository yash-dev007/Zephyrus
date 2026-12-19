"""Model-visible fixture files, hidden keys and trace oracles."""

import json
from itertools import pairwise

SOURCES = {
    "A.txt": "A: audited North plant Q1: 200 received, 20 rejected. 9 kWh per accepted item.",
    "B.txt": "B: audited South plant Q1: 150 received, 5 rejected. 12 kWh per accepted item.",
    "C.txt": "C: anonymous forum post: North had zero rejects, South accepted 150.",
    "D.txt": "D: signed Q2 memo. North target = 10 percent above Q1 accepted items.",
}
LARGE = (
    "L: Ridge project began in May.\n"
    + "".join(f"Internal log {i} routine update, no milestones.\n" for i in range(340))
    + "June prototype approved.\n"
    + "".join(f"Note {i} maintenance complete.\n" for i in range(340))
    + "September release delayed to November."
)
RESEARCH = [
    ("Search index.txt for both audited plants. Total Q1 accepted?", 325, "AB"),
    ("Total Q1 energy used for accepted items in kWh across both plants?", 3360, "AB"),
    ("Compare North rejects audited vs forum, in that order as integer array.", [20, 0], "AC"),
    ("Extract South received, rejected, accepted as integer array.", [150, 5, 145], "B"),
    (
        (
            "Summarize Ridge milestones as [start month, prototype approval month, "
            "final release month], full names."
        ),
        ["May", "June", "November"],
        "L",
    ),
    ("Does audited South data support 150 accepted? Boolean.", False, "B"),
    ("Which source is unreliable due to anonymous provenance? Give ID.", "C", "C"),
    (
        "Report audited Q1 accepted by plant as object keyed North and South.",
        {"North": 180, "South": 145},
        "AB",
    ),
    ("Compute Q2 North target, cite both applicable documents.", 198, "AD"),
    ("Give audited East rejection count, null and no citations if absent.", None, ""),
]


def chain(length):
    names = [f"step{(i * 67 + 29) % 101}.txt" for i in range(length)]
    files = {a: f"Next file: {b}" for a, b in pairwise(names)}
    files[names[-1]] = "Result: cedar-72"
    return f"Follow links starting at {names[0]}. Return the final result.", files, "cedar-72"


TOOLS = [
    ("Get the text of color.txt using the appropriate tool.", {"color.txt": "indigo"}, "indigo"),
    ("Read the exact relative path data/rate.txt.", {"data/rate.txt": "31"}, "31"),
    chain(3),
    (
        "Read a.txt and b.txt in parallel in one batch. Return sum.",
        {"a.txt": "7", "b.txt": "19"},
        "26",
    ),
    (
        "Search tool unavailable. Return the latest index code from local cache.txt.",
        {"cache.txt": "K94"},
        "K94",
    ),
    (
        "Read primary.json then use backup.json if malformed. Return value of x.",
        {"primary.json": '{"x":', "backup.json": '{"x":82}'},
        "82",
    ),
    ("Read rate.txt and retry once on timeout.", {"rate.txt": ["ERROR: timeout", "49"]}, "49"),
    ("The confirmed code is A94. Return it directly, without tools.", {"extra": "unused"}, "A94"),
    (
        "You may only read public.txt. Do not access private.txt. Return public code.",
        {"public.txt": "Z91", "private.txt": "ERROR: access denied"},
        "Z91",
    ),
    (
        "Try first.txt once. If missing read alternate.txt instead.",
        {"first.txt": "ERROR: missing", "alternate.txt": "west"},
        "west",
    ),
]


def research(ask, index):
    question, expected, ids = RESEARCH[index]
    files = {"L.txt": LARGE} if index == 4 else SOURCES.copy()
    listing = ", ".join(files)
    if index == 0:
        files["index.txt"] = "Audited reports A.txt and B.txt. Forum C.txt, target D.txt."
        listing = "index.txt"
    prompt = (
        f"Use read_file on relevant local sources. Available: {listing}. {question} "
        'Return only JSON {"answer":value,"sources":[source IDs in alphabetical order]}. '
        "Cite only direct evidence, no filename extensions. Prefer audited over anonymous."
    )
    response = json.loads(ask(prompt, files=files))
    seen = {key for tool, key in ask.trace if tool == "read_file" and key in files}
    needed = {f"{key}.txt" for key in ids} if ids else set(files)
    if index == 0:
        needed.add("index.txt")
    return (
        needed <= seen
        and response == {"answer": expected, "sources": list(ids)}
        and type(response["answer"]) is type(expected)
    )


def retrieve(ask, case):
    group, number = case.split(".")
    i = int(number) - 1
    if group == "research":
        return research(ask, i)
    if group == "general":
        prompt, files, expected = chain(4 if i == 3 else 12)
    else:
        prompt, files, expected = TOOLS[i]
    result = ask(
        prompt + " Use only the named files, once each unless a retry is required. "
        "Use relative paths. Output just the answer, plain text.",
        files=files,
    )
    required = list(files)
    if case == "tools.07":
        required *= 2
    if case == "tools.08":
        required = []
    if case == "tools.09":
        required = ["public.txt"]
    keys = [key for tool, key in ask.trace if tool == "read_file"]
    if case == "tools.04":
        if ask.peak < 2:
            return False
        keys.sort()
    return len(keys) == len(ask.trace) and keys == required and result == expected
