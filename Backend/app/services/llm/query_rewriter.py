"""LLM query framing for live-web search (specs/07 support, generic).

The raw user query is a poor search query: it carries chat phrasing, glued-on
clarification answers ("query - option - option"), and no retrieval strategy.
This module reframes it into 1-4 clean search queries before any HTTP happens.

Generic by design: no per-topic rules live here. The only standing strategy is
source diversity - when the question seeks opinions, experiences, rankings, or
fast-moving facts, one variant targets community discussion (Reddit, X,
forums), because those surface what polished pages omit. Everything
topic-specific comes from the query itself.

Fails soft: any LLM/parse failure returns [raw_query] so search behaves exactly
as before the rewrite step existed.
"""
import json
import logging
import re
from typing import Any, List, Optional

from pydantic import BaseModel, Field

from app.services.llm.groq_service import _to_strict_schema, generate_response
from app.config import get_settings

logger = logging.getLogger(__name__)


class RewriteOutput(BaseModel):
    """Structured shape of the query-framing reply (1–4 search queries)."""

    queries: List[str] = Field(default_factory=list)
    entities: List[str] = Field(default_factory=list)
    time_sensitive: bool = False


# Strict-schema payload for the rewriter, built once (Groq constrained
# decoding — see judge.py for fallback behavior).
_REWRITE_STRICT_SCHEMA = _to_strict_schema(RewriteOutput)

# Time-sensitive intent: the model has no recency signal without this, so
# "latest/current/this week" queries need a short cache lifetime. Only news requests need news search.
TIME_SENSITIVE_RE = re.compile(
    r"\b(latest|current|today|now|breaking|live|real[\s-]?time|update[sd]?|"
    r"recent|this\s+(week|month|year|quarter)|past\s+\d+\s+days?|"
    r"news|price right now)\b",
    re.IGNORECASE,
)


def is_time_sensitive_query(text: str) -> bool:
    """Deterministic recency gate (no LLM needed)."""
    return bool(text and TIME_SENSITIVE_RE.search(text))


# Explicit external-context request cues (specs/07 FR4). Deliberately a
# modest, generic phrase list -- not a topic/company whitelist. Any
# question can trigger this regardless of what it's about.
EXTERNAL_CONTEXT_RE = re.compile(
    r"\b(check the news|check live|search the web|look (this |it )?up online|"
    r"what'?s happening (in|with) the (news|market)|current market|"
    r"latest news on|what are people saying|check online|"
    r"compare (this|that|it) to the (news|market))\b",
    re.IGNORECASE,
)


def wants_external_context(text: str) -> bool:
    """Deterministic gate for specs/07 FR4: true when the raw query text
    is explicitly asking for live/external information, independent of
    the current source_scope selector."""
    return bool(text and EXTERNAL_CONTEXT_RE.search(text))


# Clarification-merge scaffolding ("original [clarification answer: X - Y -
# Z]") is meant for the LLM prompt, not a search engine. Sent verbatim, its
# brackets/colons read as bot/scraper traffic and pollute result matching, so
# every fallback path below (rewrite failure, malformed payload) must clean
# this before using raw text as a search query.
_CLARIFICATION_WRAPPER_RE = re.compile(
    r"\[clarification answer:\s*(.*?)\]\s*$", re.IGNORECASE | re.DOTALL
)


def _clean_fallback_query(text: str) -> str:
    """Unwrap (never delete) a trailing "[clarification answer: ...]"
    wrapper so the refinement the user actually picked isn't lost. The
    frontend prepends the original query when it joins selected options, so
    if the unwrapped inner text already starts with the outer original, the
    duplicate outer prefix is dropped rather than repeated."""
    text = text or ""
    match = _CLARIFICATION_WRAPPER_RE.search(text)
    if not match:
        return text.strip()
    outer = text[: match.start()].strip()
    inner = match.group(1).strip()
    if outer and inner.lower().startswith(outer.lower()):
        return inner
    if outer and inner:
        return f"{outer} {inner}".strip()
    return inner or outer or text.strip()

