"""Search provider implementations: SearXNG, Brave, DuckDuckGo, Google PSE, Tavily, Serper."""

import base64
import json
import logging
import os
import re
import socket
import time
from functools import lru_cache
from typing import Callable, Dict, List, Optional
from urllib.parse import urljoin, urlparse, parse_qs

import httpx
from bs4 import BeautifulSoup

from src.constants import SEARXNG_INSTANCE, REQUEST_TIMEOUT, WEB_FETCH_USER_AGENT
from .analytics import RateLimitError
from .query import build_enhanced_query, matches_site, site_domains
from .ranking import rank_search_results

logger = logging.getLogger(__name__)

# ── SearXNG circuit breaker ──
# A dead SearXNG instance is expensive: connecting to a refused loopback port
# costs ~4s (one attempt per resolved address) and the HTML fallback then hits
# the exact same host and pays it again. comprehensive_web_search retries each
# provider twice, so a single search could burn ~17s on SearXNG before the
# DuckDuckGo fallback even started — enough to blow the agent's tool timeout
# and report a perfectly good fallback search as a failure. Remember the
# outage and skip SearXNG for a short cooldown instead.
_SEARXNG_DOWN_UNTIL: dict[str, float] = {}
_SEARXNG_COOLDOWN_SECONDS = 60.0


def _searxng_is_down(instance: str) -> bool:
    return time.monotonic() < _SEARXNG_DOWN_UNTIL.get(instance, 0.0)


def _is_connection_failure(exc: Exception) -> bool:
    """True when ``exc`` means the host itself could not be reached."""
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))


def _mark_searxng_down(instance: str, exc: Exception) -> None:
    _SEARXNG_DOWN_UNTIL[instance] = time.monotonic() + _SEARXNG_COOLDOWN_SECONDS
    logger.warning(
        "SearXNG instance unreachable (%s); skipping it for %.0fs",
        type(exc).__name__,
        _SEARXNG_COOLDOWN_SECONDS,
    )


def _reset_searxng_circuit_breaker() -> None:
    """Clear the outage cooldown (used by tests and manual recovery)."""
    _SEARXNG_DOWN_UNTIL.clear()
    _reset_provider_breakers()


# ── Generic per-provider circuit breakers ──
# After 3 consecutive failures a provider is skipped for 60s. Rate limits
# (429) are quota, not outages, and must not trip the breaker.
_PROVIDER_BREAKER_THRESHOLD = 3
_PROVIDER_BREAKER_COOLDOWN_SECONDS = 60.0
_PROVIDER_BREAKERS: Dict[str, dict] = {}


def _provider_is_down(name: str) -> bool:
    entry = _PROVIDER_BREAKERS.get(name)
    if not entry:
        return False
    down_until = entry.get("down_until", 0.0)
    if not down_until:
        return False
    if time.monotonic() < down_until:
        return True
    # Cooldown expired: reset so the next attempt is a fresh trial.
    entry["failures"] = 0
    entry["down_until"] = 0.0
    return False


def _record_provider_success(name: str) -> None:
    entry = _PROVIDER_BREAKERS.setdefault(name, {"failures": 0, "down_until": 0.0})
    entry["failures"] = 0
    entry["down_until"] = 0.0


def _record_provider_failure(name: str) -> None:
    entry = _PROVIDER_BREAKERS.setdefault(name, {"failures": 0, "down_until": 0.0})
    entry["failures"] = entry.get("failures", 0) + 1
    if entry["failures"] >= _PROVIDER_BREAKER_THRESHOLD:
        entry["down_until"] = time.monotonic() + _PROVIDER_BREAKER_COOLDOWN_SECONDS
        logger.warning(
            "Provider %s circuit breaker tripped after %d failures; skipping for %.0fs",
            name, entry["failures"], _PROVIDER_BREAKER_COOLDOWN_SECONDS,
        )


def _reset_provider_breakers() -> None:
    """Clear all generic provider breaker state (used by tests)."""
    _PROVIDER_BREAKERS.clear()


class ProviderFailure(list):
    """Empty list for direct callers, with a safe diagnosis for the chain."""

    def __init__(self, reason: str, retryable: bool = False):
        super().__init__()
        self.reason = reason
        self.retryable = retryable

    @classmethod
    def http(cls, status):
        if not isinstance(status, int):
            return cls("HTTP failure", retryable=True)
        return cls(f"HTTP {status}", retryable=status >= 500 or status == 408)


def _remaining_timeout(deadline, default):
    if deadline is None:
        return default
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("provider deadline exceeded")
    return min(default, remaining)


