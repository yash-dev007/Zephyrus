"""Core search orchestrators: searxng_search_results, comprehensive_web_search, config, cache invalidation."""

import inspect
import json
import logging
import os
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from datetime import datetime, timedelta
from typing import Dict, Any, Optional, List, Set
from urllib.parse import urlparse

from .analytics import (
    NetworkError,
    ParseError,
    RateLimitError,
    error_logger,
    _record_query,
)
from .cache import (
    SEARCH_CACHE_DIR,
    search_cache_index,
    generate_cache_key,
    cleanup_cache,
)
from .query import _cache_duration_for_query, matches_site, site_domains
from .ranking import rank_search_results
from .providers import (
    ProviderFailure,
    VerificationRequired,
    searxng_search_api,
    brave_search,
    duckduckgo_search,
    google_pse_search,
    tavily_search,
    serper_search,
    get_provider_callable,
    _get_search_settings,
    _get_provider_key,
    _get_result_count,
    _get_safesearch_level,
)
from .content import (
    fetch_webpage_content,
    extract_key_points,
    get_tldr,
    extract_quotes,
    extract_statistics,
)

logger = logging.getLogger(__name__)

# ========= CONFIG =========
SEARCH_CONFIG: Dict[str, Any] = {
    "primary_provider": "searxng",
}


def _is_secret_key(name: str) -> bool:
    """True for config keys that hold a credential (e.g. ``brave_api_key``)."""
    return name.endswith(("_api_key", "_key", "_token", "_secret"))


def get_search_config() -> Dict[str, Any]:
    """Get current search configuration including active provider info.

    Never returns stored API keys: callers — including the unauthenticated
    ``GET /api/search/config`` route — only need key *presence* via
    ``has_api_key``, not the secret itself (#1661).
    """
    config = SEARCH_CONFIG.copy()
    settings = _get_search_settings()
    provider = settings.get("search_provider", "searxng")
    config["active_provider"] = provider
    config["has_api_key"] = bool(_get_provider_key(provider))
    config["result_count"] = _get_result_count()
    if provider == "searxng":
        from .providers import _get_search_instance
        config["search_url"] = _get_search_instance()
    # Strip any string-valued credential so secrets never reach the response;
    # the boolean has_api_key flag (presence only) is preserved.
    return {
        k: v for k, v in config.items()
        if not (isinstance(v, str) and _is_secret_key(k))
    }


def update_search_config(api_key: str = None, **kwargs):
    """Merge non-secret search config into SEARCH_CONFIG.

    Provider API keys are intentionally NOT cached here. They are read on demand
    from settings/env via ``_get_provider_key`` (e.g. ``brave_search``), so the
    previous ``SEARCH_CONFIG["brave_api_key"] = api_key`` cache was never used
    for search and only leaked the decrypted key through ``get_search_config`` /
    ``GET /api/search/config`` (#1661). ``api_key`` is accepted for backward
    compatibility but no longer stored.
    """
    for k, v in kwargs.items():
        if not _is_secret_key(k):
            SEARCH_CONFIG[k] = v


