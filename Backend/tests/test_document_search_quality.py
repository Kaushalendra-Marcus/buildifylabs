import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.services.data import pdf_parser
from app.services.data.executor import get_table_columns
from app.services.llm.context_budget import earnings_period, rank_snippet_pairs
from app.services.llm.pipeline.figures import _figures_from_snippets
from app.services.llm.pipeline.prompting import sanitize_citations


def test_pdf_only_postgres_never_runs_sqlite_pragma():
    db = SimpleNamespace(
        get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=AsyncMock(return_value=SimpleNamespace(mappings=lambda: [])),
    )
    assert asyncio.run(get_table_columns(db, "user_data_abc")) == []
    db.execute.assert_awaited_once()
    assert "information_schema.columns" in str(db.execute.await_args.args[0])


def test_chunk_pages_survive_blank_pages(monkeypatch):
    pages = [SimpleNamespace(extract_text=lambda: ""),
             SimpleNamespace(extract_text=lambda: "Sales increased")]
    monkeypatch.setattr(pdf_parser, "PdfReader", lambda _: SimpleNamespace(pages=pages))
    assert pdf_parser.extract_pdf_chunks(b"") == ["[PDF page 2]\nSales increased"]


def test_historical_release_beats_newer_search_hit():
    latest = {"url": "https://example.org/latest", "score": 1}
    archive = {"url": "https://example.org/archive", "score": 0.4}
    texts, sources = rank_snippet_pairs(
        ["Q4 2025 earnings compared with 2024", "Fourth quarter 2024 results"],
        [latest, archive], "Q4 2024 earnings",
    )
    assert sources[0] == archive and texts[0].startswith("Fourth")
    assert earnings_period("Compare Q4 2024 and Q2 2025 earnings") is None


def test_only_answered_figures_and_valid_citations():
    figures = _figures_from_snippets(
        ["Sales reached $30.9 billion. Costs were $12.5 billion."],
        answer="Sales were $30.9 billion.",
    )
    assert len(figures) == 1 and "30.9" in figures[0]["text"]
    assert sanitize_citations("Sales【1】【9】", 1).strip() == "Sales[1]"


def test_missing_pdf_marker_requires_one_matching_excerpt():
    from app.services.llm.pipeline.prose_guard import cite_document_figure

    answer = "AWS segment sales rose 17.5% to $30.9 billion."
    evidence = "AWS segment sales increased 17.5% year-over-year to $30.9 billion."
    assert cite_document_figure(answer, ["Costs fell.", evidence]) == answer[:-1] + " [2]."
    assert cite_document_figure(answer, [evidence, evidence]) == answer
    assert cite_document_figure(answer, [evidence.replace("17.5%", "5%")]) == answer
