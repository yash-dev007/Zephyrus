"""Windows desktop companion for the local Zephyrus Compose deployment."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

# Keep this process independent of the app. Importing core or src on Windows
# can open SQLite handles against the database already mounted by Docker.
def _publish(path, text):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".env.", delete=False) as tmp:
        tmp.write(text.encode("utf8"))
    try:
        for attempt in range(6):
            try:
                os.replace(tmp.name, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.05)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


ROOT = Path(__file__).resolve().parents[1]
CONTROL = ROOT / "tmp" / "workspace-picker"
ENV = ROOT / ".env"
MOUNT = re.compile(r"(?m)^AGENT_WORKSPACE=([^\r\n]*)")

_last_log = {}


def _log_error(exc):
    """Record helper failures (throttled) instead of dying/swallowing silently.

    This process runs under pythonw with no console, so without a log file a
    startup or dialog failure is completely invisible to the user.
    """
    import traceback

    key = f"{type(exc).__name__}:{exc}"
    now = time.monotonic()
    if now - _last_log.get(key, 0) < 60:
        return
    _last_log[key] = now
    try:
        with open(CONTROL / "helper.log", "a", encoding="utf8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
            fh.write("".join(traceback.format_exception(exc)))
    except OSError:
        pass


def _validate(path):
    if not path.is_dir() or path.parent == path or path == Path.home():
        raise ValueError("Choose a project directory, not a drive or home directory.")
    if ROOT == path or ROOT in path.parents or path in ROOT.parents or path in Path.home().parents:
        raise ValueError("Choose a separate project outside the Zephyrus installation.")
    private = {".git", ".env", ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker",
               "appdata", "windows", "program files", "programdata"}
    if path.name.casefold() == "users" or any(part.casefold() in private for part in path.parts):
        raise ValueError("Choose a project outside private and system directories.")
    if path.drive.startswith("\\\\") or any(c in str(path) for c in "$#'\"\r\n,"):
        raise ValueError("Choose a local project path without quotes, commas, # or $.")
    try:
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError as exc:
        raise ValueError("Choose a writable project folder.") from exc


def _compose(*args, timeout=90):
    env = os.environ.copy()
    env.pop("AGENT_WORKSPACE", None)
    return subprocess.run(
        ["docker", "compose", *args], cwd=ROOT, env=env, check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def _apply(path):
    config = json.loads(_compose("config", "--format", "json"))
    for name in ("agent", "zephyrus"):
        mounts = config["services"][name]["volumes"]
        if not any(m.get("target") == "/workspace" and Path(m["source"]) == path for m in mounts):
            raise RuntimeError("Compose did not resolve the selected mount.")
    _compose("up", "-d", "--no-build", "--no-deps", "--wait", "--wait-timeout", "50",
             "agent", "zephyrus")
    port = next(p["published"] for p in config["services"]["zephyrus"]["ports"]
                if str(p["target"]) == "7000")
    for _ in range(35):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError("The app did not return after switching projects.")


def _switch(original, old, new):
    if ENV.read_bytes().decode("utf8") != original:
        raise ValueError("The configuration changed. Please select the folder again.")
    updated = MOUNT.sub(lambda _: "AGENT_WORKSPACE=" + new.as_posix(), original)
    # Keep unrelated settings and their original line endings byte-for-byte.
    _publish(ENV, updated)
    try:
        _apply(new)
    except Exception:
        if ENV.read_bytes().decode("utf8") != updated:
            raise RuntimeError("Configuration changed during the switch. Check Docker Desktop.")
        _publish(ENV, original)
        try:
            _apply(old)
        except Exception:
            raise RuntimeError("Previous settings restored. Run docker compose up -d to reconnect.")
        raise RuntimeError("Switch failed. The previous workspace was restored.")


def _pick(report):
    import tkinter as tk
    from tkinter import filedialog, messagebox

    original = ENV.read_bytes().decode("utf8")
    matches = MOUNT.findall(original)
    if len(matches) != 1:
        raise ValueError("Set one AGENT_WORKSPACE entry in the project's .env file.")
    current = Path(matches[0].strip().strip("\"'")).resolve()
    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        selected = filedialog.askdirectory(parent=root, title="Choose project folder",
                                            initialdir=str(current), mustexist=True)
        if not selected:
            return "cancelled"
        folder = Path(selected).resolve(strict=True)
        _validate(folder)
        if folder == current:
            return "selected"
        if not messagebox.askokcancel(
            "Switch Zephyrus workspace?",
            f"Share this folder with Zephyrus for reading and writing?\n\n{folder}\n\n"
            "This changes the workspace for all chats and restarts the app and coding "
            "containers. Finish any running tasks before continuing.",
            parent=root, default="cancel",
        ):
            return "cancelled"
    finally:
        root.destroy()
    report("switching")
    _switch(original, current, folder)
    return "selected"


def main():
    if sys.platform != "win32":
        raise SystemExit("Run the picker on the Windows desktop.")
    import msvcrt
    CONTROL.mkdir(parents=True, exist_ok=True)
    # One instance per checkout. Never execute a path or command from a request.
    lock = open(ROOT / "tmp" / "workspace-picker.lock", "a+b")
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        return
    request = CONTROL / "request.json"
    # A machine shutdown can interrupt a previous dialog.
    if request.exists() and abs(time.time() - request.stat().st_mtime) > 20:
        request.unlink(missing_ok=True)
    while True:
        try:
            if not (CONTROL / "ready").exists() or time.time() - (CONTROL / "ready").stat().st_mtime > 3:
                _publish(CONTROL / "ready", "1")
            if not request.exists() or abs(time.time() - request.stat().st_mtime) > 20:
                continue
            ticket = uuid.UUID(json.loads(request.read_text(encoding="utf8"))["ticket"]).hex

            def report(state, detail=None):
                _publish(CONTROL / "result.json", json.dumps({
                    "ticket": ticket, "state": state, "detail": detail,
                }))
            try:
                report("waiting")
                report(_pick(report))
            except (ValueError, RuntimeError) as exc:
                _log_error(exc)
                report("error", str(exc))
            except Exception as exc:
                _log_error(exc)
                report("error", "Could not open the Windows dialog or reach Docker Desktop.")
            finally:
                request.unlink(missing_ok=True)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            _log_error(exc)
        finally:
            time.sleep(0.5)


if __name__ == "__main__":
    main()
