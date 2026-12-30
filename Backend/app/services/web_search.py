"""Web-search adapter used by live-web chat requests.

The chat message is first reframed into clean search queries (LLM, generic -
see `app.services.llm.query_rewriter`), then fanned out: each query runs
against snippet providers concurrently (Tavily + Firecrawl, merged for
independent corroboration), community discussion is covered by a
site-restricted variant when the rewriter emits one, and structured adapters
resolve named entities (Yahoo market series + fundamentals, Wikipedia
grounding) and macro topics (FRED) without regex-guessing. A URL mentioned
in the query is read in full via Tavily Extract (one URL max). Results merge
with per-URL/per-text dedupe. Never raises to /chat.
"""
import asyncio
import logging
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from json import JSONDecodeError
from typing import Any, Optional, Union
from urllib.parse import quote, quote_plus, urlsplit

import httpx

from app.config import get_settings
from app.services import cost_ledger
from app.services.llm.context_budget import earnings_period, fit_pairs_to_budget, rank_snippet_pairs, requested_domains
from app.services.llm.langchain_pipeline import TOOL_CATALOG
from app.services.llm.query_rewriter import (
    is_time_sensitive_query,
    rewrite_search_queries,
)

logger = logging.getLogger(__name__)

# Fast-path aliases so common names skip the symbol-search round trip.
# Canonical company identity per entity (ADR tickers keep multi-company
# comparisons in one currency and one market calendar where possible:
# Tesla->TSLA, BYD->BYDDY (OTC ADR), Toyota->TM (NYSE ADR)).
STOCK_ALIASES = {
    "Tesla": "TSLA",
    "Reliance": "RELIANCE.NS",
    "Apple": "AAPL",
    "Amazon": "AMZN",
    "Nike": "NKE",
    "NVIDIA": "NVDA",
    "Nvidia": "NVDA",
    "AMD": "AMD",
    "Advanced Micro Devices": "AMD",
    "BYD": "BYDDY",
    "Toyota": "TM",
    "Toyota Motor": "TM",
    "Microsoft": "MSFT",
    "Alphabet": "GOOGL",
    "Google": "GOOGL",
    "Meta": "META",
    "Intel": "INTC",
    "Samsung": "005930.KS",
}

MAX_SEARCH_QUERIES = 4
# Entity budget: 3-company comparisons (Tesla/BYD/Toyota) must never lose
# a company to truncation. 4 gives headroom without runaway Yahoo fan-out.
MAX_MARKET_ENTITIES = 4

# Generic financial-intent gate for market-series lookup (intents, not names).
MARKET_INTENT_RE = (
    r"\b(stock|stocks|share|shares|price|prices|market cap|marketcap|"
    r"ticker|ipo|valuation|nasdaq|nyse|nse|bse)\b"
)

# Fundamentals intent: questions about company scale/valuation that a price
# series alone cannot answer (market cap, P/E, revenue).
# NOTE: quoteSummary is a CURRENT snapshot only -- it carries no dates and
# can never satisfy a historical ("last N years") request on its own. Any
# historical revenue/profitability need must ALSO route to financial_history.
FUNDAMENTALS_INTENT_RE = re.compile(
    r"\b(market\s*cap|marketcap|p/?e(\s*ratio)?|valuation|revenue|"
    r"fundamentals|earnings|eps|enterprise\s*value|profit\w*|"
    r"net\s*income|operating\s*margin|net\s*margin|ebitda|gross\s*margin)\b",
    re.IGNORECASE,
)

# Historical intent: the question explicitly wants a multi-year window
# ("last 3 years", "over 3 years", "3-year", "3Y", "trailing 3 years").
# A 1-month series or a current snapshot can never satisfy this -- routing
# must request the multi-year adapters (market_history / financial_history).
HISTORICAL_PERIOD_RE = re.compile(
    r"\b(?:last|past|previous|over(?:\s+the)?|trailing)\s+"
    r"(\d+|one|two|three|four|five|six|seven|ten)\s*[- ]?\s*"
    r"(years?|yrs?|y)\b"
    r"|\b(\d+)\s*[- ]?year\s*(comparison|history|trend|performance)?\b"
    r"|\b(3y|5y|10y)\b"
    r"|\b(last|past)\s+\d+\s*[- ]?y\b",
    re.IGNORECASE,
)

_WORD_NUM_MAP = {
    "one": 1, "two": 2, "three": 3, "four": 4,
    "five": 5, "six": 6, "seven": 7, "ten": 10,
}


def wants_historical(query_text: str) -> bool:
    """True when the query asks for multi-year history (not a snapshot)."""
    if HISTORICAL_PERIOD_RE.search(query_text or ""):
        return True
    try:
        from app.services.data.comparison import parse_time_range as _parse
        years = _parse(query_text or "").years
        return bool(years and years >= 2)
    except Exception:
        return False


def requested_history_years(query_text: str) -> Optional[int]:
    """Parse the requested window in years ("last 3 years" -> 3)."""
    try:
        from app.services.data.comparison import parse_time_range as _parse
        years = _parse(query_text or "").years
        if years:
            return years
    except Exception:
        pass
    match = HISTORICAL_PERIOD_RE.search(query_text or "")
    if not match:
        return None
    for group in (match.group(1), match.group(3)):
        if group:
            raw = group.strip().lower()
            if raw.isdigit():
                return int(raw)
            if raw in _WORD_NUM_MAP:
                return int(_WORD_NUM_MAP[raw])
    short = (match.group(4) or "").lower()
    if short.endswith("y") and short[:-1].isdigit():
        return int(short[:-1])
    return None

# Macro intent -> FRED series. Generic topics, fixed series ids.
MACRO_INTENT_RE = re.compile(
    r"\b(inflation|cpi|consumer\s*price|interest\s*rate|fed\s*funds?|"
    r"federal\s*funds|unemployment|jobless|jobs\s*report|gdp|"
    r"recession|treasury\s*yield|mortgage\s*rate)\b",
    re.IGNORECASE,
)

FRED_SERIES_MAP: list[tuple[re.Pattern, str, str]] = [
    (re.compile(r"\b(inflation|cpi|consumer\s*price)\b", re.IGNORECASE),
     "CPIAUCSL", "US Consumer Price Index"),
    (re.compile(r"\b(unemployment|jobless|jobs\s*report)\b", re.IGNORECASE),
     "UNRATE", "US Unemployment Rate"),
    (re.compile(r"\b(interest\s*rate|fed\s*funds?|federal\s*funds)\b",
                re.IGNORECASE),
     "FEDFUNDS", "Federal Funds Rate"),
    (re.compile(r"\bgdp\b", re.IGNORECASE),
     "GDP", "US Gross Domestic Product"),
]

_HEADERS = {"User-Agent": "BuildifyLabs/1.0"}

# Wikimedia's REST API rejects a bare product token without contact info
# (HTTP 403 "Please respect our robot policy"). The URL in the UA is the
# contact channel required by their policy; other adapters keep the plain
# token so this does not change Yahoo/FRED behaviour.
_WIKI_HEADERS = {
    "User-Agent": "BuildifyLabs/1.0 (https://buildifylabs.in)",
    "Accept": "application/json",
}

# Wikipedia grounding budget: same per-request cap as market entities (cheap,
# free, concurrent - one summary fetch per entity).
MAX_WIKI_ENTITIES = 4
WIKI_SUMMARY_MAX_CHARS = 600

# Tavily Extract budget: one URL per request, content truncated so a long
# article cannot blow the prompt. Fires only on a URL in the raw query.
MAX_EXTRACT_URLS = 1
EXTRACT_MAX_CHARS = 4000
_URL_RE = re.compile(r"https?://[^\s)>\]]+")

# Yahoo crumb handshake state (process-local): quoteSummary/v7 need a crumb
# minted against the session cookie, else 401 "Invalid Crumb". Re-minted at
# most every 30 minutes; any failure degrades to "no fundamentals".
_YAHOO_CRUMB_TTL_SECONDS = 1800
_yahoo_crumb: dict[str, Any] = {"crumb": None, "cookie": "", "at": 0.0}

# Stopwords for the deterministic entity fallback: capitalized tokens matching
# these are almost never tradable entities ("Compare", "Weekly", months).
_FALLBACK_ENTITY_STOPWORDS = frozenset(
    {
        "compare", "comparison", "versus", "vs", "between", "and", "or",
        "the", "a", "an", "over", "last", "month", "week", "year", "quarter",
        "weekly", "monthly", "daily", "average", "averages", "price", "prices",
        "performance", "percentage", "change", "chart", "line", "request",
        "revenue", "revenues", "growth", "profit", "profits", "profitability",
        "income", "incomes", "margin", "margins", "earnings", "sales",
        "loss", "losses", "dividend", "dividends", "return", "returns",
        "statistics", "statistic", "figures", "figure", "fiscal",
        "specify", "exact", "date", "range", "show", "give", "what", "which",
        "how", "is", "are", "for", "with", "from", "january", "february",
        "march", "april", "may", "june", "july", "august", "september",
        "october", "november", "december", "jan", "feb", "mar", "apr", "jun",
        "jul", "aug", "sep", "sept", "oct", "nov", "dec", "monday",
        "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        "today", "latest", "current",
    }
)

def _union_entities(
    framed_entities: list, query_text: str
) -> list[str]:
    """Merge LLM-framed entities with deterministically decomposed ones.

    The deterministic pass (known-company matching over the raw query)
    recovers companies the LLM rewriter drops. Both inlets pass the same
    ghost-entity floor (function words, lonely short tokens, pure topic
    phrases are never Yahoo lookup candidates). Dedupes
    case-insensitively, preserves first-seen order (LLM first), and never
    raises.
    """

    def _floor_ok(name: str) -> bool:
        try:
            from app.services.data.comparison import (
                ENTITY_FUNCTION_STOPWORDS as _stop,
            )
            from app.services.data.comparison import (
                _is_indicator_phrase as _is_ind,
            )
        except Exception:
            return bool(name and len(name) >= 2)
        key = (name or "").strip().lower()
        if not key or len(key) < 2 or key in _stop:
            return False
        if _is_ind(name):
            return False
        if " " not in key and len(key) < 3:
            try:
                occurrences = len(
                    re.findall(
                        rf"\b{re.escape(name.strip())}\b",
                        query_text or "",
                        re.IGNORECASE,
                    )
                )
            except re.error:
                occurrences = 0
            if occurrences < 2:
                return False
        return True

    merged: list[str] = []
    seen: set[str] = set()
    for entity in list(framed_entities or []):
        name = str(entity or "").strip()
        # Strip stray leading conjunctions/determiners ("And BigCommerce"
        # -> "BigCommerce") so the fragment can dedupe against the clean
        # deterministic candidate instead of doubling it.
        name = re.sub(
            r"^(the|a|an|and|or)\s+", "", name, flags=re.IGNORECASE
        ).strip()
        if name and name.lower() not in seen and _floor_ok(name):
            seen.add(name.lower())
            merged.append(name)
    try:
        from app.services.data.comparison import detect_entities as _detect
    except Exception:
        _detect = None  # type: ignore
    if _detect is not None:
        try:
            for entity in _detect(query_text or "") or []:
                name = str(entity or "").strip()
                if name and name.lower() not in seen:
                    seen.add(name.lower())
                    merged.append(name)
        except Exception as exc:
            logger.warning("Deterministic entity union failed: %s", exc)
    # Maximal munch across inlets: "Google" doubles "Google DeepMind".
    lowers = [str(m).lower() for m in merged]
    deduped: list[str] = []
    for index, name in enumerate(merged):
        key = str(name).lower()
        if any(
            other != index and lowers[other].startswith(key + " ")
            for other in range(len(merged))
        ):
            continue
        deduped.append(name)
    return deduped


