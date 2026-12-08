"""Regression guards for the SearXNG container configuration.

The Docker logs were dominated by boot-time engine failures (Tor engines,
Radio Browser's cache race, Wikidata 403, Reuters 401), a missing
``limiter.toml``, and botdetection complaining about a missing client IP. These
tests keep the fixes in place.
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / "config" / "searxng" / "settings.yml"
LIMITER = ROOT / "config" / "searxng" / "limiter.toml"
COMPOSE_FILES = [
    ROOT / "docker-compose.yml",
    ROOT / "docker-compose.gpu-nvidia.yml",
    ROOT / "docker-compose.gpu-amd.yml",
]


def _settings():
    return yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))


def test_broken_engines_are_inactive():
    engines = {e["name"]: e for e in _settings()["engines"]}
    for name in ("ahmia", "torch", "radio browser", "wikidata", "reuters"):
        assert engines[name].get("inactive") is True, f"{name} should be inactive"


def test_outgoing_timeout_is_raised_above_upstream_default():
    outgoing = _settings()["outgoing"]
    assert outgoing["request_timeout"] >= 10.0
    assert outgoing["max_request_timeout"] >= outgoing["request_timeout"]


def test_limiter_config_exists_and_trusts_private_networks():
    assert LIMITER.is_file()
    text = LIMITER.read_text(encoding="utf-8")
    assert "trusted_proxies" in text
    assert "172.16.0.0/12" in text


def test_compose_mounts_limiter_and_sends_real_ip_on_healthcheck():
    for compose in COMPOSE_FILES:
        text = compose.read_text(encoding="utf-8")
        assert "limiter.toml:/tmp/searxng-limiter.toml" in text, compose.name
        assert "X-Real-IP" in text, compose.name
        assert "zephyrus-searxng-settings-v2" in text, compose.name
