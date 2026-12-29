"""Regression cases from the retail CSV and daily activity live evaluation."""
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.services.data.canonical import _numbers_in_text
from app.services.data.executor import execute_sql, get_data_profile
from app.services.data.parser import clean_dataframe, parse_csv_bytes, upsert_user_table
from app.services.data.period_comparison import plan_comparison
from app.services.data.result_checks import sql_result_sanity
from app.services.data.stats import compute_statistics
from app.services.llm.pipeline.prompting import build_prompt
from app.services.llm.pipeline.visuals import _visuals_from_rows


@pytest.mark.asyncio
async def test_period_totals_include_offsets_and_use_the_requested_metric():
    csv = Path(__file__).parents[1] / "data/demo/demo_retail_sales.csv"
    df = clean_dataframe(parse_csv_bytes(csv.read_bytes()))
    assert df.attrs["currency_symbols"] == {"revenue": "₹"}
    engine = create_async_engine("sqlite+aiosqlite://")
    try:
        async with async_sessionmaker(engine)() as session:
            table = await upsert_user_table(session, "retail", df)
            await session.commit()
            profile = await get_data_profile(session, table)
            # SQLite has no column comments. Use the same metadata as PostgreSQL.
            for col in profile["columns"]:
                if col["name"] == "revenue":
                    col["currency_symbol"] = df.attrs["currency_symbols"]["revenue"]
            for question in (
                "Why did revenue change last week?",
                "Compare total revenue for October 24-30, 2026 versus October 17-23, 2026. "
                "Which category contributed most to the decline?",
            ):
                plan = plan_comparison(question, profile, table)
                assert plan.metric == "revenue"
                rows = await execute_sql(plan.sql, session, table)
                output = plan.answer(rows)
                assert len(rows) == 4
                for fact in ("₹225,560", "₹207,190", "₹18,370", "8.14%", "Bakery", "₹20,480", "₹2,110"):
                    assert fact in output.answer
                assert plan.answer([{"segment": "A", "prior": None, "recent": 42}]) is None
            for question in ("Why did online revenue fall last week?", "Why did profits change last week?",
                             "Why did average revenue fall last week?", "Show revenue by channel"):
                assert plan_comparison(question, profile, table) is None
    finally:
        await engine.dispose()


def test_prompt_keeps_rows_as_readable_json():
    prompt = build_prompt("Which category sold most?", [{"category": "Bakery", "sales": 1234}])
    assert '"category": "Bakery"' in prompt
    assert '"sales": 1234' in prompt


def test_postgres_decimal_average_is_numeric_without_losing_raw_precision():
    raw = Decimal("4.6829268292682927")
    rows = [{"avg": raw}]
    stats = compute_statistics(rows)
    assert stats["averages"]["avg"] == 4.68
    assert _visuals_from_rows(rows, stats)[0].props["values"] == [["4.68"]]
    assert rows[0]["avg"] == raw


def test_tied_days_do_not_create_a_misleading_total_or_date_claims():
    rows = [{"date": datetime(2026, 8, 9), "commits": 16},
            {"date": datetime(2026, 9, 29), "commits": 16}]
    visuals = _visuals_from_rows(rows, compute_statistics(rows), query="Which days tied for most commits?")
    assert [v.visual_type for v in visuals] == ["table"]
    assert visuals[0].props["values"][0] == ["2026-08-09", "16"]
    assert _numbers_in_text("2026-08-09 and 2026-09-29 had 16 commits each.") == [16]


def test_nested_winner_limit_is_not_outer_truncation():
    sql = "SELECT name FROM (SELECT name FROM t ORDER BY sales DESC LIMIT 1) s LIMIT 100"
    assert not sql_result_sanity([{"name": "Beverages"}], sql)
