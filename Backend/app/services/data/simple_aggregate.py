"""Plan fully specified, single-measure summaries using the uploaded schema."""
import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from app.services.data.executor import _quote_ident
from app.services.data.stats import is_measure, uses_mean
from app.services.grouped_chart import grouped_chart
from app.services.llm.pipeline.models import PipelineOutput, VisualOutput


@dataclass(frozen=True)
class Aggregate:
    sql: str
    label: str
    context: str
    chart_query: str = ""
    symbol: str = ""
    ranking: bool = False

    def answer(self, rows, profile):
        if self.chart_query:
            output = grouped_chart(self.chart_query, self.sql, rows, profile)
            if output and self.context:
                output.answer = output.summary = f"{self.context}: {output.answer}"
                output.visuals[0].subtitle = self.context
            return output
        if not rows or rows[0].get("result") is None:
            return None
        value = Decimal(str(rows[0]["result"]))
        if not value.is_finite() or abs(value) > 2**53:
            return None
        display = f"{value:,.8f}".rstrip("0").rstrip(".")
        if value and Decimal(display.replace(",", "")) == 0:
            return None
        label = self.label + (f" ({self.context})" if self.context else "")
        if self.ranking:
            winners = ", ".join(str(row["winner"]) for row in rows)
            label = f"{label} · {winners}"
            answer = f"{winners} {'tied for the lead' if len(rows) > 1 else 'led'} with {self.symbol}{display} in {self.label.lower()}."
            if self.context:
                answer = f"{self.context}: {answer}"
        else:
            answer = f"{label}: {self.symbol}{display}."
        visual = VisualOutput(
            visual_type="metric", title=label,
            props={"label": label, "value": float(value), "direction": "flat", "change_pct": None},
        )
        return PipelineOutput(answer=answer, summary=answer, confidence=0.95,
                              visuals=[visual], insights=[], root_causes=[], recommendations=[],
                              news_context=[], anomalies=[], thinking=["Calculated from uploaded rows"])


def plan_aggregate(query, profile, table):
    """Only consume a request when every metric, group and filter is accounted for."""
    columns = {c["name"]: c for c in (profile or {}).get("columns", [])}
    if not columns or not profile.get("row_count"):
        return None
    text = " ".join(query.lower().split()).rstrip(".?!")
    text = re.sub(r"^(?:please )?(?:what (?:is|was)|show(?: me)?|give me) (?:the )?", "", text)
    source = _quote_ident(table)
    # Counts of records are unambiguous. An order ID, if present, can repeat.
    count = re.fullmatch(r"how many (rows|records|orders) (?:are|were) there", text)
    if count:
        noun = count[1]
        expr = "*"
        context = ""
        if noun == "orders":
            if "order_id" in columns:
                expr = 'DISTINCT "order_id"'
            elif "order_date" in columns and not any("item" in c for c in columns):
                context = "counting each row as one order"
            else:
                return None
        return Aggregate(f"SELECT COUNT({expr}) AS result FROM {source} LIMIT 1",
                         noun.capitalize(), context)

    where = context = ""
    period = re.search(r" (?:in|for|over) the (?:last|past) ([1-9]\d{0,2}) days?$", text)
    if period:
        dates = [c for c in columns.values() if c["type"] == "date"]
        if len(dates) != 1 or dates[0].get("iso_text"):
            return None
        try:
            end = date.fromisoformat(str(profile.get("date_max"))[:10])
            start = end - timedelta(days=int(period[1]) - 1)
        except (ValueError, OverflowError):
            return None
        where = f" WHERE {_quote_ident(dates[0]['name'])} >= '{start}'"
        context = f"{start} to {end}"
        text = text[:period.start()]
    else:
        # Exact, unambiguous profile values only. All other filters go to planning.
        match = re.search(r" (?:in|for) (?:the )?([a-z0-9 ]+)$", text)
        if match:
            candidates = [(k, v) for k, col in columns.items() for v in (col.get("top_values") or [])
                          if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9 ]+", v) and
                          f"{v.lower()} {k.replace('_', ' ')}" == match[1]]
            if len(candidates) != 1:
                return None
            key, value = candidates[0]
            where = f" WHERE {_quote_ident(key)} = '{value}'"
            context = f"{value} {key.replace('_', ' ')}"
            text = text[:match.start()]

    group = shape = ""
    ranking = re.fullmatch(r"which ([a-z0-9 ]+) (?:has|had|sold) the (?:highest|most) ([a-z0-9 ]+)", text)
    if ranking:
        group, text = ranking.groups()
    elif " by " in text:
        text, group = text.split(" by ", 1)
    elif text.startswith("a line chart of daily "):
        dates = [key for key, col in columns.items() if col["type"] == "date"]
        if len(dates) != 1 or columns[dates[0]].get("iso_text") or profile["row_count"] > 100:
            return None
        group, shape = dates[0], "line"
        text = text.removeprefix("a line chart of daily ")

    average = text.startswith(("average ", "mean "))
    per_order = average and text.endswith(" per order")
    if per_order:
        if "order_date" not in columns or "order_id" in columns or any("item" in c for c in columns):
            return None
        text = text.removesuffix(" per order")
        context = ", ".join(filter(None, (context, "one row per order")))
    if not group and not average and not text.startswith("total "):
        return None
    metric = re.sub(r"^(?:total|average|mean) (?:number of )?", "", text).replace(" ", "_")
    col = columns.get(metric, {})
    if col.get("type") != "numeric" or not is_measure(metric) or (not average and uses_mean(metric)):
        return None
    measure = metric.replace("_", " ")
    aggregate = f"{'AVG' if average else 'SUM'}({_quote_ident(metric)})"
    if not group:
        label = ("Average " if average else "Total ") + measure
        return Aggregate(f"SELECT {aggregate} AS result FROM {source}{where} LIMIT 1",
                         label, context, symbol=col.get("currency_symbol") or "")
    key = group.replace(" ", "_")
    dim = columns.get(key, {})
    if average or dim.get("nulls") or col.get("nulls"):
        return None
    if shape == "line":
        group_sql = f"DATE({_quote_ident(key)})"
        order = "1"
    elif dim.get("type") == "text" and 2 <= dim.get("distinct", 0) <= 30:
        group_sql = _quote_ident(key)
        order = "2 DESC, 1"
        shape = "bar"
    else:
        return None
    if ranking:
        sql = (f"SELECT winner, result FROM (SELECT {group_sql} AS winner, {aggregate} AS result, "
               f"DENSE_RANK() OVER (ORDER BY {aggregate} DESC) AS position "
               f"FROM {source}{where} GROUP BY 1) AS ranked WHERE position = 1 ORDER BY winner LIMIT 100")
        return Aggregate(sql, measure.capitalize(), context, symbol=col.get("currency_symbol") or "", ranking=True)
    sql = (f"SELECT {group_sql} AS {_quote_ident(key)}, {aggregate} AS {_quote_ident('total_' + metric)} "
           f"FROM {source}{where} GROUP BY 1 ORDER BY {order} LIMIT 100")
    return Aggregate(sql, measure, context, f"Show a {shape} chart of total {measure} by {group}")
