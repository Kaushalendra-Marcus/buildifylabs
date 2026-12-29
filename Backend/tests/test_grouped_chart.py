from decimal import Decimal

import pandas as pd
import pytest

from app.services.data.parser import clean_dataframe
from app.services.data.stats import compute_statistics
from app.services.grouped_chart import grouped_chart, preserve_trend
from app.services.llm.pipeline.visuals import _visuals_from_rows

SQL = "SELECT ticket_class, SUM(people) AS total_people FROM tickets GROUP BY ticket_class"


@pytest.mark.parametrize("shape", ["pie", "bar"])
def test_classes_remain_complete(shape):
    counts = {"1st": 325, "2nd": 285, "3rd": 706, "Crew": 885}
    rows = clean_dataframe(pd.DataFrame({
        "ticket_class": list(counts), "total_people": list(counts.values())
    })).to_dict("records")
    assert not compute_statistics(rows).get("growth_pct")
    out = grouped_chart(f"Show a {shape} chart of total people by ticket class", SQL, rows, {})
    graph, = out.visuals
    assert graph.props["chart_type"] == shape
    assert dict(zip(graph.props["labels"], graph.props["datasets"][0]["values"])) == counts
    assert "2,201" in out.answer


def test_year_is_a_dimension():
    rows = [{"year": Decimal(y), "total_passengers": n}
            for y, n in [(1960, 5714000), (1958, 4940000), (1959, 5148000)]]
    assert "year" not in compute_statistics(rows)["totals"]
    out = grouped_chart("Show total passengers by year as a line chart",
                        "SELECT year, sum(passengers) FROM flights GROUP BY year", rows, {})
    graph, = out.visuals
    assert graph.props["labels"] == ["1958", "1959", "1960"]
    assert graph.props["datasets"][0]["values"] == [4940000, 5148000, 5714000]


def test_peak_keeps_entire_monthly_series():
    sql = "SELECT month, SUM(passengers) FROM flights GROUP BY month ORDER BY 2 DESC LIMIT 1"
    q = "Line chart of monthly passenger totals. Which month was busiest?"
    assert "ORDER BY 1" in preserve_trend(q, sql)
    assert preserve_trend(q, sql).endswith("LIMIT 100")
    assert preserve_trend("Which month was busiest?", sql) == sql
    rows = [{"month": f"1960-0{i}", "total_passengers": n} for i,n in enumerate([10,30,20],1)]
    out = grouped_chart(q, preserve_trend(q, sql), rows, {})
    assert "February 1960" in out.answer
    visuals = _visuals_from_rows(rows, {"totals":{"total_passengers":60},
        "growth_pct":{"metric":"total_passengers","last_growth_pct":-33}})
    metric = next(v for v in visuals if v.visual_type == "metric")
    assert metric.props["change_pct"] is None


def test_currency_and_invalid_pie():
    rows = [{"category":"A","total_revenue":1200},{"category":"B","total_revenue":900}]
    sql = "SELECT category, SUM(revenue) FROM sales GROUP BY category"
    q = "Pie chart of revenue by category"
    profile = {"columns":[{"name":"revenue","currency_symbol":"₹"}]}
    out = grouped_chart(q, sql, rows, profile)
    assert out.visuals[0].props["currency"] == "INR"
    assert "₹2,100" in out.answer
    assert grouped_chart(q + " and explain why", sql, rows, profile) is None
    rows[1]["total_revenue"] = -100
    assert grouped_chart(q, sql, rows, profile) is None


def test_direct_category_sql_only_handles_unambiguous_totals():
    from app.services.grouped_chart import category_sql

    profile = {"columns": [
        {"name": "revenue", "type": "numeric"},
        {"name": "category", "type": "text", "distinct": 4},
    ]}
    query = "Show a pie chart of total revenue by category"
    sql = category_sql(query, profile, "sales")
    assert 'SUM("revenue")' in sql and 'GROUP BY "category"' in sql
    assert category_sql("Compare total revenue by category in a bar chart.", profile, "sales")
    for request in (query + " last week", query + " for store", query.replace("total", "average"),
                    query.replace("category", "customer"), query + " and explain the dip"):
        assert category_sql(request, profile, "sales") is None