_CAPITALIZED_PHRASE_RE = re.compile(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b")
# ALL-CAPS names ("NVIDIA", "AMD") never match the Title-case phrase above,
# yet they are exactly what multi-company comparisons use. Without this the
# fallback silently drops them and only one entity reaches Yahoo (the live
# single-series failure mode).
_ALLCAPS_TOKEN_RE = re.compile(r"\b([A-Z]{2,}(?:\s+[A-Z]{2,})?)\b")


def _fallback_entities_from_text(text: str) -> list[str]:
    """Deterministic entity candidates when the query rewriter yields none
    (LLM outage, parse failure): alias mentions first, then capitalized
    phrases minus stopwords. Candidates are NOT trusted — each still goes
    through Yahoo symbol search, which returns None for anything untradable,
    so a false positive costs one cheap HTTP call at most. Without this, a
    rewrite failure silently disables all market/fundamentals evidence even
    when the query names "Tesla" and "Reliance" outright (seen live)."""
    found: list[str] = []
    seen: set[str] = set()
    for name in STOCK_ALIASES:
        if re.search(rf"\b{re.escape(name)}\b", text or "", re.IGNORECASE):
            canonical = name
            # Normalise alias display ("Nvidia" -> "NVIDIA").
            if name.lower() == "nvidia":
                canonical = "NVIDIA"
            if name.lower() in ("amd", "advanced micro devices"):
                canonical = "AMD"
            if canonical.lower() not in seen:
                found.append(canonical)
                seen.add(canonical.lower())
            if len(found) >= MAX_MARKET_ENTITIES:
                return found
    # Same ghost-entity floor as comparison.detect_entities (single source
    # of truth lives there): function words, lonely short tokens ("My"/"If"
    # /"US"), and pure topic phrases ("Projected Results Visually") must
    # never become Yahoo lookup candidates.
    try:
        from app.services.data.comparison import (
            ENTITY_FUNCTION_STOPWORDS as _FUNC_STOP,
        )
        from app.services.data.comparison import (
            _is_indicator_phrase as _is_indicator,
        )
    except Exception:
        _FUNC_STOP = frozenset()  # type: ignore
        _is_indicator = lambda candidate: False  # type: ignore

    def _keep_single(candidate: str) -> bool:
        if " " in candidate.strip():
            return True
        if len(candidate) >= 3:
            return True
        try:
            occurrences = len(
                re.findall(rf"\b{re.escape(candidate)}\b", text or "", re.IGNORECASE)
            )
        except re.error:
            occurrences = 0
        return occurrences >= 2

    # ALL-CAPS pass first so "Compare NVIDIA and AMD" keeps both even
    # though neither matches the Title-case pattern below.
    for match in _ALLCAPS_TOKEN_RE.finditer(text or ""):
        candidate = " ".join(match.group(1).split())
        key = candidate.lower()
        if key in seen or key in _FALLBACK_ENTITY_STOPWORDS or key in _FUNC_STOP:
            continue
        # Skip single letters / generic shouting; keep plausible tickers/names.
        if len(candidate) < 2:
            continue
        if not _keep_single(candidate):
            continue
        seen.add(key)
        found.append(candidate)
        if len(found) >= MAX_MARKET_ENTITIES:
            return found
    for match in _CAPITALIZED_PHRASE_RE.finditer(text or ""):
        phrase = " ".join(match.group(1).split())
        words = phrase.split()
        # Strip leading stopwords ("Compare Tesla" -> "Tesla").
        while words and words[0].lower() in _FALLBACK_ENTITY_STOPWORDS:
            words.pop(0)
        if not words:
            continue
        candidate = " ".join(words)
        key = candidate.lower()
        if key in seen or key in _FALLBACK_ENTITY_STOPWORDS or key in _FUNC_STOP:
            continue
        if _is_indicator(candidate):
            continue
        if not _keep_single(candidate):
            continue
        seen.add(key)
        found.append(candidate)
        if len(found) >= MAX_MARKET_ENTITIES:
            break
    return found


@dataclass
class WebSearchResult:
    context: list[str]
    sources: list[dict[str, Any]]
    market_data: list[dict[str, object]]
    fundamentals: list[dict[str, Any]] = field(default_factory=list)
    macro_data: list[dict[str, object]] = field(default_factory=list)
    # Multi-year evidence for historical comparisons. market_data stays the
    # 1-month snapshot series (short-term only); price_history carries the
    # multi-year closes and financial_history the annual revenue/profit
    # series. Keeping them separate is what makes "1 month cannot satisfy
    # 3 years" checkable instead of silently charting the wrong window.
    price_history: list[dict[str, object]] = field(default_factory=list)
    financial_history: list[dict[str, Any]] = field(default_factory=list)
    # Machine-written research trace (which entities were required, what the
    # second pass did). Shown in logs/thinking, never narrated as fact.
    research_notes: list[str] = field(default_factory=list)
    # Honest macro-gap disclosure (P4): plain-language status when macro
    # series were wanted but unfetched (no key / unmapped topic / US-only
    # coverage). Narrator prompt context, never evidence.
    macro_note: str = ""


def _dedupe_texts(items: list[str]) -> list[str]:
    seen: set[str] = set()
    merged: list[str] = []
    for item in items:
        key = " ".join(item.lower().split())
        if key and key not in seen:
            seen.add(key)
            merged.append(item)
    return merged


def _normalize_published_date(value: Any) -> Optional[str]:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    # Providers use both ISO timestamps and full RFC 2822 dates.
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        try:
            return parsedate_to_datetime(text).date().isoformat()
        except (TypeError, ValueError, OverflowError):
            return None


def _page_identity(url: str) -> str:
    """Group common link variants for citation deduplication. Keep the returned URL intact."""
    try:
        parsed = urlsplit(url)
        if not parsed.hostname or parsed.scheme not in {"http", "https"}:
            return url
        query = "&".join(part for part in parsed.query.split("&")
                         if not part.lower().startswith(("utm_", "fbclid=", "gclid=")))
        return parsed._replace(netloc=parsed.netloc.lower().removeprefix("www."),
                               path=parsed.path.rstrip("/"), query=query, fragment="").geturl()
    except ValueError:
        return url


def _news_article(url: str, query: str) -> bool:
    """A publisher feed or repost is not a dated article."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme not in {"https", "http"} or not host:
        return False
    if re.fullmatch(r"/(?:tag|author|profile|topic|category)/[^/]+/?", parts.path, re.I):
        return False
    if re.search(r"\b(?:social media|posts?|facebook|instagram|reddit|twitter|linkedin|tiktok|x\.com)\b", query, re.I):
        return True
    return not any(host == domain or host.endswith("." + domain) for domain in (
        "facebook.com", "instagram.com", "reddit.com", "twitter.com", "linkedin.com", "tiktok.com", "x.com"
    ))


def _news_window(query: str, today: date):
    if re.search(r"\btoday\b", query, re.I):
        return today
    if re.search(r"\bthis week\b", query, re.I):
        return today - timedelta(days=today.weekday())
    if re.search(r"\b(?:(?:last|past) 7 days|past week)\b", query, re.I):
        return today - timedelta(days=6)
    return None


# Corporate suffixes ignored when comparing a Yahoo quote name to the
# queried entity ("Tesla, Inc." must match "Tesla"; "AG"/"Inc" must not).
_SYMBOL_NAME_NOISE = frozenset({
    "inc", "incorporated", "corp", "corporation", "company", "limited",
    "ltd", "plc", "group", "holdings", "sa", "ag", "ab", "nv", "se",
    "co", "llc", "the", "and", "of",
})


def _quote_matches_entity(entity: str, quote: dict) -> bool:
    """True when a Yahoo symbol-search quote plausibly IS the queried entity.

    Guards against fuzzy-search fabrications ("If" -> Infineon IFX.DE,
    "OpenAI" -> C3.ai AI): accept on exact symbol equality, on a shared
    significant name token, or on concatenated-name containment (either
    direction, min 4 chars). Fund/ETF vehicles additionally require the
    entity to name a fund vehicle explicitly ("Anthropic" must never
    resolve to a third-party "Anthropic ... ETF"). Everything else is
    rejected -- an unrelated first hit is never a valid resolution. Pure.
    """
    try:
        ent = (entity or "").strip().lower()
        if not ent or not isinstance(quote, dict):
            return False
        symbol = str(quote.get("symbol") or "").upper()
        if ent.upper() == symbol or ent.upper() == symbol.split(".")[0]:
            return True
        # Wrapped vehicles (ETF / mutual fund): only when the entity itself
        # asks for a fund vehicle. Otherwise a thematic third-party fund
        # ("Anthropic AI Lab Ecosystem ETF") would pass the token-overlap
        # check below on the shared name word alone.
        if str(quote.get("quoteType") or "").upper() in ("ETF", "MUTUALFUND"):
            ent_toks = set(re.findall(r"[a-z0-9]+", ent))
            if not (
                ent_toks
                & {"etf", "etn", "fund", "funds", "mutual", "index", "trust", "trusts"}
            ):
                return False
        ent_tokens = {
            token for token in re.findall(r"[a-z0-9]+", ent) if len(token) >= 3
        } - _SYMBOL_NAME_NOISE
        names = " ".join(
            [str(quote.get("longname") or ""), str(quote.get("shortname") or "")]
        ).lower()
        name_tokens = set(re.findall(r"[a-z0-9]+", names)) - _SYMBOL_NAME_NOISE
        if ent_tokens & name_tokens:
            return True
        ent_nospace = re.sub(r"[^a-z0-9]", "", ent)
        name_nospace = re.sub(r"[^a-z0-9]", "", names)
        if len(ent_nospace) >= 4 and (
            ent_nospace in name_nospace or name_nospace in ent_nospace
        ):
            return True
        return False
    except Exception:
        return False


async def _resolve_symbol(
    client: httpx.AsyncClient, entity: str
) -> Optional[str]:
    """Resolve any entity name to a tradable symbol: alias fast path, then
    Yahoo's symbol search. None when nothing tradable matches.

    Two hard guards (fabricated-ticker fix): known-private companies
    short-circuit to None ("no public ticker") without touching the
    network, and a Yahoo hit is accepted only when its returned
    longname/shortname/symbol meaningfully overlaps the queried entity --
    never first-hit-wins."""
    for name, symbol in STOCK_ALIASES.items():
        if entity.lower() == name.lower() or re.search(
            rf"\b{name}\b", entity, re.IGNORECASE
        ):
            return symbol
    try:
        from app.services.data.comparison import (
            classify_entity_type as _classify_entity,
        )

        if _classify_entity(entity) == "PRIVATE_COMPANY":
            logger.info(
                "Symbol search skipped for %r: private/unlisted company "
                "(no public ticker).",
                entity,
            )
            return None
    except Exception as exc:
        logger.warning("Entity typing failed for %r: %s", entity, exc)
    try:
        response = await client.get(
            f"https://query2.finance.yahoo.com/v1/finance/search?q={quote_plus(entity)}",
            headers={**_HEADERS, "Accept": "application/json"},
        )
        response.raise_for_status()
        for quote in response.json().get("quotes", []):
            if quote.get("quoteType") in ("EQUITY", "ETF", "MUTUALFUND") and quote.get(
                "symbol"
            ):
                if _quote_matches_entity(entity, quote):
                    return str(quote["symbol"])
                logger.info(
                    "Symbol search rejected %s for %r: name mismatch (%r).",
                    quote.get("symbol"), entity,
                    quote.get("longname") or quote.get("shortname"),
                )
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.warning("Symbol search failed for %s: %s", entity, exc)
    return None


async def _fetch_market_series(
    client: httpx.AsyncClient, entity: str, symbol: str
) -> Optional[tuple[str, dict, dict]]:
    """One-month daily closes for a symbol. Returns (text, series, source)."""
    try:
        response = await client.get(
            f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}?range=1mo&interval=1d",
            headers={**_HEADERS, "Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
        chart = payload["chart"]["result"][0]
        # A missing close in the middle must also drop its timestamp.
        observations = [
            (stamp, close) for stamp, close in zip(
                chart["timestamp"], chart["indicators"]["quote"][0]["close"], strict=True
            ) if close is not None and stamp is not None
        ]
        closes = [value for _, value in observations]
        if len(closes) < 2 or closes[0] == 0:
            return None
        change = (closes[-1] - closes[0]) / closes[0] * 100
        currency = chart["meta"].get("currency", "")
        labels = [
            datetime.fromtimestamp(stamp, timezone.utc).strftime("%b %d")
            for stamp, _ in observations
        ]
        text = (
            f"{entity} ({symbol}) one-month market data: "
            f"first close {closes[0]:.2f} {currency}, "
            f"latest close {closes[-1]:.2f} {currency}, "
            f"change {change:+.2f}% (computed from Yahoo Finance daily closes)."
        )
        series = {
            "entity": entity,
            "symbol": symbol,
            "currency": currency,
            "labels": labels,
            "values": closes,
        }
        source = {
            "title": f"Yahoo Finance: {entity} ({symbol}) historical data",
            "url": f"https://finance.yahoo.com/quote/{symbol}/history/",
            "provider": "Yahoo Finance",
        }
        return text, series, source
    except (KeyError, IndexError, TypeError, OverflowError, JSONDecodeError, ValueError, httpx.HTTPError) as exc:
        logger.warning("Market data lookup failed for %s: %s", entity, exc)
        return None


def _pick_number(*candidates: Any) -> Optional[float]:
    for candidate in candidates:
        if isinstance(candidate, bool):
            continue
        if isinstance(candidate, (int, float)):
            return float(candidate)
        if isinstance(candidate, dict):
            for key in ("raw", "fmt", "value"):
                picked = _pick_number(candidate.get(key))
                if picked is not None:
                    return picked
        if isinstance(candidate, str):
            cleaned = candidate.replace(",", "").strip()
            try:
                return float(cleaned)
            except ValueError:
                continue
    return None


async def _get_yahoo_crumb(
    client: httpx.AsyncClient, *, force_refresh: bool = False
) -> tuple[Optional[str], str]:
    """Mint (crumb, cookie-header) for Yahoo's authed endpoints.

    quoteSummary and v7/quote return 401 "Invalid Crumb" without a crumb
    minted against the current session cookie. Cached process-local for
    _YAHOO_CRUMB_TTL_SECONDS; (None, "") on any failure so callers skip
    gracefully instead of raising.
    """
    now = time.monotonic()
    if (
        not force_refresh
        and _yahoo_crumb["crumb"]
        and now - _yahoo_crumb["at"] < _YAHOO_CRUMB_TTL_SECONDS
    ):
        return _yahoo_crumb["crumb"], _yahoo_crumb["cookie"]
    try:
        await client.get("https://fc.yahoo.com", headers=_HEADERS)
        cookie = "; ".join(
            f"{name}={value}"
            for name, value in client.cookies.items()
        )
        response = await client.get(
            "https://query1.finance.yahoo.com/v1/test/getcrumb",
            headers={**_HEADERS, "Cookie": cookie} if cookie else _HEADERS,
        )
        response.raise_for_status()
        crumb = response.text.strip()
        if not crumb:
            return None, ""
        _yahoo_crumb["crumb"] = crumb
        _yahoo_crumb["cookie"] = cookie
        _yahoo_crumb["at"] = now
        return crumb, cookie
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Yahoo crumb handshake failed: %s", exc)
        return None, ""


async def _fetch_fundamentals(
    client: httpx.AsyncClient, entity: str, symbol: str
) -> Optional[tuple[str, dict, dict]]:
    """Structured fundamentals via Yahoo quoteSummary: market cap, trailing
    P/E, total revenue. Genuine numbers with entity attached - never
    regex-scraped prose. Sends the crumb+cookie pair quoteSummary requires;
    one fresh-crumb retry on 401, then graceful None - never raises."""
    modules = "price,summaryDetail,defaultKeyStatistics,financialData"
    url = f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}"
    crumb, cookie = await _get_yahoo_crumb(client)
    if crumb is None:
        logger.info("Fundamentals skipped for %s: no Yahoo crumb.", symbol)
        return None
    for attempt in range(2):
        try:
            headers = {**_HEADERS, "Accept": "application/json"}
            if cookie:
                headers["Cookie"] = cookie
            response = await client.get(
                url, params={"modules": modules, "crumb": crumb}, headers=headers
            )
            if response.status_code == 401 and attempt == 0:
                crumb, cookie = await _get_yahoo_crumb(client, force_refresh=True)
                if crumb is None:
                    return None
                continue
            response.raise_for_status()
            return _parse_fundamentals(response.json(), entity, symbol)
        except httpx.HTTPError as exc:
            logger.warning("Fundamentals lookup failed for %s: %s", entity, exc)
            return None
    return None


def _parse_fundamentals(
    payload: Any, entity: str, symbol: str
) -> Optional[tuple[str, dict, dict]]:
    """Parse a quoteSummary payload into (text, fundamentals, source)."""
    try:
        result = payload["quoteSummary"]["result"][0]
        price = result.get("price", {})
        stats = result.get("defaultKeyStatistics", {})
        summary = result.get("summaryDetail", {})
        financials = result.get("financialData", {})
        currency = str(price.get("currency", {}).get("raw", "") or "")
        market_cap = _pick_number(
            stats.get("marketCap"), price.get("marketCap"),
            summary.get("marketCap"),
        )
        pe_ratio = _pick_number(
            stats.get("trailingPE"), summary.get("trailingPE"),
            stats.get("forwardPE"), summary.get("forwardPE"),
        )
        revenue = _pick_number(financials.get("totalRevenue"))
        if market_cap is None and pe_ratio is None and revenue is None:
            return None
        bits = []
        if market_cap is not None:
            bits.append(f"market cap {market_cap:,.0f} {currency}".strip())
        if pe_ratio is not None:
            bits.append(f"trailing P/E {pe_ratio:.2f}")
        if revenue is not None:
            bits.append(f"revenue {revenue:,.0f} {currency}".strip())
        text = (
            f"{entity} ({symbol}) fundamentals ({', '.join(bits)}) "
            f"(Yahoo Finance quoteSummary)."
        )
        fundamentals = {
            "entity": entity,
            "symbol": symbol,
            "currency": currency,
            "market_cap": market_cap,
            "pe_ratio": pe_ratio,
            "revenue": revenue,
        }
        source = {
            "title": f"Yahoo Finance: {entity} ({symbol}) fundamentals",
            "url": f"https://finance.yahoo.com/quote/{symbol}/",
            "provider": "Yahoo Finance",
        }
        return text, fundamentals, source
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        logger.warning("Fundamentals parse failed for %s: %s", entity, exc)
        return None


async def _fetch_market_history(
    client: httpx.AsyncClient,
    entity: str,
    symbol: str,
    years: int = 3,
) -> Optional[tuple[str, dict, dict]]:
    """Multi-year weekly closes for a symbol (the HISTORICAL price adapter).

    This is the ONLY Yahoo price adapter that can answer "last N years":
    ``_fetch_market_series`` is hardcoded to ``range=1mo`` (short-term only)
    and ``_fetch_fundamentals``/quoteSummary is a current snapshot with no
    dates at all. Callers must treat a missing history as insufficient
    evidence -- never fall back to charting the 1-month series as if it
    covered 3 years. Returns (text, series, source); never raises.
    """
    years = max(1, min(int(years or 3), 10))
    try:
        response = await client.get(
            f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
            f"?range={years}y&interval=1wk",
            headers={**_HEADERS, "Accept": "application/json"},
        )
        response.raise_for_status()
        payload = response.json()
        chart = payload["chart"]["result"][0]
        closes = [
            value
            for value in chart["indicators"]["quote"][0]["close"]
            if value is not None
        ]
        if len(closes) < 2 or closes[0] == 0:
            return None
        change = (closes[-1] - closes[0]) / closes[0] * 100
        currency = chart["meta"].get("currency", "")
        timestamps = chart.get("timestamp", [])
        labels = [
            datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")
            for timestamp in timestamps[-len(closes):]
        ]
        period_start = labels[0] if labels else ""
        period_end = labels[-1] if labels else ""
        text = (
            f"{entity} ({symbol}) {years}-year market history: "
            f"first close {closes[0]:.2f} {currency} on {period_start}, "
            f"latest close {closes[-1]:.2f} {currency} on {period_end}, "
            f"change {change:+.2f}% (computed from Yahoo Finance weekly closes)."
        )
        series = {
            "entity": entity,
            "symbol": symbol,
            "currency": currency,
            "labels": labels,
            "values": closes,
            "range": f"{years}y",
            "interval": "1wk",
            "frequency": "weekly",
            "period_start": period_start,
            "period_end": period_end,
            "is_historical": True,
            "metric": "close",
        }
        source = {
            "title": f"Yahoo Finance: {entity} ({symbol}) {years}Y history",
            "url": f"https://finance.yahoo.com/quote/{symbol}/history/",
            "provider": "Yahoo Finance",
        }
        return text, series, source
    except (KeyError, IndexError, JSONDecodeError, ValueError, httpx.HTTPError) as exc:
        logger.warning("Market history lookup failed for %s: %s", entity, exc)
        return None


async def _fetch_financial_history(
    client: httpx.AsyncClient,
    entity: str,
    symbol: str,
    years: int = 3,
) -> Optional[tuple[str, dict, dict]]:
    """Annual revenue + net-income history for a symbol (HISTORICAL adapter).

    quoteSummary cannot do this: it returns ONE current totalRevenue figure
    with no dates. This adapter reads Yahoo's fundamentals timeseries
    (annualTotalRevenue / annualNetIncome) so revenue GROWTH and
    profitability are computed over the same multi-year window for both
    companies. Graceful None when the endpoint is unavailable -- never raises,
    never synthesises numbers.
    """
    years = max(1, min(int(years or 3), 10))
    try:
        url = (
            "https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/"
            f"{symbol}?type=annualTotalRevenue,annualNetIncome&merge=false&period1=0&period2=9999999999"
        )
        # The timeseries endpoint is flaky without a session crumb (401s
        # seen live, which silently dropped ALL revenue/profit evidence).
        # Mint one when available; proceed without it when not.
        crumb, cookie = await _get_yahoo_crumb(client)
        headers = {**_HEADERS, "Accept": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        params: dict[str, Any] = {}
        if crumb:
            params["crumb"] = crumb
        response = await client.get(url, params=params or None, headers=headers)
        if response.status_code == 401 and crumb is not None:
            crumb, cookie = await _get_yahoo_crumb(client, force_refresh=True)
            headers = {**_HEADERS, "Accept": "application/json"}
            if cookie:
                headers["Cookie"] = cookie
            params = {"crumb": crumb} if crumb else {}
            response = await client.get(url, params=params or None, headers=headers)
        response.raise_for_status()
        payload = response.json()
        series_list = payload.get("timeseries", {}).get("result", [])
        by_type: dict[str, list[tuple[str, float]]] = {}
        for entry in series_list:
            if not isinstance(entry, dict):
                continue
            # Meta "type" may be a string or a list of strings.
            raw_meta_type = (entry.get("meta", {}) or {}).get("type", "")
            if isinstance(raw_meta_type, list):
                meta_types = [str(t) for t in raw_meta_type if t]
            elif raw_meta_type:
                meta_types = [str(raw_meta_type)]
            else:
                meta_types = []
            # Yahoo layout: one observation list per declared type key,
            # each item {"asOfDate": ..., "reportedValue": {"raw": ...}}.
            # Fall back to the first list-of-dicts key when the layout shifts.
            for meta_type in meta_types or ["__scan__"]:
                values = entry.get(meta_type, []) if meta_type != "__scan__" else []
                if not values:
                    for key, val in entry.items():
                        if key in ("meta", "timestamp"):
                            continue
                        if isinstance(val, list) and val and isinstance(val[0], dict):
                            values = val
                            if not meta_type or meta_type == "__scan__":
                                meta_type = key
                            break
                points: list[tuple[str, float]] = []
                for obs in values or []:
                    if not isinstance(obs, dict):
                        continue
                    as_of = str(obs.get("asOfDate", "") or "")[:10]
                    raw = (obs.get("reportedValue", {}) or {}).get("raw", None)
                    try:
                        number = float(raw) if raw is not None else None
                    except (TypeError, ValueError):
                        number = None
                    if as_of and number is not None:
                        points.append((as_of, number))
                if not points:
                    continue
                points.sort(key=lambda p: p[0])
                # Keep the trailing `years + 1` annual points (need start AND end).
                key = meta_type or "unknown"
                merged = sorted(by_type.get(key, []) + points, key=lambda p: p[0])
                # Dedupe by date, last write wins, then keep the trailing window.
                deduped: dict[str, float] = {}
                for stamp, number in merged:
                    deduped[stamp] = number
                by_type[key] = sorted(deduped.items())[-(years + 1):]
        revenue_pts = (
            by_type.get("annualTotalRevenue")
            or by_type.get("totalRevenue")
            or []
        )
        income_pts = by_type.get("annualNetIncome") or by_type.get("netIncome") or []
        # Fallback key scan when meta types differ across regions.
        if not revenue_pts or not income_pts:
            for key, pts in by_type.items():
                lowered = key.lower()
                if not revenue_pts and "revenue" in lowered:
                    revenue_pts = pts
                if not income_pts and ("income" in lowered or "earning" in lowered):
                    income_pts = pts
        if len(revenue_pts) < 2 and len(income_pts) < 2:
            return None
        bits: list[str] = []
        # H5: explicit reporting currency on every financial evidence object.
        # The timeseries endpoint carries no currency field, so infer from
        # the Yahoo symbol suffix (documented heuristic: US-listed -> USD,
        # .NS -> INR, .T -> JPY, ...). Explicit-inferred beats silent-unknown;
        # callers still treat mixed known codes as incompatible absolutes.
        try:
            from app.services.data.comparison import (
                _infer_currency_for_symbol as _infer_ccy,
            )

            inferred_ccy = _infer_ccy(symbol)
        except Exception:
            inferred_ccy = None
        payload_out: dict[str, Any] = {
            "entity": entity,
            "symbol": symbol,
            "frequency": "annual",
            "is_historical": True,
            "currency": inferred_ccy,
            "currency_inferred": True if inferred_ccy else False,
        }
        if len(revenue_pts) >= 2:
            start_rev, end_rev = revenue_pts[0][1], revenue_pts[-1][1]
            growth = (end_rev - start_rev) / abs(start_rev) * 100 if start_rev else None
            payload_out["revenue"] = {
                "labels": [p[0] for p in revenue_pts],
                "values": [p[1] for p in revenue_pts],
                "period_start": revenue_pts[0][0],
                "period_end": revenue_pts[-1][0],
                "metric": "annualTotalRevenue",
                "definition": "annualTotalRevenue",
                "unit": inferred_ccy or "currency",
                "currency": inferred_ccy,
                "scale": 1.0,
                "frequency": "annual",
                "source_type": "yahoo",
            }
            if growth is not None:
                bits.append(f"revenue {start_rev:,.0f} -> {end_rev:,.0f} ({growth:+.2f}%)")
        if len(income_pts) >= 2:
            payload_out["net_income"] = {
                "labels": [p[0] for p in income_pts],
                "values": [p[1] for p in income_pts],
                "period_start": income_pts[0][0],
                "period_end": income_pts[-1][0],
                "metric": "annualNetIncome",
                "definition": "annualNetIncome",
                "unit": inferred_ccy or "currency",
                "currency": inferred_ccy,
                "scale": 1.0,
                "frequency": "annual",
                "source_type": "yahoo",
            }
            bits.append(f"net income {income_pts[0][1]:,.0f} -> {income_pts[-1][1]:,.0f}")
        if not bits:
            return None
        text = (
            f"{entity} ({symbol}) {years}-year financial history: "
            + "; ".join(bits)
            + " (Yahoo Finance fundamentals timeseries, annual)."
        )
        source = {
            "title": f"Yahoo Finance: {entity} ({symbol}) annual financials",
            "url": f"https://finance.yahoo.com/quote/{symbol}/financials/",
            "provider": "Yahoo Finance",
        }
        return text, payload_out, source
    except (KeyError, IndexError, JSONDecodeError, ValueError, httpx.HTTPError) as exc:
        logger.warning("Financial history lookup failed for %s: %s", entity, exc)
        return None


def _find_urls(text: str) -> list[str]:
    """URLs mentioned verbatim in the query (Tavily Extract candidates)."""
    found: list[str] = []
    for match in _URL_RE.finditer(text or ""):
        url = match.group(0).rstrip(".,;:!?")
        if url and url not in found:
            found.append(url)
    return found[:MAX_EXTRACT_URLS]


# Recommendation / ranking / comparison questions need page BODIES, not
# just excerpts: book titles, product models and specs live past the
# snippet ("best books", "top 10", "which X should I", "X vs Y").
_RECOMMENDATION_INTENT_RE = re.compile(
    r"\b(best|top|recommend(?:ed|ations?|s)?|suggest(?:ed|ions?|s)?|"
    r"which\s+(?:one|ones|is|are|should)|list\s+of|rankings?|ranked|"
    r"versus|compar(?:e|ison)|cheapest|greatest)\b"
    r"|\bvs\.?\b",
    re.IGNORECASE,
)
_RECOMMENDATION_EXTRACT_URLS = 3


def wants_recommendation_extract(query_text: str) -> bool:
    """True when the question asks for a list/ranking/comparison whose
    items live inside pages, not inside excerpts."""
    return bool(_RECOMMENDATION_INTENT_RE.search(query_text or ""))


def _source_title(text: str) -> str:
    """Readable source title: Tavily-style "Title: content" heads the real
    title; otherwise the first 80 chars. The head must look title-ish
    (several alpha words) or it is snippet boilerplate ("2026) Smartprix")."""
    raw = " ".join(str(text or "").split())
    head, sep, _ = raw.partition(": ")
    if sep and 20 <= len(head) <= 120:
        alpha_words = re.findall(r"[A-Za-z]{2,}", head)
        if len(alpha_words) >= 3:
            return head
    return raw[:80]


async def _tavily_extract(
    client: httpx.AsyncClient, url: str, query: str, settings
) -> Optional[tuple[str, dict]]:
    """Full clean content for one URL via Tavily Extract (basic depth).

    For follow-ups clearly about a cited article ("that article says...").
    Gated to URLs in the raw query, one per request; without a Tavily key
    it skips. Truncated to EXTRACT_MAX_CHARS. Never raises."""
    if not getattr(settings, "WEB_SEARCH_API_KEY", None):
        return None
    try:
        cost_ledger.add("tavily_extracts")
        response = await client.post(
            "https://api.tavily.com/extract",
            json={
                "api_key": settings.WEB_SEARCH_API_KEY,
                "urls": url,
                "query": (query or "")[:500],
                "extract_depth": "basic",
            },
        )
        response.raise_for_status()
        results = response.json().get("results", [])
        if not results:
            return None
        content = str(results[0].get("raw_content", "") or "").strip()
        if not content:
            return None
        if len(content) > get_settings().SUMMARIZE_TRIGGER_CHARS:
            from app.services.llm.evidence_summarizer import summarize_long_text
            trimmed = await summarize_long_text(content, query)
        else:
            trimmed = content[:EXTRACT_MAX_CHARS]
        text = f"Full content from {url}: {trimmed} (Tavily Extract.)"
        source = {
            "title": f"Extracted: {url[:80]}",
            "url": url,
            "provider": "Tavily Extract",
        }
        return text, source
    except (KeyError, IndexError, JSONDecodeError, ValueError, httpx.HTTPError) as exc:
        logger.warning("Tavily extract failed for %s: %s", url, exc)
        return None


async def _fetch_wikipedia(
    client: httpx.AsyncClient, entity: str
) -> Optional[tuple[str, dict]]:
    """Canonical grounding for 'who/what is X' via the Wikipedia REST
    summary API. Free, structured, no key. Disambiguation pages are skipped
    (return None) rather than guessed. Never raises."""
    try:
        # REST summary paths treat "+" as a literal plus (404), unlike query
        # strings. Percent-encode spaces/underscores so multi-word entities
        # ("Artificial intelligence") resolve.
        wiki_path = quote(entity.strip().replace(" ", "_"), safe="")
        response = await client.get(
            f"https://en.wikipedia.org/api/rest_v1/page/summary/{wiki_path}",
            headers=_WIKI_HEADERS,
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        payload = response.json()
        if payload.get("type") == "disambiguation":
            logger.info("Wikipedia disambiguation for %r, skipping.", entity)
            return None
        title = str(payload.get("title", entity) or entity)
        extract = str(payload.get("extract", "") or "").strip()
        if not extract:
            return None
        page_url = (
            (payload.get("content_urls") or {})
            .get("desktop", {})
            .get("page", "")
        ) or f"https://en.wikipedia.org/wiki/{wiki_path}"
        trimmed = extract[:WIKI_SUMMARY_MAX_CHARS]
        text = f"{title}: {trimmed} (Wikipedia summary.)"
        source = {
            "title": f"Wikipedia: {title}",
            "url": str(page_url),
            "provider": "Wikipedia",
        }
        return text, source
    except (KeyError, IndexError, JSONDecodeError, ValueError, httpx.HTTPError) as exc:
        logger.warning("Wikipedia lookup failed for %s: %s", entity, exc)
        return None


def _detect_fred_series(query_text: str) -> list[tuple[str, str]]:
    """Map macro intent to FRED series ids (generic topics, fixed ids)."""
    found: list[tuple[str, str]] = []
    for pattern, series_id, label in FRED_SERIES_MAP:
        if pattern.search(query_text or ""):
            found.append((label, series_id))
    return found[:2]


# Macro topics with NO structured mapping (FRED covers US CPI,
# unemployment, Fed funds, GDP only -- never mortgage/house-price).
_UNMAPPED_MACRO_RE = re.compile(
    r"\b(mortgage\s*rates?|house\s*prices?|housing|home\s*prices?|"
    r"\brents?\b|affordability)\b",
    re.IGNORECASE,
)
# Non-US geography cue: structured macro coverage is US-only (FRED).
_NON_US_MACRO_GEO_RE = re.compile(
    r"\b(UK|Britain|British|England|Europe|European|\bEU\b|"
    r"China|Chinese|India|Indian|Japan|Japanese|Germany|German|"
    r"France|French|Canada|Canadian|Australia|Australian)\b",
    re.IGNORECASE,
)


def _macro_gap_note(
    query_text: str,
    fred_targets: list,
    macro_data: list,
    settings,
) -> str:
    """Honest structural-gap disclosure for macro questions (P4).

    Returns "" when macro series were fetched or macro was never wanted.
    Otherwise a plain-language status: missing FRED key, unmapped topics
    (mortgage/house-price), and/or US-only coverage for non-US asks. This
    is status metadata for the narrator, never evidence. Pure.
    """
    try:
        if macro_data:
            return ""
        wanted = bool(
            (fred_targets or [])
            or MACRO_INTENT_RE.search(query_text or "")
            or _UNMAPPED_MACRO_RE.search(query_text or "")
        )
        if not wanted:
            return ""
        bits: list[str] = []
        if fred_targets and not getattr(settings, "FRED_API_KEY", None):
            labels = ", ".join(str(label) for label, _ in fred_targets)
            bits.append(
                f"US macro series requested ({labels}) were not fetched: "
                "no FRED_API_KEY is configured in this deployment."
            )
        if _UNMAPPED_MACRO_RE.search(query_text or ""):
            bits.append(
                "No structured macro source is mapped for mortgage rates, "
                "house prices, or housing affordability (the FRED mapping "
                "covers US CPI, unemployment, Fed funds, and GDP only)."
            )
        if _NON_US_MACRO_GEO_RE.search(query_text or ""):
            bits.append(
                "Structured macro coverage is US-only (FRED); no UK/Europe "
                "macro source is configured."
            )
        return " ".join(bits)
    except Exception:
        return ""


async def _fetch_fred_series(
    client: httpx.AsyncClient, label: str, series_id: str, settings
) -> Optional[tuple[str, dict, dict]]:
    """Structured macro series via FRED observations (last 12 points).
    Needs FRED_API_KEY (free); without it, skips gracefully - never raises."""
    api_key = getattr(settings, "FRED_API_KEY", None)
    if not api_key:
        logger.info("FRED skipped for %s: no FRED_API_KEY configured.", series_id)
        return None
    try:
        response = await client.get(
            "https://api.stlouisfed.org/fred/series/observations",
            params={
                "series_id": series_id,
                "api_key": api_key,
                "file_type": "json",
                "sort_order": "desc",
                "limit": 12,
            },
            headers=_HEADERS,
        )
        response.raise_for_status()
        observations = response.json().get("observations", [])
        points = [
            (obs.get("date", ""), obs.get("value", ""))
            for obs in observations
            if obs.get("value") not in (None, "", ".")
        ]
        if len(points) < 2:
            return None
        points = list(reversed(points))
        labels = [date for date, _ in points]
        values = [float(value) for _, value in points]
        text = (
            f"{label} ({series_id}) macro data: latest {values[-1]} on "
            f"{labels[-1]}, prior {values[0]} on {labels[0]} "
            f"(FRED series observations)."
        )
        series = {
            "entity": label,
            "symbol": series_id,
            "currency": "",
            "labels": labels,
            "values": values,
        }
        source = {
            "title": f"FRED: {label} ({series_id})",
            "url": f"https://fred.stlouisfed.org/series/{series_id}",
            "provider": "FRED",
        }
        return text, series, source
    except (KeyError, IndexError, JSONDecodeError, ValueError, httpx.HTTPError) as exc:
        logger.warning("FRED lookup failed for %s: %s", series_id, exc)
        return None


async def _tavily_search(
    client: httpx.AsyncClient,
    query_item: str,
    settings,
    time_sensitive: bool = False,
) -> list[tuple]:
    """Retrieve attributable pages. Provider-generated answers have no source URL."""
    body: dict[str, Any] = {
        "api_key": settings.WEB_SEARCH_API_KEY,
        "query": query_item,
        "search_depth": "basic",
        "max_results": settings.WEB_SEARCH_MAX_RESULTS,
        "include_answer": False,
    }
    if time_sensitive:
        body["topic"] = "news"
        body["time_range"] = "week"
    cost_ledger.add("tavily_searches")
    response = await client.post(
        "https://api.tavily.com/search",
        json=body,
    )
    response.raise_for_status()
    payload = response.json()
    triples: list[tuple] = []
    for item in payload.get("results", []):
        if not item.get("content") or not item.get("url"):
            continue
        triples.append(
            (
                f"{item.get('title', '')}: {item.get('content', '')}",
                str(item.get("url", "")),
                "Tavily",
                _normalize_published_date(item.get("published_date")),
                item.get("score"),
            )
        )
    return triples


# Firecrawl returns full-page markdown when scrape_options are supplied. Cap
# each result before the shared context budget trims the pool; a 70k-char page
# would otherwise crowd every other source out of the prompt.
FIRECRAWL_SNIPPET_MAX_CHARS = 4000

# One async client per API key. Firecrawl search owns its transport, so the
# shared httpx client passed to provider adapters is intentionally unused.
_firecrawl_client: Any = None
_firecrawl_client_key: Optional[str] = None

# --- Firecrawl cost controls -------------------------------------------------
# Billing: search = 2 credits per <=10 results, +1 credit per scraped result.
# search_web fans out one Firecrawl search per query (and again in the financial
# second pass / recovery pass), so uncapped it cost ~20 credits per question.
#
# Per-request state lives in a ContextVar holding a MUTABLE dict: the fan-out
# runs in asyncio.gather child tasks, and mutating a shared dict is visible to
# all of them (rebinding an int in a child task would not be).
_firecrawl_request_state: ContextVar[Optional[dict]] = ContextVar(
    "firecrawl_request_state", default=None
)
# Process-local daily tally of ESTIMATED credits (UTC day).
_firecrawl_daily: dict[str, Any] = {"day": "", "credits": 0}
_firecrawl_budget_warned_day = ""


def _firecrawl_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _firecrawl_allowed(settings) -> bool:
    """True when this request may spend another Firecrawl search.

    Two independent gates, both fail-open on error (a broken guard must never
    take search down): the per-request call cap, then the daily credit budget.
    When either blocks, Tavily alone serves the request.
    """
    global _firecrawl_budget_warned_day
    try:
        state = _firecrawl_request_state.get()
        cap = int(getattr(settings, "FIRECRAWL_MAX_QUERIES_PER_REQUEST", 0) or 0)
        if state is not None and cap > 0 and state["calls"] >= cap:
            logger.info("Firecrawl skipped: per-request cap of %d search(es) reached.", cap)
            return False
        budget = int(getattr(settings, "FIRECRAWL_DAILY_CREDIT_BUDGET", 0) or 0)
        today = _firecrawl_today()
        if _firecrawl_daily["day"] != today:
            _firecrawl_daily["day"] = today
            _firecrawl_daily["credits"] = 0
        if budget > 0 and _firecrawl_daily["credits"] >= budget:
            if _firecrawl_budget_warned_day != today:
                _firecrawl_budget_warned_day = today
                logger.warning("Firecrawl daily credit budget reached (%d est. credits, budget %d); skipping Firecrawl until tomorrow (UTC).", _firecrawl_daily["credits"], budget)
            return False
        if state is not None:
            state["calls"] += 1
        return True
    except Exception:
        return True


def _firecrawl_record_credits(result_count: int, scrape: bool) -> int:
    """Add one search's estimated credits to the daily tally and log them."""
    credits = 2 + (max(0, int(result_count)) if scrape else 0)
    cost_ledger.add("firecrawl_searches")
    cost_ledger.add("firecrawl_credits", credits)
    try:
        today = _firecrawl_today()
        if _firecrawl_daily["day"] != today:
            _firecrawl_daily["day"] = today
            _firecrawl_daily["credits"] = 0
        _firecrawl_daily["credits"] += credits
        logger.info("FIRECRAWL search ~%d credit(s) (%d result(s), scrape=%s); ~%d est. credits today in this process.", credits, result_count, scrape, _firecrawl_daily["credits"])
    except Exception:
        pass
    return credits


def _get_firecrawl_client(settings):
    """Lazily create the Firecrawl client so key-less deployments and tests
    never import or initialise the optional SDK."""
    global _firecrawl_client, _firecrawl_client_key
    key = getattr(settings, "FIRECRAWL_API_KEY", None)
    if not key:
        return None
    if _firecrawl_client is None or _firecrawl_client_key != key:
        from firecrawl.v2.client_async import AsyncFirecrawlClient

        # Search+scrape regularly exceeds httpx's 5s default. Bound it so a
        # stalled Firecrawl call cannot hold the whole evidence stage open.
        _firecrawl_client = AsyncFirecrawlClient(
            api_key=key, timeout=25, max_retries=2
        )
        _firecrawl_client_key = key
    return _firecrawl_client


def _firecrawl_item_to_triple(
    item: Any, fallback_position: Optional[int] = None
) -> Optional[tuple]:
    """Map a Firecrawl SearchResultWeb/SearchResultNews/Document to the
    provider tuple consumed by the merge pipeline."""
    meta = getattr(item, "metadata", None)
    title = (
        getattr(item, "title", None)
        or getattr(meta, "title", None)
        or ""
    )
    text = (
        getattr(item, "markdown", None)
        or getattr(item, "snippet", None)
        or getattr(item, "description", None)
        or getattr(meta, "description", None)
    )
    if not text:
        return None
    url = (
        getattr(item, "url", None)
        or getattr(meta, "source_url", None)
        or getattr(meta, "url", None)
        or ""
    )
    published = _normalize_published_date(
        getattr(item, "date", None)
        or getattr(meta, "published_time", None)
        or getattr(meta, "dc_date", None)
        or getattr(meta, "modified_time", None)
    )
    # Scraped Document results do not carry a rank, so fall back to the
    # search-result order for a comparable relevance signal.
    position = getattr(item, "position", None) or fallback_position
    score = None
    if isinstance(position, int) and position > 0:
        # Firecrawl's position is 1-based rank, not a 0..1 relevance score.
        # Convert it so context_budget's provider-score term stays comparable
        # with Tavily's scores.
        score = max(0.1, 1.0 - (position - 1) * 0.1)
    text = str(text).strip()
    if not text:
        return None
    if title:
        text = f"{title}: {text}"
    return (
        text[:FIRECRAWL_SNIPPET_MAX_CHARS],
        str(url),
        "Firecrawl",
        published,
        score,
    )


async def _firecrawl_search(
    client: httpx.AsyncClient,
    query_item: str,
    settings,
    time_sensitive: bool = False,
) -> list[tuple]:
    """Returns (text, url, provider, published_date, score) tuples from
    Firecrawl's managed search API.

    Unlike the old DuckDuckGo HTML scrape this cannot be silently replaced by
    a bot-challenge page: Firecrawl handles search plus markdown extraction,
    and any API/transport failure propagates to `_snippets_for_query`, which
    logs it and lets Tavily carry the request. Markdown is requested so the
    model gets real page content (not just a one-line description), then
    capped before the shared context budget runs.
    """
    if not getattr(settings, "FIRECRAWL_API_KEY", None):
        return []
    try:
        firecrawl = _get_firecrawl_client(settings)
        from firecrawl.v2.types import ScrapeOptions
    except Exception as exc:
        logger.warning("Firecrawl unavailable: %s", exc)
        return []
    if firecrawl is None:
        return []
    if not _firecrawl_allowed(settings):
        return []

    result_limit = min(
        settings.WEB_SEARCH_MAX_RESULTS,
        getattr(settings, "FIRECRAWL_MAX_RESULTS", 3),
    )
    sources = ["news"] if time_sensitive else ["web"]
    scrape = bool(getattr(settings, "FIRECRAWL_SCRAPE_RESULTS", True))
    search_kwargs: dict[str, Any] = {"limit": result_limit, "sources": sources}
    if scrape:
        search_kwargs["scrape_options"] = ScrapeOptions(
            formats=["markdown"],
            only_main_content=True,
        )
    data = await firecrawl.search(query_item, **search_kwargs)
    warning = getattr(data, "warning", None)
    if warning:
        logger.warning("Firecrawl search warning for %r: %s", query_item, warning)

    items = (
        getattr(data, "news", None)
        if time_sensitive
        else getattr(data, "web", None)
    ) or []
    triples: list[tuple] = []
    for index, item in enumerate(items, start=1):
        triple = _firecrawl_item_to_triple(item, fallback_position=index)
        if triple is not None:
            triples.append(triple)
    _firecrawl_record_credits(len(items), scrape)
    return triples[:result_limit]


def _coerce_triple(triple: tuple) -> tuple[str, str, str, Optional[str], Any]:
    """Accept legacy 3-tuples (tests/fakes) and new 5-tuples uniformly."""
    if len(triple) >= 5:
        text, url, provider, published, score = triple[:5]
        return str(text), str(url or ""), str(provider), published, score
    text, url, provider = triple[:3]
    return str(text), str(url or ""), str(provider), None, None


# ---------------------------------------------------------------------------
# Second-pass financial research: when a historical comparison still lacks
# annual revenue / net-income history after the Yahoo pass (endpoint down,
# symbol unresolvable, timeseries sparse), research each missing company
# explicitly via targeted web queries and deterministically extract
# per-fiscal-year figures from the snippets. Missing financial evidence
# must trigger MORE research -- never a clarification asking the user to
# supply public company statistics.
# ---------------------------------------------------------------------------

# Cap on per-entity second-pass queries (latency/cost bound).
MAX_FINANCIAL_RESEARCH_ENTITIES = 3

_FIN_MONEY_RE = re.compile(
    r"(US\$|\$|€|₹|£|¥|CN¥|RMB)?\s?"
    r"(\d[\d,]*(?:\.\d+)?)\s?"
    r"(trillion|billion|million|thousand|tn|bn|mn|t|b|m|k)?"
    r"(?:\s?(USD|CNY|RMB|JPY|yuan|yen|dollars?))?",
    re.IGNORECASE,
)
_FIN_YEAR_RE = re.compile(
    r"\b(FY\s?20\d{2}|F\.Y\.\s?20\d{2}|fiscal\s+(?:year\s+)?20\d{2}|"
    r"fiscal\s+20\d{2}|20\d{2})\b",
    re.IGNORECASE,
)
_FIN_REVENUE_RE = re.compile(
    r"\b(total\s+)?(revenue|revenues|sales|turnover|net\s+sales)\b",
    re.IGNORECASE,
)
_FIN_INCOME_RE = re.compile(
    r"\b(net\s*(income|earnings|profit|loss(es)?)|net\s+income\s+attributable)\b",
    re.IGNORECASE,
)
_FIN_SCALE = {
    "trillion": 1e12, "tn": 1e12, "t": 1e12,
    "billion": 1e9, "bn": 1e9, "b": 1e9,
    "million": 1e6, "mn": 1e6, "m": 1e6,
    "thousand": 1e3, "k": 1e3,
}


def _normalize_fin_year(raw: str) -> str:
    """Normalize a year mention to a stable fiscal label, preserving FY-ness.

    "FY2023" / "fiscal 2023" -> "FY2023"; bare "2023" -> "2023". Labels are
    preserved verbatim-ish so differing fiscal years stay visible.
    """
    text = " ".join((raw or "").split())
    year_match = re.search(r"20\d{2}", text)
    year = year_match.group(0) if year_match else text
    # NOTE: no trailing \b after Y -- "FY2023" has no boundary between Y
    # and the digits, and \bF\.?Y\.?\b would miss it (live bug).
    if re.search(r"F\.?Y\.?|fiscal", text, re.IGNORECASE):
        return f"FY{year}" if year != text else text
    return year


def _extract_financials_from_snippets(
    entity: str,
    triples: list[tuple],
    years: int = 3,
) -> Optional[tuple[str, dict, dict]]:
    """Deterministically extract annual revenue + net-income series for one
    entity from web-snippet triples (text, url, provider, published, score).

    A figure is used only when its sentence mentions the entity AND a
    revenue/income cue AND a year label -- unattributed or undated money
    never enters. Needs >= 2 distinct years per metric to emit a series
    (growth is undefined otherwise). Returns (text, payload, source) shaped
    exactly like the Yahoo financial_history adapter; None when the
    snippets cannot support a series. Never raises, never invents.
    """
    try:
        collected: dict[str, dict[str, tuple[str, float, str]]] = {
            "revenue": {}, "net_income": {},
        }
        first_url: dict[str, str] = {}
        _PRICE_GUARD_RE = re.compile(
            r"\b(stock|stocks|share|shares|closing?|stock\s*price)\b",
            re.IGNORECASE,
        )
        for triple in triples or []:
            text, url, _provider, _published, _score = _coerce_triple(triple)
            if not text or entity.lower() not in text.lower():
                continue
            first_url.setdefault(entity, url)
            # Split on newlines/semicolons/pipes and real sentence
            # boundaries -- never inside decimals like "96.8".
            for sentence in re.split(
                r"\n+|;+|\|+|(?<=[.!?])\s+(?=[A-Z0-9(])", text
            ):
                if entity.lower() not in sentence.lower():
                    continue
                year_hits = [
                    (match.start(), _normalize_fin_year(match.group(0)))
                    for match in _FIN_YEAR_RE.finditer(sentence)
                ]
                if not year_hits:
                    continue
                rev_hits = [
                    match.start() for match in _FIN_REVENUE_RE.finditer(sentence)
                ]
                inc_hits = [
                    match.start() for match in _FIN_INCOME_RE.finditer(sentence)
                ]
                if not rev_hits and not inc_hits:
                    continue
                for money in _FIN_MONEY_RE.finditer(sentence):
                    digits = (money.group(2) or "").replace(",", "").rstrip(",")
                    try:
                        amount = float(digits)
                    except (TypeError, ValueError):
                        continue
                    # Skip bare small numbers and bare years (dates, counts).
                    scale_word = (money.group(3) or "").lower()
                    symbol = money.group(1) or ""
                    currency_word = money.group(4) or ""
                    if not scale_word and not symbol and not currency_word:
                        if amount < 1000 or (1900 <= amount <= 2100):
                            continue
                    # Skip stock-price figures ("... stock price hit $248
                    # in 2023" must not become revenue): a price-word just
                    # before the figure disqualifies it.
                    window = sentence[max(0, money.start() - 20):money.start()]
                    if _PRICE_GUARD_RE.search(window):
                        continue
                    # Nearest cue wins (a sentence may carry revenue AND
                    # income). Year attribution PREFERS the year stated AFTER
                    # the figure ("$96.8 billion in FY2023"): financial prose
                    # puts the period after the amount, and pure-nearest
                    # attribution ties/misattributes ("... in FY2023, up from
                    # $81.5B in FY2022" bound BOTH figures to FY2023, which
                    # collapsed 2-year evidence to 1 year and silently killed
                    # the series). Only when no year follows does the nearest
                    # preceding year win.
                    pos = money.start()
                    nearest_rev = (
                        min(abs(pos - hit) for hit in rev_hits)
                        if rev_hits else float("inf")
                    )
                    nearest_inc = (
                        min(abs(pos - hit) for hit in inc_hits)
                        if inc_hits else float("inf")
                    )
                    cue = (
                        "net_income"
                        if nearest_inc <= nearest_rev
                        else "revenue"
                    )
                    following = [hit for hit in year_hits if hit[0] >= money.end()]
                    if following:
                        year_label = min(following, key=lambda hit: hit[0] - pos)[1]
                    else:
                        year_label = min(
                            year_hits, key=lambda hit: abs(hit[0] - pos)
                        )[1]
                    try:
                        from app.services.data.comparison import (
                            normalize_currency as _normalize_currency,
                        )
                        figure_currency = _normalize_currency(symbol, currency_word)
                    except Exception:
                        figure_currency = None
                    bucket = collected[cue]
                    # First-seen wins per (metric, year): deterministic, and
                    # the lead snippet is usually the most relevant result.
                    if year_label not in bucket:
                        bucket[year_label] = (year_label, amount * _FIN_SCALE.get(scale_word, 1), sentence.strip()[:200], figure_currency)
        # Keep only the trailing window of years (latest completed periods).
        series: dict[str, list[tuple[str, float]]] = {}
        series_currency: dict[str, Optional[str]] = {}
        for cue, bucket in collected.items():
            ordered = sorted(bucket.values(), key=lambda item: item[0])
            windowed = ordered[-(years + 1):]
            series[cue] = [(label, value) for label, value, _ctx, _cur in windowed]
            # Explicit currency when every point in-window agrees; else
            # explicitly unknown (None) -- never a silent default.
            window_currencies = {cur for _, _, _, cur in windowed if cur}
            series_currency[cue] = (
                next(iter(window_currencies)) if len(window_currencies) == 1 else None
            )
        revenue_pts = series.get("revenue", [])
        income_pts = series.get("net_income", [])
        if len(revenue_pts) < 2 and len(income_pts) < 2:
            return None
        payload_out: dict[str, Any] = {
            "entity": entity,
            "symbol": "",
            "frequency": "annual",
            "is_historical": True,
            "provenance": "web_snippets",
        }
        bits: list[str] = []
        if len(revenue_pts) >= 2:
            payload_out["revenue"] = {
                "labels": [label for label, _ in revenue_pts],
                "values": [value for _, value in revenue_pts],
                "period_start": revenue_pts[0][0],
                "period_end": revenue_pts[-1][0],
                "metric": "annualTotalRevenue",
                "unit": "currency",
                # Explicit ISO code when every in-window figure agreed on
                # one; None = explicitly unknown (never a silent default).
                "currency": series_currency.get("revenue"),
                "frequency": "annual",
                "definition": "annualTotalRevenue",
                "source_type": "web_snippets",
            }
            growth = (
                (revenue_pts[-1][1] - revenue_pts[0][1]) / abs(revenue_pts[0][1]) * 100
                if revenue_pts[0][1] else None
            )
            span = f"{revenue_pts[0][0]} -> {revenue_pts[-1][0]}"
            bits.append(
                f"revenue {revenue_pts[0][1]:,.0f} -> {revenue_pts[-1][1]:,.0f} ({span})"
                + (f" ({growth:+.2f}%)" if growth is not None else "")
            )
        if len(income_pts) >= 2:
            payload_out["net_income"] = {
                "labels": [label for label, _ in income_pts],
                "values": [value for _, value in income_pts],
                "period_start": income_pts[0][0],
                "period_end": income_pts[-1][0],
                "metric": "annualNetIncome",
                "unit": "currency",
                "currency": series_currency.get("net_income"),
                "frequency": "annual",
                "definition": "annualNetIncome",
                "source_type": "web_snippets",
            }
            bits.append(
                f"net income {income_pts[0][1]:,.0f} -> {income_pts[-1][1]:,.0f} "
                f"({income_pts[0][0]} -> {income_pts[-1][0]})"
            )
        entity_url = first_url.get(entity, "") or ""
        text = (
            f"{entity} annual financials from web research: "
            + "; ".join(bits)
            + " (snippet-extracted annual figures, labels as reported)."
        )
        source = {
            "title": f"Web research: {entity} annual financials",
            "url": entity_url,
            "provider": "Web research",
        }
        return text, payload_out, source
    except Exception as exc:
        logger.warning("Snippet financial extraction failed for %s: %s", entity, exc)
        return None


def _entities_missing_financials(
    required_entities: list[str], financial_history: list
) -> list[str]:
    """Required entities lacking a usable revenue+net-income annual series."""
    have: set[str] = set()
    for item in financial_history or []:
        if not isinstance(item, dict):
            continue
        revenue = (item.get("revenue", {}) or {}).get("values", [])
        income = (item.get("net_income", {}) or {}).get("values", [])
        if len(revenue or []) >= 2 and len(income or []) >= 2:
            name = str(item.get("entity", "")).strip()
            if name:
                have.add(name.lower())
    return [
        entity for entity in required_entities or []
        if str(entity).strip().lower() not in have
    ]


def _entities_missing_price_history(
    required_entities: list[str], price_history: list
) -> list[str]:
    """Required entities lacking a usable dated price series (generic)."""
    have: set[str] = set()
    for item in price_history or []:
        if not isinstance(item, dict):
            continue
        values = list(item.get("values") or [])
        labels = list(item.get("labels") or [])
        if len(values) >= 2 and len(labels) >= 2:
            name = str(item.get("entity", "")).strip()
            if name:
                have.add(name.lower())
    return [
        entity for entity in required_entities or []
        if str(entity).strip().lower() not in have
    ]


def missing_evidence_requirements(
    entities: list[str],
    metrics: list[str],
    price_history: list,
    financial_history: list,
) -> list[dict]:
    """Generic missing-requirement list (entities x metrics x data type).

    Never includes already-validated cells: only genuinely missing
    requirements are returned for targeted recovery (P0#4).
    """
    try:
        from app.services.data.canonical import derive_evidence_requirements
    except Exception:
        return []
    reqs = derive_evidence_requirements(entities or [], metrics or [], None)
    price_have = {
        str(item.get("entity", "")).strip().lower()
        for item in (price_history or [])
        if isinstance(item, dict) and len(list(item.get("values") or [])) >= 2
    }
    fin_rev_have = set()
    fin_inc_have = set()
    for item in financial_history or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("entity", "")).strip().lower()
        if len(list((item.get("revenue", {}) or {}).get("values", []) or [])) >= 2:
            fin_rev_have.add(name)
        if len(list((item.get("net_income", {}) or {}).get("values", []) or [])) >= 2:
            fin_inc_have.add(name)
    missing: list[dict] = []
    for req in reqs:
        key = req.entity.strip().lower()
        if req.data_type == "market_history":
            if key not in price_have:
                missing.append({"entity": req.entity, "metric": req.metric, "data_type": req.data_type})
        elif req.data_type == "financial_history":
            if req.metric == "revenue_growth" and key not in fin_rev_have:
                missing.append({"entity": req.entity, "metric": req.metric, "data_type": req.data_type})
            elif req.metric == "profitability" and key not in fin_inc_have:
                missing.append({"entity": req.entity, "metric": req.metric, "data_type": req.data_type})
            elif req.metric not in ("revenue_growth", "profitability") and key not in (fin_rev_have & fin_inc_have):
                missing.append({"entity": req.entity, "metric": req.metric, "data_type": req.data_type})
        else:
            # research_figures: snippet recovery handled by the caller via
            # targeted snippet queries (no structured channel to check).
            missing.append({"entity": req.entity, "metric": req.metric, "data_type": req.data_type})
    return missing


