from app.services.provider_revenue import RevenueRequest, annual_values, resolve_request


def test_unresolved_and_nonannual_queries_do_not_reuse_companies():
    prior = {"model_providers": ["OpenAI"]}
    assert resolve_request("their revenue last 4 years", None) is None
    for question in ("their monthly revenue", "their revenue growth", "their model revenue",
                     "compare revenue for OpenAI and Other"):
        assert resolve_request(question + " over the last 4 years", prior) is None
    retry = resolve_request("Compare annual company revenue for OpenAI, Alphabet over the last 4 years", None)
    assert retry.companies == ("OpenAI", "Alphabet")


def test_annual_table_excludes_projections_unlinked_sources_and_other_metrics():
    req = RevenueRequest(("OpenAI", "Alphabet"), (2023, 2024))
    table = """OpenAI revenue
| Year | Revenue | Profit |
|---|---|---|
| 2024 | $7B | projected |
| 2023 | $120 million | $9M |
| April 2024 | $8M | $7M |
"""
    assert not req.answer([table], [{}]).visuals
    assert not annual_values(table.replace('revenue', 'monthly revenue'), 'OpenAI', req.years)
    assert not annual_values(table.replace('$', ''), 'OpenAI', req.years)
    result = req.answer(['However $100 million', table], [{}, {'url': 'https://example.org'}])
    assert result.visuals[0].props['values'] == [
        ['OpenAI [2]', '$120M', '—'], ['Alphabet', '—', '—'],
    ]


def test_fiscal_table_preferred_at_equal_coverage():
    req = RevenueRequest(("Alphabet",), (2023, 2024))
    result = req.answer([
        "| Year | Alphabet Revenue |\n| 2023 | $2B |",
        "Alphabet (USD)\n| Fiscal Year End | Revenue |\n| Dec 31, 2023 | 2.04B |",
    ], [{"url": "https://a.example"}, {"url": "https://b.example"}])
    assert result.visuals[0].props["values"] == [["Alphabet [2]", "$2.04B", "—"]]