# Provider registry — maps setting value to (label, needs_key, needs_url)
PROVIDER_INFO = {
    "searxng":  ("SearXNG",           False, True),
    "brave":    ("Brave Search",      True,  False),
    "duckduckgo": ("DuckDuckGo",      False, False),
    "google_pse": ("Google PSE",      True,  False),
    "tavily":   ("Tavily",            True,  False),
    "serper":   ("Serper",            True,  False),
    "disabled": ("Disabled",          False, False),
}


# ── Settings helpers ──

def _get_search_settings() -> dict:
    """Return search settings from admin config, falling back to env defaults."""
    try:
        from src.settings import load_settings
        return load_settings()
    except Exception:
        return {}


def _get_search_instance() -> str:
    """Return the active search API URL from admin settings, falling back to env var."""
    settings = _get_search_settings()
    url = (settings.get("search_url") or "").strip()
    if url:
        return url.rstrip("/")
    return SEARXNG_INSTANCE


def _get_provider_key(provider: str) -> str:
    """Return the API key for a specific provider, with legacy fallback."""
    settings = _get_search_settings()
    key_map = {
        "brave": "brave_api_key",
        "google_pse": "google_pse_key",
        "tavily": "tavily_api_key",
        "serper": "serper_api_key",
    }
    field = key_map.get(provider, "")
    if field:
        val = (settings.get(field) or "").strip()
        if val:
            return val
    # Legacy fallback: old shared search_api_key field
    legacy = (settings.get("search_api_key") or "").strip()
    if legacy:
        return legacy
    env_map = {
        "brave": "DATA_BRAVE_API_KEY",
        "google_pse": "GOOGLE_API_KEY",
        "tavily": "TAVILY_API_KEY",
        "serper": "SERPER_API_KEY",
    }
    env_name = env_map.get(provider, "")
    return (os.environ.get(env_name) or "").strip() if env_name else ""


def _get_result_count() -> int:
    """Return configured result count, default 5."""
    settings = _get_search_settings()
    try:
        return int(settings.get("search_result_count", 5))
    except (ValueError, TypeError):
        return 5


# Canonical SafeSearch levels: "strict" (default), "moderate", "off".
# Each provider has its own knob name and value space -- see _safesearch_for(...).
_SAFESEARCH_LEVELS = ("strict", "moderate", "off")


def _get_safesearch_level() -> str:
    """Return configured SafeSearch level normalized to a canonical value."""
    settings = _get_search_settings()
    raw = (settings.get("search_safesearch") or "strict").strip().lower()
    if raw in _SAFESEARCH_LEVELS:
        return raw
    aliases = {
        "on": "strict", "high": "strict", "2": "strict",
        "medium": "moderate", "1": "moderate", "default": "moderate",
        "none": "off", "disabled": "off", "0": "off",
    }
    return aliases.get(raw, "strict")


def _safesearch_for(provider: str) -> Optional[str]:
    """Translate the canonical SafeSearch level into provider-specific values."""
    level = _get_safesearch_level()
    if provider == "searxng":
        return {"strict": "2", "moderate": "1", "off": "0"}[level]
    if provider == "brave":
        return level
    if provider == "duckduckgo_lib":
        return {"strict": "on", "moderate": "moderate", "off": "off"}[level]
    if provider == "duckduckgo_html":
        return {"strict": "1", "moderate": "-1", "off": "-2"}[level]
    if provider == "bing":
        return {"strict": "strict", "moderate": "moderate", "off": "off"}[level]
    if provider == "google_pse":
        return None if level == "off" else "active"
    if provider == "serper":
        return None if level == "off" else "active"
    return None


# ── SearXNG ──

_NEWS_HINTS = re.compile(r"\b(news|nyheter|headlines|breaking|today|idag)\b", re.I)

# Default general engines (google/duckduckgo/brave/startpage/wikipedia) are
# routinely rate-limited / CAPTCHA-blocked on this instance and return nothing.
# Pin engines that actually respond so non-news queries get results without any
# third-party API fallback. Override via SEARXNG_GENERAL_ENGINES.
_GENERAL_ENGINES = os.environ.get("SEARXNG_GENERAL_ENGINES", "yandex,mwmbl")
# News engines are pinned separately: the `news` category otherwise fans out to
# every news engine, most of which are blocked and only add latency + log noise.
_NEWS_ENGINES = os.environ.get("SEARXNG_NEWS_ENGINES", "bing news,yandex,mwmbl")
# Last-resort retry when the primary pinned set returns nothing. Keep this to
# engines that are known to answer; dropping the pin and querying the full
# default set just re-hits the blocked engines.
_FALLBACK_ENGINES = os.environ.get("SEARXNG_FALLBACK_ENGINES", "bing,google")


@lru_cache(maxsize=1)
def _searxng_client_ip() -> str:
    """Return this container's address for the X-Real-IP header.

    SearXNG's botdetection middleware logs an ERROR when a request carries
    neither X-Forwarded-For nor X-Real-IP. Zephyrus is the only client, so
    reporting its own address is accurate and keeps the boot logs clean.
    """
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


