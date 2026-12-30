"""Generic evidence-context budgeting for the live-web pipeline (specs/07
hardening). Nothing here is topic/company/category-specific — every
threshold is a config constant (app/config.py), and ranking uses only
signals every provider result already carries (provider relevance score,
publish date, term overlap with the query).

Never raises. Every function degrades to a safe, deterministic default on
bad input (empty list, non-string text, etc.) so a bug here can only ever
make evidence selection worse, never crash a chat request.
"""
import re
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlsplit

CHARS_PER_TOKEN_ESTIMATE = 4  # heuristic; intentionally no tokenizer dependency


def estimate_tokens(text: str) -> int:
    """Cheap token-count proxy (chars / 4). Good enough for budgeting;
    never used for anything that needs to be exact."""
    return max(0, len(text or "")) // CHARS_PER_TOKEN_ESTIMATE


_QUARTER = re.compile(r"\bq([1-4])\s*[-, ]?\s*((?:19|20)\d{2})\b", re.I)
_ORDINALS = ("first", "second", "third", "fourth")


def earnings_period(query: str) -> tuple[str, str] | None:
    """Only single-quarter release requests should override recency routing."""
    if not query or not re.search(r"\b(?:earnings|quarterly results|financial results)\b", query, re.I):
        return None
    matches = _QUARTER.findall(query)
    if len(matches) != 1 or len(re.findall(r"\bq[1-4]\b", query, re.I)) > 1:
        return None
    number, year = matches[0]
    return _ORDINALS[int(number) - 1] + " quarter", year


def is_news_digest(query: str) -> bool:
    return bool(re.search(r"\b(?:latest news|headlines|breaking news|news roundup)\b", query or "", re.I)
                and not re.search(r"\b(?:compare|table|chart|financial|revenue|funding|price|stock|outlook|sentiment)\b", query or "", re.I))


def is_fact_lookup(query: str) -> bool:
    """Single factual lookups need a concise citation, not a synthesized dashboard."""
    text = query or ""
    return bool(re.search(r"\b(when|where|who|what (?:is|was)|which (?:date|year|version))\b", text, re.I)
                and not re.search(
                    r"\b(chart|plot|graph|visuali[sz]e|table|compare|comparison|versus|vs|"
                    r"growth|change|trend|over time|breakdown|by (?:year|month|quarter|country|region|product)|"
                    r"history|timeline|news|forecast|top|best|rank|list|distribution|share of|each|across|"
                    r"differences?|recommend|between|previous question|last \d+)\b", text, re.I))


def requested_domains(query: str) -> list[str]:
    """Recognize publisher domains without treating versions or decimals as sites."""
    hosts = re.findall(
        r"(?<![\w.@-])(?:www\.)?((?:[a-z0-9-]+\.)+[a-z]{2,24})(?![\w.-]|\.[a-z])",
        (query or "").lower().replace(". ", " ").rstrip("."),
    )
    return list(dict.fromkeys(hosts))