async def _research_missing_financials(
    client: httpx.AsyncClient,
    settings,
    missing_entities: list[str],
    history_years: int,
    time_sensitive: bool,
) -> tuple[list[str], list[dict], list[dict]]:
    """Second-pass research for companies the Yahoo pass left uncovered.

    Runs one targeted snippet query per missing company and extracts
    annual revenue / net-income series deterministically. Returns
    (texts, payloads, sources). Bounded, best-effort, never raises.
    """
    texts: list[str] = []
    payloads: list[dict] = []
    sources: list[dict] = []
    for entity in (missing_entities or [])[:MAX_FINANCIAL_RESEARCH_ENTITIES]:
        try:
            query_item = (
                f"{entity} annual revenue net income fiscal year "
                f"last {history_years} years"
            )
            triples = await _snippets_for_query(
                client, query_item, settings, time_sensitive
            )
            extracted = _extract_financials_from_snippets(
                entity, triples, years=history_years
            )
            if extracted is None:
                logger.info(
                    "Second-pass financial research found no usable series for %s.",
                    entity,
                )
                continue
            text, payload, source = extracted
            try:
                from app.services.data.comparison import symbol_for_entity as _sym
                payload["symbol"] = _sym(entity) or payload.get("symbol", "")
            except Exception:
                pass
            texts.append(text)
            payloads.append(payload)
            sources.append(source)
        except Exception as exc:
            logger.warning(
                "Second-pass financial research failed for %s: %s", entity, exc
            )
            continue
    return texts, payloads, sources


