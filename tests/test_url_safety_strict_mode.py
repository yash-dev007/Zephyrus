"""Tests for the strict-mode / timeout additions in ``src/url_safety.py``."""

import time

from src.url_safety import check_outbound_url


def _resolver(mapping):
    def resolve(host):
        if host in mapping:
            return mapping[host]
        raise OSError(f"unresolvable: {host}")

    return resolve


LOOPBACK = _resolver({"localhost": ["127.0.0.1"]})


def test_env_strict_mode_blocks_loopback(monkeypatch):
    monkeypatch.setenv("EMBEDDING_BLOCK_PRIVATE_IPS", "true")
    ok, reason = check_outbound_url("http://localhost:8080", resolver=LOOPBACK)
    assert ok is False
    assert "private" in reason


def test_explicit_false_overrides_env(monkeypatch):
    monkeypatch.setenv("EMBEDDING_BLOCK_PRIVATE_IPS", "true")
    ok, _ = check_outbound_url(
        "http://localhost:8080", block_private=False, resolver=LOOPBACK
    )
    assert ok is True


def test_explicit_true_overrides_env(monkeypatch):
    monkeypatch.delenv("EMBEDDING_BLOCK_PRIVATE_IPS", raising=False)
    ok, _ = check_outbound_url(
        "http://localhost:8080", block_private=True, resolver=LOOPBACK
    )
    assert ok is False


def test_env_falsey_values_do_not_block(monkeypatch):
    monkeypatch.setenv("EMBEDDING_BLOCK_PRIVATE_IPS", "0")
    ok, _ = check_outbound_url("http://localhost:8080", resolver=LOOPBACK)
    assert ok is True


def test_resolver_timeout_returns_error():
    def slow(_host):
        time.sleep(0.2)
        return ["93.184.216.34"]

    ok, reason = check_outbound_url(
        "https://example.com", resolver=slow, resolver_timeout=0.01
    )
    assert ok is False
    assert "does not resolve" in reason
