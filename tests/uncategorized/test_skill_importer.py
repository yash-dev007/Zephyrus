"""Skill URL importer — GitHub path parsing."""
import pytest

from services.memory.skill_importer import (
    ResolvedSource,
    SkillImportError,
    _assert_github_url,
    _fetch_bytes,
    _github_get,
    _has_skill_md,
    _is_text_file,
    _list_github_dir,
    _parse_github_url,
    _safe_relpath,
    _total_bytes,
    fetch_skill_bundle,
    parse_skill_source,
    pick_skill_md,
)


def test_parse_github_blob_skill_md():
    src = parse_skill_source(
        "https://github.com/anthropics/skills/blob/main/skills/pdf/SKILL.md"
    )
    assert src.owner == "anthropics"
    assert src.repo == "skills"
    assert src.ref == "main"
    assert src.path.endswith("skills/pdf/SKILL.md")


def test_parse_github_tree_directory():
    src = parse_skill_source(
        "https://github.com/example/my-skills/tree/develop/caveman-skill"
    )
    assert src.owner == "example"
    assert src.repo == "my-skills"
    assert src.ref == "develop"
    assert src.path == "caveman-skill"


def test_parse_raw_github():
    src = parse_skill_source(
        "https://raw.githubusercontent.com/o/r/main/path/SKILL.md"
    )
    assert src.owner == "o"
    assert src.repo == "r"
    assert src.ref == "main"
    assert src.path == "path/SKILL.md"


def test_rejects_non_github():
    with pytest.raises(SkillImportError):
        parse_skill_source("https://example.com/skill.md")


def test_fetch_bytes_rejects_cross_host_redirect(monkeypatch):
    class _Resp:
        url = "https://evil.example/secret"
        status_code = 200
        content = b"x"

        def raise_for_status(self):
            return None

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            return _Resp()

    monkeypatch.setattr("services.memory.skill_importer.httpx.Client", _Client)
    monkeypatch.setattr(
        "services.memory.skill_importer.check_outbound_url",
        lambda url: (True, ""),
    )
    with pytest.raises(SkillImportError, match="redirect target"):
        _fetch_bytes("https://raw.githubusercontent.com/o/r/main/SKILL.md")


@pytest.mark.parametrize("raw", [
    "C:/Windows/win.ini",
    "C:evil.txt",
    "D:/outside/SKILL.md",
    "/etc/passwd",
    "\\\\server\\share\\evil.md",
])
def test_safe_relpath_rejects_absolute_and_drive_paths(raw):
    """A bundle entry must stay relative to the skill directory.

    os.path.join() treats a Windows drive path as absolute, so accepting one
    would let a malicious bundle write outside the skill dir.
    """
    with pytest.raises(SkillImportError, match="unsafe path"):
        _safe_relpath(raw)


def test_safe_relpath_accepts_normal_bundle_paths():
    assert _safe_relpath("references/notes.md") == "references/notes.md"
    assert _safe_relpath("./templates/a.txt") == "templates/a.txt"
    assert _safe_relpath("SKILL.md") == "SKILL.md"


def test_assert_github_url_allows_api_host():
    _assert_github_url(
        "https://api.github.com/repos/o/r/contents?ref=main",
        context="redirect target",
    )


def test_list_github_dir_accepts_api_github_response(monkeypatch):
    monkeypatch.setattr(
        "services.memory.skill_importer._fetch_text",
        lambda url: "# skill\n",
    )
    monkeypatch.setattr(
        "services.memory.skill_importer.check_outbound_url",
        lambda url: (True, ""),
    )

    class _Resp:
        url = "https://api.github.com/repos/o/r/contents?ref=main"
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return [{
                "name": "SKILL.md",
                "type": "file",
                "download_url": "https://raw.githubusercontent.com/o/r/main/SKILL.md",
            }]

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            return _Resp()

    monkeypatch.setattr("services.memory.skill_importer.httpx.Client", _Client)

    out = {}
    src = ResolvedSource(owner="o", repo="r", ref="main", path="")
    _list_github_dir(src, "", out)
    assert "SKILL.md" in out


def _mock_httpx_client(monkeypatch, response):
    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            return response

    monkeypatch.setattr("services.memory.skill_importer.httpx.Client", _Client)
    monkeypatch.setattr(
        "services.memory.skill_importer.check_outbound_url",
        lambda url: (True, ""),
    )


def test_list_github_dir_surfaces_rate_limit(monkeypatch):
    class _Resp:
        url = "https://api.github.com/repos/o/r/contents?ref=main"
        status_code = 403

        def json(self):
            return {"message": "API rate limit exceeded for 203.0.113.1"}

    _mock_httpx_client(monkeypatch, _Resp())
    src = ResolvedSource(owner="o", repo="r", ref="main", path="")
    with pytest.raises(SkillImportError, match="rate limit"):
        _list_github_dir(src, "", {})


