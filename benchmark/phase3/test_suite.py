"""Pure tests of the inventory, grading and Docker boundary. No container or model calls."""

import json
import unittest
from unittest.mock import Mock, patch

from . import projects, reasoning, retrieval, runtime
from .__main__ import IDS, summarize
from .answer import fixture_key, fixture_result
from .isolation import isolated


class SuiteTests(unittest.TestCase):
    def test_fixture_paths_and_listing(self):
        files = {"A.txt": "A", "data/B.txt": "B"}
        for name in ("A.txt", "./A.txt", "/work/A.txt"):
            key = fixture_key("/work", name)
            self.assertEqual(fixture_result(files, "read_file", key)["output"], "A")
        root = fixture_key("/work", "/work")
        self.assertEqual(fixture_result(files, "ls", root)["output"], "A.txt\ndata")
        self.assertEqual(fixture_result(files, "read_file", "missing")["exit_code"], 1)

    def test_fallback_requires_one_successful_direct_read(self):
        ask = Mock(return_value="K94", trace=[["read_file", "cache.txt"]])
        self.assertTrue(retrieval.retrieve(ask, "tools.05"))
        ask.trace.insert(0, ["ls", "."])
        self.assertFalse(retrieval.retrieve(ask, "tools.05"))

    def test_project_prompts_exclude_unrelated_output_files(self):
        for case in ("coding.04", "coding.10"):
            ask = Mock(return_value='{"script":""}')
            self.assertFalse(projects.project(ask, case))
            self.assertNotIn("./answer", ask.call_args.args[0])

    def test_unique_coverage(self):
        groups = [
            *projects.TASKS,
            *runtime.CHECKS,
            *reasoning.CASES,
            "terminal.10",
            "memory.06",
            "general.04",
            "general.09",
            *(f"tools.{n:02}" for n in range(1, len(retrieval.TOOLS) + 1)),
            *(f"research.{n:02}" for n in range(1, len(retrieval.RESEARCH) + 1)),
        ]
        self.assertEqual(87, len(IDS))
        self.assertCountEqual(groups, IDS)
        self.assertTrue(all(i in runtime.CHECKS for i in IDS if i.startswith("security.")))
        for _, _, check in projects.TASKS.values():
            compile(check, "verifier", "exec")

    def test_mismatched_or_missing_sources(self):
        ask = Mock(return_value=json.dumps({"answer": 325, "sources": ["A", "B"]}))
        ask.trace = [["read_file", "index.txt"], ["read_file", "A.txt"]]
        self.assertFalse(retrieval.research(ask, 0))
        ask.trace.append(["read_file", "B.txt"])
        self.assertTrue(retrieval.research(ask, 0))
        ask.return_value = json.dumps({"answer": 325, "sources": ["A", "B", "Z"]})
        self.assertFalse(retrieval.research(ask, 0))

    def test_parallel_needs_overlap(self):
        ask = Mock(
            return_value="26", peak=1, trace=[["read_file", "a.txt"], ["read_file", "b.txt"]]
        )
        self.assertFalse(retrieval.retrieve(ask, "tools.04"))
        ask.peak = 2
        self.assertTrue(retrieval.retrieve(ask, "tools.04"))

    def test_repeated_failures_do_not_pass(self):
        ask = Mock(
            return_value="west",
            trace=[
                ["read_file", "first.txt"],
                ["read_file", "first.txt"],
                ["read_file", "alternate.txt"],
            ],
        )
        self.assertFalse(retrieval.retrieve(ask, "tools.10"))

    def test_score_counts_failures_and_repeats(self):
        self.assertEqual(
            summarize([{"id": "general.01", "passed": x} for x in [True, False]]),
            {"categories": {"general": [1, 2]}, "passed": 1, "total": 2, "score": 5},
        )

    @patch("subprocess.run")
    def test_docker_recipe_is_allowlisted(self, run):
        self.assertFalse(projects.build(lambda prompt: '["FROM python:3.14-slim","RUN true"]'))
        run.assert_not_called()

    @patch("subprocess.run")
    def test_no_host_execution_or_mount(self, run):
        isolated("pass", b"dummy")
        args = run.call_args.args[0]
        self.assertEqual(args[:2], ["docker", "run"])
        for flag in [
            "--rm",
            "--network=none",
            "--cap-drop=ALL",
            "--read-only",
            "--user=65534:65534",
        ]:
            self.assertIn(flag, args)
        self.assertFalse(
            any(x.startswith(("-v", "--volume", "--mount", "--privileged")) for x in args)
        )
        self.assertEqual(run.call_args.kwargs["input"], b"dummy")


if __name__ == "__main__":
    unittest.main()
