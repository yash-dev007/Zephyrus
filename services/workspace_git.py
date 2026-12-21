"""Read Git status for one approved project and manage native linked checkouts."""
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import uuid
from contextlib import closing
from functools import lru_cache

from fastapi import HTTPException

from src.constants import DATA_DIR
from src.tool_execution import _is_sensitive_path, vet_workspace


@lru_cache(maxsize=1)
def _line_endings():
    # Preserve Git's Windows conversion setting without importing executable helpers.
    for scope in ("--global", "--system"):
        try:
            value = subprocess.check_output(["git", "config", scope, "--get", "core.autocrlf"],
                                            stderr=subprocess.DEVNULL, timeout=3).strip().lower()
        except (OSError, subprocess.SubprocessError):
            continue
        if value in (b"true", b"false", b"input"):
            return value.decode()
    return "false"


def _git(root, *args, limit=8 << 20, timeout=5):
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("GIT_", "SSH_"))}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_LITERAL_PATHSPECS="1", GIT_NO_LAZY_FETCH="1", LC_ALL="C",
               GIT_CEILING_DIRECTORIES=str(root.parent))
    cmd = ["git", "--no-pager", "-c", "core.hooksPath=" + os.devnull,
           "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false",
           "-c", "core.untrackedCache=false", "-c", "gc.auto=0", *args]
    if os.name == "nt" and args[0] != "config":
        local = _git(root, "config", "--local", "--no-includes", "--list", "--name-only", "-z")
        if b"core.autocrlf" not in local.lower().split(b"\0"):
            cmd[1:1] = ["-c", "core.autocrlf=" + _line_endings()]
    if os.environ.get("ZEPHYRUS_AGENT_SOCKET") and root == Path("/workspace"):
        cmd[1:1] = ["-c", "safe.directory=/workspace"]
    try:
        with subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            timer = threading.Timer(timeout, proc.kill)
            timer.start()
            try:
                output = proc.stdout.read(limit + 1)
                if len(output) > limit:
                    proc.kill()
                    raise HTTPException(413, "Too much output to display. Narrow the changes first.")
                if proc.wait():
                    raise HTTPException(409, "Git could not finish. Check the repository and refresh.")
                return output
            finally:
                timer.cancel()
    except FileNotFoundError as exc:
        raise HTTPException(503, "Git or the selected folder is unavailable.") from exc
    except OSError as exc:
        raise HTTPException(503, "Cannot access Git in this folder.") from exc


def _identity(path):
    stat = path.stat()
    return f"{stat.st_dev}:{stat.st_ino}"


def _check_config(root, common):
    # Repository-controlled helper programs must never run during a preview or checkout.
    for name in ("config", "objects", "refs", "HEAD", "index", "worktrees", "objects/info"):
        if (common / name).resolve() != common / name:
            raise HTTPException(403, "External Git metadata is unsupported.")
    if any((common / p).exists() for p in ("objects/info/alternates", "config.worktree", "commondir")):
        raise HTTPException(409, "This repository uses unsupported shared Git settings.")
    keys = _git(root, "config", "--no-includes", "--file", str(common / "config"),
                "--name-only", "--list", "-z").lower().split(b"\0")
    if any(k.startswith((b"filter.", b"include.", b"includeif.", b"credential.",
                         b"core.worktree", b"core.fsmonitor", b"core.sshcommand",
                         b"core.alternaterefscommand", b"extensions.partialclone",
                         b"extensions.worktreeconfig", b"diff.external"))
           or k.endswith((b".promisor", b".command", b".textconv")) for k in keys):
        raise HTTPException(409, "This project uses external Git settings. Review it in Git.")


def _visible(root, name):
    path = root / name
    return (not _is_sensitive_path(str(path)) and not _is_sensitive_path(str(path.resolve()))
            and path.resolve().is_relative_to(root) and not path.is_symlink()
            and not path.name.casefold().startswith(".env."))


def _changes(root, head):
    records = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                   "--ignore-submodules=all", "--find-renames").split(b"\0")
    files = {}
    restricted = False
    rows = iter(records)
    for row in rows:
        if not row:
            continue
        xy = row[:2].decode("ascii")
        name = os.fsdecode(row[3:])
        old = os.fsdecode(next(rows)) if "R" in xy or "C" in xy else ""
        if any(0xDC80 <= ord(c) <= 0xDCFF for c in name + old):
            restricted = True
            continue
        if not _visible(root, name) or (old and not _visible(root, old)):
            restricted = True
            continue
        conflict = "U" in xy or xy in ("AA", "DD")
        kind = ("Conflict" if conflict else "New" if xy == "??" or "A" in xy
                else "Renamed" if old else "Deleted" if "D" in xy else "Edited")
        if name in files:
            files[name].update(kind="Recreated", preview=False)
            continue
        files[name] = dict(name=name, old=old, kind=kind, staged=xy[0] not in " ?",
                           preview=xy != "??" and not conflict, plus=0, minus=0)
    diff = ["diff", "--no-ext-diff", "--no-textconv", "--ignore-submodules=all",
            "--find-renames", head]
    stats = iter(_git(root, *diff, "--numstat", "-z", "--").split(b"\0"))
    for row in stats:
        if not row:
            continue
        plus, minus, path = row.split(b"\t", 2)
        if not path:
            next(stats)
            path = next(stats)
        item = files.get(os.fsdecode(path))
        if not item:
            restricted = True
        elif plus == b"-":
            item.update(kind="Binary", preview=False)
        elif item["preview"]:
            item.update(plus=int(plus), minus=int(minus))
    return list(files.values()), restricted, diff