def test_fetch_bytes_surfaces_github_error_detail(monkeypatch):
    class _Resp:
        url = "https://raw.githubusercontent.com/o/r/main/SKILL.md"
        status_code = 403
        content = b""

        def json(self):
            return {"message": "Forbidden"}

    _mock_httpx_client(monkeypatch, _Resp())
    with pytest.raises(SkillImportError, match="GitHub request failed \\(403\\): Forbidden"):
        _fetch_bytes("https://raw.githubusercontent.com/o/r/main/SKILL.md")


# ── Pure helper coverage (no network) ─────────────────────────────────────
def test_parse_github_url_tree_with_nested_path():
    src = _parse_github_url(
        "https://github.com/o/r/tree/main/skills/pdf/references"
    )
    assert src == ResolvedSource(
        owner="o", repo="r", ref="main", path="skills/pdf/references"
    )


def test_parse_github_url_rejects_owner_only():
    with pytest.raises(SkillImportError, match="Invalid GitHub URL"):
        _parse_github_url("https://github.com/onlyowner")


def test_parse_github_url_rejects_missing_tree_segment():
    with pytest.raises(SkillImportError, match="tree"):
        _parse_github_url("https://github.com/o/r/some/path")


@pytest.mark.parametrize("name", ["SKILL.md", "license", "README.md", "notes.txt", "a.py"])
def test_is_text_file_accepts_known_names_and_suffixes(name):
    assert _is_text_file(name)


@pytest.mark.parametrize("name", ["image.png", "archive.zip", "binary.exe"])
def test_is_text_file_rejects_binaries(name):
    assert not _is_text_file(name)


def test_has_skill_md_is_case_insensitive():
    assert _has_skill_md({"skills/pdf/skill.MD": "x"})
    assert not _has_skill_md({"skills/pdf/README.md": "x"})


def test_total_bytes_counts_utf8():
    assert _total_bytes({"a": "é", "b": "abc"}) == len("é".encode("utf-8")) + 3


def test_pick_skill_md_returns_matching_entry():
    rel, content = pick_skill_md({"README.md": "r", "skills/x/SKILL.md": "s"})
    assert rel == "skills/x/SKILL.md"
    assert content == "s"


def test_pick_skill_md_raises_without_skill_md():
    with pytest.raises(SkillImportError, match="no SKILL.md"):
        pick_skill_md({"README.md": "r"})


# ── End-to-end bundle resolution (mocked transport) ───────────────────────
class _RouteResp:
    def __init__(self, url, status_code=200, content=b"", json_data=None):
        self.url = url
        self.status_code = status_code
        self.content = content
        self.text = content.decode("utf-8", errors="replace")
        self._json = json_data

    def json(self):
        if self._json is None:
            raise ValueError("no json body")
        return self._json


def _route_client(monkeypatch, routes):
    """Patch httpx.Client + SSRF check with a URL→response router."""
    calls = []

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            calls.append(url)
            if url not in routes:
                raise AssertionError(f"unexpected URL: {url}")
            value = routes[url]
            return value() if callable(value) else value

    monkeypatch.setattr("services.memory.skill_importer.httpx.Client", _Client)
    monkeypatch.setattr(
        "services.memory.skill_importer.check_outbound_url",
        lambda url: (True, ""),
    )
    return calls


def test_fetch_skill_bundle_directory(monkeypatch):
    src_url = "https://github.com/o/r/tree/main/skills/pdf"
    api = "https://api.github.com/repos/o/r/contents/skills/pdf?ref=main"
    raw_skill = "https://raw.githubusercontent.com/o/r/main/skills/pdf/SKILL.md"
    raw_notes = "https://raw.githubusercontent.com/o/r/main/skills/pdf/notes.md"
    routes = {
        raw_skill: _RouteResp(raw_skill, content=b"# skill\n"),
        raw_notes: _RouteResp(raw_notes, content=b"notes\n"),
        api: _RouteResp(api, json_data=[
            {"name": "SKILL.md", "type": "file", "download_url": raw_skill},
            {"name": "notes.md", "type": "file", "download_url": raw_notes},
        ]),
    }
    _route_client(monkeypatch, routes)

    fractions = []
    files, src = fetch_skill_bundle(src_url, progress=fractions.append)

    assert fractions == [0, 0.5, 1]
    assert src.owner == "o" and src.repo == "r" and src.ref == "main"
    assert files["skills/pdf/SKILL.md"] == "# skill\n"
    assert files["skills/pdf/notes.md"] == "notes\n"


