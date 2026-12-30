"""Offline regressions for failures observed with real search providers."""
import asyncio
from unittest.mock import AsyncMock

from app.routes.chat import _web_followup
from app.services import web_search as search, web_search_cache as cache
from app.services.data.comparison.plans import required_tools_for_query
from app.services.llm.context_budget import is_fact_lookup, rank_snippet_pairs
from app.services.llm.pipeline.guarantee import ensure_visuals
from app.services.llm.pipeline.prompting import fallback_output


def test_unknown_proper_names_do_not_require_ticker_lookup():
    tools = required_tools_for_query("According to NASA, when did Perseverance land on Mars?")
    assert "snippets" in tools and "fundamentals" not in tools
    assert "fundamentals" in required_tools_for_query("What is Microsoft's market cap?")


def test_latest_fact_can_use_archived_pages_and_preserves_retrieval_time(monkeypatch):
    cache._reset_cache_state()
    question = "Latest version according to example.org?"
    monkeypatch.setattr(search, "rewrite_search_queries", AsyncMock(return_value={
        "queries": ["stable release"], "entities": [], "time_sensitive": True,
    }))
    calls = []

    async def snippets(client, query, settings, news_only):
        calls.append((query, news_only))
        return [("Version 7.2.3", "https://example.org/releases", "Tavily")]

    monkeypatch.setattr(search, "_snippets_for_query", snippets)
    save = AsyncMock(wraps=cache.set_cached_result)
    monkeypatch.setattr(cache, "set_cached_result", save)
    first = asyncio.run(search.search_web(question, planned_tools=["snippets"]))
    second = asyncio.run(search.search_web(question, planned_tools=["snippets"]))
    assert first.sources[0]["retrieved_at"] == second.sources[0]["retrieved_at"]
    assert calls == [("site:example.org stable release", False), ("stable release", False)]
    assert save.call_args.kwargs["ttl_seconds"] <= 900
    asyncio.run(search.search_web("Latest release news", planned_tools=["snippets"]))
    assert calls[-1] == ("stable release", True)


def test_release_index_beats_series_guide_and_lookalike_domain():
    texts = ["Release 7.2.3", "Latest major version 7.2", "Release 7.2.4"]
    urls = ["https://example.org/releases/", "https://docs.example.org/guide",
            "https://example.org.invalid/releases/"]
    ranked, sources = rank_snippet_pairs(texts, [{"url": url} for url in urls],
                                         "Latest release according to example.org?")
    assert ranked[0] == texts[0] and sources[0]["url"] == urls[0]


def test_single_fact_has_no_unrelated_figures_or_recommendations():
    q = "Where did the expedition land?"
    answer = fallback_output(reason="At the coast [1].", confidence=0.8)
    out = ensure_visuals(answer, query=q, rows=[], preferred_visual=None, computed_numbers={},
                         market_data=[], web_sources=[{"url": "https://example.org"}],
                         news_context=['At the coast. "Expedition guide" cost $20 and maps cost $30.'])
    assert not out.visuals and out.answer == answer.answer
    assert not is_fact_lookup("What was the revenue trend by year?")
    assert not is_fact_lookup("Show a bar chart of who won")


def test_short_country_followup_only_in_same_verified_web_context():
    state = {"scope_effective": "live_web", "intent": "public_series",
             "canonical_query": "Show annual US population from 2019 to 2023 using the World Bank"}
    updated, _ = _web_followup("What about Canada?", "", state)
    assert updated == "show annual canada population from 2019 to 2023 using the world bank"
    for prior in [None, {**state, "scope_effective": "own_data"}]:
        assert _web_followup("What about Canada?", "", prior)[0] == "What about Canada?"
    different = "What about Canada GDP per capita?"
    assert _web_followup(different, "", state)[0] == different


def test_provider_timestamps_and_news_window():
    from datetime import date

    assert search._normalize_published_date("Mon, 28 Dec 2026 10:45:00 GMT") == "2026-12-28"
    assert search._normalize_published_date("2026-12-29T16:20:00Z") == "2026-12-29"
    assert search._normalize_published_date("Mon, 28 De") is None
    assert search._normalize_published_date("2026-02-30") is None
    day = date(2026, 12, 30)
    assert search._news_window("Latest news this week", day) == date(2026, 12, 28)


def test_missing_stock_close_keeps_timestamp_pairs():
    import httpx

    payload = {"chart": {"result": [{"timestamp": [0, 86400, 172800], "meta": {"currency": "USD"},
                "indicators": {"quote": [{"close": [100, None, 105]}]}}]}}
    response = httpx.Response(200, json=payload, request=httpx.Request("GET", "https://example.org"))
    client = AsyncMock()
    client.get.return_value = response
    _, series, _ = asyncio.run(search._fetch_market_series(client, "Example", "EX"))
    assert series["labels"] == ["Jan 01", "Jan 03"]
    assert series["values"] == [100, 105]


def test_news_articles_exclude_feeds_and_unrequested_reposts():
    query = "Latest news about space travel"
    assert search._news_article("https://science.example/space-travel", query)
    assert not search._news_article("https://science.example/profile/space", query)
    assert not search._news_article("https://www.facebook.com/repost", query)
    assert search._news_article("https://www.facebook.com/repost", query + " on Facebook")


def test_long_report_keeps_relevant_passage_instead_of_only_cover():
    from app.services.llm.context_budget import fact_excerpt

    text = "Introduction and index. " * 110 + "Fiscal 2024 revenue was $1.6 billion."
    excerpt = fact_excerpt(text, "What was fiscal 2024 revenue?")
    assert len(excerpt) <= 1300 and excerpt in text and "$1.6 billion" in excerpt


def test_citation_identity_keeps_filters_and_deduplicates_tracking():
    page = 'https://www.example.org/article/?year=2024&utm_source=feed#data'
    assert search._page_identity(page) == 'https://example.org/article?year=2024'
    assert search._page_identity(page) != search._page_identity(page.replace('2024', '2025'))


def test_filing_search_prefers_regulator_over_mirror():
    texts = ['2023 annual report net sales', '2023 annual report net sales for fiscal year']
    urls = ['https://sec.gov.invalid/Archives/edgar/report', 'https://www.sec.gov/Archives/edgar/report']
    texts.append('2023 annual report net sales')
    candidates = [{'url': url} for url in urls]
    candidates.append({'title': 'EX-99.1 Results', 'url': 'https://sec.gov/Archives/edgar/exhibit', 'score': 1})
    _, sources = rank_snippet_pairs(texts, candidates, '2023 annual report net sales')
    assert sources[0]['url'] == urls[1]


def test_annual_reports_search_edgar_and_general_sources(monkeypatch):
    cache._reset_cache_state()
    monkeypatch.setattr(search, "rewrite_search_queries", AsyncMock(return_value={
        "queries": ["annual total revenue fiscal 2023"], "entities": [],
    }))
    snippets = AsyncMock(return_value=[("Report", "https://example.org/report", "Tavily")])
    monkeypatch.setattr(search, "_snippets_for_query", snippets)
    asyncio.run(search.search_web("What was total revenue in the 2023 annual report?",
                                  planned_tools=["snippets"]))
    assert [call.args[1] for call in snippets.call_args_list] == [
        "site:sec.gov annual total revenue fiscal 2023", "annual total revenue fiscal 2023",
    ]
