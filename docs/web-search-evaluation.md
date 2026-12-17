# Web search evaluation

## What happens on a turn

1. The composer sends `use_web` for chat pre-search or `allow_web_search` for agent tools. An explicit denial wins. A current-events question alone does not grant network permission.
2. Chat can ask the model to shorten the message into a query before running search. This can happen even for a stable question when the user enables pre-search. Agent mode exposes tools to the model. Detecting a web intent does not guarantee a tool call.
3. The search service checks cache, tries providers, ranks rows, applies filters and fetches selected pages. A snippet can exist without a successful page download.
4. The tool executor merges sources by URL across the turn, updates citation numbers and streams the full list. The chat route saves the latest list for reload. A listed source does not prove that the model used it correctly.
5. Compare Search uses its own search endpoint. Compare Agent uses a separate opt-in. Deep research runs a separate report workflow.

## Repeat the review

Start with the offline regression cases. Include the browser test on a host with a supported headless browser.

```powershell
venv/Scripts/python.exe -m pytest -q tests/test_web_search_intent.py tests/test_chat_route_tool_policy.py tests/test_search_provider.py tests/test_search_core_unified_cache.py tests/test_web_search_evidence.py tests/test_compare_web_browser.py
```

The live check sends three public prompts to the configured providers and fetches pages. It can consume quota. Run it in isolation so other tests cannot stub providers. The optional ddgs fallback can contact multiple search engines.

```powershell
$env:ZEPHYRUS_LIVE_SEARCH_TESTS = "1"
try {
    venv/Scripts/python.exe -m pytest -qs tests/test_web_search_live.py
} finally {
    Remove-Item Env:ZEPHYRUS_LIVE_SEARCH_TESTS
}
```

Record pass count, elapsed time, top domains and fetched page labels for each run. A live pass requires an official domain among the first three results and at least one fetched page with a valid label. Run again after each change and keep failed attempts in the record. Treat any unauthorized lookup, false success or source mismatch as a release blocker.

For model acceptance, repeat the intent matrix in chat and agent mode with web enabled and disabled. Capture actual tool calls and check each current claim against its cited page. Include an outage and a follow-up requiring two searches. Verify that the response acknowledges missing evidence and that citation numbers still match after reload. This step requires a running model and is outside the automated retrieval score.

## Local audit results on 2026-12-17

The adversarial intent matrix improved from 2/16 to 16/16. Seven targeted provider regressions passed. The broader focused run passed 372 tests, plus a separate headless Edge check with simulated streams. These are targeted cases and do not estimate production accuracy.

| Live run in the project venv | Python docs | Python release | NASA news |
| --- | --- | --- | --- |
| After installing ddgs | Failed, 15.8 s | Failed, 12.2 s | Failed, 5.5 s |
| After narrowing when date filters apply | Failed, 13.5 s | 5 sources, 6.7 s | 5 sources, 7.0 s |
| Repeat with saved live test | 5 sources, 14.9 s | Failed, 13.7 s | Failed, 7.9 s |

The last two runs used the same search behavior. Results varied across runs. Attribution to the date filter alone would be unjustified. SearXNG refused the connection, DuckDuckGo repeatedly required human verification and the other configured fallbacks lacked credentials. Restore a reachable primary provider before relying on the feature. Neither live model invocation nor final answer accuracy was measured.

## Repair and verification

Docker Desktop was stopped. Starting it restored the Compose SearXNG service. On this machine, the previous Bing-only general search returned results about the first word of some multiword queries. General searches now use Yandex and Mwmbl through SearXNG. News adds Bing News. Set `SEARXNG_GENERAL_ENGINES` and `SEARXNG_NEWS_ENGINES` to choose different upstreams. Explicit publication windows are preserved. A generic news query can include undated pages, so check dates before making time-sensitive claims.

When web access is enabled, the streaming route also pre-searches clear standalone agent lookups. A passive-model route test checks actual calls under both positive and negative controls. Long, contextual, private-looking and site-navigation messages can skip automatic pre-search. Tool permissions still apply to subsequent model calls. This is not network isolation for arbitrary shell commands or external tools.

The first live rerun passed both Python cases but the NASA query returned four pages from one inaccessible publisher. After improving ranking and publisher diversity, three complete rounds passed.

