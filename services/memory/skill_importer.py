"""Import SKILL.md bundles from public GitHub (or skills.sh → GitHub) URLs.

The module is split into four small layers so each can evolve independently:

1. **Validation** — path and URL hardening (``_safe_relpath``,
   ``_assert_github_url``, ``_require_safe_url``).
2. **Transport** — the only place that talks HTTP (``_fetch_bytes``,
   ``_fetch_text``, ``_list_github_dir``).
3. **Parsing** — turn a user-supplied URL into a :class:`ResolvedSource`
   (``parse_skill_source``) and build the URLs used to fetch a bundle.
4. **Assembly** — decide which files make up a bundle
   (``fetch_skill_bundle``, ``pick_skill_md``).

Keeping transport isolated makes it easy to swap in a shared client, add
retries, or stub the network in tests without touching parsing logic.
"""
from __future__ import annotations

import logging
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Iterator, Mapping, Optional
from urllib.parse import quote, urlparse

import httpx

from src.url_safety import check_outbound_url

logger = logging.getLogger(__name__)

__all__ = [
    "ResolvedSource",
    "SkillImportError",
    "parse_skill_source",
    "fetch_skill_bundle",
    "pick_skill_md",
    "default_category_from_source",
]

# ── Limits ────────────────────────────────────────────────────────────────
MAX_FILES = 64
MAX_TOTAL_BYTES = 2_000_000
MAX_FILE_BYTES = 400_000
MAX_DEPTH = 4

ALLOWED_SUFFIXES = (
    ".md", ".txt", ".json", ".yaml", ".yml", ".py", ".sh", ".toml",
    ".js", ".ts", ".css", ".html", ".xml", ".csv",
)
TEXT_NAMES = {"skill.md", "license", "license.md", "readme.md"}

_GITHUB_HOSTS = frozenset({
    "github.com", "www.github.com", "api.github.com", "raw.githubusercontent.com",
})
_GITHUB_ACCEPT = {"Accept": "application/vnd.github+json"}
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

# Transient GitHub failures are retried with linear backoff. 403 (including
# rate limits) and 404 are terminal: retrying them only burns the quota.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRIES = 3
RETRY_BACKOFF_SECONDS = 0.5


# ── Errors & models ───────────────────────────────────────────────────────
class SkillImportError(ValueError):
    """Raised when a skill URL cannot be imported safely."""


@dataclass
class ResolvedSource:
    owner: str
    repo: str
    ref: str
    path: str  # directory or file path inside repo (no leading slash)


# ── Validation ────────────────────────────────────────────────────────────
def _github_host(url: str) -> str:
    return (urlparse(str(url)).hostname or "").lower()


def _assert_github_url(url: str, *, context: str = "URL") -> None:
    host = _github_host(url)
    if host not in _GITHUB_HOSTS:
        raise SkillImportError(
            f"{context} must stay on GitHub (got {host or 'unknown host'})"
        )


def _require_safe_url(url: str) -> None:
    ok, reason = check_outbound_url(url)
    if not ok:
        raise SkillImportError(reason)


def _safe_relpath(rel: str) -> str:
    """Return a normalized relative path, rejecting anything that escapes it."""
    raw = (rel or "").replace("\\", "/").strip()
    # Reject absolute paths and Windows drive/UNC prefixes BEFORE stripping the
    # leading slash. os.path.join() treats "C:/x" (and "C:x") as absolute on
    # Windows, so a malicious bundle entry could otherwise write outside the
    # skill directory. The explicit drive-letter check also covers POSIX, where
    # splitdrive() does not recognize "C:".
    if (
        os.path.isabs(raw)
        or raw.startswith("/")
        or os.path.splitdrive(raw)[0]
        or _WINDOWS_DRIVE_RE.match(raw)
    ):
        raise SkillImportError(f"unsafe path: {rel!r}")

    parts = [p for p in raw.split("/") if p and p != "."]
    if not raw or raw.startswith("..") or any(p == ".." for p in parts):
        raise SkillImportError(f"unsafe path: {rel!r}")
    return "/".join(parts)


def _is_text_file(name: str) -> bool:
    low = name.lower()
    if low in TEXT_NAMES:
        return True
    return any(low.endswith(suffix) for suffix in ALLOWED_SUFFIXES)