def _branch(root):
    return _git(root, "branch", "--show-current").decode("utf8", "replace").strip()


def _inspect(root, branch, page, revision, file_id):
    status = _git(root, "status", "--porcelain=v2", "--branch", "-uno", "--ignore-submodules=all")
    oid = status.splitlines()[0].split()[-1].decode("ascii")
    base = oid if oid != "(initial)" else _git(root, "hash-object", "-t", "tree", "--stdin").strip().decode()
    files, restricted, diff = _changes(root, base)
    stamp = hashlib.sha256()
    stamp.update(str((root, _identity(root), branch, oid, restricted, files)).encode("utf8", "surrogatepass"))
    for item in files:
        try:
            st = (root / item["name"]).lstat()
            stamp.update(str((st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode())
        except FileNotFoundError:
            pass
    token = stamp.hexdigest()
    if revision and token != revision:
        raise HTTPException(409, "Files changed. Refresh the summary.")
    if file_id is not None:
        if not revision or not 0 <= file_id < len(files) or not files[file_id]["preview"]:
            raise HTTPException(404, "Preview unavailable.")
        item = files[file_id]
        paths = [p for p in (item["old"], item["name"]) if p]
        # Literal Git pathspecs still recurse into directories on either side of a diff.
        output = _git(root, *diff, "--raw", "-z", "-p", "--", *paths, limit=256 << 10)
        raw, separator, patch = output.partition(b"\0\0")
        if output and (not separator or raw.split(b"\0")[1:] != [os.fsencode(p) for p in paths]):
            raise HTTPException(409, "Preview spans other paths. Review this change in Git.")
        if not all(_visible(root, name) for name in paths):
            raise HTTPException(409, "Files changed. Refresh the summary.")
        return {"patch": patch.decode("utf8", "replace")}
    return dict(revision=token, head=oid, count=len(files), restricted=restricted,
                plus=sum(f["plus"] for f in files), minus=sum(f["minus"] for f in files),
                files=files[page * 100:page * 100 + 100])


def _registry():
    db = sqlite3.connect(Path(DATA_DIR) / "worktrees.sqlite3", timeout=2)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS trees (
        ticket TEXT PRIMARY KEY, owner TEXT, original TEXT, identity TEXT,
        path TEXT UNIQUE, branch TEXT, base TEXT, checkout TEXT)""")
    return db


def _verify_link(path, common):
    link = path / ".git"
    if not link.is_file() or link.resolve() != link or link.stat().st_size > 4096:
        return False
    line = link.read_text(encoding="utf8").strip()
    if not line.startswith("gitdir: "):
        return False
    meta = (path / line[8:]).resolve()
    if meta.parent != common / "worktrees" or not meta.is_dir():
        return False
    for name, expected in (("commondir", common), ("gitdir", link)):
        pointer = meta / name
        if not pointer.is_file() or pointer.is_symlink() or pointer.stat().st_size > 4096:
            return False
        if (meta / pointer.read_text(encoding="utf8").strip()).resolve() != expected:
            return False
    return not (meta / "config.worktree").exists()


def managed_head(path, owner):
    """Only use the branch pointer of a verified, owner-scoped linked checkout."""
    folder = Path(path)
    if not re.fullmatch(r"zephyrus-[a-f0-9-]{36}", folder.name, re.I):
        return None
    with closing(_registry()) as db:
        row = db.execute("SELECT * FROM trees WHERE path=?", (path,)).fetchone()
    if not row:
        return None
    original = Path(row["original"])
    common = original / ".git"
    if (row["owner"] != (owner or "") or _identity(folder) != row["checkout"]
            or common.resolve() != common
            or _identity(original) + "/" + _identity(common) != row["identity"]
            or not _verify_link(folder, common)):
        raise HTTPException(409, "Worktree unavailable. Choose the original project.")
    link = (folder / ".git").read_text(encoding="utf8").strip()[8:]
    head = (folder / link).resolve() / "HEAD"
    if head.resolve() != head or not head.is_file() or head.stat().st_size > 1024:
        raise HTTPException(409, "The worktree branch is unavailable.")
    if head.read_text(encoding="utf8").strip() != "ref: refs/heads/" + row["branch"]:
        raise HTTPException(409, "The active branch changed. Review the worktree before continuing.")
    return str(head)


def _create(db, root, owner, identity, branch, ticket, base):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]{0,62}", branch):
        raise HTTPException(400, "Use a short name with letters, numbers, dots, dashes or slashes.")
    if not re.fullmatch(r"[0-9a-f]{40,64}", base):
        raise HTTPException(409, "Make a first commit before creating a worktree.")
    key = str(uuid.UUID(ticket))
    target = root.with_name("zephyrus-" + key)
    db.execute("BEGIN IMMEDIATE")
    existing = db.execute("SELECT * FROM trees WHERE ticket=?", (key,)).fetchone()
    if existing:
        if (existing["owner"], existing["identity"], existing["branch"], existing["base"]) != (owner, identity, branch, base):
            raise HTTPException(409, "This request has already been used.")
    else:
        _git(root, "check-ref-format", "--branch", branch)
        if _git(root, "rev-parse", "HEAD").strip().decode() != base:
            raise HTTPException(409, "The starting commit changed. Refresh first.")
        refs = _git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads").decode("utf8", "replace")
        if branch.casefold() in refs.casefold().splitlines():
            raise HTTPException(409, "That branch already exists. Choose another name.")
        if target.exists() or target.is_symlink():
            raise HTTPException(409, "Destination already exists.")
        db.execute("INSERT INTO trees VALUES (?,?,?,?,?,?,?,NULL)",
                   (key, owner, str(root), identity, str(target), branch, base))
        db.commit()
        _git(root, "worktree", "add", "-b", branch, str(target), base, timeout=60)
    if not target.is_dir() or target.resolve() != target or not _verify_link(target, root / ".git"):
        raise HTTPException(409, "Creation could not be verified. Check Git worktrees before retrying.")
    if existing and existing["checkout"] and _identity(target) != existing["checkout"]:
        raise HTTPException(409, "The worktree folder has been replaced.")
    if _branch(target) != branch or not vet_workspace(str(target)):
        raise HTTPException(409, "Cannot activate this worktree. Check its branch and permissions.")
    db.execute("UPDATE trees SET checkout=? WHERE ticket=?", (_identity(target), key))
    db.commit()
    return {"path": str(target), "branch": branch}


def workspace_git(owner, path, *, action="summary", branch="", ticket="", base="",
                  page=0, revision="", file_id=None):
    resolved = vet_workspace(path)
    if not resolved or os.path.normcase(os.path.abspath(path)) != os.path.normcase(resolved):
        raise HTTPException(409, "Choose the project folder again.")
    root = Path(resolved)
    docker = bool(os.environ.get("ZEPHYRUS_AGENT_SOCKET"))
    if not (root / ".git").exists():
        raise HTTPException(404, "This folder doesn't use Git.")
    with closing(_registry()) as db:
        record = db.execute("SELECT * FROM trees WHERE path=?", (resolved,)).fetchone()
        if record and record["owner"] != owner:
            raise HTTPException(403, "Worktree unavailable.")
        original = Path(record["original"]) if record else root
        common = original / ".git"
        if not common.is_dir() or common.resolve() != common:
            raise HTTPException(409, "Choose the original Git project or a managed worktree.")
        identity = _identity(original) + "/" + _identity(common)
        if record and (identity != record["identity"] or _identity(root) != record["checkout"]
                       or not _verify_link(root, common)):
            raise HTTPException(409, "Worktree changed. Choose the original project again.")
        _check_config(root, common)
        top = _git(root, "rev-parse", "--show-toplevel").rstrip(b"\r\n")
        if Path(os.fsdecode(top)).resolve() != root:
            raise HTTPException(409, "Choose the Git project root.")
        current = _branch(root)
        if action == "info" and record and current != record["branch"]:
            raise HTTPException(409, "The worktree branch changed outside Zephyrus.")
        busy = any((common / p).exists() for p in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                                                   "rebase-apply", "rebase-merge", "index.lock", "BISECT_START"))
        if action == "create":
            if docker or record or busy or not current:
                raise HTTPException(409, "Create from the original project on an active branch.")
            return _create(db, root, owner, identity, branch, ticket, base)
        result = _inspect(root, current, page, revision, file_id) if action != "info" else {}
        if file_id is not None:
            return result
        trees = []
        for row in db.execute("SELECT * FROM trees WHERE owner=? AND original=? AND identity=?",
                              (owner, str(original), identity)):
            folder = Path(row["path"])
            if folder == root:
                continue
            available = (folder.is_dir() and folder.resolve() == folder and _verify_link(folder, common)
                         and (not row["checkout"] or _identity(folder) == row["checkout"]))
            if available and not row["checkout"] and _branch(folder) == row["branch"]:
                db.execute("UPDATE trees SET checkout=? WHERE ticket=? AND checkout IS NULL",
                           (_identity(folder), row["ticket"]))
                db.commit()
            trees.append(dict(path=str(folder), branch=row["branch"], available=bool(available)))
        result.update(branch=current or "Detached HEAD", original=str(original), linked=bool(record),
                      trees=trees, docker=docker, can_create=bool(current and not (busy or docker or record)))
        return result
