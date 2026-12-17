"""Search result ranking based on relevance, source quality, and recency."""

import math
import re
import logging
from datetime import datetime, timedelta, timezone
from typing import List, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_AGE_FORMATS = ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S")


def _utcnow_naive() -> datetime:
    """Naive UTC 'now'. Matches the naive, UTC-style published dates parsed below,
    and is safe on Python 3.14 where ``datetime.utcnow()`` is removed (#1116)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


_RELATIVE_AGE_RE = re.compile(
    r"^(?:(\d+)|(a|an))\s+"
    r"(minute|minutes|min|mins|hour|hours|hr|hrs|day|days|week|weeks|month|months|year|years)"
    r"\s+ago$"
)


def _to_naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _parse_age(age_str: str, now: datetime) -> Optional[datetime]:
    """Parse an age string to a naive-UTC datetime, or None if unparseable."""
    text = age_str.strip()
    if not text:
        return None
    lowered = text.lower()
    if lowered in ("just now", "today"):
        return now
    if lowered == "yesterday":
        return now - timedelta(days=1)
    match = _RELATIVE_AGE_RE.match(lowered.rstrip("."))
    if match:
        amount = int(match.group(1)) if match.group(1) else 1
        unit = match.group(3)
        if unit.startswith("min"):
            delta = timedelta(minutes=amount)
        elif unit.startswith("hour") or unit.startswith("hr"):
            delta = timedelta(hours=amount)
        elif unit.startswith("day"):
            delta = timedelta(days=amount)
        elif unit.startswith("week"):
            delta = timedelta(days=7 * amount)
        elif unit.startswith("month"):
            delta = timedelta(days=30 * amount)
        else:  # year(s)
            delta = timedelta(days=365 * amount)
        return now - delta
    # ISO dates/datetimes, with optional Z or ±offset (fromisoformat in
    # 3.11+ handles offsets/fractional seconds; Z needs substitution).
    iso_text = text
    if iso_text.endswith(("Z", "z")):
        iso_text = iso_text[:-1] + "+00:00"
    try:
        return _to_naive_utc(datetime.fromisoformat(iso_text))
    except ValueError:
        pass
    for fmt in _AGE_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except Exception:
            continue
    return None


def recency_score(age_str: Optional[str], now: Optional[datetime] = None) -> float:
    """Score how recent a result is: 1.0 for <=7 days old, 0.0 for >=30 days.

    The age is measured against UTC, not local time. The previous code used
    ``datetime.now()`` (local) against UTC-style published dates, so the age was
    skewed by the host's UTC offset; it was also a latent crash once neighbouring
    code moves to timezone-aware datetimes (#1116). ``now`` is injectable for tests.

    Accepts ISO dates/datetimes (optional ``Z`` or ``±offset``), plain dates,
    and relative phrases ("3 days ago", "today", "yesterday", "just now").
    """
    if not age_str or not isinstance(age_str, str):
        return 0.0
    now = _to_naive_utc(now) if now is not None else _utcnow_naive()
    dt = _parse_age(age_str, now)
    if not dt:
        return 0.0
    days_old = (now - dt).days
    if days_old <= 7:
        return 1.0
    if days_old >= 30:
        return 0.0
    return (30 - days_old) / 23


_NEWS_HINTS = {"news", "nyheter", "headlines", "breaking", "latest", "today", "idag"}
_SPORTS_HINTS = {
    "sport", "sports", "soccer", "football", "hockey", "nba", "nfl", "mlb",
    "fifa", "world cup", "championship", "quarterfinal", "eliminates",
}
# Word-boundary match so "sport" does not fire inside "transport"/"passport"
# and a domain like "transport.gov" is not mistaken for a sports site.
_SPORTS_HINT_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(h) for h in _SPORTS_HINTS) + r")\b"
)
_LOW_VALUE_NEWS_DOMAINS = {
    "facebook.com", "www.facebook.com", "sports.yahoo.com", "yahoo.com",
    "www.yahoo.com", "msn.com", "www.msn.com",
}
_TRUSTED_NEWS_DOMAINS = {
    "apnews.com", "www.apnews.com", "reuters.com", "www.reuters.com",
    "bbc.com", "www.bbc.com", "cbc.ca", "www.cbc.ca",
    "ctvnews.ca", "www.ctvnews.ca", "globalnews.ca", "www.globalnews.ca",
    "theguardian.com",
    "www.theguardian.com", "euronews.com", "www.euronews.com",
    "dw.com", "www.dw.com", "government.se", "www.government.se",
}


def _domain(url: str) -> str:
    try:
        return urlparse(url).netloc.lower()
    except Exception:
        return ""


def _has_word(text: str, term: str) -> bool:
    """True if ``term`` appears in ``text`` as a whole word.

    Query terms are matched on word boundaries so a short term doesn't match
    inside an unrelated word: "us" must not match "business"/"music", "port"
    must not match "transport"/"support". This mirrors the tokenization used to
    build ``query_terms`` (``\\b\\w+\\b``). #1473 converted the title and sports
    checks to word boundaries; the snippet and subject-term checks below use
    the same helper so the whole file stays consistent.
    """
    return re.search(rf"\b{re.escape(term)}\b", text) is not None


def rank_search_results(query: str, results: List[dict]) -> List[dict]:
    """Rank search results by title relevance, snippet quality, domain authority, and recency."""
    query_terms = [t.lower() for t in re.findall(r"\b\w+\b", query)]
    query_lc = query.lower()
    is_news_query = any(term in _NEWS_HINTS for term in query_terms)
    is_sports_query = bool(_SPORTS_HINT_RE.search(query_lc))
    wants_docs = bool({"docs", "documentation", "manual", "reference"} & set(query_terms))
    # Match dotted product names such as Node.js to their project domains.
    subjects = {term.replace(".", "") for term in re.findall(r"\w+(?:\.\w+)*", query_lc)}

    def title_score(title: str) -> float:
        if not title:
            return 0.0
        title_lc = title.lower()
        matches = sum(1 for term in query_terms if _has_word(title_lc, term))
        return matches / len(query_terms) if query_terms else 0.0

    def snippet_score(snippet: str) -> float:
        if not snippet:
            return 0.0
        length_factor = min(len(snippet), 200) / 200
        term_hits = sum(1 for term in query_terms if _has_word(snippet.lower(), term))
        term_factor = term_hits / len(query_terms) if query_terms else 0.0
        return (length_factor + term_factor) / 2

    def domain_score(url: str) -> float:
        netloc = _domain(url)
        if not netloc:
            return 0.0
        if netloc in _TRUSTED_NEWS_DOMAINS:
            return 1.0
        if netloc.endswith(".edu") or netloc.endswith(".gov"):
            return 1.0
        if netloc.endswith(".org"):
            return 0.7
        return 0.4

    def news_quality_adjustment(title: str, snippet: str, url: str) -> float:
        if not is_news_query:
            return 0.0
        text = f"{title} {snippet}".lower()
        netloc = _domain(url)
        adjustment = 0.0
        # Generic publisher reputation must not bury a named agency's own
        # updates. Match the institution label, never a lookalike substring.
        labels = netloc.split(".")
        if len(labels) >= 2 and labels[-1] in {"gov", "edu", "org"} and labels[-2] in subjects:
            adjustment += 1.8
            if _has_word(title.lower(), "news"):
                adjustment += 0.4
        if netloc in _TRUSTED_NEWS_DOMAINS and {"news", "headlines", "breaking"} & subjects:
            adjustment += 1.2
        if any(term in text for term in ("latest news", "breaking news", "daily coverage", "news from")):
            adjustment += 0.4
        if netloc in _LOW_VALUE_NEWS_DOMAINS:
            adjustment -= 0.8
        if not is_sports_query and (_SPORTS_HINT_RE.search(text) or _SPORTS_HINT_RE.search(netloc)):
            adjustment -= 1.5
        # A country/news query should not rank a page whose title/snippet barely
        # mentions the country above actual news pages for that country.
        subject_terms = [t for t in query_terms if t not in _NEWS_HINTS and t != "current"]
        # "Weather today" is a weak match when the requested location
        # appears nowhere on the result.
        if {"weather", "forecast", "temperature"} & subjects:
            subject_terms = [t for t in subject_terms if t not in {"weather", "forecast", "temperature", "in", "for"}]
        if subject_terms and not any(_has_word(text, t) or _has_word(netloc, t) for t in subject_terms):
            adjustment -= 1.0
        return adjustment

    ranked = []
    for position, result in enumerate(results):
        title = result.get("title", "")
        snippet = result.get("snippet", "")
        url = result.get("url", "")
        age = result.get("age", None)

        # Retain some of the engine's relevance signal. Exact keyword density
        # alone favors forum questions and SEO headlines over short page titles.
        prior = 0.6 / (1 + position / 3)
        host = _domain(url)
        if wants_docs and (host.startswith(("doc.", "docs.", "developer.")) or "/docs/" in url):
            prior += 1.0
            # Prefer the requested manual entry over a generic docs homepage.
            path = url.partition("://")[2].partition("/")[2].split("?")[0].lower()
            terms = subjects - {"docs", "documentation", "manual", "reference", "official"}
            if terms.intersection(re.findall(r"\w+", path)):
                prior += 1.0
        score = (
            prior + 2.0 * title_score(title)
            + 1.0 * snippet_score(snippet)
            + 1.5 * domain_score(url)
            + 1.0 * recency_score(age)
            + news_quality_adjustment(title, snippet, url)
        )
        ranked.append((score, result))

    ranked.sort(key=lambda x: x[0], reverse=True)
    if is_news_query and "site:" not in query_lc:
        # Reserve the first few slots for distinct publishers. A single
        # inaccessible host should not consume the entire fetch budget.
        chosen, rest, seen = [], [], set()
        for _, row in ranked:
            host = _domain(row.get("url", "")).removeprefix("www.")
            if len(chosen) < 3 and host not in seen:
                chosen.append(row)
                seen.add(host)
            else:
                rest.append(row)
        return chosen + rest
    return [r for _, r in ranked]


def semantic_rerank(query: str, results: list[dict], embed_fn) -> list[dict]:
    """Re-sort ``results`` by cosine similarity to ``query`` (descending).

    Embeds the query plus each result's ``f"{title} {snippet}"`` (each text
    truncated to ~1000 chars) via ``embed_fn(texts)`` and sorts by cosine
    similarity, stably — ties keep the caller's (heuristic) order. Any failure
    (embed_fn raises, length/dimension mismatch, zero norm) returns the
    results in their original order. Non-dict rows are tolerated: their text
    is treated as "" and the row itself is kept untouched in the output.
    """
    if not results:
        return results
    try:
        def _text(value) -> str:
            if isinstance(value, str):
                return value
            if value is None:
                return ""
            return str(value)

        texts = [_text(query)[:1000]]
        for row in results:
            if isinstance(row, dict):
                doc_text = f"{_text(row.get('title', ''))} {_text(row.get('snippet', ''))}"
            else:
                doc_text = ""
            texts.append(doc_text[:1000])

        vecs = [list(map(float, v)) for v in embed_fn(texts)]
        if len(vecs) != len(results) + 1:
            raise ValueError(
                f"embed_fn returned {len(vecs)} vectors for {len(results) + 1} texts"
            )
        dim = len(vecs[0])
        if dim == 0 or any(len(v) != dim for v in vecs):
            raise ValueError("embed_fn returned vectors with mismatched dimensions")

        def _norm(vec) -> float:
            return math.sqrt(sum(x * x for x in vec))

        query_vec, doc_vecs = vecs[0], vecs[1:]
        query_norm = _norm(query_vec)
        if query_norm == 0.0:
            raise ValueError("query embedding has zero norm")
        scores = []
        for vec in doc_vecs:
            norm = _norm(vec)
            if norm == 0.0:
                raise ValueError("result embedding has zero norm")
            dot = sum(a * b for a, b in zip(query_vec, vec))
            scores.append(dot / (query_norm * norm))

        # Stable sort on enumerated indices: equal scores keep input order.
        order = sorted(range(len(results)), key=lambda i: -scores[i])
        return [results[i] for i in order]
    except Exception as exc:
        logger.warning("semantic_rerank failed, keeping original order: %s", exc)
        return results
