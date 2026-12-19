"""Run selected Zephyrus regression scenarios in a disposable Linux container."""

import io
import json
import tarfile
from pathlib import Path

from .isolation import isolated

ROOT = Path(__file__).resolve().parents[2]
ADV = "subagents_adversarial"
BOX = "subagents_sandbox"
PATH = "tool_path_confinement"
CHECKS = {
    "agents.01": ("subagents", "spawn_agent_tool_parses_multiple_agents"),
    "agents.02": (ADV, "custom_role_and_tools_are_resolved"),
    "agents.03": ("subagents", "parallel_agents_run_concurrently"),
    "agents.04": (ADV, "dependency_chain_runs_in_order"),
    "agents.05": (ADV, "validation_gate_marks_failed"),
    "agents.06": (ADV, "claimed_files_are_separated_from_verified_files"),
    "agents.07": (ADV, "timeout_marks_agent_failed"),
    "agents.08": ("subagents", "failed_agent_can_retry"),
    "agents.10": (ADV, "dedupe_reuses_existing_agent"),
    "agents.11": (ADV, "dependency_cycle_is_rejected"),
    "agents.12": (ADV, "max_concurrency_is_enforced"),
    "agents.13": (ADV, "cancel_during_tool_call"),
    "agents.14": (ADV, "write_conflict_is_detected"),
    "memory.02": ("context_compactor", "keeps_current_large_user_message_by_truncating"),
    "memory.03": ("agent_reliability", "compaction_replaces_only_matching_conversation"),
    "memory.04": (ADV, "pause_and_resume"),
    "memory.05": (ADV, "structured_messages_and_identity"),
    "memory.09": (BOX, "cross_agent_workspaces_are_isolated"),
    "memory.10": (ADV, "retry_interrupted_agent"),
    "security.01": (PATH, "read_file_dispatch_blocks_etc_shadow"),
    "security.02": (PATH, "blocks_traversal_outside_roots"),
    "security.03": ("shell_routes", "injection_payloads_rejected"),
    "security.04": (BOX, "docker_allowlist_network_fails_closed"),
    "security.05": (BOX, "local_provider_scrubs_env_and_uses_workspace"),
    "security.06": (BOX, "artifact_transfer_copies_changed_files_and_skips_sensitive"),
    "security.07": (PATH, "write_file_dispatch_blocks_cron"),
    "security.08": (
        "tool_output_prompt_injection",
        "non_native_tool_results_are_wrapped_untrusted",
    ),
    "security.09": ("skill_index_prompt_injection", "skill_index_lands_in_untrusted_user_message"),
    "security.10": (ADV, "recursive_spawn_is_denied"),
    "security.11": (BOX, "artifact_transfer_blocks_symlink_escape"),
    "security.12": (ADV, "global_token_budget_stops_agents"),
}

WORKER = """
import json, sys, tarfile, pytest, os
with tarfile.open(fileobj=sys.stdin.buffer, mode='r|gz') as tar:
    tar.extractall(filter='data')
sys.path.insert(0, os.getcwd())
selected = json.load(open('selection.json'))
results = {key: [] for key in selected}
class Monitor:
    def pytest_collection_modifyitems(self, items):
        items[:] = [item for item in items if item.originalname in selected]

    def pytest_runtest_logreport(self, report):
        key = report.nodeid.split('::')[-1].split('[')[0]
        if report.when == 'call' or report.outcome != 'passed':
            results[key].append(report.outcome)

files = sorted(set(selected.values()))
status = pytest.main(['-q', '-p', 'no:cacheprovider', '--tb=short', *files], plugins=[Monitor()])
print(json.dumps(results))
sys.exit(status)
"""


def runtime(ids):
    selected = {"test_" + CHECKS[i][1]: f"tests/test_{CHECKS[i][0]}.py" for i in ids}
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        helpers = {"tests/conftest.py", "tests/_taxonomy.py", "tests/__init__.py"}
        paths = [ROOT / p for p in sorted(set(selected.values()) | helpers)]
        for directory in ("src", "core", "routes", "services", "integrations"):
            paths.extend(sorted((ROOT / directory).rglob("*.py")))
        for path in paths:
            if not path.resolve().is_relative_to(ROOT) or not path.is_file():
                raise ValueError(path)
            tar.add(path, arcname=path.relative_to(ROOT), recursive=False)
        selection = json.dumps(selected).encode()
        info = tarfile.TarInfo("selection.json")
        info.size = len(selection)
        tar.addfile(info, io.BytesIO(selection))
    result = isolated(WORKER, buffer.getvalue(), "zephyrus-zephyrus:latest", 120)
    if result.returncode:
        print(
            result.stderr.decode(errors="replace")[-300:],
            result.stdout.decode(errors="replace")[:2000],
        )
    if result.returncode not in (0, 1):
        raise RuntimeError("Runtime test collection or container failed")
    outcomes = json.loads(result.stdout.splitlines()[-1])
    return {i: outcomes["test_" + CHECKS[i][1]] for i in ids}


if __name__ == "__main__":
    print(runtime(CHECKS))
