"""Workspace API - browse server directories to pick a tool workspace folder."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from core.atomic_io import atomic_write_json
from urllib.parse import urlsplit
from fastapi.responses import JSONResponse
from fastapi import APIRouter, Request, HTTPException, Query

from src.auth_helpers import get_current_user
from src.tool_security import owner_is_admin_or_single_user

# Cap entries returned per directory (mirrors filesystem_tools._CODENAV_MAX_HITS).
# A huge directory shouldn't dump thousands of rows into the picker; the user can
# type/paste a path to jump straight in instead.
_MAX_BROWSE_DIRS = 500


_picker_lock = threading.Lock()
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}

# Tk uses the Windows shell folder dialog on Windows. Keep its UI thread
# isolated from the ASGI event loop and from other requests.
_PICKER_SCRIPT = """
import json, sys, tkinter
from tkinter import filedialog
root = tkinter.Tk()
root.withdraw()
try:
    root.attributes("-topmost", True)
    folder = filedialog.askdirectory(parent=root, title="Choose project folder",
                                     initialdir=json.load(sys.stdin), mustexist=True)
    print(json.dumps(folder or ""))
finally:
    root.destroy()
"""


def _pick_windows_folder(initial: str) -> str:
    result = subprocess.run(
        [sys.executable, "-I", "-c", _PICKER_SCRIPT],
        input=json.dumps(initial), capture_output=True, text=True,
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=300, check=True,
    )
    return json.loads(result.stdout)


_MAC_PICKER = """
on run argv
    try
        set startFolder to POSIX file (item 1 of argv) as alias
        return POSIX path of (choose folder with prompt "Choose project folder" default location startFolder)
    on error number -128
        return ""
    end try