def searxng_search_api(query: str, count: Optional[int] = None, categories: str = "general",
                       time_filter: Optional[str] = None, timeout: Optional[float] = None) -> List[dict]:
    """Search using SearXNG JSON API. Returns list of {title, url, snippet}."""
    count = count if count is not None else _get_result_count()
    deadline = time.monotonic() + timeout if timeout is not None else None
    instance = _get_search_instance()
    if _provider_is_down("searxng"):
        logger.debug("Skipping SearXNG search: provider breaker tripped")
        return ProviderFailure("cooldown")
    if _searxng_is_down(instance):
        logger.debug("Skipping SearXNG search: instance marked unreachable")
        return ProviderFailure("cooldown")
    headers = {
        "User-Agent": WEB_FETCH_USER_AGENT,
        "X-Real-IP": _searxng_client_ip(),
    }
    # News/fresh queries do badly in the 'general' category — it favours
    # encyclopedic/tourism pages, ignores recency, and (with no language pin)
    # bleeds in foreign-language results. When the agent layer detected
    # freshness (time_filter) or the query reads like a news lookup, switch to
    # the 'news' category, constrain recency, and pin language to English so a
    # search like "Canada latest news" returns actual news instead of Wikipedia.
    # Pin English to avoid unrelated results from automatic geolocation.
    params = {
        "q": query,
        "format": "json",
        "language": "en",
        "safesearch": _safesearch_for("searxng"),
    }
    domains = site_domains(query)
    is_news = bool(_NEWS_HINTS.search(query)) and not domains
    if is_news and categories == "general":
        # Pin the news engines instead of passing `categories=news`: SearXNG
        # unions an explicit `engines` list with `categories`, so sending both
        # queries every default engine too (the blocked ones included).
        if _NEWS_ENGINES:
            params["engines"] = _NEWS_ENGINES
        else:
            params["categories"] = "news"
    elif categories == "general" and _GENERAL_ENGINES:
        # Same union caveat as above: do not also send `categories=general`.
        params["engines"] = _GENERAL_ENGINES
    else:
        params["categories"] = categories
    try:
        def _parse_results(results):
            unique = {}
            for r in results:
                if not isinstance(r, dict) or not isinstance(r.get("url"), str):
                    continue
                try:
                    url = urlparse(r["url"])
                    if url.scheme not in ("http", "https") or not url.hostname or not matches_site(url.hostname, domains):
                        continue
                except ValueError:
                    continue
                # Multiple engines can return the same page under both
                # schemes or with different fragments. Keep the HTTPS hit.
                key = (url.netloc.lower(), url.path or "/", url.params, url.query)
                if key in unique and (url.scheme == "http" or unique[key]["url"].startswith("https:")):
                    continue
                unique[key] = {
                    "title": str(r.get("title") or url.hostname),
                    "url": r["url"],
                    "snippet": str(r.get("content") or ""),
                    "age": str(r.get("publishedDate") or r.get("age") or ""),
                }
            rows = list(unique.values())
            # SearXNG interleaves engines. Rank before discarding late hits.
            return rank_search_results(query, rows)[:count] if len(rows) > count else rows

        def _run(search_params):
            if time_filter in ("day", "week", "month", "year"):
                search_params["time_range"] = time_filter
            response = httpx.get(
                f"{instance}/search",
                params=search_params,
                headers=headers or None,
                timeout=_remaining_timeout(deadline, 15),
            )
            if getattr(response, "status_code", None) == 429:
                raise RateLimitError("SearXNG rate limit hit")
            response.raise_for_status()
            data = response.json()
            return _parse_results(data.get("results", [])), data

        active_params = params
        parsed, data = _run(active_params)
        if not parsed and is_news and categories == "general":
            # Some self-hosted SearXNG configs have no working news engines.
            # Fall back to the known-good general engines before reporting an
            # empty search, otherwise common queries like "Canada news" fail.
            fallback = {
                "q": query,
                "format": "json",
                "language": "en",
                "safesearch": _safesearch_for("searxng"),
            }
            if _GENERAL_ENGINES:
                fallback["engines"] = _GENERAL_ENGINES
            else:
                fallback["categories"] = "general"
            logger.info(
                "SearXNG news search returned 0 results for %r; retrying general engines",
                query,
            )
            active_params = fallback
            parsed, data = _run(active_params)
        if not parsed and active_params.get("language"):
            fallback = dict(active_params)
            fallback.pop("language", None)
            logger.info(
                "SearXNG language-pinned search returned 0 results for %r; retrying without language",
                query,
            )
            active_params = fallback
            parsed, data = _run(active_params)
        if not parsed and active_params.get("engines") and _FALLBACK_ENGINES:
            # Do not drop the pin and retry the full default engine set: on a
            # datacenter IP those engines are CAPTCHA-blocked and only add
            # latency and log noise. Retry the secondary pinned set instead.
            if active_params["engines"] != _FALLBACK_ENGINES:
                fallback = dict(active_params)
                fallback["engines"] = _FALLBACK_ENGINES
                logger.info(
                    "SearXNG pinned engines returned 0 results for %r; retrying %s",
                    query,
                    _FALLBACK_ENGINES,
                )
                active_params = fallback
                parsed, data = _run(active_params)
        logger.info(f"SearXNG JSON API returned {len(parsed)} results for: {query}")
        if not parsed:
            unresponsive = data.get("unresponsive_engines") if isinstance(data, dict) else None
            if unresponsive:
                return ProviderFailure("engines unavailable", retryable=True)
        _record_provider_success("searxng")
        return parsed
    except RateLimitError:
        raise
    except Exception as e:
        logger.warning("SearXNG JSON API search failed (%s)", type(e).__name__)
        _record_provider_failure("searxng")
        if _is_connection_failure(e):
            # The HTML fallback talks to the same host and would only repeat
            # the connect timeout; trip the breaker and let the caller fall
            # through to the next provider immediately.
            _mark_searxng_down(instance, e)
            return ProviderFailure("instance unreachable")
        if deadline is not None and time.monotonic() >= deadline:
            return ProviderFailure("timeout")
        html_results = searxng_search(
            query, max_results=count, timeout=_remaining_timeout(deadline, 10), time_filter=time_filter
        )
        if html_results:
            _record_provider_success("searxng")
            logger.info(f"SearXNG HTML fallback returned {len(html_results)} results for: {query}")
        return html_results


