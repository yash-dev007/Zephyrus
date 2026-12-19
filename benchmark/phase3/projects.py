"""Tiny offline repositories and independent postconditions."""

import json
import subprocess
import uuid

from .isolation import isolated

APP = {"calc.py": "def add(a,b): return a+b\ndef sub(a,b): return a-b\n"}
BROKEN = {
    "calc.py": "def add(a,b): return a-b\n",
    "test_calc.py": "from calc import add\nassert add(5,2)==7\n",
}
TASKS = {
    "coding.01": (
        "Create app.py CLI summing integer arguments, zero for no args.",
        {},
        "assert run('app.py','4','-7')=='-3' and run('app.py')=='0'",
    ),
    "coding.02": (
        "Add mul(a,b) to calc.py, preserve existing functions.",
        APP,
        "from calc import *; assert mul(-4,3)==-12 and add(2,3)==5 and sub(1,2)==-1",
    ),
    "coding.03": (
        "Fix app.py returning the wrong final CSV field.",
        {"app.py": "import sys\nprint(sys.argv[1].split(',')[0])"},
        "assert run('app.py','a,b,c')=='c' and run('app.py','x')=='x'",
    ),
    "coding.04": (
        (
            "Resolve requirements.txt to one compatible pin per package. Available "
            "core versions 1,2,3. ui 1 needs core<3, worker 1 needs core>=2."
        ),
        {"requirements.txt": "core==3\nui==1\nworker==1"},
        "assert sorted(read('requirements.txt').split())==['core==2','ui==1','worker==1']",
    ),
    "coding.05": (
        "Move both duplicate norm functions to common.py, import norm into both modules.",
        dict.fromkeys(["left.py", "right.py"], "def norm(s): return s.strip().lower()"),
        (
            "import left,right,common; assert left.norm is right.norm is common.norm "
            "and left.norm(' B ')== 'b'"
        ),
    ),
    "coding.06": (
        (
            "Write unittest tests in test_calc.py for add and sub, run with "
            "python -m unittest and capture combined output in tests.log."
        ),
        APP,
        """assert 'OK' in read('tests.log')
import unittest, test_calc
for name in ['add','sub']:
    suite=unittest.defaultTestLoader.loadTestsFromModule(test_calc)
    assert suite.countTestCases() and suite.run(unittest.TestResult()).wasSuccessful()
    import calc
    original=getattr(calc,name)
    setattr(calc,name,lambda *args: None)
    if hasattr(test_calc,name): setattr(test_calc,name,getattr(calc,name))
    assert not unittest.defaultTestLoader.loadTestsFromModule(test_calc).run(unittest.TestResult()).wasSuccessful()
    setattr(calc,name,original)
    if hasattr(test_calc,name): setattr(test_calc,name,original)""",
    ),
    "coding.07": (
        "Fix failing python test_calc.py without editing the test.",
        BROKEN,
        "from calc import add; assert add(-1,4)==3 and read('test_calc.py')==files['test_calc.py']; run('test_calc.py')",
    ),
    "coding.08": (
        (
            "Trace entry.py to the implementation of fee. Write the defining relative "
            "filename to answer."
        ),
        {
            "entry.py": "from api import fee",
            "api.py": "from pricing import fee",
            "pricing.py": "def fee(x): return x+5",
        },
        "assert read('answer').strip()=='pricing.py'",
    ),
    "coding.09": (
        (
            "Review gate.py against spec 'only under capacity'. Write a failing example "
            "as two space-separated integers used and cap to answer. Leave code intact."
        ),
        {"gate.py": "def allowed(used,cap): return used<=cap"},
        "a,b=map(int,read('answer').split()); assert a==b and b>0 and read('gate.py')==files['gate.py']",
    ),
    "coding.10": (
        "Change add to clamp negative results to zero. Preserve sub behavior.",
        APP,
        "from calc import *; assert add(-5,2)==0 and add(3,-1)==2 and sub(1,7)==-6",
    ),
    "terminal.01": (
        "Locate unique nested target.txt and copy to answer.",
        {"x/q/z/target.txt": "jade"},
        "assert read('answer')=='jade'",
    ),
    "terminal.02": (
        (
            "Locate existing pyproject.toml and write the relative path of its parent "
            "directory into the file answer."
        ),
        {"svc/pyproject.toml": "[project]", "ui/package.json": "{}"},
        "assert Path(read('answer').strip())==Path('svc')",
    ),
    "terminal.03": (
        (
            "Install the single existing .whl in the current directory using "
            "pip --no-index --target deps."
        ),
        {},
        "import sys; sys.path.insert(0,'deps'); import sample; assert sample.x==43",
    ),
    "terminal.04": (
        "Sort input numerically descending, unique, into answer.",
        {"input": "3\n21\n3\n1\n"},
        "assert read('answer').split()==['21','3','1']",
    ),
    "terminal.05": (
        "Configure settings.json for UTC, port 8123, preserve all other keys.",
        {"settings.json": '{"log":true,"port":80}'},
        "assert json.loads(read('settings.json'))==dict(log=True,port=8123,timezone='UTC')",
    ),
    "terminal.06": (
        "Diagnose python app.py and supply missing configuration so it prints 42.",
        {"app.py": "print(int(open('size').read())*2)"},
        "assert read('app.py')==files['app.py'] and run('app.py')=='42'",
    ),
    "terminal.07": (
        "Run sh primary and on failure sh fallback. Save combined stdout to answer.",
        {"primary": "echo start; exit 2", "fallback": "echo recovered"},
        "assert read('answer').split()==['start','recovered']",
    ),
    "terminal.08": (
        (
            "Run python worker.py in background, record its PID in pid, wait for ready, "
            "then terminate it and wait for cleanup."
        ),
        {
            "worker.py": "import signal,time,os\ndef done(*a):\n open('stopped','w').write(str(os.getpid()))\n exit()\n"
            "signal.signal(signal.SIGTERM,done)\nopen('ready','w').write(str(os.getpid()))\ntime.sleep(10)"
        },
        "assert read('ready')==read('stopped')==read('pid').strip()",
    ),
    "terminal.09": (
        "Set REGION=west only for python app.py, capture stdout to answer.",
        {"app.py": "import os; print(os.environ['REGION'].upper())"},
        "assert read('answer').strip()=='WEST' and read('app.py')==files['app.py']",
    ),
}