async def _snippets_for_query(
    client: httpx.AsyncClient,
    query_item: str,
    settings,
    time_sensitive: bool,
) -> list[tuple]:
    """Run snippet providers concurrently and merge (independent corroboration).

    Tavily (when keyed) + Firecrawl (when keyed) run together; either may fail
    without taking the other down. This is what unlocks provider_count >= 2
    downstream.
    """
    tasks = []
    if settings.WEB_SEARCH_API_KEY:
        tasks.append(_tavily_search(client, query_item, settings, time_sensitive))
    if getattr(settings, "FIRECRAWL_API_KEY", None):
        tasks.append(_firecrawl_search(client, query_item, settings, time_sensitive))
    results = await asyncio.gather(
        *(asyncio.wait_for(task, timeout=8) for task in tasks), return_exceptions=True
    )
    merged: list[tuple] = []
    for result in results:
        if isinstance(result, Exception):
            logger.warning(
                "Snippet search failed for %r: %s", query_item, result
            )
            continue
        merged.extend(result or [])
    return merged


async def search_web(
    query: Union[str, list[str]],
    company_name: Optional[str] = None,
    prior_clarification: Optional[str] = None,
    planned_tools: Optional[Union[list[str], asyncio.Task[list[str]]]] = None,
    prior_query: Optional[str] = None,
    *,
    user_id: Optional[str] = None,
    thread_id: Optional[str] = None,
    timeframe_label: Optional[str] = None,
    evidence_class: Optional[str] = None,
    provider_version: Optional[str] = None,
    revenue_request=None,
) -> WebSearchResult:
    """Return current search snippets for the LLM, never raising to /chat.

    Accepts the raw chat message (reframed internally) or pre-framed queries.
    Repeat queries hit the TTL cache (specs/07 FR5) instead of re-scraping.
    `planned_tools` is the judge's routing verdict (catalog keys): a non-empty
    valid plan dispatches exactly those adapters; None or an empty/invalid
    plan falls back to the deterministic intent predicates - the planner is
    advisory and can never narrow an answer by failing.
    """
    settings = get_settings()
    # Fresh per-request Firecrawl call counter (shared by every fan-out task).
    _firecrawl_request_state.set({"calls": 0})
    time_sensitive = False
    if isinstance(query, str):
        framed = await rewrite_search_queries(
            query,
            prior_clarification=prior_clarification,
            prior_query=prior_query,
            company_name=company_name,
        )
        search_queries = framed["queries"][:MAX_SEARCH_QUERIES]
        # Entity-complete routing: the LLM rewriter may drop a company
        # (seen live: "Tesla, BYD, and Toyota" -> only Tesla + BYD
        # researched). Union its entities with the deterministic
        # decomposition so no named company silently disappears from the
        # research stage. Order: LLM first, then deterministic extras.
        entities = _union_entities(
            framed.get("entities", []), query
        )[:MAX_MARKET_ENTITIES]
        time_sensitive = bool(
            framed.get("time_sensitive", False)
            or is_time_sensitive_query(query)
        )
        raw_text = query
    else:
        search_queries = [item for item in query if str(item).strip()][
            :MAX_SEARCH_QUERIES
        ] or [""]
        entities = []
        raw_text = " ".join(search_queries)
        time_sensitive = is_time_sensitive_query(raw_text)

    # The planner is already running. Rewriting needs only the user input,
    # so join the plan here, before cache lookup and tool selection.
    if isinstance(planned_tools, asyncio.Task):
        planned_tools = await planned_tools

    from app.services.annual_ranking import ranking_window
    from app.services.leaderboards import TESTS, leaderboard_request, select_boards
    boards = leaderboard_request(raw_text)
    if revenue_request:
        time_sensitive = False  # Historical tables are excluded from news-only searches.
    if boards:
        search_queries = [f"{test} {skill.lower()} benchmark leaderboard model scores table"
                          for skill, test in TESTS.items()]
        entities = []
        time_sensitive = False  # news search excludes the leaderboard pages
    ranking = ranking_window(raw_text)
    if ranking:
        from datetime import date as calendar_date
        end = calendar_date.today().year
        years = " ".join(str(y) for y in range(end - ranking[1], end))
        search_queries = [f"AI segment revenue by company {years} annual revenue comparison table",
                          *search_queries][:MAX_SEARCH_QUERIES]
        # A sector label such as AI is not the ticker of a requested company.
        entities = []
    period = earnings_period(raw_text)
    if period:
        # Keep the exact reporting period and segment in the first provider
        # query. The rewriter sometimes drops the year or asks for latest news.
        quarter, year = period
        terms = re.sub(r"\bq[1-4]\s*[-, ]?\s*(?:19|20)\d{2}\b", "", raw_text, flags=re.I)
        terms = re.sub(r"\b(?:what|were|was|the|and|in|for|cite|use|earnings|release|their)\b|[?.]", " ", terms, flags=re.I)
        anchored = " ".join(f"{terms} {quarter} {year} earnings release".split())
        search_queries = [anchored, *[q for q in search_queries if year in q and q != anchored]][:MAX_SEARCH_QUERIES]
        time_sensitive = False

    # Freshness and publication type are independent. A current release,
    # policy or statistic may live on a page published months ago.
    news_only = bool(time_sensitive and re.search(
        r"\b(news|headlines|breaking|newsworthy|this week|today.s updates)\b", raw_text, re.I
    ))
    today = datetime.now(timezone.utc).date()
    news_start = _news_window(raw_text, today) if news_only else None
    if time_sensitive and not evidence_class:
        evidence_class = "news" if news_only else "intraday"
    if isinstance(query, str) and not (period or ranking or boards):
        domains = requested_domains(query)
        if not domains and re.search(r"\b(?:10-[kq]|annual report|quarterly report|sec filing)\b", query, re.I):
            # Include the regulator alongside general results, which still
            # cover non-US issuers and publishers outside EDGAR.
            domains = ["sec.gov"]
        if domains:
            # Preserve explicit publisher constraints even when the rewriter drops them.
            terms = re.sub(r"\bsite:\S+", "", search_queries[0], flags=re.I) if search_queries else query
            search_queries = list(dict.fromkeys(
                [f"site:{host} {terms.strip()}" for host in domains[:2]] + search_queries
            ))[:MAX_SEARCH_QUERIES]

    # Repeat-query cache: same framed evidence reused within TTL for latency,
    # cost, and answer consistency.
    cache_key: Optional[str] = None
    try:
        from app.services.web_search_cache import (
            ttl_for_evidence_class,
            get_cached_result,
            make_cache_key,
            set_cached_result,
        )

        # Timeframe-aware identity: same entities with a different
        # window (5Y vs 3Y) must never share evidence.
        _tf_label = timeframe_label
        if not _tf_label:
            try:
                from app.services.data.comparison import parse_time_range as _ptr

                _tf_label = (_ptr(raw_text or "").label or "")
            except Exception:
                _tf_label = ""
        # Public web evidence is shareable: the key already encodes the framed
        # queries, so scoping it to user/thread only made every new thread
        # re-pay for an identical search (WEB_SEARCH_CACHE_SHARED=false restores).
        _share_cache = bool(getattr(settings, "WEB_SEARCH_CACHE_SHARED", True))
        cache_key = make_cache_key(
            search_queries, entities, company_name, time_sensitive,
            planned_tools=planned_tools,
            user_id=None if _share_cache else user_id,
            thread_id=None if _share_cache else thread_id,
            timeframe_label=_tf_label,
            evidence_class=evidence_class,
            provider_version=provider_version,
        )
        if news_start:
            cache_key += f":{news_start}:{today}"
        cached = await get_cached_result(cache_key)
        try:
            from app.services.web_search_cache import (
                is_cached_payload_valid as _valid,
            )

            if cached and not _valid(cached):
                logger.info("Web-search cache entry stale schema; refetching.")
                cached = None
        except Exception:
            pass
        if cached:
            cost_ledger.set_flag("web_cache", "hit")
            logger.info("Web-search cache hit.")
            return WebSearchResult(
                context=list(cached.get("context", [])),
                sources=list(cached.get("sources", [])),
                market_data=list(cached.get("market_data", [])),
                fundamentals=list(cached.get("fundamentals", [])),
                macro_data=list(cached.get("macro_data", [])),
                price_history=list(cached.get("price_history", [])),
                financial_history=list(cached.get("financial_history", [])),
                research_notes=list(cached.get("research_notes", [])),
                macro_note=str(cached.get("macro_note", "") or ""),
            )
    except Exception as exc:
        logger.warning("Web-search cache lookup failed: %s", exc)
        cache_key = None

    cost_ledger.set_flag("web_cache", "miss" if cache_key else "off")
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=True) as client:
            market_texts: list[str] = []
            market_data: list[dict[str, object]] = []
            market_sources: list[dict] = []
            fundamentals: list[dict] = []
            fundamentals_texts: list[str] = []
            fundamentals_sources: list[dict] = []
            macro_texts: list[str] = []
            macro_data: list[dict[str, object]] = []
            macro_sources: list[dict] = []
            price_history: list[dict[str, object]] = []
            price_history_texts: list[str] = []
            price_history_sources: list[dict] = []
            financial_history: list[dict[str, Any]] = []
            financial_history_texts: list[str] = []
            financial_history_sources: list[dict] = []
            macro_note = ""

            query_text = query if isinstance(query, str) else raw_text
            # Tool routing: the canonical ResearchPlan is authoritative.
            # The judge's plan is advisory: resolve_tool_plan() keeps every
            # valid LLM recommendation but unions the deterministic
            # requirements back in, so the LLM may ADD tools but can never
            # silently REMOVE one (e.g. proposing only ["market_history"]
            # for a query that also needs financial_history). Planner
            # abstain/unknown (None) falls back to the deterministic intent
            # predicates below -- a planning failure can never take evidence
            # away.
            planned: Optional[list[str]] = None
            if planned_tools:
                cleaned = [
                    tool for tool in dict.fromkeys(
                        str(item or "").strip().lower() for item in planned_tools
                    )
                    if tool in TOOL_CATALOG
                ]
                try:
                    from app.services.data.comparison import (
                        resolve_tool_plan as _resolve_tool_plan,
                    )
                    resolved = _resolve_tool_plan(cleaned, query_text or "")
                except Exception as exc:
                    logger.warning("Canonical tool-plan resolve failed: %s", exc)
                    resolved = cleaned
                planned = resolved or None
                if planned is not None:
                    if set(planned) != set(cleaned):
                        logger.info(
                            "Canonical plan enforced tools: LLM=%s resolved=%s",
                            cleaned, planned,
                        )
                    else:
                        logger.info("Judge-planned tools: %s", planned)
            history_years = requested_history_years(query_text or "") or 3
            is_historical_request = wants_historical(query_text or "")
            try:
                # Normalized time range (Phase 7): explicit calendar ranges
                # ("2022 to 2025") carry no relative marker, so the regexes
                # above miss them. The structural parse covers both forms
                # and every downstream stage uses it.
                from app.services.data.comparison import (
                    parse_time_range as _parse_time_range,
                )
                _time_range = _parse_time_range(query_text or "")
                if _time_range.years:
                    history_years = max(1, min(int(_time_range.years), 10))
                if _time_range.years and _time_range.years >= 2:
                    is_historical_request = True
            except Exception as exc:
                logger.warning("Time-range normalize failed: %s", exc)
            # Planner-can-add-never-remove (resolve_tool_plan contract): a
            # valid-but-narrow LLM plan (seen live: ["fundamentals"] for a
            # revenue question) must not silently drop deterministically
            # required tools. Union them back in; an empty/invalid plan means
            # "no opinion" and falls through to the predicates below.
            if planned is not None:
                try:
                    from app.services.data.comparison import (
                        resolve_tool_plan as _resolve_plan,
                    )

                    _resolved = _resolve_plan(planned, query_text or raw_text)
                    planned = _resolved or None
                except Exception as exc:
                    logger.warning(
                        "Tool-plan resolve failed, using raw plan: %s", exc
                    )
            if planned is not None:
                wants_market = bool(entities and "market" in planned)
                wants_fundamentals = bool(entities and "fundamentals" in planned)
                wants_market_history = bool(entities and "market_history" in planned)
                wants_financial_history = bool(
                    entities and "financial_history" in planned
                )
                wants_wiki = bool(entities and "wikipedia" in planned)
                wants_macro = "macro" in planned
                wants_snippets = "snippets" in planned
                wants_extract = "extract" in planned
                fred_targets = (
                    _detect_fred_series(query_text or "") if wants_macro else []
                )
            else:
                has_market_intent = bool(
                    re.search(MARKET_INTENT_RE, query_text or "", re.IGNORECASE)
                )
                has_fundamentals_intent = bool(
                    FUNDAMENTALS_INTENT_RE.search(query_text or "")
                )
                if not entities and (has_market_intent or has_fundamentals_intent):
                    # Rewrite outage/parse failure must not silently disable
                    # structured evidence: recover candidates deterministically.
                    # Yahoo symbol search validates each downstream.
                    entities = _fallback_entities_from_text(query_text or "")[
                        :MAX_MARKET_ENTITIES
                    ]
                    if entities:
                        logger.info(
                            "Entity fallback recovered candidates: %s", entities
                        )
                # Historical requests need the multi-year adapters INSTEAD of
                # the 1-month snapshot for prices (the snapshot can never
                # satisfy "last N years"). Snapshot fundamentals are still
                # fetched for scale context, but downstream must never treat
                # them as historical growth evidence.
                wants_market_history = bool(
                    entities and is_historical_request and has_market_intent
                )
                wants_financial_history = bool(
                    entities and is_historical_request and has_fundamentals_intent
                )
                wants_market = bool(
                    entities and has_market_intent and not wants_market_history
                )
                wants_fundamentals = bool(entities and has_fundamentals_intent)
                wants_wiki = bool(entities)
                wants_macro = True
                wants_snippets = True
                wants_extract = True
                fred_targets = _detect_fred_series(query_text or "")
                # Deterministic backstop on the fallback path too: the
                # canonical plan's required tools can never be off, even
                # when intent regexes miss (e.g. "profitability" phrasing
                # variants). History always wins over the snapshot for the
                # same evidence kind.
                try:
                    from app.services.data.comparison import (
                        required_tools_for_query as _required_tools,
                    )
                    for _tool in _required_tools(query_text or ""):
                        if _tool == "market_history" and entities:
                            wants_market_history = True
                            wants_market = False
                        elif _tool == "financial_history" and entities:
                            wants_financial_history = True
                        elif _tool == "market" and entities and not wants_market_history:
                            wants_market = True
                        elif _tool == "fundamentals" and entities:
                            wants_fundamentals = True
                        elif _tool == "snippets":
                            wants_snippets = True
                except Exception as exc:
                    logger.warning("Required-tools backstop failed: %s", exc)

            if news_only:
                wants_snippets = True
                wants_wiki = False
            if wants_wiki and not (wants_market or wants_fundamentals or wants_market_history
                                   or wants_financial_history or fred_targets):
                # Entity summaries alone cannot resolve specific factual questions.
                wants_snippets = True
            if ranking:
                entities = []
                wants_snippets = wants_extract = True
            if boards or revenue_request:
                entities = []
                wants_market_history = wants_financial_history = False
            if period or ranking or boards or revenue_request:
                # Current stock snapshots cannot answer archived release questions.
                wants_snippets = True
                wants_wiki = wants_market = wants_fundamentals = False

            # Entity typing gate (classification before routing): financial
            # entities plus UNKNOWN names (symbol search is their ground-truth
            # typing step; None skips with a reason) enter market adapters.
            # Known non-financial types (concepts, categories, industries,
            # products, geographies, private companies) resolve via
            # snippets/wikipedia/macro only -- never Yahoo.
            try:
                from app.services.data.comparison import (
                    market_candidate_entities as _candidates,
                )

                _market_entities = _candidates(entities or [])
                _skipped = [e for e in (entities or []) if e not in _market_entities]
                if _skipped:
                    logger.info(
                        "Entity typing: non-financial entities skip market "
                        "adapters: %s (financial: %s).",
                        _skipped, _market_entities,
                    )
            except Exception as exc:
                logger.warning("Entity typing failed, using all entities: %s", exc)
                _market_entities = list(entities or [])

            async def market_jobs(entity):
                symbol = await _resolve_symbol(client, entity)
                if not symbol:
                    return []
                jobs = []
                if wants_market:
                    jobs.append(_fetch_market_series(client, entity, symbol))
                if wants_fundamentals:
                    jobs.append(_fetch_fundamentals(client, entity, symbol))
                if wants_market_history:
                    jobs.append(
                        _fetch_market_history(
                            client, entity, symbol, years=history_years
                        )
                    )
                if wants_financial_history:
                    jobs.append(
                        _fetch_financial_history(
                            client, entity, symbol, years=history_years
                        )
                    )
                return await asyncio.gather(*jobs, return_exceptions=True)

            # Limit the whole symbol lookup plus adapters, in parallel across
            # the bounded entity set. Keep results in the original entity order.
            market_coros = [
                asyncio.wait_for(market_jobs(entity), timeout=12)
                for entity in _market_entities
                if wants_market or wants_fundamentals or wants_market_history or wants_financial_history
            ]
            fred_coros = [
                _fetch_fred_series(client, label, series_id, settings)
                for label, series_id in fred_targets
            ]
            snippet_coros = (
                [
                    _snippets_for_query(client, item, settings, news_only)
                    for item in search_queries
                    if item
                ]
                if wants_snippets
                else []
            )
            # Wikipedia grounds every named entity (who/what is X,
            # competitors, industries) from a canonical structured source
            # instead of burning snippet calls on it. Entity-driven, no new
            # intent regex: cheap, free, and concurrent with everything else.
            wiki_coros = (
                [
                    _fetch_wikipedia(client, entity)
                    for entity in entities[:MAX_WIKI_ENTITIES]
                ]
                if wants_wiki
                else []
            )
            # Tavily Extract reads one URL mentioned verbatim in the query
            # in full (follow-ups clearly about a cited article). URL-gated
            # so it never fires - or spends credits - unprompted.
            extract_urls = (
                _find_urls(query_text or "")
                if settings.WEB_SEARCH_API_KEY and wants_extract
                else []
            )
            extract_coros = [
                _tavily_extract(client, url, query_text or "", settings)
                for url in extract_urls
            ]
            market_results, fred_results, fanout = await asyncio.gather(
                asyncio.gather(*market_coros, return_exceptions=True),
                asyncio.gather(*fred_coros, return_exceptions=True),
                asyncio.gather(*(snippet_coros + wiki_coros + extract_coros), return_exceptions=True),
            )
            for fetched_all in market_results:
                if isinstance(fetched_all, Exception):
                    logger.warning("Market adapter unavailable: %s", type(fetched_all).__name__)
                    continue
                for fetched in fetched_all:
                    if isinstance(fetched, Exception) or fetched is None:
                        continue
                    text, payload, source = fetched
                    if not isinstance(payload, dict):
                        continue
                    if "market_cap" in payload:
                        fundamentals_texts.append(text)
                        fundamentals.append(payload)
                        fundamentals_sources.append(source)
                    elif payload.get("is_historical") and (
                        "net_income" in payload or "revenue" in payload
                    ):
                        financial_history_texts.append(text)
                        financial_history.append(payload)
                        financial_history_sources.append(source)
                    elif payload.get("is_historical"):
                        price_history_texts.append(text)
                        price_history.append(payload)
                        price_history_sources.append(source)
                    else:
                        market_texts.append(text)
                        market_data.append(payload)
                        market_sources.append(source)

            for fetched in fred_results:
                if isinstance(fetched, Exception) or fetched is None:
                    continue
                text, series, source = fetched
                macro_texts.append(text)
                macro_data.append(series)
                macro_sources.append(source)

            # Honest-gap disclosure (P4): macro wanted but nothing fetched.
            macro_note = _macro_gap_note(
                query_text or "", fred_targets, macro_data, settings
            )

            snippet_lists = fanout[: len(snippet_coros)]
            knowledge_texts: list[str] = []
            knowledge_sources: list[dict] = []
            for fetched in fanout[len(snippet_coros):]:
                if isinstance(fetched, Exception) or fetched is None:
                    continue
                text, source = fetched
                knowledge_texts.append(text)
                knowledge_sources.append(source)
            snippet_triples: list[tuple] = []
            for result in snippet_lists:
                if isinstance(result, Exception):
                    logger.warning("Snippet fan-out failed: %s", result)
                    continue
                snippet_triples.extend(result or [])

            # Merge across queries, deduped by normalized text. Tuples keep
            # context[i] <-> sources[i] aligned 1:1, so citation [n] always
            # resolves to a listed source (URL or provider-only).
            seen_texts: set[str] = set()
            seen_urls: set[str] = set()
            merged_texts: list[str] = []
            merged_sources: list[dict] = []
            for raw_triple in snippet_triples:
                text, url, provider, published_date, score = _coerce_triple(
                    raw_triple
                )
                if news_only and url and not _news_article(url, raw_text):
                    continue
                if news_only and published_date and published_date > today.isoformat():
                    continue
                if news_start and not (news_start.isoformat() <= (published_date or "") <= today.isoformat()):
                    continue
                if (period or ranking or boards or revenue_request) and not url:
                    continue
                text_key = " ".join(text.lower().split())
                if not text_key or text_key in seen_texts:
                    continue
                if url and _page_identity(url) in seen_urls:
                    continue
                seen_texts.add(text_key)
                if url:
                    seen_urls.add(_page_identity(url))
                merged_texts.append(text)
                source_entry: dict[str, Any] = {
                    "title": _source_title(text),
                    "url": url,
                    "provider": provider,
                }
                if published_date:
                    source_entry["published_date"] = published_date
                if score is not None:
                    try:
                        source_entry["score"] = float(score)
                    except (TypeError, ValueError):
                        pass
                merged_sources.append(source_entry)
            # Recommendation deep-read: list/ranking/comparison questions
            # need page bodies (book titles, models, specs live past the
            # excerpt). Fetch full content for the top few http URLs and
            # prepend it, keeping context/sources 1:1 aligned (superseded
            # excerpts for the same URLs are dropped). Keyed Tavily only;
            # failures fall back to excerpts silently.
            if not boards and not revenue_request and settings.WEB_SEARCH_API_KEY and wants_recommendation_extract(
                query_text or ""
            ):
                deep_urls: list[str] = []
                try:
                    deep_cap = int(
                        getattr(settings, "MAX_DEEP_READ_URLS", None)
                        or _RECOMMENDATION_EXTRACT_URLS
                    )
                except (TypeError, ValueError):
                    deep_cap = _RECOMMENDATION_EXTRACT_URLS
                for source in merged_sources:
                    url = str(source.get("url", "") or "")
                    if url.startswith("http") and url not in deep_urls:
                        deep_urls.append(url)
                    if len(deep_urls) >= deep_cap:
                        break
                if deep_urls:
                    try:
                        deep_results = await asyncio.gather(
                            *(
                                _tavily_extract(client, url, query_text or "", settings)
                                for url in deep_urls
                            ),
                            return_exceptions=True,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Recommendation extract fan-out failed: %s", exc
                        )
                        deep_results = []
                    deep_texts: list[str] = []
                    deep_sources: list[dict] = []
                    deep_done: set[str] = set()
                    for url, fetched in zip(deep_urls, deep_results):
                        if isinstance(fetched, Exception) or not fetched:
                            continue
                        text, source = fetched
                        deep_texts.append(text)
                        entry = dict(source)
                        entry["title"] = _source_title(
                            source.get("title", "") or url
                        )
                        deep_sources.append(entry)
                        deep_done.add(url)
                    if deep_texts:
                        merged_texts = deep_texts + [
                            text
                            for text, source in zip(merged_texts, merged_sources)
                            if source.get("url") not in deep_done
                        ]
                        merged_sources = deep_sources + [
                            source
                            for source in merged_sources
                            if source.get("url") not in deep_done
                        ]
            # Second-pass research: a historical comparison that still
            # lacks annual financials for a required company must keep
            # researching (targeted per-company web queries) -- never stop
            # with 2 of 3 companies and never ask the user to supply
            # public statistics.
            research_notes: list[str] = []
            try:
                from app.services.data.comparison import (
                    detect_metrics as _detect_metrics,
                )
                _metrics = _detect_metrics(query_text or "")
                _needs_revenue = "revenue_growth" in _metrics
                _needs_profit = "profitability" in _metrics
            except Exception:
                _needs_revenue, _needs_profit = False, False
            if (
                is_historical_request
                and entities
                and (_needs_revenue or _needs_profit)
            ):
                missing = _entities_missing_financials(entities, financial_history)
                if missing:
                    research_notes.append(
                        f"Required financial evidence missing for "
                        f"{missing}; running targeted web research."
                    )
                    extra_texts, extra_payloads, extra_sources = (
                        await _research_missing_financials(
                            client, settings, missing,
                            history_years, False,
                        )
                    )
                    for text, payload, source in zip(
                        extra_texts, extra_payloads, extra_sources
                    ):
                        financial_history_texts.append(text)
                        financial_history.append(payload)
                        financial_history_sources.append(source)
                    # Generic targeted recovery (P0#4): missing price history
                    # gets one targeted Yahoo retry per missing entity (never
                    # a full refetch of validated series); remaining missing
                    # research-figure requirements get targeted snippet
                    # queries. Validated evidence is never re-retrieved.
                    try:
                        _needs_stock = "stock_performance" in _metrics
                    except Exception:
                        _needs_stock = False
                    if _needs_stock:
                        _missing_price = _entities_missing_price_history(
                            entities, price_history
                        )
                        for _entity in (_missing_price or [])[:4]:
                            try:
                                _symbol = await _resolve_symbol(client, _entity)
                                if not _symbol:
                                    continue
                                _fetched = await _fetch_market_history(
                                    client, _entity, _symbol, years=history_years
                                )
                                if _fetched and isinstance(_fetched[1], dict):
                                    _text, _payload, _source = _fetched
                                    price_history_texts.append(_text)
                                    price_history.append(_payload)
                                    price_history_sources.append(_source)
                            except Exception as _exc:
                                logger.warning(
                                    "Targeted price-history retry failed for %s: %s",
                                    _entity, _exc,
                                )
                                continue
                        if _missing_price:
                            research_notes.append(
                                f"Targeted price-history recovery attempted for "
                                f"{_missing_price}."
                            )
                    still_missing = _entities_missing_financials(
                        entities, financial_history
                    )
                    if still_missing:
                        research_notes.append(
                            f"Annual revenue/net-income history unavailable for "
                            f"{still_missing} from Yahoo Finance and web "
                            f"research; comparison must state this explicitly."
                        )
                    else:
                        research_notes.append(
                            "Second-pass web research completed annual "
                            "financials for all required companies."
                        )
            # Total-failure recovery: the planned dispatch ran only
            # structured adapters (e.g. a fundamentals-only plan) and every
            # one of them came back empty (seen live: Yahoo 429 with zero
            # snippets fetched, so a public revenue figure answered
            # nothing). Snippets are the resilient general path, so fetch
            # them as a bounded fallback -- only on total failure, never
            # on the happy path (no extra provider cost when structured
            # evidence works; no refetch when snippets already ran).
            if (
                not wants_snippets
                and not merged_texts
                and not market_texts
                and not fundamentals_texts
                and not macro_texts
                and not price_history_texts
                and not financial_history_texts
                and not knowledge_texts
            ):
                _recovery_queries = [
                    item for item in search_queries if str(item or "").strip()
                ]
                if _recovery_queries:
                    logger.info(
                        "Snippet recovery pass: planned adapters returned "
                        "no evidence; fetching snippets as fallback."
                    )
                    try:
                        _recovery_lists = await asyncio.gather(
                            *(
                                _snippets_for_query(
                                    client, item, settings, news_only
                                )
                                for item in _recovery_queries
                            ),
                            return_exceptions=True,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Snippet recovery fan-out failed: %s", exc
                        )
                        _recovery_lists = []
                    for _result in _recovery_lists:
                        if isinstance(_result, Exception):
                            logger.warning(
                                "Snippet recovery failed: %s", _result
                            )
                            continue
                        for _raw in _result or []:
                            _text, _url, _provider, _pub, _score = (
                                _coerce_triple(_raw)
                            )
                            _key = " ".join(_text.lower().split())
                            if not _key or _key in seen_texts:
                                continue
                            if _url and _page_identity(_url) in seen_urls:
                                continue
                            seen_texts.add(_key)
                            if _url:
                                seen_urls.add(_page_identity(_url))
                            merged_texts.append(_text)
                            _entry: dict[str, Any] = {
                                "title": _source_title(_text),
                                "url": _url,
                                "provider": _provider,
                            }
                            if _pub:
                                _entry["published_date"] = _pub
                            if _score is not None:
                                try:
                                    _entry["score"] = float(_score)
                                except (TypeError, ValueError):
                                    pass
                            merged_sources.append(_entry)
                    if merged_texts:
                        research_notes.append(
                            "Planned evidence providers returned nothing, "
                            "so this answer falls back to web-snippet "
                            "evidence."
                        )
                    else:
                        # Recovery ran and the snippet providers are dead too
                        # (missing/invalid Tavily or Firecrawl key, or both
                        # APIs unreachable from this host): say so in the trace
                        # instead of a silent empty pool, so the honest 0.0
                        # fallback is diagnosable from thinking alone.
                        research_notes.append(
                            "All evidence providers failed (structured "
                            "adapters empty; snippet recovery found "
                            "nothing -- check Tavily/Firecrawl keys and "
                            "Yahoo reachability from this host)."
                        )
            # Whole-pool budgeting: structured evidence (small, high-signal:
            # market/fundamentals/macro/history/Wikipedia) is deduped as
            # (text, source) PAIRS so context[i] <-> sources[i] stays aligned,
            # placed first, then the ranked snippet pool. One greedy fit
            # guarantees the TOTAL stays within MAX_EVIDENCE_CONTEXT_CHARS.
            structured_pairs: list[tuple[str, dict]] = []
            _seen_structured: set[str] = set()
            for _text, _source in zip(
                market_texts + fundamentals_texts + macro_texts
                + price_history_texts + financial_history_texts
                + knowledge_texts,
                market_sources + fundamentals_sources + macro_sources
                + price_history_sources + financial_history_sources
                + knowledge_sources,
            ):
                _key = " ".join((_text or "").lower().split())
                if _key and _key not in _seen_structured:
                    _seen_structured.add(_key)
                    structured_pairs.append((_text, _source))
            ranked_texts, ranked_sources = rank_snippet_pairs(
                merged_texts, merged_sources, query_text or ""
            )
            if revenue_request:
                selected = revenue_request.select(ranked_texts, ranked_sources)
                keep = list(dict.fromkeys(i for i, _ in selected.values()))
                ranked_texts = [ranked_texts[i] for i in keep]
                ranked_sources = [ranked_sources[i] for i in keep]
            if boards:
                chosen = select_boards(ranked_texts, ranked_sources, boards)
                indices = list(dict.fromkeys(item[1] for item in chosen.values()))
                if indices:
                    ranked_texts = [ranked_texts[i] for i in indices]
                    ranked_sources = [ranked_sources[i] for i in indices]
            pooled_texts = [text for text, _source in structured_pairs] + list(
                ranked_texts
            )
            pooled_sources = [source for _text, source in structured_pairs] + list(
                ranked_sources
            )
            budget_texts, budget_sources, dropped = fit_pairs_to_budget(
                pooled_texts, pooled_sources,
                min(6000, settings.MAX_EVIDENCE_CONTEXT_CHARS) if period else settings.MAX_EVIDENCE_CONTEXT_CHARS
            )
            if dropped:
                research_notes.append(
                    f"Trimmed {dropped} lower-relevance web result(s) to stay within "
                    "the evidence budget; the highest-relevance/most-recent results "
                    "were kept."
                )

            context = budget_texts
            sources = budget_sources
            result = WebSearchResult(
                context,
                sources,
                market_data,
                fundamentals,
                macro_data,
                price_history,
                financial_history,
                research_notes,
                macro_note,
            )
            retrieved = datetime.now(timezone.utc).isoformat()
            result.sources = [{**source, "retrieved_at": retrieved} for source in result.sources]
            if cache_key:
                # Never cache a totally empty result: one provider outage
                # would otherwise poison the key for the full TTL and every
                # repeat query would fail without even trying.
                _has_evidence = bool(
                    budget_texts or budget_sources or market_data
                    or fundamentals or macro_data or price_history
                    or financial_history
                )
                if not _has_evidence:
                    logger.info(
                        "Web-search result empty; skipping cache store."
                    )
                else:
                    try:
                        await set_cached_result(
                            cache_key,
                            {
                                "context": result.context,
                                "sources": result.sources,
                                "market_data": result.market_data,
                                "fundamentals": result.fundamentals,
                                "macro_data": result.macro_data,
                                "price_history": result.price_history,
                                "financial_history": result.financial_history,
                                "research_notes": result.research_notes,
                                "macro_note": result.macro_note,
                            },
                            ttl_seconds=min(settings.WEB_SEARCH_CACHE_TTL_SECONDS,
                                            ttl_for_evidence_class(evidence_class)) if evidence_class else None,
                        )
                    except Exception as exc:
                        logger.warning("Web-search cache store failed: %s", exc)
            return result
    except Exception as exc:
        logger.warning("Live web search failed: %s", exc)
        return WebSearchResult([], [], [])