# ── Transport ─────────────────────────────────────────────────────────────
@contextmanager
def _http_client(timeout: float = 30.0) -> Iterator[httpx.Client]:
    """Single place that constructs the outbound HTTP client."""
    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        yield client


def _raise_for_github_status(response: httpx.Response) -> None:
    if response.status_code >= 400:
        raise _github_response_error(response)


def _github_response_error(response: httpx.Response) -> SkillImportError:
    """Turn a failed GitHub HTTP response into a user-visible import error."""
    status = response.status_code
    detail = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            detail = str(body.get("message") or "").strip()
    except Exception:
        detail = (response.text or "").strip()[:200]

    low = detail.lower()
    if status == 403 and "rate limit" in low:
        return SkillImportError(
            "GitHub API rate limit exceeded — try again in a bit"
            + (f" ({detail})" if detail else "")
        )
    if status == 404:
        return SkillImportError("path not found on GitHub")
    if detail:
        return SkillImportError(f"GitHub request failed ({status}): {detail}")
    return SkillImportError(f"GitHub request failed ({status})")


def _github_get(url: str, *, timeout: float = 30.0) -> httpx.Response:
    """GET a GitHub URL with SSRF checks, redirect pinning, and bounded retries."""
    _require_safe_url(url)
    last_error: Optional[Exception] = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with _http_client(timeout=timeout) as client:
                response = client.get(url, headers=_GITHUB_ACCEPT)
        except httpx.HTTPError as exc:
            last_error = exc
            if attempt >= MAX_RETRIES:
                raise SkillImportError(f"GitHub request failed: {exc}") from exc
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)
            continue

        if response.status_code in RETRY_STATUSES and attempt < MAX_RETRIES:
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)
            continue

        _raise_for_github_status(response)
        _assert_github_url(str(response.url), context="redirect target")
        return response

    raise SkillImportError(f"GitHub request failed: {last_error}")


def _fetch_bytes(url: str) -> bytes:
    response = _github_get(url)
    if len(response.content) > MAX_FILE_BYTES:
        raise SkillImportError(f"file too large: {url}")
    return response.content


def _fetch_text(url: str) -> str:
    data = _fetch_bytes(url)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillImportError(f"non-text file: {url}") from exc


# ── Parsing & URL builders ────────────────────────────────────────────────
def parse_skill_source(url: str) -> ResolvedSource:
    """Normalize skills.sh / GitHub web URLs into owner/repo/ref/path."""
    return _parse_github_url(_resolve_skills_sh(url))


def _resolve_skills_sh(url: str) -> str:
    """Follow a skills.sh page to the GitHub URL it points at, if needed."""
    raw = (url or "").strip()
    if not raw:
        raise SkillImportError("URL is required")
    if "skills.sh" not in raw or "github.com" in raw:
        return raw

    _require_safe_url(raw)
    with _http_client(timeout=20.0) as client:
        response = client.get(raw)
        _raise_for_github_status(response)
        final = str(response.url)
        _assert_github_url(final, context="redirect target")
        if "github.com" in final:
            return final
        match = re.search(r"https?://github\.com/[^\s\"')]+", response.text or "")
        if match:
            return match.group(0).rstrip(".,)")
    return raw


def _parse_github_url(raw: str) -> ResolvedSource:
    parsed = urlparse(raw)
    host = _github_host(raw)
    if host not in _GITHUB_HOSTS:
        raise SkillImportError(
            "Only GitHub URLs are supported (https://github.com/... or raw.githubusercontent.com/...)"
        )

    bits = [part for part in parsed.path.split("/") if part]

    if host == "raw.githubusercontent.com":
        # /owner/repo/ref/path/to/file
        if len(bits) < 4:
            raise SkillImportError("Invalid raw GitHub URL")
        return ResolvedSource(
            owner=bits[0], repo=bits[1], ref=bits[2], path="/".join(bits[3:])
        )

    if len(bits) < 2:
        raise SkillImportError("Invalid GitHub URL")
    owner, repo = bits[0], bits[1]

    if len(bits) >= 4 and bits[2] in ("tree", "blob"):
        return ResolvedSource(
            owner=owner, repo=repo, ref=bits[3], path="/".join(bits[4:])
        )
    if len(bits) == 2:
        # HTTPS clone links include a transport suffix that the contents API
        # does not accept. Leave file paths and explicit refs untouched.
        repo = repo.removesuffix(".git")
        if not repo or repo in {".", ".."}:
            raise SkillImportError("GitHub URL must include a repository name")
        return ResolvedSource(owner=owner, repo=repo, ref="main", path="")
    raise SkillImportError(
        "GitHub URL must include /tree/<branch>/... or /blob/<branch>/..."
    )