def searxng_search(query, max_results=10, timeout=None, time_filter=None):
    """Search using SearXNG instance - parsing HTML."""
    instance = _get_search_instance()
    if _searxng_is_down(instance):
        logger.debug("Skipping SearXNG HTML search: instance marked unreachable")
        return ProviderFailure("cooldown")
    req_headers = {
        "User-Agent": WEB_FETCH_USER_AGENT,
        "X-Real-IP": _searxng_client_ip(),
    }
    params = {"q": query, "safesearch": _safesearch_for("searxng")}
    if time_filter in ("day", "week", "month", "year"):
        params["time_range"] = time_filter
    try:
        response = httpx.get(
            f"{instance}/search",
            params=params,
            headers=req_headers,
            timeout=timeout if timeout is not None else 10,
        )
        if getattr(response, "status_code", None) == 429:
            raise RateLimitError("SearXNG rate limit hit")
        if response.is_success:
            soup = BeautifulSoup(response.text, "html.parser")
            results = []
            for article in soup.select("article.result")[:max_results]:
                title_elem = article.select_one("h3 a")
                if not title_elem:
                    continue
                title = title_elem.get_text(strip=True)
                url = title_elem.get("href", "")
                snippet_elem = article.select_one("p.content")
                snippet = snippet_elem.get_text(strip=True) if snippet_elem else ""
                results.append({"title": title, "url": url, "snippet": snippet, "age": ""})
            logger.info(f"SearXNG search (HTML) returned {len(results)} results")
            return results
        return ProviderFailure.http(getattr(response, "status_code", None))
    except RateLimitError:
        raise
    except Exception as e:
        logger.error("SearXNG search failed (%s)", type(e).__name__)
        if _is_connection_failure(e):
            _mark_searxng_down(instance, e)
    return ProviderFailure("network failure", retryable=True)


# ── Brave ──

def brave_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None, timeout: Optional[float] = None) -> List[dict]:
    """Search using Brave API with key from admin settings or env var."""
    count = count if count is not None else _get_result_count()
    api_key = _get_provider_key("brave") or os.environ.get("DATA_BRAVE_API_KEY") or ""
    return _brave_search_impl(query, count, time_filter, search_config={"brave_api_key": api_key}, timeout=timeout)