| Uncached round | Python docs | Python release | NASA news |
| --- | --- | --- | --- |
| 1 | 5.0 s | 3.6 s | 6.5 s |
| 2 | 9.0 s | 4.7 s | 3.7 s |
| 3 | 5.7 s | 3.6 s | 3.6 s |

Additional probes exposed ranking issues for programming manuals, project releases and location-specific weather. Regression tests now cover these cases too.

Run the following separately from pytest to use the configured default model. It consumes two model requests, sends public evidence and does not include chat history.

```powershell
venv/Scripts/python.exe -m scripts.check_search_answer
```

The live model check found the reported patch version in the numbered Python.org source and verified that the model declined to give a version without evidence. This is a narrow acceptance test. Runtime checks flag missing evidence and out-of-range citations. They cannot prove that every claim follows from a cited page. Timed-out SDK calls may finish in the background within the bounded provider pool.

The broader combined regression run passed 441 tests with the three opt-in live checks skipped. The rebuilt Docker application returned HTTP 200 from `/api/health` and fetched at least one page each for the original three prompts plus Rust Cargo documentation, Mumbai weather and Node.js LTS. The additional weather test caught a generic Canadian forecast ranked above Mumbai, which led to the location-specific ranking change. A duplicate HTTP/HTTPS homepage in the Docker results also led to merging equivalent SearXNG URLs before slicing.

For a native Windows app with Docker installed, run `docker compose up -d --no-deps --wait searxng` to bring up just the local search service. The full Compose installation uses the internal service hostname. Use `docker compose ps` and the live probes above to distinguish container health from search quality.

Final verification after duplicate removal passed 442 focused tests, with three opt-in live checks excluded from the offline run. In the rebuilt container, the Python manual, Rust manual, release and NASA probes all returned fetched pages. One Python lookup returned the French edition of the official manual despite the English language hint. Across these four probes, elapsed time ranged from 0.9 to 10.7 seconds.

Docker logs showed upstream blocks during the initial engine comparison. The final five-minute sample contained no SearXNG warnings or errors. The app loaded FastEmbed after the custom HTTP embedding endpoint refused connections and local cache metadata warnings appeared. The optional Playwright MCP server was unavailable because its npm package was absent from the offline cache. Ordinary web search and page fetching worked without it.

## Browser, embeddings and evidence checks

The default Compose stack runs Playwright MCP and Chromium in the browser service. The service has a read-only root, a temporary writable profile area and no app data mounts or published ports. Its dedicated network connects it to Zephyrus. The service uses the [Playwright Docker seccomp profile](https://github.com/microsoft/playwright/blob/v1.66.0/utils/docker/seccomp_profile.json) and keeps the Chromium sandbox enabled. The vendored file in `docker/browser/seccomp_profile.json` has SHA256 `cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849`. Native installations retain their offline npx path. The browser uses a temporary profile per MCP session, not a separate process per chat.

Run `docker compose exec -T --user zephyrus zephyrus python -m scripts.check_search_runtime` with the default Compose user. This opens a temporary test page on an unpublished port, navigates, clicks and verifies the changed snapshot. It also compares related and unrelated vectors and checks local client reuse. For custom UIDs, substitute the actual app account.

With no explicit HTTP endpoint and a loopback model host, Docker uses local FastEmbed directly. A configured endpoint or remote model host still takes precedence. A complete MiniLM snapshot with Windows metadata paths can be loaded on Linux after validating the revision and required file sizes. The shared cache is left intact.

Short keyword lookups can bypass model-based query generation. Page fetching can finish early once a majority of requested pages return substantive content. Slow top-ranked pages and missing publisher diversity get more time. Snippets remain numbered even if their full pages arrive too late. After these changes the three live retrieval checks passed in 5.4, 3.2 and 3.2 seconds respectively. Network timing remains variable.

Citation checks compare directly attributed release numbers and verbatim quotations of five or more words with the specific retrieved excerpts. They skip ambiguous cases such as grouped references and redirects. A missing match generates a warning, not a judgment that the claim is false. This is not general semantic fact checking.

Runtime verification on 2026-12-17 confirmed 31 browser tools registered over HTTP. The private Docker Host allowlist must match `browser:8931`, including the port. The non-root application account navigated the fixture, read a snapshot, clicked the button and verified the changed text. The embedding check returned three 384-dimensional vectors. Related queries scored 0.909 cosine similarity and unrelated queries scored 0.058. The shared local client check passed. The final startup log contained one FastEmbed load and no browser or embedding warnings. All five Compose services were running.
