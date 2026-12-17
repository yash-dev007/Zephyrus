# services/search/service.py
"""Search service — clean interface for web search."""

import asyncio
from dataclasses import dataclass
from typing import List, Optional, Dict, Any

from .core import (
    comprehensive_web_search,
    get_search_config,
    searxng_search_results,
)
from .content import fetch_webpage_content


@dataclass
class SearchResult:
    """A single search result."""
    url: str
    title: str
    snippet: str
    content: Optional[str] = None
    age: str = ""


@dataclass
class SearchResponse:
    """Response from a search query."""
    query: str
    results: List[SearchResult]
    total: int
    cached: bool = False


_DEPTH_MAX_PAGES = {1: 3, 2: 5, 3: 10}


def _max_pages_for_depth(depth: int) -> int:
    if depth <= 1:
        return _DEPTH_MAX_PAGES[1]
    if depth >= 3:
        return _DEPTH_MAX_PAGES[3]
    return _DEPTH_MAX_PAGES[2]


class SearchService:
    """
    Web search service.

    Usage:
        service = SearchService()
        result = await service.search("python async patterns")
        for r in result.results:
            print(f"{r.title}: {r.url}")
    """

    def __init__(self, default_depth: int = 1, fetch_content: bool = True):
        self.default_depth = default_depth
        self._fetch_content_enabled = fetch_content

    async def search(
        self,
        query: str,
        depth: Optional[int] = None,
        fetch_content: Optional[bool] = None,
    ) -> SearchResponse:
        """
        Search the web.

        Args:
            query: Search query
            depth: Search depth (1=quick, 2=thorough, 3=comprehensive)
            fetch_content: Whether to fetch full page content

        Returns:
            SearchResponse with results
        """
        depth = depth or self.default_depth
        max_pages = _max_pages_for_depth(depth)
        want_content = self._fetch_content_enabled if fetch_content is None else fetch_content

        if not want_content:
            # Row-only path: comprehensive's sources carry only url/title, so
            # snippet/age would always be empty. The cached row search
            # returns full provider rows.
            raw_results = await asyncio.to_thread(
                searxng_search_results, query, max_pages,
            )
        else:
            # comprehensive_web_search is synchronous and, with
            # return_sources=True, returns (context_str, sources). Run it off
            # the event loop so we don't block it.
            outcome = await asyncio.to_thread(
                comprehensive_web_search,
                query,
                max_pages=max_pages,
                return_sources=True,
            )
            if isinstance(outcome, tuple) and len(outcome) == 2:
                _context, raw_results = outcome
            else:
                raw_results = outcome

        results = []
        for r in raw_results or []:
            if not isinstance(r, dict):
                continue
            results.append(SearchResult(
                url=r.get("url", "") or "",
                title=r.get("title", "") or "",
                snippet=r.get("snippet", "") or "",
                content=r.get("content"),
                age=r.get("age", "") or "",
            ))

        return SearchResponse(
            query=query,
            results=results,
            total=len(results),
        )

    async def fetch_content(self, url: str) -> Optional[str]:
        """Fetch content from a URL."""
        result = await asyncio.to_thread(fetch_webpage_content, url)
        if isinstance(result, dict):
            return result.get("content") or None
        return None

    def get_config(self) -> Dict[str, Any]:
        """Get current search configuration."""
        return get_search_config()