def _raw_url(src: ResolvedSource, rel_path: str) -> str:
    rel = _safe_relpath(rel_path)
    return (
        f"https://raw.githubusercontent.com/{src.owner}/{src.repo}/"
        f"{quote(src.ref, safe='')}/{quote(rel, safe='/')}"
    )


def _api_contents_url(src: ResolvedSource, rel_path: str = "") -> str:
    rel = _safe_relpath(rel_path) if rel_path else ""
    base = f"https://api.github.com/repos/{src.owner}/{src.repo}/contents"
    if rel:
        base += f"/{quote(rel, safe='/')}"
    return f"{base}?ref={quote(src.ref, safe='')}"


# ── Bundle assembly ───────────────────────────────────────────────────────
def _total_bytes(files: Mapping[str, str]) -> int:
    return sum(len(value.encode("utf-8")) for value in files.values())


def _has_skill_md(files: Mapping[str, str]) -> bool:
    return any(path.rsplit("/", 1)[-1].lower() == "skill.md" for path in files)


def _directory_entries(src: ResolvedSource, path: str) -> list[dict]:
    entries = _github_get(_api_contents_url(src, path)).json()
    if not isinstance(entries, list):
        raise SkillImportError("expected a directory on GitHub")
    return [entry for entry in entries if isinstance(entry, dict)]


def _single_skill_folder(src: ResolvedSource, root: list[dict]) -> str:
    """Avoid crawling fixtures or benchmarks before the actual skill."""
    if any(str(item.get("name")).lower() == "skill.md" for item in root):
        return ""
    if not any(item.get("type") == "dir" and item.get("name") == "skills" for item in root):
        return ""
    entries = _directory_entries(src, "skills")
    if any(str(item.get("name")).lower() == "skill.md" for item in entries):
        return "skills"
    folders = [item["name"] for item in entries if item.get("type") == "dir" and item.get("name")]
    if len(folders) != 1:
        raise SkillImportError(
            "Choose one skill. Paste the GitHub link to its folder or SKILL.md file."
        )
    return "skills/" + _safe_relpath(folders[0])


_Progress = Callable[[float], None]


def _list_github_dir(
    src: ResolvedSource,
    rel_dir: str,
    out: dict[str, str],
    *,
    depth: int = 0,
    progress: Optional[_Progress] = None,
) -> None:
    """Recursively collect text files from a GitHub directory into ``out``."""
    if depth > MAX_DEPTH or len(out) >= MAX_FILES:
        return

    entries = _directory_entries(src, rel_dir)
    if not rel_dir and depth == 0:
        folder = _single_skill_folder(src, entries)
        if folder:
            bundle = {}
            _list_github_dir(src, folder, bundle, progress=progress)
            prefix = folder + "/"
            out.update({key.removeprefix(prefix): value for key, value in bundle.items()})
            if not any(key.lower() == "skill.md" for key in out):
                raise SkillImportError("No SKILL.md in the skill folder. Paste a direct SKILL.md link.")
            return

    # Reserve space for the manifest before optional files reach the size limits.
    entries.sort(key=lambda entry: str(entry.get("name")).lower() != "skill.md")
    total = _total_bytes(out)
    # Divide the download phase among eligible entries. A subdirectory
    # shares its portion among its children as GitHub reveals them.
    entries = [item for item in entries if item.get("name") and (
        item.get("type") == "dir" or
        (item.get("type") == "file" and item.get("download_url") and _is_text_file(item["name"]))
    )]
    for index, entry in enumerate(entries):
        if len(out) >= MAX_FILES or total >= MAX_TOTAL_BYTES:
            break
        name = entry["name"]
        rel = _safe_relpath(f"{rel_dir}/{name}" if rel_dir else name)
        if entry["type"] == "dir":
            def child_progress(fraction, start=index):
                progress((start + fraction) / len(entries))

            _list_github_dir(src, rel, out, depth=depth + 1,
                             progress=child_progress if progress else None)
            total = _total_bytes(out)
            if progress:
                progress((index + 1) / len(entries))
            continue

        download_url = entry["download_url"]
        _assert_github_url(download_url, context="download URL")

        text = _fetch_text(download_url)
        total += len(text.encode("utf-8"))
        if total > MAX_TOTAL_BYTES:
            raise SkillImportError("skill bundle exceeds size limit")
        out[rel] = text
        if progress:
            progress((index + 1) / len(entries))