def _accepts_timeout_param(fn) -> bool:
    """True if ``fn`` accepts a ``timeout`` kwarg (or **kwargs)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    if "timeout" in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


# Cache of timeout-support decisions per provider: name -> (callable, bool).
_PROVIDER_TIMEOUT_SUPPORT: Dict[str, Any] = {}


def _provider_accepts_timeout(provider_name: str, fn) -> bool:
    cached = _PROVIDER_TIMEOUT_SUPPORT.get(provider_name)
    if cached is not None and cached[0] is fn:
        return cached[1]
    accepts = _accepts_timeout_param(fn)
    _PROVIDER_TIMEOUT_SUPPORT[provider_name] = (fn, accepts)
    return accepts


def _call_provider(provider_name: str, query: str, count: int, time_filter: str = None, timeout: float = None) -> List[dict]:
    """Call a search provider by name via the registry. Returns [] if unknown.

    ``timeout`` is forwarded only when the provider callable accepts it, so
    test fakes / legacy providers with fixed signatures keep working.
    ``time_filter`` is passed by keyword: SearXNG's third positional is
    ``categories``, not ``time_filter``.
    """
    fn = get_provider_callable(provider_name)
    if fn is None:
        return ProviderFailure("unknown provider")
    kwargs: Dict[str, Any] = {}
    if _provider_accepts_timeout(provider_name, fn):
        kwargs["timeout"] = timeout
    return fn(query, count, time_filter=time_filter, **kwargs)


def _backoff_delay(attempt: int) -> float:
    """Exponential backoff before a retry: 0.2s, 0.4s, 0.8s, capped at 1.0s."""
    return min(1.0, 0.2 * (2 ** attempt))


def _record_provider_attempt_guarded(provider_name: str, outcome: str, latency_s: float) -> None:
    """Record one provider attempt via analytics, never breaking search."""
    try:
        from .analytics import record_provider_attempt
    except Exception as e:
        logger.debug("record_provider_attempt unavailable: %s", e)
        return
    try:
        record_provider_attempt(provider_name, outcome, latency_s)
    except Exception as e:
        logger.debug("record_provider_attempt failed for %s: %s", provider_name, e)


def _maybe_semantic_rerank(query: str, results: List[dict]) -> List[dict]:
    """Optionally rerank with embeddings when ``search_semantic_rerank`` is on.

    Default OFF: returns ``results`` unchanged unless the setting is truthy.
    Any failure (no client, no reranker, embed error) returns the originals.
    """
    if not results:
        return results
    try:
        settings = _get_search_settings() or {}
        if not settings.get("search_semantic_rerank"):
            return results
        from src.embeddings import get_embedding_client
        client = get_embedding_client()
        if client is None:
            return results

        def embed_fn(texts):
            return [list(vec) for vec in client.encode(list(texts))]

        from .ranking import semantic_rerank
        return semantic_rerank(query, results, embed_fn)
    except Exception as e:
        logger.debug("Semantic rerank skipped/failed, keeping original order: %s", e)
        return results


# If the self-hosted SearXNG instance is up but all enabled engines return
# empty, fall back to the no-key provider so "search X" still works on fresh
# installs. Users can override/disable with `search_fallback_chain`.
_FALLBACK_ORDER = ["duckduckgo"]


def _build_provider_chain(primary: str) -> List[str]:
    """Build ordered list: primary first, then configured/default fallbacks."""
    chain = [primary]
    settings = _get_search_settings()
    user_chain = settings.get("search_fallback_chain") or []
    if isinstance(user_chain, str):
        user_chain = [s.strip() for s in user_chain.split(",") if s.strip()]
    fallbacks = user_chain if user_chain else _FALLBACK_ORDER
    for fb in fallbacks:
        if fb and fb != primary and fb not in chain and fb != "disabled":
            chain.append(fb)
    return chain


# ----------------------------------------------------------------------
# Unified search with caching and retry
# ----------------------------------------------------------------------
def _usable_rows(rows, query="") -> list[dict]:
    """Only usable web links can count as a provider success or cache hit."""
    valid = []
    domains = site_domains(query)
    for row in rows or []:
        if not isinstance(row, dict) or not isinstance(row.get("url"), str):
            continue
        url = row["url"].strip()
        try:
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                continue
            if not matches_site(parsed.hostname, domains):
                continue
        except ValueError:
            continue
        valid.append({
            **row,
            "url": url,
            "title": str(row.get("title") or parsed.hostname),
            "snippet": str(row.get("snippet") or ""),
            "age": str(row.get("age") or ""),
        })
    return valid


# A timed-out synchronous SDK call cannot be killed. Bound the number of
# stragglers and cancel queued work once its request has expired.
_provider_pool = ThreadPoolExecutor(max_workers=12, thread_name_prefix="search-provider")


def _provider_attempt(provider, query, count, time_filter, budget):
    if budget is None:
        return _call_provider(provider, query, count, time_filter)
    kwargs = {"timeout": budget} if _accepts_timeout_param(_call_provider) else {}
    future = _provider_pool.submit(
        copy_context().run, _call_provider, provider, query, count, time_filter, **kwargs
    )
    try:
        return future.result(timeout=budget)
    except TimeoutError:
        future.cancel()
        return ProviderFailure("timeout")


def _run_provider_chain(
    query: str,
    count: int,
    time_filter: str = None,
    deadline: Optional[float] = None,
) -> tuple[list[dict], Dict[str, str]]:
    """Run the configured provider fallback chain. Ranking is NOT applied.

    ``deadline`` is a ``time.monotonic()`` timestamp; when exceeded between
    providers/attempts the chain stops and returns what it has so far.
    Returns ``(results, provider_attempts)`` where attempts values are
    ``"ok (n)"``, ``"empty"``, ``"error: …"`` or ``"rate_limited"``.
    A rate-limited provider is not retried (HTTP 429 will not clear on an
    immediate retry); other errors and empty results get a second attempt.
    """
    settings = _get_search_settings()
    search_provider = settings.get("search_provider", "searxng")
    provider_chain = _build_provider_chain(search_provider)

    results: List[dict] = []
    provider_attempts: Dict[str, str] = {}
    for index, provider_name in enumerate(provider_chain):
        if deadline is not None and time.monotonic() >= deadline:
            logger.warning("Search deadline exceeded before provider %s", provider_name)
            break
        last_err = None
        empty = False
        rate_limited = False
        for attempt in range(2):
            if attempt:
                # Retry only happens after error/empty (success & 429 break).
                if deadline is not None and time.monotonic() >= deadline:
                    logger.warning("Search deadline exceeded before retrying %s", provider_name)
                    break
                delay = _backoff_delay(attempt - 1)
                if deadline is not None and time.monotonic() + delay >= deadline:
                    break
                time.sleep(delay)
            remaining = None
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning("Search deadline exceeded before provider %s", provider_name)
                    break
            started = time.monotonic()
            try:
                logger.info(f"Attempting {provider_name} search (attempt {attempt + 1})")
                # Leave a window for a fallback even when the primary hangs.
                if remaining is not None and index + 1 < len(provider_chain):
                    remaining /= 2
                raw = _provider_attempt(provider_name, query, count, time_filter, remaining)
                latency_s = time.monotonic() - started
                if isinstance(raw, ProviderFailure):
                    _record_provider_attempt_guarded(provider_name, "error", latency_s)
                    last_err = raw.reason
                    if not raw.retryable:
                        break
                    continue
                attempt_results = _usable_rows(raw, query)
                if attempt_results:
                    results = attempt_results
                    provider_attempts[provider_name] = f"ok ({len(results)})"
                    _record_provider_attempt_guarded(provider_name, "success", latency_s)
                    logger.info(f"{provider_name} search succeeded with {len(results)} results")
                    break
                empty = True
                _record_provider_attempt_guarded(provider_name, "empty", latency_s)
            except RateLimitError as e:
                latency_s = time.monotonic() - started
                _record_provider_attempt_guarded(provider_name, "rate_limited", latency_s)
                error_logger.error("%s search rate-limited", provider_name)
                provider_attempts[provider_name] = (
                    "error: human verification required" if isinstance(e, VerificationRequired)
                    else "rate_limited"
                )
                rate_limited = True
                break
            except Exception as e:
                latency_s = time.monotonic() - started
                _record_provider_attempt_guarded(provider_name, "error", latency_s)
                # Exception strings can include API keys from request URLs.
                last_err = "provider failure"
                error_logger.error("%s search failed (%s)", provider_name, type(e).__name__)
        if results:
            break
        if rate_limited:
            continue
        if last_err is not None:
            provider_attempts[provider_name] = f"error: {last_err}"
        elif empty:
            provider_attempts[provider_name] = "empty"
        if deadline is not None and time.monotonic() >= deadline:
            break
    return results, provider_attempts


def _search_cached_with_attempts(
    query: str,
    count: int,
    time_filter: str = None,
    deadline: Optional[float] = None,
) -> tuple[list[dict], Dict[str, str]]:
    """Cached provider-chain search. Returns ``(results, provider_attempts)``.

    Shared by ``searxng_search_results`` and ``comprehensive_web_search`` so
    the live (comprehensive) path uses the disk cache too. Results are
    stored unranked; callers apply ``rank_search_results`` themselves.
    """
    settings = _get_search_settings()
    search_provider = settings.get("search_provider", "searxng")
    try:
        safesearch = _get_safesearch_level()
    except Exception:
        safesearch = ""
    cache_key = generate_cache_key(f"{search_provider}|{safesearch}|{query}|{count}|{time_filter}")
    cache_file = SEARCH_CACHE_DIR / f"{cache_key}.cache"

    # Check cache
    if cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                cached_data = json.load(f)
            expiry_raw = cached_data.get("expiry") if isinstance(cached_data, dict) else None
            expiry = datetime.fromisoformat(expiry_raw) if expiry_raw else None
            if expiry and datetime.now() < expiry:
                logger.debug(f"Search cache hit for query: {query}")
                results = _usable_rows(cached_data["data"], query)
                if results:
                    _record_query(query, True, cache_hit=True)
                    return results, {}
            else:
                cache_file.unlink(missing_ok=True)
                search_cache_index.pop(cache_key, None)
        except Exception as e:
            logger.warning(f"Failed to read search cache for {query}: {e}")
            cache_file.unlink(missing_ok=True)
            search_cache_index.pop(cache_key, None)

    logger.debug(f"Search cache miss for query: {query}")

    if search_provider == "disabled":
        logger.info("Search is disabled via admin settings")
        return [], {}

    if deadline is None:
        deadline = time.monotonic() + 45
    results, provider_attempts = _run_provider_chain(query, count, time_filter, deadline=deadline)

    success = bool(results)
    _record_query(query, success, cache_hit=False)

    if success:
        try:
            SEARCH_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            expiry = datetime.now() + _cache_duration_for_query(query)
            cache_data = {
                "timestamp": datetime.now().isoformat(),
                "expiry": expiry.isoformat(),
                "data": results,
                "query": query,
                "provider": search_provider,
            }
            tmp_file = SEARCH_CACHE_DIR / f".{cache_key}.tmp"
            try:
                with open(tmp_file, "w", encoding="utf-8") as f:
                    json.dump(cache_data, f)
                os.replace(tmp_file, cache_file)
            except Exception:
                tmp_file.unlink(missing_ok=True)
                raise
            cleanup_cache(SEARCH_CACHE_DIR, search_cache_index, timedelta(hours=1), written_key=cache_key)
        except Exception as e:
            logger.warning(f"Failed to write search cache for {query}: {e}")

    if not success:
        logger.error(f"All search providers failed for query: {query}")

    return results, provider_attempts


def _search_cached(
    query: str,
    count: int,
    time_filter: str = None,
    deadline: Optional[float] = None,
) -> list[dict]:
    """Cached provider-chain search returning just the result rows."""
    results, _attempts = _search_cached_with_attempts(query, count, time_filter, deadline=deadline)
    return results


def searxng_search_results(query: str, count: Optional[int] = None, time_filter: str = None) -> list[dict]:
    """Perform a web search using configured provider with caching and retry."""
    if count is None:
        count = _get_result_count()
    results = _search_cached(query, count, time_filter)
    if results:
        results = _maybe_semantic_rerank(query, rank_search_results(query, results))
    return results


# ----------------------------------------------------------------------
# Cache invalidation
# ----------------------------------------------------------------------
def invalidate_search_cache(query: Optional[str] = None) -> None:
    """Invalidate cached search results. None clears all, otherwise just the given query."""
    if query is None:
        for file in SEARCH_CACHE_DIR.glob("*.cache"):
            try:
                file.unlink(missing_ok=True)
            except Exception as e:
                error_logger.warning(f"Failed to delete cache file {file}: {e}")
        search_cache_index.clear()
        logger.info("All search cache entries have been cleared.")
    else:
        # Scan metadata: current entries store "query" in their JSON, so any
        # count/provider/safesearch/time_filter variant matches. Legacy files
        # without metadata fall back to the old key f"{query}|{_get_result_count()}|None".
        legacy_key = generate_cache_key(f"{query}|{_get_result_count()}|None")
        matched = False
        try:
            cache_files = list(SEARCH_CACHE_DIR.glob("*.cache"))
        except Exception:
            cache_files = []
        for cache_file in cache_files:
            file_key = cache_file.stem
            stored_query = None
            try:
                with open(cache_file, "r", encoding="utf-8") as f:
                    cached_data = json.load(f)
                if isinstance(cached_data, dict):
                    stored_query = cached_data.get("query")
            except Exception:
                stored_query = None
            if stored_query != query and file_key != legacy_key:
                continue
            try:
                cache_file.unlink(missing_ok=True)
                search_cache_index.pop(file_key, None)
                matched = True
                logger.info(f"Cache entry for query '{query}' has been invalidated.")
            except Exception as e:
                error_logger.warning(f"Failed to delete cache file for query '{query}': {e}")
        if not matched:
            logger.info(f"No cache entry found for query '{query}'.")


# ----------------------------------------------------------------------
# Comprehensive web search (with advanced filtering)
# ----------------------------------------------------------------------
def _fetch_ranked_pages(urls, max_workers, min_content_length, deadline):
    """Keep source numbers stable while limiting the wait for slow pages."""
    if time.monotonic() >= deadline:
        return []

    def download(url):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        return fetch_webpage_content(url, min(8, remaining), retry_attempt=0)

    # A majority of substantive pages is enough to stop waiting for the tail.
    # Keep all snippets, including those for pages still in flight.
    target = max(2, len(urls) // 2 + 1)
    hosts = {urlparse(url).hostname for url in urls}
    useful_urls = set()
    useful_hosts = set()
    pages = []
    pool = ThreadPoolExecutor(max_workers=max_workers)
    try:
        indices = {pool.submit(download, url): i for i, url in enumerate(urls, 1)}
        pending = set(indices)
        stop = deadline
        while pending:
            remaining = stop - time.monotonic()
            if remaining <= 0:
                break
            done, pending = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            for future in done:
                try:
                    result = future.result()
                    if not result or not result["success"]:
                        continue
                    text = result["content"]
                    if not text or len(text) < min_content_length:
                        continue
                    # The original rank survives redirects and completion order.
                    pages.append({**result, "source_index": indices[future]})
                    if len(text.strip()) >= 300:
                        useful_urls.add(result["url"])
                        useful_hosts.add(urlparse(result["url"]).hostname)
                except Exception as exc:
                    logger.warning("Page %s fetch failed (%s)", indices[future], type(exc).__name__)
            if len(useful_urls) >= target:
                # Give high-ranked pages and a second host extra time to arrive.
                top_pending = any(indices[f] <= 2 for f in pending)
                need_diversity = len(hosts) > 1 and len(useful_hosts) < 2
                grace = 1.5 if top_pending or need_diversity else 0.25
                stop = min(stop, time.monotonic() + grace)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return pages


def comprehensive_web_search(
    query: str,
    max_pages: int = 3,
    max_workers: int = 4,
    time_filter: str = None,
    domain_whitelist: Optional[Set[str]] = None,
    domain_blacklist: Optional[Set[str]] = None,
    content_type: Optional[str] = None,
    language: Optional[str] = None,
    min_content_length: int = 0,
    return_sources: bool = False,
):
    """Perform comprehensive web search with content fetching and advanced filtering."""
    logger.info(f"Starting comprehensive search for: {query}")
    if time_filter:
        logger.info(f"Applying time filter: {time_filter}")

    settings = _get_search_settings()
    search_provider = settings.get("search_provider", "searxng")
    result_count = _get_result_count()

    if search_provider == "disabled":
        logger.info("Search is disabled via admin settings")
        msg = "Web search is disabled by the administrator."
        return (msg, []) if return_sources else msg

    # Use configured result count (at least max_pages for content fetching)
    fetch_count = max(result_count, max_pages)

    # Live path goes through the shared cached entry (45s provider deadline).
    deadline = time.monotonic() + 45
    search_results, provider_attempts = _search_cached_with_attempts(
        query, fetch_count, time_filter, deadline=deadline
    )

    if not search_results:
        tally = ", ".join(f"{p}:{r}" for p, r in provider_attempts.items()) or "no providers configured"
        any_errors = any(
            r.startswith("error") or r == "rate_limited" for r in provider_attempts.values()
        )
        if any_errors:
            msg = f"Web search failed — all providers errored or returned empty. Tried: {tally}"
        else:
            msg = (
                f"No search results found. Tried: {tally}. "
                "All providers returned empty — possibly a niche query or upstream rate-limiting; "
                "rephrasing or using the browser tool for a specific URL may help."
            )
        logger.warning(msg)
        return (msg, []) if return_sources else msg

    search_results = _maybe_semantic_rerank(query, rank_search_results(query, search_results))

    # URL filter helper
    def url_passes_filters(url: str) -> bool:
        try:
            netloc = urlparse(url).netloc.lower()
        except Exception:
            return False
        if domain_whitelist is not None and netloc not in domain_whitelist:
            return False
        if domain_blacklist is not None and netloc in domain_blacklist:
            return False
        if content_type:
            ct = content_type.lower()
            if ct == "article":
                if not any(k in url.lower() for k in ("article", "blog", "news", "post")):
                    return False
            elif ct == "forum":
                if not any(k in url.lower() for k in ("forum", "discussion", "thread", "topic")):
                    return False
            elif ct == "academic":
                if not any(k in url.lower() for k in ("pdf", "doi", "scholar", "arxiv", "journal", "research")):
                    return False
        if language:
            lang_pat = language.lower()
            if not (f"/{lang_pat}/" in url.lower() or f"?lang={lang_pat}" in url.lower() or f"&lang={lang_pat}" in url.lower()):
                return False
        return True

    # Apply exclusions to the evidence and citation list too. max_pages
    # limits only full-page downloads, not the eligible snippets.
    search_results = [
        r for r in search_results if r.get("url") and url_passes_filters(r["url"])
    ]
    filtered_urls = [r["url"] for r in search_results[:max_pages]]
    if not filtered_urls:
        logger.warning("All URLs filtered out by advanced criteria")
        msg = "No suitable results after applying filters."
        return (msg, []) if return_sources else msg

    # Build sources list for the frontend (before content fetching)
    _source_list = [
        {"url": r.get("url", ""), "title": r.get("title", "")}
        for r in search_results if r.get("url")
    ]

    fetched_content = _fetch_ranked_pages(
        filtered_urls, max_workers, min_content_length, deadline
    )

    logger.info(f"Successfully fetched content from {len(fetched_content)} pages")

    # Format results
    output_parts = []

    if search_results:
        output_parts.append("```sources")
        for i, result in enumerate(search_results, 1):
            output_parts.append(f"[{i}] {result['title']}")
            output_parts.append(f"    {result['url']}")
            if result.get("age"):
                output_parts.append(f"    {result['age']}")
        output_parts.append("```")
        output_parts.append("")

    output_parts.append("=" * 70)
    output_parts.append("WEB SEARCH RESULTS AND FETCHED CONTENT")
    output_parts.append(f"Query: {query}")
    output_parts.append(f"Searched {len(search_results)} results, fetched {len(fetched_content)} pages")
    output_parts.append("=" * 70)
    output_parts.append("")

    output_parts.append("SEARCH RESULTS SUMMARY:")
    output_parts.append("-" * 50)
    for i, result in enumerate(search_results, 1):
        output_parts.append(f"\n[{i}] {result['title']}")
        output_parts.append(f"    URL: {result['url']}")
        output_parts.append(f"    Snippet: {result['snippet'][:200]}...")
        if result.get("age"):
            output_parts.append(f"    Age: {result['age']}")

    if fetched_content:
        output_parts.append("\n" + "=" * 70)
        output_parts.append("FETCHED PAGE CONTENT:")
        output_parts.append("-" * 50)

        # Emit blocks in source order, numbered with the same [i] as the
        # sources list, so [CONTENT 2] really is content from source [2].
        # Before this, blocks were numbered 1..N in fetch COMPLETION order,
        # which matched neither the sources list nor each other run to run.
        fetched_content.sort(key=lambda c: c.get("source_index") or len(search_results) + 1)
        for content in fetched_content:
            _idx = content.get("source_index")
            _label = f"[CONTENT {_idx}]" if _idx else "[CONTENT]"
            output_parts.append(f"\n{_label} From: {content['url']}")
            output_parts.append(f"Title: {content['title']}")
            output_parts.append("-" * 30)

            text = content["content"][:3000]
            if len(content["content"]) > 3000:
                text += "... [truncated]"
            output_parts.append(text)

            key_points = extract_key_points(content["content"])
            if key_points:
                output_parts.append("\nKey Points:")
                for pt in key_points[:5]:
                    output_parts.append(f"- {pt}")

            tldr = get_tldr(content["content"])
            if tldr:
                output_parts.append("\nTL;DR:")
                output_parts.append(tldr)

            quotes = extract_quotes(content["content"])
            if quotes:
                output_parts.append("\nImportant Quotes:")
                for q in quotes[:3]:
                    output_parts.append(f"\u201c{q}\u201d")

            stats = extract_statistics(content["content"])
            if stats:
                output_parts.append("\nData / Statistics:")
                for s in stats[:5]:
                    output_parts.append(f"- {s}")

            output_parts.append("")

    output_parts.append("=" * 70)
    output_parts.append("END OF WEB SEARCH RESULTS")
    output_parts.append("=" * 70)

    instructions = (
        "\n\nIMPORTANT INSTRUCTIONS:\n"
        "1. Use the above web search results and fetched content to answer the user's question\n"
        "2. Prioritize information from the FETCHED PAGE CONTENT section as it contains actual page data\n"
        "3. Cross-reference multiple sources when possible\n"
        "4. If the information is time-sensitive, pay attention to the age of the results\n"
        "5. Be explicit if the search results don't contain sufficient information to fully answer the question"
    )
    output_parts.append(instructions)

    result = "\n".join(output_parts)
    return (result, _source_list) if return_sources else result
