"""Bound the replay cost of completed tool rounds without changing UI history."""
from collections import deque
import hashlib
import json
import os
import re

from src.prompt_security import untrusted_context_message


def _command(event):
    tool = event["tool"]
    command = event.get("command") or ""
    if tool in {"write_file", "edit_file"}:
        try:
            command = json.loads(command)["path"] if command.startswith("{") else command.split("\n", 1)[0]
        except (ValueError, KeyError, TypeError):
            command = ""
    return str(command)


def _receipt(event):
    tool = event["tool"]
    command = _command(event)
    output = (event.get("output") or "").strip()
    # Test totals and error messages are frequently at the end.
    if len(output) > 340:
        output = output[:100] + " ... " + output[-220:]
    return f'{tool} {str(command)[:140]} (exit {event.get("exit_code")}): {output}'


def _user_anchor(messages):
    """Keep synthetic evidence before the most recent user instruction."""
    return next((i for i in range(len(messages) - 1, -1, -1)
                 if messages[i].get("role") == "user"
                 and (messages[i].get("metadata") or {}).get("trusted") is not False), len(messages))


class WorkspaceHistory:
    """Archive whole assistant/result groups in chunks to keep the prefix stable."""

    def __init__(self, budget=None):
        # Aggressive eviction caused repeated file reads in the SQLite trial.
        # Keep normal provider context management by default.
        if budget is None and os.getenv("ZEPHYRUS_COMPACT_WORKSPACE_HISTORY") == "1":
            budget = 48000
        self.budget = budget
        self.groups = deque()
        self.size = 0
        self.summary = None
        self.notes = ""
        self.failure = ""
        self.retries = 0
        self.reads = deque(maxlen=32)
        self.duplicates = 0

    def _observe(self, event):
        tool = event["tool"]
        output = event.get("output") or ""
        if tool == "read_file" and event.get("exit_code") == 0 and output:
            command = _command(event)
            try:
                path = json.loads(command)["path"] if command.startswith("{") else command
            except (ValueError, KeyError, TypeError):
                return
            if not isinstance(path, str) or not path:
                return
            # Different offsets can return the same text. Distinct pages and
            # external file changes must still count as new information.
            key = (os.path.normcase(os.path.normpath(path)),
                   hashlib.blake2s(output.encode("utf8", "replace")).digest())
            if self.retries and key in self.reads:
                self.duplicates += 1
            self.reads.append(key)
        elif tool in {"write_file", "edit_file"} and event.get("exit_code") == 0:
            self.reads.clear()
            self.failure = ""
            self.retries = self.duplicates = 0
        elif tool == "bash" and _TEST_COMMAND.search(_command(event)):
            if event.get("exit_code") or _TEST_FAILURE.search(output):
                self.retries += 1
                self.failure = output[-4000:]
            else:
                self.failure = ""
                self.retries = self.duplicates = 0

    def recovery_round(self, messages, schemas):
        """Offer one decision round after repeated unchanged reads following a failure."""
        if self.duplicates < 2:
            return messages, schemas
        self.duplicates = 0
        # Limit only this request. Never modify the authorized schema cache.
        alternatives = [s for s in schemas if s.get("function", {}).get("name") != "read_file"]
        if not alternatives or len(alternatives) == len(schemas):
            return messages, schemas
        prompt = list(messages)
        if self.failure:
            prompt.insert(_user_anchor(prompt), untrusted_context_message(
                "Latest failing test output", self.failure
            ))
        prompt.append({"role": "system", "content": (
            "You have already inspected the same file contents repeatedly since a test failed. "
            "For this round use the existing evidence. Compare one failing assertion with the "
            "requested behavior. If authorized, make a targeted correction and verify it with "
            "the failing case, or run a focused diagnostic that supplies new evidence. "
            "Do not weaken tests, bypass permissions or use a shell to repeat file reads. "
            "If blocked, explain the specific missing information."
        )})
        return prompt, alternatives

    def record(self, messages, start, events):
        for event in events:
            self._observe(event)
        if self.budget is None:
            return
        batch = messages[start:]
        if not batch:
            return
        size = len(json.dumps(batch, ensure_ascii=False, default=str))
        self.groups.append((batch, size, "\n".join(map(_receipt, events))))
        self.size += size
        if self.size <= self.budget or len(self.groups) <= 3:
            return

        # Remove only messages appended by _append_tool_results. Interleaved
        # policy, user and system messages stay untouched, as does the newest
        # batch, including reasoning, call IDs and provider signatures.
        retired = set()
        # Keep a failing command and the two files being compared. Evicting
        # a source file on the very next read causes alternating read loops.
        while len(self.groups) > 3 and self.size > self.budget // 2:
            old, size, note = self.groups.popleft()
            retired.update(map(id, old))
            self.notes = (self.notes + "\n" + note)[-5000:]
            self.size -= size
        if self.summary is not None:
            retired.add(id(self.summary))
        self.summary = untrusted_context_message(
            "Earlier workspace actions (abridged, use recent results first)",
            self.notes + ("\nLatest failing tests:\n" + self.failure if self.failure else ""),
        )
        kept = [message for message in messages if id(message) not in retired]
        # A synthetic result must never become the newest user instruction.
        kept.insert(_user_anchor(kept), self.summary)
        messages[:] = kept


_TEST_COMMAND = re.compile(
    r"(?:^|[&|;\n])\s*(?:python(?:3(?:\.\d+)?)?(?:\.exe)?\s+-m\s+)?"
    r"(?:pytest|unittest|vitest|jest|go test|cargo test|npm (?:run )?test|pnpm test|yarn test|dotnet test)\b", re.I,
)
_TEST_FAILURE = re.compile(r"(?im)^\s*(?:FAILED \(|FAIL\s+|[1-9]\d* failed\b|=+ .*?\b[1-9]\d* failed\b)")


def check_test_claim(answer, events):
    """Check positive test claims against command evidence, without running code."""
    if not re.search(r"\b(?:tests? (?:all )?pass(?:ed|ing)?|\d+ (?:tests? )?passed|all (?:tests|checks) (?:are )?green)\b", answer, re.I):
        return None
    for event in reversed(events):
        if event["tool"] in {"write_file", "edit_file"} and event.get("exit_code") == 0:
            command = _command(event)
            if re.search(r"\.(?:py|[jt]sx?|go|rs|java|cs|cpp|rb|php)\b", command.partition("\n")[0], re.I):
                return "Source or tests changed after the last recorded test run."
        if event["tool"] not in {"bash", "python"}:
            continue
        if not _TEST_COMMAND.search(event.get("command") or ""):
            continue
        if event.get("exit_code") != 0 or _TEST_FAILURE.search(event.get("output") or ""):
            return "The latest recorded test command showed a failure."
        return None
    return "No recognized test command confirms the reported pass."