def _try_fetch_text(url: str) -> Optional[str]:
    try:
        return _fetch_text(url)
    except (SkillImportError, httpx.HTTPError) as exc:
        logger.debug("skill import: fetch failed for %s: %s", url, exc)
        return None


def _try_list_dir(src: ResolvedSource, rel_dir: str, files: dict[str, str], progress: Optional[_Progress]) -> None:
    try:
        _list_github_dir(src, rel_dir, files, progress=progress)
    except (SkillImportError, httpx.HTTPError) as exc:
        logger.debug("skill import: listing failed for %s: %s", rel_dir, exc)


def _try_fetch_skill_dir(
    src: ResolvedSource, path: str, files: dict[str, str], progress: Optional[_Progress]
) -> bool:
    """Return True when ``path`` is a skill directory that was fully listed."""
    if _try_fetch_text(_raw_url(src, f"{path}/SKILL.md")) is None:
        return False
    try:
        _list_github_dir(src, path, files, progress=progress)
        return True
    except (SkillImportError, httpx.HTTPError) as exc:
        logger.debug("skill import: skill dir listing failed for %s: %s", path, exc)
        return False


class _BundleResolver:
    """Resolve the files that make up a skill bundle from a parsed source.

    The URL can point at a ``SKILL.md`` file, a skill directory, or a repo
    root. Each shape is a small strategy so the fallback order is explicit
    instead of a nested try/except cascade.
    """

    def __init__(self, src: ResolvedSource, progress: Optional[_Progress]) -> None:
        self.progress = progress
        self.src = src
        self.files: dict[str, str] = {}

    def resolve(self) -> dict[str, str]:
        path = _safe_relpath(self.src.path) if self.src.path else ""
        if path.lower().endswith("skill.md"):
            return self._from_skill_file(path)
        if path:
            return self._from_path(path)
        return self._from_root()

    def _from_skill_file(self, path: str) -> dict[str, str]:
        self.files[path] = _fetch_text(_raw_url(self.src, path))
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        if parent:
            _try_list_dir(self.src, parent, self.files, self.progress)
        return self.files

    def _from_path(self, path: str) -> dict[str, str]:
        if _try_fetch_skill_dir(self.src, path, self.files, self.progress):
            return self.files

        text = _try_fetch_text(_raw_url(self.src, path))
        if text is not None and path.lower().endswith(".md"):
            self.files[path] = text
            return self.files

        _list_github_dir(self.src, path, self.files, progress=self.progress)
        return self._ensure_skill_md()

    def _from_root(self) -> dict[str, str]:
        _list_github_dir(self.src, "", self.files, progress=self.progress)
        return self._ensure_skill_md()

    def _ensure_skill_md(self) -> dict[str, str]:
        if _has_skill_md(self.files):
            return self.files
        try:
            self.files["SKILL.md"] = _fetch_text(_raw_url(self.src, "SKILL.md"))
        except SkillImportError as exc:
            raise SkillImportError(
                "No SKILL.md found — link to a skill folder or SKILL.md on GitHub"
            ) from exc
        return self.files


def fetch_skill_bundle(url: str, *, progress: Optional[_Progress] = None) -> tuple[dict[str, str], ResolvedSource]:
    """Download SKILL.md and sibling text assets. Returns relative_path → content."""
    src = parse_skill_source(url)
    if progress:
        progress(0)
    return _BundleResolver(src, progress).resolve(), src


def pick_skill_md(files: Mapping[str, str]) -> tuple[str, str]:
    for rel, content in files.items():
        if rel.rsplit("/", 1)[-1].lower() == "skill.md":
            return rel, content
    raise SkillImportError("bundle has no SKILL.md")


def default_category_from_source(src: ResolvedSource) -> str:
    """Category assigned to imported skills (kept for callers/tests)."""
    return "imported"