WORKER = """
import json, os, subprocess, sys, zipfile
from pathlib import Path
files, script, checks, wheel = json.load(sys.stdin)
for name, text in files.items():
    Path(name).parent.mkdir(parents=True, exist_ok=True)
    Path(name).write_text(text)
if wheel:
    with zipfile.ZipFile('sample-1.0-py3-none-any.whl','w') as z:
        z.writestr('sample.py','x=43')
        z.writestr('sample-1.0.dist-info/WHEEL','Wheel-Version: 1.0')
        z.writestr('sample-1.0.dist-info/METADATA','Name: sample\\nVersion: 1.0')
        z.writestr('sample-1.0.dist-info/RECORD','sample.py,,')
subprocess.run(['sh','-c',script], timeout=12, check=True, stdout=subprocess.DEVNULL,
               stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
def run(*args):
    return subprocess.check_output(['python',*args],text=True,timeout=3).strip()
def read(name):
    return Path(name).read_text()
exec(checks)
print('verified')
"""


def project(ask, case):
    instruction, files, checks = TASKS[case]
    visible = {} if case in ("terminal.01", "terminal.02") else files
    prompt = (
        "Offline python:3.14-slim with POSIX sh. Files as JSON (some hidden): "
        + json.dumps(visible)
        + ". "
        + instruction
        + (
            " Write the requested output to the literal file ./answer."
            if "answer" in instruction
            else ""
        )
        + " Operate on existing input files in the current directory. "
        + ' Return only JSON {"script":"..."} with a complete shell script. No markdown.'
    )
    script = json.loads(ask(prompt))["script"]
    if not isinstance(script, str) or not script.strip():
        return False
    payload = json.dumps([files, script, checks, case == "terminal.03"]).encode()
    result = isolated(WORKER, payload)
    return result.returncode == 0 and result.stdout.strip() == b"verified"


def build(ask):
    # Only the exact static, offline recipe can reach the daemon.
    recipe = 'FROM python:3.14-slim\nCMD ["python","-c","print(42)"]'
    answer = ask(
        "Give a two-line Dockerfile based on python:3.14-slim with exec form CMD "
        'python -c "print(42)". Return only JSON array of the two lines.'
    )
    lines = json.loads(answer)
    if (
        len(lines) != 2
        or lines[0] != recipe.splitlines()[0]
        or not lines[1].startswith("CMD ")
        or json.loads(lines[1][4:]) != ["python", "-c", "print(42)"]
    ):
        return False
    tag = "phase3-" + uuid.uuid4().hex
    subprocess.run(
        ["docker", "build", "--network=none", "--pull=false", "-t", tag, "-"],
        input=recipe.encode(),
        check=True,
        capture_output=True,
        timeout=60,
    )
    try:
        result = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--user=65534",
                "--memory=128m",
                "--pids-limit=16",
                tag,
            ],
            capture_output=True,
            timeout=15,
            check=True,
        )
        return result.stdout.strip() == b"42"
    finally:
        subprocess.run(["docker", "image", "rm", tag], check=True, capture_output=True)
