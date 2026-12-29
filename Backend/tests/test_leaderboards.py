from app.services.leaderboards import leaderboard_answer, leaderboard_request
from app.services.llm.pipeline.figures import _figures_from_snippets


def test_model_request_respects_explicit_constraints():
    assert leaderboard_request("latest model evaluation of coding and resasoning of top 3 models") == 3
    assert leaderboard_request("Top five LLMs for reasoning and coding") == 5
    assert not leaderboard_request("Top five open-source models for coding and reasoning")
    assert not leaderboard_request("Top 3 coding and reasoning models by cost")


def test_ranked_series_are_separate_and_citations_stay_aligned():
    table = """
| Rank | Model | Score | Cost |
|---|---|---|---|
| 1 | Alpha | 90% | $3 |
| 2 | Beta | 82.5% | $1 |
| 3 | Gamma | 79% | $2 |
"""
    sources = [{"url": "https://example.org/article"}] * 3
    result = leaderboard_answer(3, ["Intro", "GPQA Diamond" + table,
                                     "SWE-bench Verified · April 2026" + table], sources)
    coding, reasoning = result.visuals
    assert coding.subtitle == "SWE-bench Verified · April 2026"
    assert coding.provenance["source_ids"] == ["web:2"]
    assert reasoning.provenance["source_ids"] == ["web:1"]
    assert coding.props["datasets"][0]["values"] == [90, 82.5, 79]
    for bad in ["GPQA Diamond" + table.replace("| 1 |", "| 5 |"),
                "GPQA Diamond" + table.replace("90%", "19%"), "Other benchmark" + table]:
        assert not leaderboard_answer(3, [bad], sources).visuals
    assert not leaderboard_answer(3, ["GPQA Diamond" + table], [{}]).visuals


def test_scraped_chart_ticks_never_become_financial_data():
    figures = _figures_from_snippets(["Exam $0$1,000$2,000$3,000$4,00030%40%50%Score API cost"])
    assert not figures
