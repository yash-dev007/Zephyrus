"""Focused tests for the ``_BundleResolver`` strategies and ``_github_get``."""

import pytest

from services.memory import skill_importer as si


# ── _BundleResolver strategies ────────────────────────────────────────────
def test_bundle_resolver_skill_file(monkeypatch):
    monkeypatch.setattr(si, "_fetch_text", lambda url: "# skill")
    monkeypatch.setattr(
        si,
        "_list_github_dir",
        lambda src, rel, out, **kw: out.update({"skills/x/notes.md": "n"}),
    )
    src = si.ResolvedSource(
        owner="o", repo="r", ref="main", path="skills/x/SKILL.md"
    )

    files = si._BundleResolver(src).resolve()

    assert files["skills/x/SKILL.md"] == "# skill"
    assert files["skills/x/notes.md"] == "n"


def test_bundle_resolver_path_falls_back_to_single_markdown(monkeypatch):
    monkeypatch.setattr(si, "_try_fetch_skill_dir", lambda src, path, files: False)
    monkeypatch.setattr(si, "_try_fetch_text", lambda url: "# single")
    src = si.ResolvedSource(owner="o", repo="r", ref="main", path="docs/guide.md")

    files = si._BundleResolver(src).resolve()

    assert files == {"docs/guide.md": "# single"}


def test_bundle_resolver_root_requires_skill_md(monkeypatch):
    monkeypatch.setattr(
        si,
        "_list_github_dir",
        lambda src, rel, out, **kw: out.update({"README.md": "r"}),
    )

    def _missing(url):
        raise si.SkillImportError("404")

    monkeypatch.setattr(si, "_fetch_text", _missing)
    src = si.ResolvedSource(owner="o", repo="r", ref="main", path="")

    with pytest.raises(si.SkillImportError, match="No SKILL.md"):
        si._BundleResolver(src).resolve()


# ── _github_get retry / terminal behaviour ────────────────────────────────
class _Resp:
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


def _client(monkeypatch, responses):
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
            value = responses.pop(0)
            return value() if callable(value) else value

    monkeypatch.setattr(si.httpx, "Client", _Client)
    monkeypatch.setattr(si, "check_outbound_url", lambda url: (True, ""))
    monkeypatch.setattr(si.time, "sleep", lambda *_: None)
    return calls


def test_github_get_retries_transient_status(monkeypatch):
    url = "https://raw.githubusercontent.com/o/r/main/SKILL.md"
    calls = _client(monkeypatch, [
        _Resp(url, status_code=503, json_data={"message": "unavailable"}),
        _Resp(url, content=b"ok"),
    ])

    response = si._github_get(url)

    assert response.content == b"ok"
    assert len(calls) == 2


def test_github_get_raises_after_retry_exhaustion(monkeypatch):
    url = "https://raw.githubusercontent.com/o/r/main/SKILL.md"
    calls = _client(monkeypatch, [
        _Resp(url, status_code=503, json_data={"message": "unavailable"})
        for _ in range(si.MAX_RETRIES)
    ])

    with pytest.raises(si.SkillImportError, match="GitHub request failed"):
        si._github_get(url)

    assert len(calls) == si.MAX_RETRIES


def test_github_get_does_not_retry_403(monkeypatch):
    url = "https://api.github.com/repos/o/r/contents?ref=main"
    calls = _client(monkeypatch, [
        _Resp(url, status_code=403, json_data={"message": "API rate limit exceeded"}),
    ])

    with pytest.raises(si.SkillImportError, match="rate limit"):
        si._github_get(url)

    assert len(calls) == 1


def test_github_get_rejects_cross_host_redirect(monkeypatch):
    url = "https://raw.githubusercontent.com/o/r/main/SKILL.md"
    _client(monkeypatch, [
        _Resp("https://evil.example/secret", content=b"x"),
    ])

    with pytest.raises(si.SkillImportError, match="redirect target"):
        si._github_get(url)