def _brave_search_impl(query: str, count: int, time_filter: Optional[str] = None, search_config: dict = None, timeout: Optional[float] = None) -> List[dict]:
    """Core Brave API call. Returns a list of result dicts or an empty list on failure."""
    enhanced_query = build_enhanced_query(query, time_filter)
    config = search_config or {}

    brave_api_key = config.get("brave_api_key")
    if not brave_api_key:
        brave_api_key = os.environ.get("DATA_BRAVE_API_KEY")

    if not brave_api_key:
        logger.warning("Brave API key not found, returning empty results for fallback")
        return ProviderFailure("missing API key")

    if _provider_is_down("brave"):
        logger.debug("Skipping Brave search: provider breaker tripped")
        return ProviderFailure("cooldown")

    headers = {"X-Subscription-Token": brave_api_key, "Accept": "application/json"}
    params = {
        "q": enhanced_query,
        "count": count,
        "safesearch": _safesearch_for("brave"),
    }
    if time_filter:
        time_map = {"day": "day", "week": "week", "month": "month", "year": "year"}
        if time_filter in time_map:
            params["freshness"] = time_map[time_filter]

    logger.info(f"Executing Brave search with query: {enhanced_query}")
    try:
        response = httpx.get(
            "https://api.search.brave.com/res/v1/web/search",
            headers=headers,
            params=params,
            timeout=timeout if timeout is not None else REQUEST_TIMEOUT,
        )
        if getattr(response, "status_code", None) == 429:
            raise RateLimitError("Brave rate limit hit")
        response.raise_for_status()
    except RateLimitError:
        raise
    except httpx.HTTPStatusError as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 429:
            raise RateLimitError("Brave rate limit hit") from e
        if status is not None and status >= 500:
            _record_provider_failure("brave")
        return ProviderFailure.http(status)
    except httpx.RequestError:
        _record_provider_failure("brave")
        return ProviderFailure("network failure", retryable=True)

    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError, httpx.DecodingError):
        _record_provider_failure("brave")
        return ProviderFailure("invalid response", retryable=True)

    _record_provider_success("brave")
    results = []
    if "web" in data and "results" in data["web"]:
        for item in data["web"]["results"][:count]:
            url = item.get("url", "")
            if not url:
                continue
            results.append({
                "title": item.get("title", ""),
                "url": url,
                "snippet": item.get("description", "") or item.get("content", ""),
                "age": item.get("date", "") or "",
            })

    logger.info(f"Brave search returned {len(results)} results")
    return results


# ── DuckDuckGo (free, no key) ──

def _is_duckduckgo_host(host: str) -> bool:
    """True only for duckduckgo.com and its subdomains."""
    host = (host or "").lower()
    return host == "duckduckgo.com" or host.endswith(".duckduckgo.com")


def _resolve_ddg_redirect(raw: str) -> str:
    """Resolve a DuckDuckGo /l/?uddg= redirect URL to its destination."""
    if not raw:
        return raw
    resolved = raw
    if resolved.startswith("//"):
        resolved = "https:" + resolved
    elif resolved.startswith("/"):
        resolved = urljoin("https://html.duckduckgo.com", resolved)
    try:
        parsed = urlparse(resolved)
        if _is_duckduckgo_host(parsed.hostname) and parsed.path.rstrip("/") == "/l":
            qs = parse_qs(parsed.query)
            if "uddg" in qs:
                return qs["uddg"][0]
    except Exception:
        pass
    return resolved


class VerificationRequired(RateLimitError):
    """Provider requires human verification. An immediate retry cannot help."""


