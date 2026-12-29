from datetime import date

from app.services.annual_ranking import annual_ranking, ranking_window

QUERY = "compare ai revenues of last 3 years of top 3 companies"
SOURCE = {"url": "https://example.org/analysis"}


def table(end, heading="AI segment revenue"):
    return f"""{heading}
| Company | {end-2} | {end-1} | {end} | Growth |
|---|---|---|---|---|
| One | $900M | $1B | $1.1B | 10% |
| Two | $1B | $1B | $3B | 200% |
| Three | $2B | $2B | $2B | 0% |
| Four | $50M | $60M | $75M | 25% |
"""


def test_rank_latest_year_and_preserve_reference():
    end = date.today().year - 1
    out = annual_ranking(QUERY, [table(end-2), table(end)], [SOURCE, SOURCE])
    assert "[2]" in out.answer
    card, = out.visuals
    assert card.provenance["source_ids"] == ["web:1"]
    assert card.props["labels"][-1] == str(end)
    assert [s["name"] for s in card.props["datasets"]] == ["Two", "Three", "One"]
    assert card.props["datasets"][-1]["values"] == [900000000, 1000000000, 1100000000]


def test_no_current_ranking_from_old_or_unlinked_evidence():
    out = annual_ranking(QUERY, [table(2021)], [SOURCE])
    assert "2019–2021" in out.answer and "couldn’t verify" in out.answer
    end = date.today().year - 1
    out = annual_ranking(QUERY, [table(end), table(end, "AI revenue run rates")], [{}, SOURCE])
    assert not out.visuals and not out.confidence


def test_general_ai_company_source_is_labeled_and_scope_is_limited():
    out = annual_ranking(QUERY, [table(date.today().year-1, "AI company revenue")], [SOURCE])
    assert "don’t establish a global ranking" in out.answer
    assert ranking_window("Top three AI companies by revenue over the past three years") == (3, 3)
    assert not ranking_window("Compare Microsoft and Amazon by total revenue")
    assert not ranking_window(QUERY + " in India")
