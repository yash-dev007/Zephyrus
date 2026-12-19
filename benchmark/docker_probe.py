"""Send only selected workspace modules and synthetic benchmarks to a new Docker exec process."""
import argparse
import base64
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def build_script(case, updated, probe=None):
    if probe is None:
        probe = (ROOT / "benchmark" / f"live_{case}.py").read_text(encoding="utf-8")
    if case == "team" and not updated:
        raise ValueError("The team probe requires --updated for the shared budget")
    if not updated:
        return probe
    if case == "model":
        files = ["agent/prepare.py", "agent_loop.py"]
    else:
        files = [p.relative_to(ROOT / "src").as_posix()
                 for p in (ROOT / "src/subagents").rglob("*.py")]
    files += ["agent_runs.py", "turn_budget.py", "llm_core.py"]
    if case == "phase3":
        files += ["agent/prepare.py", "agent_loop.py", "agent/prompts.py", "tool_policy.py"]
    encoded = {f: base64.b64encode((ROOT / "src" / f).read_bytes()).decode() for f in files}
    return f"""
import base64, pathlib, tempfile
import src, src.agent
_overlay = tempfile.TemporaryDirectory()
_root = pathlib.Path(_overlay.name)
for _path, _data in {encoded!r}.items():
    (_root / _path).parent.mkdir(parents=True, exist_ok=True)
    (_root / _path).write_bytes(base64.b64decode(_data))
src.__path__ = [str(_root), *src.__path__]
src.agent.__path__ = [str(_root / 'agent'), *src.agent.__path__]
if {case!r} == 'model':
    import src.agent_loop, src.agent.prepare
    assert pathlib.Path(src.agent_loop.__file__).is_relative_to(_root)
    assert pathlib.Path(src.agent.prepare.__file__).is_relative_to(_root)
else:
    import src.subagents.loop
    assert pathlib.Path(src.subagents.loop.__file__).is_relative_to(_root)
if {case!r} == "phase3":
    import src.agent_loop, src.agent.prepare, src.agent.prompts, src.tool_policy
    for module in (src.agent_loop, src.agent.prepare, src.agent.prompts, src.tool_policy):
        assert pathlib.Path(module.__file__).is_relative_to(_root)
""" + probe


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("model", "child", "team"))
    parser.add_argument("--updated", action="store_true")
    parser.add_argument("--holdout", action="store_true")
    parser.add_argument("--container", default="zephyrus-zephyrus-1")
    args = parser.parse_args()
    flags = ["-e", "PROBE_SET=holdout"] if args.holdout else []
    subprocess.run(["docker", "exec", "-i", *flags, args.container, "python", "-"],
                   input=build_script(args.case, args.updated).encode(), check=True)
