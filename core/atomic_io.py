"""Atomically replace JSON and text files using sibling temporary files."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
from contextlib import contextmanager, suppress
from typing import Any, Iterator, Optional, TextIO


def _replace(source: str, target: str) -> None:
    # Windows can briefly deny replacement while another writer is publishing.
    for delay in (0.005, 0.01, 0.02, 0.04, 0.08):
        try:
            os.replace(source, target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            time.sleep(delay)
    os.replace(source, target)


@contextmanager
def _atomic_writer(path: str) -> Iterator[TextIO]:
    target = os.path.abspath(path)
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False,
    )
    try:
        with stream:
            yield stream
            stream.flush()
            if os.name == "posix":
                try:
                    mode = os.stat(target, follow_symlinks=False).st_mode
                except FileNotFoundError:
                    pass
                else:
                    if stat.S_ISREG(mode):
                        os.fchmod(stream.fileno(), mode & 0o777)
            os.fsync(stream.fileno())
        _replace(stream.name, target)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(stream.name)
        raise


def atomic_write_json(path: str, data: Any, *, indent: Optional[int] = None) -> None:
    """Serialize JSON completely before replacing the destination."""
    with _atomic_writer(path) as stream:
        json.dump(data, stream, indent=indent)


def atomic_write_text(path: str, text: str) -> None:
    if not isinstance(text, str):
        raise TypeError("atomic_write_text expects a string")
    with _atomic_writer(path) as stream:
        stream.write(text)