REWRITE_SYSTEM_PROMPT = """You frame web-search queries. You do NOT answer the user.

You receive a chat message (possibly with appended clarification answers joined
by " - ") and optional prior context. Extract what to search for and return
1-4 short search queries as JSON:

{"queries": ["primary query", "optional second angle"], "entities": ["named things"], "time_sensitive": false}

Rules (all generic, no topic special-casing):
- Strip chat phrasing ("can you tell me", "please", "show in chart form") and
  merge any appended clarification answers into the intent (they refine it).
- If one message contains unrelated subjects or asks for different metrics
  (for example a film's collection plus a person's biography), emit separate
  queries for each subject. Do not combine them into one search query.
- Keep named entities, numbers, comparisons, and time bounds verbatim.
- Expand to at most 4 queries only when genuinely different angles help
  (e.g. a general angle plus a discussion/experience angle).
- When the question seeks opinions, experiences, rankings, controversies, or
  fast-moving facts, make one variant target community discussion with a
  site: restriction (site:reddit.com, site:x.com, or site:indiehackers.com -
  pick at most one, whichever fits the question best).
- Set "time_sensitive" true when the question asks about recency ("latest",
  "current", "today", "this week/month", "news", "price right now", a year
  like 2025/2026) - false otherwise.
- Never invent entities, dates, or numbers not present in the message.
- Return ONLY the JSON object, no other text."""

MAX_REWRITE_QUERIES = 4


def _coerce_rewrite_payload(payload: Any, raw_query: str) -> dict:
    clean_query = _clean_fallback_query(raw_query)
    if not isinstance(payload, dict):
        return {
            "queries": [clean_query],
            "entities": [],
            "time_sensitive": is_time_sensitive_query(clean_query),
        }
    queries = payload.get("queries")
    if not isinstance(queries, list):
        queries = [clean_query]
    cleaned = [str(item).strip() for item in queries if str(item).strip()]
    entities = payload.get("entities")
    if not isinstance(entities, list):
        entities = []
    coerced_queries = cleaned[:MAX_REWRITE_QUERIES] or [clean_query]
    flag = payload.get("time_sensitive")
    if not isinstance(flag, bool):
        # Deterministic backstop: regex over the raw message + framed queries
        # so a model that omits the flag still gets recency routing.
        flag = is_time_sensitive_query(
            raw_query + " " + " ".join(coerced_queries)
        )
    return {
        "queries": coerced_queries,
        "entities": [str(item).strip() for item in entities if str(item).strip()],
        "time_sensitive": flag,
    }


async def rewrite_search_queries(
    user_query: str,
    prior_clarification: Optional[str] = None,
    company_name: Optional[str] = None,
    prior_query: Optional[str] = None,
) -> dict:
    """Frame 1-3 search queries from a chat message. Never raises."""
    context_lines = []
    if company_name:
        context_lines.append(f"Company context: {company_name}")
    if prior_clarification:
        context_lines.append(f"Previously asked: {prior_clarification}")
    if prior_query:
        context_lines.append(
            f"Previous question in this conversation (context only, resolve "
            f"follow-up references like 'that'/'it'/'last one' against it — "
            f"ignore it completely if this question is self-contained): {prior_query}"
        )
    context = "\n".join(context_lines) or "none"
    prompt = (
        f"Chat message:\n{user_query}\n\nContext:\n{context}\n\n"
        f"Return ONLY the JSON object."
    )
    try:
        result = await generate_response(
            prompt=prompt,
            system_prompt=REWRITE_SYSTEM_PROMPT,
            model=get_settings().groq_fast_model,
            temperature=0.0,
            max_tokens=300,
            json_schema={"name": "rewrite_queries", "schema": _REWRITE_STRICT_SCHEMA},
        )
        content = (result.get("content") or "").strip()
        if not content:
            raise ValueError("empty rewrite reply")
        text = content.replace("```json", "").replace("```", "").strip()
        return _coerce_rewrite_payload(json.loads(text), user_query)
    except Exception as exc:
        logger.warning(f"Query rewrite failed, searching raw query: {exc}")
        clean_query = _clean_fallback_query(user_query)
        return {
            "queries": [clean_query],
            "entities": [],
            "time_sensitive": is_time_sensitive_query(clean_query),
        }