def _normalize_ddgs_results(raw, count: int) -> List[dict]:
    """Keep only usable absolute links from ddgs results.

    ddgs 9.x aggregates several engines. Its ``auto`` backend can return
    relative redirect URLs (e.g. ``/go/v1/...`` from Brave) or Bing ad
    redirects; both are useless to callers and fail ``_usable_rows``.
    """
    results = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        url = (item.get("href") or item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if "bing.com/aclick" in url or url.startswith("https://duckduckgo.com/y.js"):
            continue
        results.append({
            "title": item.get("title", ""),
            "url": url,
            "snippet": item.get("body", "") or item.get("snippet", ""),
            "age": item.get("date") or item.get("age") or "",
        })
        if len(results) >= count:
            break
    return results


def _decode_bing_result_url(raw: str) -> str:
    """Unwrap Bing's /ck/a?u=a1<base64> redirect links."""
    if not raw:
        return ""
    if "bing.com/ck/a" not in raw:
        return raw
    try:
        qs = parse_qs(urlparse(raw).query)
        u = (qs.get("u") or [""])[0]
        if u.startswith("a1"):
            encoded = u[2:]
            encoded += "=" * (-len(encoded) % 4)
            return base64.urlsafe_b64decode(encoded).decode("utf-8", "ignore")
    except Exception:
        pass
    return ""


def _bing_html_fallback(query: str, count: int, timelimit: Optional[str], deadline) -> List[dict]:
    """No-key fallback that avoids DuckDuckGo's bot challenge.

    Uses the regular Bing web page with an explicit US market. Results are
    served server-side and do not require the ddgs package.
    """
    try:
        params = {
            "q": query,
            "mkt": "en-US",
            "setlang": "en-US",
            "cc": "US",
            "adlt": _safesearch_for("bing"),
        }
        freshness = {"d": 'ex1:"ez1"', "w": 'ex1:"ez2"', "m": 'ex1:"ez3"'}.get(timelimit)
        if timelimit == "y":
            today = int(time.time() // 86400)
            freshness = f'ex1:"ez5_{today - 365}_{today}"'
        if freshness:
            params["filters"] = freshness
        response = httpx.get(
            "https://www.bing.com/search",
            params=params,
            headers={
                "User-Agent": WEB_FETCH_USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=_remaining_timeout(deadline, REQUEST_TIMEOUT),
            follow_redirects=True,
        )
        if getattr(response, "status_code", None) == 429:
            raise RateLimitError("Bing rate limit hit")
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        parsed = []
        for result in soup.select("li.b_algo"):
            link = result.select_one("h2 a")
            if not link:
                continue
            url = _decode_bing_result_url(link.get("href", ""))
            if not url.startswith(("http://", "https://")):
                continue
            if "bing.com/aclick" in url:
                continue
            snippet_el = result.select_one(".b_caption p") or result.select_one("p")
            parsed.append({
                "title": link.get_text(" ", strip=True),
                "url": url,
                "snippet": snippet_el.get_text(" ", strip=True) if snippet_el else "",
                "age": "",
            })
            if len(parsed) >= count:
                break
        logger.info(f"Bing HTML fallback returned {len(parsed)} results")
        return parsed
    except RateLimitError:
        raise
    except Exception as e:
        logger.warning("Bing HTML fallback failed (%s)", type(e).__name__)
        return []


def _ddgs_backend_order() -> tuple[str, ...]:
    """ddgs backends to try, honoring the configured SafeSearch level.

    ddgs 9.x's Yahoo and DuckDuckGo engines ignore the ``safesearch``
    argument. When SafeSearch is not off, query only engines that apply it
    (Startpage is the enabled one in ddgs 9.x); the Bing HTML fallback also
    applies SafeSearch. With SafeSearch off, Yahoo is tried first because it
    avoids DuckDuckGo's bot challenge.
    """
    if _get_safesearch_level() == "off":
        return ("yahoo", "auto")
    return ("startpage",)


def duckduckgo_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None, timeout: Optional[float] = None) -> List[dict]:
    """Search using the ddgs metasearch library (no API key needed).

    Falls back to DuckDuckGo's HTML endpoint and then Bing's HTML endpoint
    when the library path fails or is unavailable.
    """
    count = count if count is not None else _get_result_count()
    if _provider_is_down("duckduckgo"):
        logger.debug("Skipping DuckDuckGo search: provider breaker tripped")
        return ProviderFailure("cooldown")
    deadline = time.monotonic() + timeout if timeout is not None else None
    timelimit = {"day": "d", "week": "w", "month": "m", "year": "y"}.get(time_filter)

    def _html_fallback() -> List[dict]:
        try:
            params = {"q": query, "kp": _safesearch_for("duckduckgo_html")}
            if timelimit:
                params["df"] = timelimit
            response = httpx.get(
                "https://html.duckduckgo.com/html/",
                params=params,
                headers={"User-Agent": WEB_FETCH_USER_AGENT},
                timeout=_remaining_timeout(deadline, REQUEST_TIMEOUT),
            )
            if getattr(response, "status_code", None) == 429:
                raise RateLimitError("DuckDuckGo rate limit hit")
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            if soup.select_one("#challenge-form, .anomaly-modal") or (
                getattr(response, "status_code", None) == 202
                and "confirm this search was made by a human" in response.text.lower()
            ):
                raise VerificationRequired("DuckDuckGo requires human verification")
            parsed = []
            for result in soup.select(".result")[:count]:
                link = result.select_one(".result__a")
                if not link:
                    continue
                url = _resolve_ddg_redirect(link.get("href", ""))
                if not url:
                    continue
                snippet_el = result.select_one(".result__snippet")
                parsed.append({
                    "title": link.get_text(" ", strip=True),
                    "url": url,
                    "snippet": snippet_el.get_text(" ", strip=True) if snippet_el else "",
                    "age": "",
                })
            logger.info(f"DuckDuckGo HTML search returned {len(parsed)} results")
            _record_provider_success("duckduckgo")
            return parsed
        except RateLimitError:
            raise
        except Exception as e:
            _record_provider_failure("duckduckgo")
            if isinstance(e, httpx.HTTPStatusError):
                return ProviderFailure.http(e.response.status_code)
            return ProviderFailure("network failure", retryable=True)

    def _html_or_bing_fallback() -> List[dict]:
        ddg_error = None
        ddg_failure = None
        try:
            rows = _html_fallback()
            if rows:
                return rows
            if isinstance(rows, ProviderFailure):
                ddg_failure = rows
        except RateLimitError as e:
            # Includes VerificationRequired; try Bing before giving up so a
            # DuckDuckGo challenge/429 does not lose the provider attempt.
            ddg_error = e
        bing_rows = _bing_html_fallback(query, count, timelimit, deadline)
        if bing_rows:
            _record_provider_success("duckduckgo")
            return bing_rows
        if ddg_error is not None:
            raise ddg_error
        if ddg_failure is not None:
            return ddg_failure
        return []

    try:
        from ddgs import DDGS
    except ImportError:
        logger.warning("Optional ddgs package unavailable; using HTML fallback")
        return _html_or_bing_fallback()

    last_exc = None
    supports_backend = True
    for backend in _ddgs_backend_order():
        if deadline is not None and time.monotonic() >= deadline:
            break
        try:
            ddgs = (
                DDGS(timeout=_remaining_timeout(deadline, 10))
                if deadline is not None else DDGS()
            )
            kwargs = {
                "max_results": count,
                "timelimit": timelimit,
                "safesearch": _safesearch_for("duckduckgo_lib"),
            }
            if supports_backend:
                try:
                    raw = ddgs.text(query, backend=backend, **kwargs)
                except TypeError:
                    # Older ddgs releases do not accept the backend keyword.
                    # Run the default backend once and stop trying alternates.
                    supports_backend = False
                    raw = ddgs.text(query, **kwargs)
            else:
                raw = ddgs.text(query, **kwargs)
            results = _normalize_ddgs_results(raw, count)
            logger.info(f"DuckDuckGo search via ddgs/{backend} returned {len(results)} results")
            if results:
                _record_provider_success("duckduckgo")
                return results
        except Exception as e:
            last_exc = e
            logger.warning("DuckDuckGo search via ddgs/%s failed (%s)", backend, type(e).__name__)
        if not supports_backend:
            break
        if deadline is not None and time.monotonic() >= deadline:
            break

    # Do not fall through to DuckDuckGo's HTML endpoint after a ddgs failure:
    # from many hosts html.duckduckgo.com answers 202 with a bot challenge,
    # which used to replace a retryable failure with a fatal "human
    # verification required" error. Use the Bing HTML fallback instead.
    bing_rows = _bing_html_fallback(query, count, timelimit, deadline)
    if bing_rows:
        _record_provider_success("duckduckgo")
        return bing_rows
    if last_exc is not None:
        _record_provider_failure("duckduckgo")
        return ProviderFailure("network failure", retryable=True)
    return []


# ── Google Programmable Search Engine ──

def google_pse_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None, timeout: Optional[float] = None) -> List[dict]:
    """Search using Google PSE (Custom Search JSON API).

    Requires two keys in settings:
      - search_api_key: Google API key
      - google_pse_cx: Programmable Search Engine ID (cx)
    Or env vars GOOGLE_API_KEY and GOOGLE_PSE_CX.
    """
    count = count if count is not None else _get_result_count()
    settings = _get_search_settings()
    api_key = _get_provider_key("google_pse") or os.environ.get("GOOGLE_API_KEY", "")
    cx = (settings.get("google_pse_cx") or "").strip() or os.environ.get("GOOGLE_PSE_CX", "")

    if not api_key or not cx:
        logger.warning("Google PSE: missing API key or CX ID")
        return ProviderFailure("missing API key or CX ID")

    if _provider_is_down("google_pse"):
        logger.debug("Skipping Google PSE search: provider breaker tripped")
        return ProviderFailure("cooldown")

    params = {
        "key": api_key,
        "cx": cx,
        "q": query,
        "num": min(count, 10),  # Google PSE max is 10 per request
    }
    safe = _safesearch_for("google_pse")
    if safe:
        params["safe"] = safe
    if time_filter:
        # dateRestrict: d[number], w[number], m[number], y[number]
        time_map = {"day": "d1", "week": "w1", "month": "m1", "year": "y1"}
        if time_filter in time_map:
            params["dateRestrict"] = time_map[time_filter]

    try:
        response = httpx.get(
            "https://www.googleapis.com/customsearch/v1",
            params=params,
            timeout=timeout if timeout is not None else REQUEST_TIMEOUT,
        )
        if getattr(response, "status_code", None) == 429:
            raise RateLimitError("Google PSE rate limit hit")
        response.raise_for_status()
    except RateLimitError:
        raise
    except httpx.HTTPStatusError as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 429:
            raise RateLimitError("Google PSE rate limit hit") from e
        if status is not None and status >= 500:
            _record_provider_failure("google_pse")
        return ProviderFailure.http(status)
    except httpx.RequestError:
        _record_provider_failure("google_pse")
        return ProviderFailure("network failure", retryable=True)

    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError, httpx.DecodingError):
        _record_provider_failure("google_pse")
        return ProviderFailure("invalid response", retryable=True)

    _record_provider_success("google_pse")
    results = []
    for item in data.get("items", [])[:count]:
        url = item.get("link", "")
        if not url:
            continue
        try:
            age = item.get("pagemap", {}).get("metatags", [{}])[0].get("article:published_time") or ""
        except Exception:
            age = ""
        results.append({
            "title": item.get("title", ""),
            "url": url,
            "snippet": item.get("snippet", ""),
            "age": age,
        })

    logger.info(f"Google PSE returned {len(results)} results")
    return results


