# Search and web

**What this covers:** web search providers, fallback chain, SafeSearch, caching, ranking, page fetching, and the browser MCP server.
**Who it is for:** users configuring search and developers changing search or web-fetch behavior.

## Search providers

Zephyrus supports these search providers (implemented in `services/search/providers.py`):

| Provider | Key/URL requirement |
| --- | --- |
| SearXNG | Instance URL (`SEARXNG_INSTANCE` or Settings). |
| Brave Search | API key (`brave_api_key` or `DATA_BRAVE_API_KEY`). |
| DuckDuckGo | No key; uses `ddgs` (with HTML fallback when the package is missing). |
| Google Programmable Search | API key + search engine ID (`google_pse_key`, `google_pse_cx`). |
| Tavily | API key (`tavily_api_key`). |
| Serper | API key (`serper_api_key`). |

The default provider is `searxng`; the default fallback chain is `["duckduckgo"]`. A provider that fails 3 times consecutively is skipped for 60 seconds by a circuit breaker. SearXNG also has a connection-failure breaker.

### Search routes

| Endpoint | Purpose |
| --- | --- |
| `GET /api/search/config` | Current search configuration. |
| `POST /api/search` | Standalone search returning `context` and `sources`. |
| `GET /api/search/providers` | Provider list with availability. |
| `POST /api/search/query` | Search with a specific provider. |

`POST /api/search` accepts JSON, form data, or query params. `query` is required; `time_filter` accepts `day`, `week`, `month`, or `year`. Missing query or invalid time filter returns `422`; provider failure returns `502`.

## Search settings

Settings include:

- `search_provider` - primary provider.
- `search_fallback_chain` - ordered fallbacks.
- `search_result_count` - number of results (default 5).
- `search_safesearch` - `strict` (default), `moderate`, or `off`; translated per provider.
- Provider API keys and `search_url` for custom backends.
- `WEB_SEARCH_TIMEOUT_SECONDS` - budget for one agent web search call (default 60).

SearXNG engine pins are controlled by `SEARXNG_GENERAL_ENGINES`, `SEARXNG_NEWS_ENGINES`, and `SEARXNG_FALLBACK_ENGINES`. Compose defaults to `yandex,mwmbl` for general and `bing news,yandex,mwmbl` for news.

## Ranking, caching, and fetching

`services/search/` contains:

- `core.py` - orchestrators and cache invalidation.
- `providers.py` - provider implementations and circuit breakers.
- `ranking.py` - relevance, source quality, recency, and publisher diversity.
- `cache.py` - search and content cache with LRU eviction.
- `content.py` - webpage fetching, PDF extraction, summarization helpers.
- `extract.py` - HTML/text extraction helpers.
- `query.py` - query enhancement, entity extraction, cache duration.
- `analytics.py` - metrics and exceptions.

Web fetch downloads are bounded: soft cap 5 MB, hard cap 20 MB (`WEB_FETCH_SOFT_MAX_BYTES`, `WEB_FETCH_HARD_MAX_BYTES`). Outbound URLs are checked for SSRF (`src/url_safety.py`, `src/url_security.py`). The agent can call `web_search` and `web_fetch`; chat can run web pre-search when enabled.

## Browser MCP

The optional browser MCP server (`@playwright/mcp`) provides page navigation, snapshots, screenshots, and vision. On native installs it starts only when the npm package is cached:

```bash
npx -y @playwright/mcp@latest --version
```

In Docker Compose, the `browser` service runs Chromium with a read-only root, temporary profile, no published ports, a dedicated network, and a seccomp profile. Zephyrus reaches it through `ZEPHYRUS_BROWSER_MCP_URL=http://browser:8931/mcp`.

## Related pages

- [Deep Research](deep-research.md)
- [Testing](../development/testing.md) - live search checks and focused test runs.
- [Integrations, MCP, and tokens](integrations-mcp.md)
- [Configuration](../operations/configuration.md)
