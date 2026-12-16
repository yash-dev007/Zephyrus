"""Outbound URL safety checks (SSRF hardening).

Run before the server makes a request to a *user-supplied* URL — e.g. the custom
embedding endpoint set via ``POST /api/embeddings/endpoint``, which then triggers
an outbound ``httpx`` call.

Zephyrus is local-first: pointing the embedding endpoint at a loopback or LAN
address (a local vLLM / llama.cpp / Ollama server) is a normal, intended setup.
So this guard does **not** blanket-block private addresses by default — that would
break the primary use case. What it *always* rejects:

  - a non-HTTP(S) scheme (``file://``, ``gopher://``, ``ftp://`` …), and
  - the link-local range (``169.254.0.0/16`` / ``fe80::/10``), i.e. the cloud
    instance-metadata SSRF credential-exfil vector — nobody serves embeddings
    there — plus multicast / reserved / unspecified addresses.

For exposed multi-tenant deployments, set ``EMBEDDING_BLOCK_PRIVATE_IPS=true`` to
additionally reject all private and loopback targets (full SSRF lockdown). The
environment flag is consulted only when the caller does not pass an explicit
``block_private`` value.

Security note (TOCTOU): this validates the address the host resolves to *now*.
A hostile DNS server can still rebind between this check and the subsequent
fetch. Callers that need a hard guarantee should pin the resolved IP for the
actual connection instead of re-resolving.
"""

import ipaddress
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Callable, List, Optional, Tuple, Union
from urllib.parse import urlparse

__all__ = ["ALLOWED_SCHEMES", "check_outbound_url"]

ALLOWED_SCHEMES = ("http", "https")

IPAddress = Union[ipaddress.IPv4Address, ipaddress.IPv6Address]

_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _env_block_private() -> bool:
    """Read the strict-mode flag from the environment."""
    return os.getenv("EMBEDDING_BLOCK_PRIVATE_IPS", "").strip().lower() in _TRUTHY


def _default_resolver(host: str) -> List[str]:
    """Resolve a hostname to the list of IP strings it maps to (A + AAAA)."""
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def _resolve(
    host: str,
    resolver: Callable[[str], List[str]],
    timeout: Optional[float],
) -> List[str]:
    """Run the resolver, optionally bounding it with a timeout."""
    if timeout is None:
        return resolver(host)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(resolver, host)
        try:
            return future.result(timeout=timeout)
        except FutureTimeoutError as exc:
            raise TimeoutError(
                f"DNS resolution timed out after {timeout}s"
            ) from exc


def _classify(ip: IPAddress, *, block_private: bool) -> Optional[str]:
    """Return a rejection reason for an IP, or None if it is allowed."""
    # IPv4-mapped IPv6 (e.g. ::ffff:169.254.169.254) — judge the embedded v4.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    elif isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_WELL_KNOWN:
        # DNS64 can synthesize a public AAAA record alongside a valid A
        # record. Only permit global v4 destinations in this exact prefix.
        ip = ipaddress.IPv4Address(ip.packed[-4:])
        if not ip.is_global:
            return f"non-public NAT64 destination blocked: {ip}"
    if ip.is_link_local:
        return f"link-local address blocked (SSRF metadata risk): {ip}"
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return f"disallowed address: {ip}"
    if block_private and (ip.is_private or ip.is_loopback):
        return f"private/loopback address blocked: {ip}"
    return None


def check_outbound_url(
    url: str,
    *,
    block_private: Optional[bool] = None,
    resolver: Optional[Callable[[str], List[str]]] = None,
    resolver_timeout: Optional[float] = None,
) -> Tuple[bool, str]:
    """Validate a user-supplied outbound URL.

    Returns ``(ok, reason)``. ``ok`` is True only when the URL is safe to fetch.

    ``block_private`` defaults to the ``EMBEDDING_BLOCK_PRIVATE_IPS`` environment
    flag; pass ``True``/``False`` to override it explicitly.

    ``resolver`` and ``resolver_timeout`` are injectable so callers/tests can
    avoid real DNS and bound a slow lookup.
    """
    if not isinstance(url, str):
        return False, "URL must be a string"
    if not url or not url.strip():
        return False, "URL is required"
    try:
        parsed = urlparse(url.strip())
    except Exception as e:  # pragma: no cover - urlparse is very tolerant
        return False, f"unparseable URL: {e}"

    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        return False, f"scheme must be http or https, got '{parsed.scheme or '(none)'}'"
    host = parsed.hostname
    if not host:
        return False, "URL has no host"

    if block_private is None:
        block_private = _env_block_private()

    try:
        raw_ips = _resolve(host, resolver or _default_resolver, resolver_timeout)
    except Exception as e:
        return False, f"host does not resolve: {e}"
    if not raw_ips:
        return False, "host does not resolve"

    saw_ip = False
    for raw in raw_ips:
        if not isinstance(raw, str):
            continue
        try:
            ip = ipaddress.ip_address(raw.split("%")[0])  # strip IPv6 zone id
        except ValueError:
            continue
        saw_ip = True
        reason = _classify(ip, block_private=block_private)
        if reason:
            return False, reason
    if not saw_ip:
        return False, "host does not resolve to an IP"
    return True, "ok"