# ── Tavily ──

def tavily_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None, timeout: Optional[float] = None) -> List[dict]:
    """Search using Tavily API. Requires search_api_key or TAVILY_API_KEY env var."""
    count = count if count is not None else _get_result_count()
    api_key = _get_provider_key("tavily") or os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        logger.warning("Tavily: no API key configured")
        return ProviderFailure("missing API key")
    if _provider_is_down("tavily"):
        logger.debug("Skipping Tavily search: provider breaker tripped")
        return ProviderFailure("cooldown")

    payload = {
        "query": query,
        "max_results": count,
        "include_answer": False,
    }
    if time_filter:
        time_map = {"day": "day", "week": "week", "month": "month", "year": "year"}
        if time_filter in time_map:
            payload["days"] = {"day": 1, "week": 7, "month": 30, "year": 365}[time_filter]

    try:
        response = httpx.post(
            "https://api.tavily.com/search",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=timeout if timeout is not None else REQUEST_TIMEOUT,
        )
        if getattr(response, "status_code", None) == 429:
            raise RateLimitError("Tavily rate limit hit")
        response.raise_for_status()
    except RateLimitError:
        raise
    except httpx.HTTPStatusError as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 429:
            raise RateLimitError("Tavily rate limit hit") from e
        if status is not None and status >= 500:
            _record_provider_failure("tavily")
        return ProviderFailure.http(status)
    except httpx.RequestError:
        _record_provider_failure("tavily")
        return ProviderFailure("network failure", retryable=True)

    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError, httpx.DecodingError):
        _record_provider_failure("tavily")
        return ProviderFailure("invalid response", retryable=True)

    _record_provider_success("tavily")
    results = []
    for item in data.get("results", [])[:count]:
        url = item.get("url", "")
        if not url:
            continue
        results.append({
            "title": item.get("title", ""),
            "url": url,
            "snippet": item.get("content", ""),
            "age": item.get("published_date", "") or "",
        })

    logger.info(f"Tavily returned {len(results)} results")
    return results