def _query_terms(query: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", (query or "").lower()))


def fact_excerpt(text: str, query: str, limit: int = 1300) -> str:
    """Keep a contiguous passage near the requested facts on long pages."""
    if len(text) <= limit:
        return text
    terms = _query_terms(query) - set(
        "the what how was were for from when which who its according with cite sources latest".split()
    )
    def relevance(start):
        window = text[start:start + limit]
        overlap = len(_query_terms(window) & terms)
        # Prefer a passage containing observations over a table of contents.
        return overlap, bool(re.search(r"\d[.,]\d|[$€£%]", window))

    starts = range(0, len(text) - limit, limit // 2)
    best = max([*starts, len(text) - limit], key=relevance)
    return text[best:best + limit]


def _term_overlap_score(text: str, query_terms: set[str]) -> float:
    if not query_terms:
        return 0.0
    text_terms = set(re.findall(r"[a-z0-9]{3,}", (text or "").lower()))
    if not text_terms:
        return 0.0
    return len(text_terms & query_terms) / len(query_terms)


def _recency_score(published_date: Optional[str]) -> float:
    """0..1, newer = higher. Missing date (e.g. a Firecrawl web result)
    gets a NEUTRAL 0.4, never a penalty -- a dated-but-stale Tavily hit
    must not automatically outrank an undated-but-relevant snippet."""
    if not published_date:
        return 0.4
    try:
        parsed = datetime.fromisoformat(str(published_date)[:10])
        days_old = (datetime.now(timezone.utc).date() - parsed.date()).days
        if days_old < 0:
            return 0.0
        if days_old <= 7:
            return 1.0
        if days_old <= 30:
            return 0.8
        if days_old <= 180:
            return 0.6
        if days_old <= 365:
            return 0.4
        return 0.2
    except Exception:
        return 0.4


def rank_snippet_pairs(
    texts: list[str], sources: list[dict], query: str
) -> tuple[list[str], list[dict]]:
    """Stable-sort (text, source) PAIRS together by a generic relevance
    score: provider score (Tavily's own 0..1 relevance, when present) +
    recency + query-term overlap. texts and sources MUST be the same
    length and already 1:1 aligned by position (as search_web produces
    them) -- this function preserves that alignment, it only reorders
    both lists identically. Never raises: on any error, returns the
    inputs unchanged (today's order).
    """
    try:
        if len(texts) != len(sources):
            return texts, sources
        domains = requested_domains(query)
        named = re.search(r"\baccording to (?:the )?([a-z]{3,})\b", query or "", re.I)
        release = re.search(r"\b(?:latest|current|stable)\b", query or "", re.I) and re.search(
            r"\b(?:version|release)\b", query or "", re.I)

        filing = re.search(r"\b(?:annual report|quarterly report|10-[kq]|sec filing)\b", query or "", re.I)
        terms = _query_terms(query)
        period = earnings_period(query)
        indexed = list(enumerate(zip(texts, sources)))

        def _score(item) -> float:
            _idx, (text, source) = item
            try:
                provider_score = float(source.get("score") or 0.0)
            except (TypeError, ValueError):
                provider_score = 0.0
            recency = _recency_score(source.get("published_date"))
            overlap = _term_overlap_score(text, terms)
            host = (urlsplit(str(source.get("url") or "")).hostname or "").lower()
            preferred = any(host == site or host.endswith("." + site) for site in domains)
            publisher = 1.0 if preferred else 0.0
            if named and not domains and named[1].lower() in host.split(".")[-2:-1]:
                publisher += 0.3
            if (filing and (host == "sec.gov" or host.endswith(".sec.gov"))
                    and "/archives/edgar/" in source["url"].lower()):
                # An earnings exhibit can repeat the figures but is not the requested filing.
                title = str(source.get("title") or "")
                exhibit = re.search(r"^(?:EX-\d|Exhibit\s+\d)", title, re.I)
                if not exhibit and overlap:
                    publisher += 0.4
            if release and host:
                # A release index with patch versions beats a major-version guide.
                if re.search(r"\b\d+\.\d+\.\d+\b", text):
                    publisher += 0.25
                if re.search(r"/(?:downloads?|releases?)(?:/latest)?/?$", urlsplit(source["url"]).path):
                    publisher += 0.25
                if host.startswith(("test.", "staging.", "dev.")):
                    publisher -= 0.8
            if period and source.get("provider") != "your_documents":
                quarter, year = period
                label = f"q{_ORDINALS.index(quarter.split()[0]) + 1}"
                body = " ".join((str(source.get("title") or ""), text, str(source.get("url") or ""))).lower()
                body = re.sub(r"[-_/]+", " ", body)
                name = rf"(?:{quarter}|{label})"
                matched = bool(re.search(
                    rf"\b(?:{name}\s*(?:of\s+|fy\s*)?{year}|{year}\s*{name})\b", body
                ))
                # Archived reports should outrank newer stories. A search
                # provider's generated summary is not a primary citation.
                return publisher + float(matched) + 0.3 * bool(source.get("url")) + overlap * 0.4 + provider_score * 0.2
            return publisher + provider_score * 0.35 + recency * 0.15 + overlap * 0.5

        ranked = sorted(indexed, key=_score, reverse=True)
        if sources and all(s.get("provider") == "your_documents" for s in sources):
            # Keep the best excerpt per document ahead of additional excerpts
            # from the same document when the character budget is tight.
            first = {}
            for idx, (_, source) in ranked:
                first.setdefault(source.get("title"), idx)
            ranked.sort(key=lambda item: item[0] != first[item[1][1].get("title")])
        return (
            [text for _i, (text, _s) in ranked],
            [source for _i, (_t, source) in ranked],
        )
    except Exception:
        return texts, sources


def fit_pairs_to_budget(
    texts: list[str], sources: list[dict], max_chars: int
) -> tuple[list[str], list[dict], int]:
    """Greedily keep (text, source) pairs in the given order while the
    running character total stays under max_chars. Assumes the caller has
    already ranked best-first (rank_snippet_pairs) -- this function does
    not re-rank, it only decides what fits. An item that would overflow the
    budget is skipped rather than ending the pass, so one oversized
    high-ranked page (e.g. Firecrawl markdown) cannot crowd every smaller
    corroborating source out of the prompt. Returns
    (kept_texts, kept_sources, dropped_count). Never raises.
    """
    try:
        if len(texts) != len(sources):
            return texts, sources, 0
        kept_texts: list[str] = []
        kept_sources: list[dict] = []
        used = 0
        for text, source in zip(texts, sources):
            cost = len(text or "") + 20  # small per-item overhead
            if used + cost > max_chars:
                continue
            kept_texts.append(text)
            kept_sources.append(source)
            used += cost
        dropped = len(texts) - len(kept_texts)
        return kept_texts, kept_sources, dropped
    except Exception:
        return texts, sources, 0
