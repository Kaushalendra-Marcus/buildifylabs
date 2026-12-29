"""Exact, unfiltered comparisons of two periods on an uploaded table."""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from app.services.data.drivers import _parse_iso, _pick_dimensions, _pick_value_column
from app.services.data.executor import _quote_ident
from app.services.data.stats import uses_mean
from app.services.llm.pipeline.models import PipelineOutput, VisualOutput

_RANGE = re.compile(
    r"\b([a-z]+)\s+(\d{1,2})\s*[-–—]\s*(\d{1,2}),?\s+((?:19|20)\d{2})\b", re.I
)


def _periods(query: str, latest: date) -> tuple[date, date, date, date] | None:
    matches = list(_RANGE.finditer(query))
    if not matches and re.search(r"\b(?:last|past|latest) week\b", query, re.I):
        return (latest - timedelta(days=13), latest - timedelta(days=7),
                latest - timedelta(days=6), latest)
    if len(matches) != 2:
        return None
    ranges = []
    for month, start, end, year in (m.groups() for m in matches):
        try:
            number = datetime.strptime(month, "%b" if len(month) == 3 else "%B").month
            ranges.append((date(int(year), number, int(start)), date(int(year), number, int(end))))
        except ValueError:
            return None
    (a, b), (c, d) = sorted(ranges)
    return (a, b, c, d) if a <= b < c <= d else None


@dataclass(frozen=True)
class PeriodComparison:
    metric: str
    symbol: str
    dimension: str
    dates: tuple[date, date, date, date]
    sql: str

    def answer(self, rows: list[dict]) -> PipelineOutput | None:
        if not rows or len(rows) >= 100:
            return None
        if any(r[k] is None for r in rows for k in ("prior", "recent")):
            # Partial coverage is not proof of zero sales.
            return None

        def amount(value):
            return self.symbol + f"{value:,.2f}".rstrip("0").rstrip(".")

        prior, recent = (sum(r[k] or 0 for r in rows) for k in ("prior", "recent"))
        change = recent - prior
        pct = f" ({abs(change / prior):.2%})" if prior else ""
        verb = "rose" if change > 0 else "fell" if change < 0 else "was unchanged"
        movement = f" by {amount(abs(change))}{pct}" if change else ""
        a, b, c, d = self.dates
        label = self.metric.replace("_", " ").capitalize()
        text = (f"{label} {verb}{movement}. "
                f"The total was {amount(recent)} for {c} to {d}, "
                f"compared with {amount(prior)} for {a} to {b}.")
        ranked = sorted(rows, key=lambda r: (r["recent"] or 0) - (r["prior"] or 0),
                        reverse=change > 0)
        top = ranked[0]
        delta = (top["recent"] or 0) - (top["prior"] or 0)
        if change and delta and top["segment"] is not None:
            direction = "increase" if delta > 0 else "decline"
            leaders = [str(r["segment"]) for r in ranked
                       if r["recent"] - r["prior"] == delta and r["segment"] is not None]
            text += (f" {', '.join(leaders)} had the largest {direction} by "
                     f"{self.dimension.replace('_', ' ')} ({amount(abs(delta))}).")
            if len(leaders) == 1 and abs(delta) > abs(change):
                text += f" Other segments offset {amount(abs(delta - change))} of that change."
        table = VisualOutput(
            visual_type="table", title=f"{label} by {self.dimension.replace('_', ' ')}",
            props={"columns": [self.dimension.replace("_", " ").title(), f"{a} – {b}", f"{c} – {d}", "Change"],
                   "values": [[str(r["segment"] or "Unspecified"), amount(r["prior"] or 0),
                               amount(r["recent"] or 0), amount((r["recent"] or 0) - (r["prior"] or 0))]
                              for r in ranked]},
            provenance={"source_ids": ["rows"], "data_points": {"row_count": len(rows)}},
        )
        return PipelineOutput(answer=text, visuals=[table], summary=text, insights=[],
                              recommendations=[], anomalies=[], root_causes=[], news_context=[],
                              confidence=0.9)


def plan_comparison(query: str, profile: dict, table: str) -> PeriodComparison | None:
    """Use a bounded plan only when the measure, dates and grouping are unambiguous."""
    columns = profile.get("columns", [])
    metric = _pick_value_column(columns, query)
    day = profile.get("date_column")
    latest, first = _parse_iso(profile.get("date_max")), _parse_iso(profile.get("date_min"))
    if not metric or not day or not first or not latest or uses_mean(metric["name"]) or metric.get("nulls"):
        return None
    periods = _periods(query, latest)
    if not periods or periods[0] < first or periods[-1] > latest or periods[-1] == date.max:
        return None
    dims = _pick_dimensions(columns)
    if not dims or sum(c.get("type") == "date" for c in columns) != 1:
        return None
    # Keep filters, non-additive requests and ambiguous breakdowns on the
    # general SQL path. Never silently turn a scoped question into a total.
    clean = _RANGE.sub(" ", query.lower())
    measure = metric["name"].replace("_", " ")
    if not re.search(r"\b" + re.escape(measure) + r"\b", clean):
        return None
    clean = re.sub(r"\b" + re.escape(measure) + r"\b", " ", clean)
    named = [dim["name"] for dim in dims if re.search(r"\b" + re.escape(dim["name"]) + r"\b", clean)]
    if len(named) > 1:
        return None
    dimension = named[0] if named else dims[0]["name"]
    words = set(re.findall(r"\w+", clean))
    if not words.intersection({"why", "contributed", "drove", "driving", "drivers"}):
        return None
    allowed = set(("why did has my our the change changed fall fell rise rose grow drop decline increase "
                   "decrease last past latest week compare total for versus vs and to from which what "
                   "contributed most drove driving drivers of by").split())
    if words - allowed - {dimension}:
        return None
    a, b, c, d = periods
    dt, value, group = map(_quote_ident, (day, metric["name"], dimension))

    def between(start: date, end: date) -> str:
        return f"{dt} >= '{start}' AND {dt} < '{end + timedelta(days=1)}'"
    before, after = between(a, b), between(c, d)
    sql = (f"SELECT {group} AS segment, SUM(CASE WHEN {before} THEN {value} END) AS prior, "
           f"SUM(CASE WHEN {after} THEN {value} END) AS recent FROM {_quote_ident(table)} "
           f"WHERE ({before}) OR ({after}) GROUP BY {group} LIMIT 100")
    return PeriodComparison(metric["name"], metric.get("currency_symbol", ""), dimension, periods, sql)