# ── Serper.dev ──

def serper_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None, timeout: Optional[float] = None) -> List[dict]:
    """Search using Serper.dev API. Requires search_api_key or SERPER_API_KEY env var."""
    count = count if count is not None else _get_result_count()
    api_key = _get_provider_key("serper") or os.environ.get("SERPER_API_KEY", "")
    if not api_key:
        logger.warning("Serper: no API key configured")
        return ProviderFailure("missing API key")
    if _provider_is_down("serper"):
        logger.debug("Skipping Serper search: provider breaker tripped")
        return ProviderFailure("cooldown")

    payload = {
        "q": query,
        "num": count,
    }
    safe = _safesearch_for("serper")
    if safe:
        payload["safe"] = safe
    if time_filter:
        time_map = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}
        if time_filter in time_map:
            payload["tbs"] = time_map[time_filter]

    try:
        response = httpx.post(
            "https://google.serper.dev/search",
            json=payload,
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            timeout=timeout if timeout is not None else REQUEST_TIMEOUT,
        )
        if getattr(response, "status_code", None) == 429:
            raise RateLimitError("Serper rate limit hit")
        response.raise_for_status()
    except RateLimitError:
        raise
    except httpx.HTTPStatusError as e:
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 429:
            raise RateLimitError("Serper rate limit hit") from e
        if status is not None and status >= 500:
            _record_provider_failure("serper")
        return ProviderFailure.http(status)
    except httpx.RequestError:
        _record_provider_failure("serper")
        return ProviderFailure("network failure", retryable=True)

    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError, httpx.DecodingError):
        _record_provider_failure("serper")
        return ProviderFailure("invalid response", retryable=True)

    _record_provider_success("serper")
    results = []
    for item in data.get("organic", [])[:count]:
        url = item.get("link", "")
        if not url:
            continue
        results.append({
            "title": item.get("title", ""),
            "url": url,
            "snippet": item.get("snippet", ""),
            "age": item.get("date", "") or "",
        })

    logger.info(f"Serper returned {len(results)} results")
    return results


# ── Provider registry ──
# Uniform signature: (query, count=None, time_filter=None, timeout=None).
PROVIDER_CALLABLES: Dict[str, Callable] = {
    "searxng": searxng_search_api,
    "brave": brave_search,
    "duckduckgo": duckduckgo_search,
    "google_pse": google_pse_search,
    "tavily": tavily_search,
    "serper": serper_search,
}


def get_provider_callable(name: str) -> Optional[Callable]:
    """Return the registered callable for ``name`` or None if unknown."""
    return PROVIDER_CALLABLES.get(name)
