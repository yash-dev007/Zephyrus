import ipaddress

import pytest

from services.search import content as service_content


@pytest.mark.parametrize("module", [service_content])
@pytest.mark.parametrize("url", [
    "http://printer.local/",
    "http://nas.lan/",
    "http://admin.internal/",
    "http://service.intranet/",
    "http://[::ffff:169.254.169.254]/latest/meta-data/",
    "http://224.0.0.1/",
    "http://[ff02::1]/",
    "http://[::]/",
])
def test_search_content_url_guard_blocks_internal_names_and_address_classes(module, url):
    assert module._public_http_url(url) is False


@pytest.mark.parametrize("module", [service_content])
def test_search_content_url_guard_blocks_dns_to_multicast(monkeypatch, module):
    # _public_http_url delegates to src.url_security.is_public_http_url,
    # so the DNS resolver to stub is the canonical guard's. Patch the
    # content module's resolver too (used by _resolve_public_ips).
    from src import url_security

    monkeypatch.setattr(
        url_security,
        "_resolve_hostname_ips",
        lambda host: [ipaddress.ip_address("224.0.0.1")],
    )
    monkeypatch.setattr(
        module,
        "_resolve_hostname_ips",
        lambda host: [ipaddress.ip_address("224.0.0.1")],
    )

    assert module._public_http_url("https://example.test/page") is False


@pytest.mark.parametrize("module", [service_content])
def test_search_content_url_guard_still_allows_public_ip(module):
    assert module._public_http_url("https://93.184.216.34/") is True


@pytest.mark.parametrize("module", [service_content])
def test_search_content_url_guard_blocks_unresolvable_host(module):
    assert module._public_http_url("https://no-such-host.invalid/") is False
    assert module._public_http_url("http://localhost/") is False
    assert module._public_http_url("http://192.168.1.1/") is False