end run
"""


def _pick_folder(initial: str):
    """A path means selected, empty means cancelled, None requests server browsing."""
    if sys.platform == "win32":
        if getattr(sys, "frozen", False) or os.environ.get("SESSIONNAME", "").lower() == "services":
            return None
        return _pick_windows_folder(initial)
    if sys.platform == "darwin":
        if os.environ.get("SSH_CONNECTION"):
            return None
        command = ["/usr/bin/osascript", "-e", _MAC_PICKER, initial]
    elif sys.platform.startswith("linux"):
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return None
        zenity = shutil.which("zenity")
        kdialog = shutil.which("kdialog")
        if kdialog and ("KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper() or not zenity):
            command = [kdialog, "--getexistingdirectory", initial, "--title", "Choose project folder"]
        elif zenity:
            command = [zenity, "--file-selection", "--directory", "--title=Choose project folder",
                       "--filename=" + os.path.join(initial, "")]
        else:
            return None
    else:
        return None
    result = subprocess.run(command, capture_output=True, timeout=300)
    if result.returncode:
        # Linux dialogs use exit 1 for Cancel. A missing display or broken
        # installation should still let the user browse the server.
        if sys.platform.startswith("linux") and result.returncode == 1 and not result.stderr:
            return ""
        return None
    return result.stdout.decode("utf-8").removesuffix("\n")


def _local_desktop(request: Request) -> bool:
    return (
        request.client is not None and request.client.host in _LOOPBACK
        and request.url.hostname in _LOOPBACK
        and not any(header in request.headers for header in ("forwarded", "x-forwarded-for"))
    )


def _picker_directory():
    folder = os.getenv("ZEPHYRUS_PICKER_DIR")
    return Path(folder) if folder and os.getenv("ZEPHYRUS_AGENT_SOCKET") else None


def _recent(path, age):
    try:
        return abs(time.time() - path.stat().st_mtime) < age
    except OSError:
        return False


def _request_windows_pick(folder):
    if not _recent(folder / "ready", 12):
        # The host helper (scripts/windows_workspace_picker.py) is not running.
        # Signal that distinctly so the UI can tell the user to start it,
        # instead of silently degrading to the server-side browser.
        return {"native": False, "picker_offline": True}
    with _picker_lock:
        request = folder / "request.json"
        if _recent(request, 600):
            raise HTTPException(409, "A Windows folder dialog is already open.")
        ticket = uuid.uuid4().hex
        try:
            atomic_write_json(request, {"ticket": ticket})
        except OSError as exc:
            raise HTTPException(503, "Cannot write the folder request. Check the Docker picker directory permissions and disk space.") from exc
        return {"native": True, "ticket": ticket}


def setup_workspace_routes():
    router = APIRouter(prefix="/api/workspace", tags=["workspace"])

    @router.post("/pick")
    def pick(request: Request, options: dict):
        """Open a desktop dialog only for a same-origin local user."""
        if not owner_is_admin_or_single_user(get_current_user(request)):
            raise HTTPException(403, "Workspace selection is admin-only")
        if os.environ.get("ZEPHYRUS_AGENT_SOCKET"):
            folder = _picker_directory()
            if not folder or request.url.hostname not in _LOOPBACK:
                return {"native": False}
            if request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}":
                raise HTTPException(403, "Open the folder picker from Zephyrus.")
            return _request_windows_pick(folder)
        if not _local_desktop(request):
            return {"native": False}
        origin = urlsplit(request.headers.get("origin", ""))
        if (origin.scheme, origin.netloc) != (request.url.scheme, request.url.netloc):
            raise HTTPException(403, "Open the folder picker from Zephyrus.")
        if not _picker_lock.acquire(blocking=False):
            raise HTTPException(409, "A folder dialog is already open.")
        try:
            initial = options.get("path")
            if not isinstance(initial, str) or not os.path.isdir(initial):
                initial = os.path.expanduser("~")
            try:
                selected = _pick_folder(initial)
            except (OSError, subprocess.SubprocessError, ValueError):
                return {"native": False}
            if selected is None:
                return {"native": False}
            if not selected:
                return {"native": True, "path": None}
            from src.tool_execution import vet_workspace
            # Never silently bind a different folder when a POSIX name ends in whitespace.
            path = vet_workspace(selected) if selected == selected.strip() else None
            if not path:
                raise HTTPException(400, "Choose a writable project folder, not a drive root or protected folder.")
            return {"native": True, "path": path}
        finally:
            _picker_lock.release()

    @router.get("/pick/{ticket}")
    def pick_status(request: Request, ticket: uuid.UUID):
        if not owner_is_admin_or_single_user(get_current_user(request)):
            raise HTTPException(403, "Workspace selection is admin-only")
        folder = _picker_directory()
        if not folder:
            raise HTTPException(404)
        try:
            result = json.loads((folder / "result.json").read_text(encoding="utf8"))
        except (OSError, ValueError):
            result = {}
        if not isinstance(result, dict) or result.get("ticket") != ticket.hex:
            return {"state": "waiting"}
        if result.get("state") == "selected":
            from src.tool_execution import vet_workspace
            if not vet_workspace("/workspace"):
                raise HTTPException(409, "The new project mount is not writable.")
            return {"state": "selected", "path": "/workspace",
                    "label": os.path.basename(os.getenv("ZEPHYRUS_PROJECT_SOURCE", ""))}
        return {"state": result.get("state"), "detail": result.get("detail")}

    @router.get("/browse")
    def browse(request: Request, path: str = Query(default="")):
        """List subdirectories of `path` (default: home) so the UI can navigate
        the server filesystem and pick a workspace folder. Directories only.

        ADMIN-ONLY: this enumerates the server filesystem, so it is gated the
        same way the file/shell tools are (read_file/write_file/bash are in
        NON_ADMIN_BLOCKED_TOOLS). A non-admin who can't use those tools must not
        be able to map the host's directory tree either.
        """
        owner = get_current_user(request)
        if not owner_is_admin_or_single_user(owner):
            raise HTTPException(status_code=403, detail="Workspace browsing is admin-only")

        if os.environ.get("ZEPHYRUS_AGENT_SOCKET"):
            from src.tool_execution import vet_workspace
            return {"path": "/workspace", "parent": None, "dirs": [], "truncated": False,
                    "docker_workspace": True,
                    "label": os.path.basename(os.getenv("ZEPHYRUS_PROJECT_SOURCE", "")),
                    "selectable": vet_workspace("/workspace") is not None}

        # Resolve symlinks so the reported path is canonical and the UI navigates
        # real directories (defends against symlink games in displayed paths).
        target = os.path.realpath(os.path.expanduser(path.strip() or "~"))
        if not os.path.isdir(target):
            raise HTTPException(404, "Folder not found")

        dirs = []
        try:
            with os.scandir(target) as it:
                for entry in it:
                    try:
                        # Don't follow symlinks when classifying - a symlinked
                        # dir is skipped rather than letting the browser wander
                        # off via a link. Hidden entries are omitted.
                        if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                            # Build the child path server-side with os.path.join
                            # so it's correct on Windows (backslashes) and Linux.
                            dirs.append({"name": entry.name, "path": os.path.join(target, entry.name)})
                    except OSError:
                        continue
        except (PermissionError, OSError):
            dirs = []

        dirs_sorted = sorted(dirs, key=lambda d: d["name"].lower())
        truncated = len(dirs_sorted) > _MAX_BROWSE_DIRS
        parent = os.path.dirname(target)
        from src.tool_execution import vet_workspace
        return {
            "path": target,
            "parent": parent if parent and parent != target else None,
            "dirs": dirs_sorted[:_MAX_BROWSE_DIRS],
            "truncated": truncated,
            # Whether this directory may be bound as a workspace (filesystem
            # roots, sensitive dirs, and unwritable dirs may be browsed through
            # but not chosen).
            "selectable": vet_workspace(target) is not None,
        }

    @router.get("/vet")
    def vet(request: Request, path: str = Query(default="")):
        """Validate a workspace path without binding it.

        The UI calls this before persisting a manually typed path (/workspace
        set) so a typo, file path, deleted folder, sensitive dir, unwritable
        dir, or filesystem root is rejected up front with the canonical path
        returned on success, instead of being stored client-side and silently
        dropped at chat time. Admin-gated like /browse: it confirms path
        existence on the host.
        """
        owner = get_current_user(request)
        if not owner_is_admin_or_single_user(owner):
            raise HTTPException(status_code=403, detail="Workspace selection is admin-only")
        from src.tool_execution import vet_workspace
        resolved = vet_workspace(path)
        return {"ok": resolved is not None, "path": resolved}

    @router.post("/git")
    def git_project(request: Request, options: dict):
        owner = get_current_user(request)
        if not owner_is_admin_or_single_user(owner):
            raise HTTPException(403, "Project changes are admin-only.")
        if request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}":
            raise HTTPException(403, "Open Changes from Zephyrus.")
        action = options.get("action", "summary")
        if action not in ("summary", "info", "create") or not isinstance(options.get("path"), str):
            raise HTTPException(400, "Invalid project request.")
        if action == "create" and not _local_desktop(request):
            raise HTTPException(403, "Create worktrees on the local desktop.")
        page = options.get("page", 0)
        index = options.get("file_id")
        if (type(page) is not int or not 0 <= page <= 100000 or
                (index is not None and type(index) is not int) or
                any(not isinstance(options.get(k, ""), str) for k in ("branch", "ticket", "base", "revision"))):
            raise HTTPException(400, "Invalid project options.")
        from services.workspace_git import workspace_git
        try:
            result = workspace_git(owner or "", options["path"], action=action, page=page, file_id=index,
                                   **{k: options.get(k, "") for k in ("branch", "ticket", "base", "revision")})
        except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
            raise HTTPException(409, "Project unavailable. Check the folder and refresh.") from exc
        if not _local_desktop(request):
            result["can_create"] = False
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    return router
