"""Search routes — /api/search/config GET, /api/search POST."""

import asyncio
import logging
from typing import Dict, Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

import time

from services.search import get_search_config, comprehensive_web_search, PROVIDER_INFO
from services.search.core import _call_provider
from services.search.providers import ProviderFailure, _get_provider_key, _get_search_instance

logger = logging.getLogger(__name__)

_VALID_TIME_FILTERS = {"day", "week", "month", "year"}


def _normalize_time_filter(value) -> tuple[Optional[str], bool]:
    """Return (time_filter, is_valid). Empty/missing normalizes to (None, True)."""
    if value is None:
        return None, True
    normalized = str(value).strip().lower() or None
    if normalized is None:
        return None, True
    return normalized, normalized in _VALID_TIME_FILTERS


async def _request_values(request: Request) -> Dict[str, Any]:
    """Accept JSON, form data, or query params for search endpoints.

    The browser UI posts FormData, while the agent's generic app_api tool
    posts JSON. FastAPI Form(...) rejects JSON with a 422 before our handler
    runs, which made the model think SearXNG was broken.
    """
    values: Dict[str, Any] = dict(request.query_params)
    content_type = (request.headers.get("content-type") or "").lower()
    try:
        if "application/json" in content_type:
            body = await request.json()
            if isinstance(body, dict):
                values.update(body)
        else:
            form = await request.form()
            values.update(dict(form))
    except Exception:
        pass
    return values


def setup_search_routes(config) -> APIRouter:
    router = APIRouter(tags=["search"])

    @router.get("/api/search/config")
    async def get_search_settings() -> Dict[str, Any]:
        return get_search_config()

    @router.post("/api/search")
    async def do_web_search(request: Request):
        """Standalone web search — returns context string + source list.

        Used by Compare mode to pre-search once and share results across panes.
        """
        values = await _request_values(request)
        query = str(values.get("query") or values.get("q") or "").strip()
        if not query:
            return JSONResponse(
                status_code=422,
                content={"context": "", "sources": [], "error": "query is required"},
            )
        time_filter, valid_time_filter = _normalize_time_filter(
            values.get("time_filter") or values.get("freshness")
        )
        if not valid_time_filter:
            return JSONResponse(
                status_code=422,
                content={"context": "", "sources": [], "error": "invalid time_filter"},
            )
        try:
            context, sources = await asyncio.to_thread(
                comprehensive_web_search,
                query, return_sources=True, time_filter=time_filter,
            )
            return {"context": context, "sources": sources}
        except Exception as e:
            logger.error(f"Standalone web search failed: {e}")
            return JSONResponse(
                status_code=502,
                content={"context": "", "sources": [], "error": str(e)},
            )

    @router.get("/api/search/providers")
    async def list_search_providers():
        """Return available search providers with config status."""
        providers = []
        for pid, (label, needs_key, needs_url) in PROVIDER_INFO.items():
            if pid == "disabled":
                continue
            available = True
            if needs_key and not _get_provider_key(pid):
                available = False
            if needs_url and pid == "searxng" and not _get_search_instance():
                available = False
            providers.append({
                "id": pid,
                "label": label,
                "available": available,
            })
        return providers

    @router.post("/api/search/query")
    async def search_with_provider(request: Request):
        """Search using a specific provider. Used by compare search mode."""
        values = await _request_values(request)
        query = str(values.get("query") or values.get("q") or "").strip()
        provider = str(values.get("provider") or "").strip()
        try:
            count = int(values.get("count") or values.get("limit") or 10)
        except Exception:
            count = 10
        # Guard non-positive counts with the default, then clamp to [1, 20].
        if count <= 0:
            count = 10
        count = max(1, min(count, 20))
        if not query:
            return JSONResponse(
                status_code=422,
                content={"results": [], "provider": provider, "error": "query is required"},
            )
        time_filter, valid_time_filter = _normalize_time_filter(
            values.get("time_filter") or values.get("freshness")
        )
        if not valid_time_filter:
            return JSONResponse(
                status_code=422,
                content={"results": [], "provider": provider, "error": "invalid time_filter"},
            )
        if provider not in PROVIDER_INFO or provider == "disabled":
            return JSONResponse(
                status_code=400,
                content={"results": [], "provider": provider, "error": "Unknown provider"},
            )
        t0 = time.time()
        try:
            if time_filter is not None:
                results = await asyncio.to_thread(
                    _call_provider, provider, query, count, time_filter,
                )
            else:
                results = await asyncio.to_thread(
                    _call_provider, provider, query, count,
                )
            elapsed = round(time.time() - t0, 2)
            if isinstance(results, ProviderFailure):
                return JSONResponse(
                    status_code=502,
                    content={"results": [], "provider": provider, "time": elapsed, "error": results.reason},
                )
            return {"results": results, "provider": provider, "time": elapsed}
        except Exception as e:
            elapsed = round(time.time() - t0, 2)
            logger.error(f"Search provider {provider} failed: {e}")
            return JSONResponse(
                status_code=502,
                content={"results": [], "provider": provider, "time": elapsed, "error": str(e)},
            )

    return router