def test_fetch_skill_bundle_single_skill_file(monkeypatch):
    src_url = "https://github.com/o/r/blob/main/skills/pdf/SKILL.md"
    raw_skill = "https://raw.githubusercontent.com/o/r/main/skills/pdf/SKILL.md"
    api_parent = "https://api.github.com/repos/o/r/contents/skills/pdf?ref=main"
    routes = {
        raw_skill: _RouteResp(raw_skill, content=b"# skill\n"),
        api_parent: _RouteResp(api_parent, status_code=404, json_data={"message": "Not Found"}),
    }
    _route_client(monkeypatch, routes)

    files, _ = fetch_skill_bundle(src_url)

    assert files == {"skills/pdf/SKILL.md": "# skill\n"}


@pytest.mark.parametrize("suffix", ["", ".git", ".git/", ".git?tab=readme-ov-file"])
def test_fetch_skill_bundle_repo_root(monkeypatch, suffix):
    src_url = "https://github.com/o/r" + suffix
    api = "https://api.github.com/repos/o/r/contents?ref=main"
    raw_skill = "https://raw.githubusercontent.com/o/r/main/SKILL.md"
    routes = {
        api: _RouteResp(api, json_data=[
            {"name": "SKILL.md", "type": "file", "download_url": raw_skill},
        ]),
        raw_skill: _RouteResp(raw_skill, content=b"# skill\n"),
    }
    _route_client(monkeypatch, routes)

    files, _ = fetch_skill_bundle(src_url)

    assert files == {"SKILL.md": "# skill\n"}


def test_fetch_skill_bundle_missing_skill_md(monkeypatch):
    src_url = "https://github.com/o/r"
    api = "https://api.github.com/repos/o/r/contents?ref=main"
    raw_readme = "https://raw.githubusercontent.com/o/r/main/README.md"
    raw_skill = "https://raw.githubusercontent.com/o/r/main/SKILL.md"
    routes = {
        api: _RouteResp(api, json_data=[
            {"name": "README.md", "type": "file", "download_url": raw_readme},
        ]),
        raw_readme: _RouteResp(raw_readme, content=b"readme\n"),
        raw_skill: _RouteResp(raw_skill, status_code=404, json_data={"message": "Not Found"}),
    }
    _route_client(monkeypatch, routes)

    with pytest.raises(SkillImportError, match="No SKILL.md"):
        fetch_skill_bundle(src_url)


def test_github_get_retries_transient_status(monkeypatch):
    url = "https://raw.githubusercontent.com/o/r/main/SKILL.md"
    responses = [
        _RouteResp(url, status_code=503, json_data={"message": "unavailable"}),
        _RouteResp(url, content=b"ok"),
    ]
    calls = _route_client(monkeypatch, {url: lambda: responses.pop(0)})
    monkeypatch.setattr("services.memory.skill_importer.time.sleep", lambda *_: None)

    response = _github_get(url)

    assert response.content == b"ok"
    assert len(calls) == 2

def test_clone_url_repository_name():
    src = parse_skill_source("https://github.com/cloudflare/security-audit-skill.git")
    assert (src.owner, src.repo, src.path) == ("cloudflare", "security-audit-skill", "")
    with pytest.raises(SkillImportError, match="repository name"):
        parse_skill_source("https://github.com/example/.git")


def test_clone_import_skips_benchmark_and_preserves_relative_assets(monkeypatch):
    base = "https://api.github.com/repos/o/r/contents"
    root = base + "?ref=main"
    skills = base + "/skills?ref=main"
    folder = base + "/skills/example?ref=main"
    raw = "https://raw.githubusercontent.com/o/r/main/skills/example/"
    routes = {
        root: _RouteResp(root, json_data=[
            {"type": "dir", "name": "bench"}, {"type": "dir", "name": "skills"},
        ]),
        skills: _RouteResp(skills, json_data=[{"type": "dir", "name": "example"}]),
        folder: _RouteResp(folder, json_data=[
            {"type": "file", "name": name, "download_url": raw + name}
            for name in ("notes.md", "SKILL.md")
        ]),
        raw + "SKILL.md": _RouteResp(raw + "SKILL.md", content=b"# example"),
        raw + "notes.md": _RouteResp(raw + "notes.md", content=b"notes"),
    }
    _route_client(monkeypatch, routes)
    files, _ = fetch_skill_bundle("https://github.com/o/r.git")
    assert files == {"SKILL.md": "# example", "notes.md": "notes"}


def test_repository_with_multiple_skills_requires_specific_link(monkeypatch):
    root = "https://api.github.com/repos/o/r/contents?ref=main"
    skills = "https://api.github.com/repos/o/r/contents/skills?ref=main"
    _route_client(monkeypatch, {
        root: _RouteResp(root, json_data=[{"type": "dir", "name": "skills"}]),
        skills: _RouteResp(skills, json_data=[
            {"type": "dir", "name": "one"}, {"type": "dir", "name": "two"},
        ]),
    })
    with pytest.raises(SkillImportError, match="Choose one skill"):
        fetch_skill_bundle("https://github.com/o/r.git")
