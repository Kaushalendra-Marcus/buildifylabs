"""Render direct, single-measure chart requests from grouped upload results."""
import re
from datetime import datetime
from decimal import Decimal

import sqlglot
from sqlglot import exp

from app.services.data.executor import _quote_ident
from app.services.data.stats import is_measure, uses_mean
from app.services.llm.pipeline.models import PipelineOutput
from app.services.llm.pipeline.prompting import detect_preferred_visual
from app.services.llm.pipeline.visuals import _visuals_from_rows


def category_sql(query, profile, table):
    """Skip SQL generation only for complete, unfiltered category requests."""
    match = re.fullmatch(
        r"(?:(?:please )?show (?:me )?(?:a )?(?:pie|bar) (?:chart|graph) (?:of|for|comparing) "
        r"(?:the share of )?|compare )"
        r"(?:total )?([a-z0-9 ]+?) by ([a-z0-9 ]+?)"
        r"(?: in a (?:pie|bar) (?:graph|chart))?[.?!]?",
        " ".join(query.lower().split()),
    )
    if not match or detect_preferred_visual(query) not in {"pie", "bar"}:
        return None
    metric, group = (part.replace(" ", "_") for part in match.groups())
    columns = {col["name"]: col for col in (profile or {}).get("columns", [])}
    category = columns.get(group, {})
    if (columns.get(metric, {}).get("type") != "numeric" or uses_mean(metric)
            or not is_measure(metric) or category.get("type") != "text"
            or category.get("nulls") or not 2 <= (category.get("distinct") or 0) <= 12):
        return None
    dimension = _quote_ident(group)
    return (f"SELECT {dimension}, SUM({_quote_ident(metric)}) AS {_quote_ident('total_' + metric)} "
            f"FROM {_quote_ident(table)} GROUP BY {dimension} ORDER BY 2 DESC, 1 LIMIT 100")


def preserve_trend(query, sql):
    """A follow-up asking for the peak must not truncate the requested trend."""
    if not sql or detect_preferred_visual(query) != "line" or not re.search(
        r"\b(busiest|highest|peak|maximum)\b", query, re.I
    ) or not re.search(r"\b(monthly|yearly|annual|by (month|year))\b", query, re.I):
        return sql
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.SqlglotError:
        return sql
    if (not isinstance(tree, exp.Select) or len(tree.expressions) != 2
            or not tree.args.get("group") or tree.args.get("offset")
            or not isinstance(tree.expressions[1].unalias(), exp.Sum)
            or not tree.args.get("limit") or str(tree.args["limit"].expression) != "1"):
        return sql
    return tree.order_by("1", append=False).limit(100).sql(dialect="postgres")


def grouped_chart(query, sql, rows, profile):
    shape = detect_preferred_visual(query)
    if shape not in {"bar", "line", "pie"} or not sql or not 2 <= len(rows) <= 30:
        return None
    # Keep questions requiring analysis, multiple measures, or a second
    # calculation in the normal pipeline.
    if re.search(r"\b(why|explain|forecast|growth|change|average|rate|lowest|least|compare with|predict|median|decline|difference|top|bottom|correlation)\b", query, re.I):
        return None
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except sqlglot.errors.SqlglotError:
        return None
    if not isinstance(tree, exp.Select) or len(tree.expressions) != 2 or not tree.args.get("group"):
        return None
    if tree.args.get("limit") and str(tree.args["limit"].expression) == str(len(rows)):
        return None
    if len(tree.args["group"].expressions) != 1 or tree.args.get("offset"):
        return None
    _, metric = tree.expressions
    total = metric.unalias()
    if not isinstance(total, exp.Sum) or not isinstance(total.this, exp.Column):
        return None
    name = total.this.name
    stem = name.replace("_", " ").removesuffix("s")
    if not stem or uses_mean(name) or not re.search(rf"\b{re.escape(stem)}s?\b", query, re.I):
        return None
    keys = list(rows[0])
    if len(keys) != 2 or any(row.get(keys[0]) is None or row.get(keys[1]) is None for row in rows):
        return None
    graph = next((v for v in _visuals_from_rows(rows, {}, shape, query=query)
                  if v.visual_type == "graph"), None)
    if not graph or graph.props["chart_type"] != shape or len(graph.props["labels"]) != len(rows):
        return None
    dimension = keys[0].replace("_", " ")
    label = name.replace("_", " ")
    labels = graph.props["labels"]
    values = graph.props["datasets"][0]["values"]
    temporal = all(re.fullmatch(r"\d{4}(?:-\d\d(?:-\d\d)?)?", x) for x in labels)
    if not temporal and (min(values) < 0 or not any(values)):
        return None
    if shape == "line" and not temporal:
        return None
    if temporal and shape == "pie":
        return None
    if temporal and all(x.endswith("-01") and len(x) == 10 for x in labels) and re.search(r"\bmonth(?:ly)?\b", query, re.I):
        labels = [x[:7] for x in labels]
        graph.props["labels"] = labels
        dimension = "month"
    if all(re.fullmatch(r"\d{4}-\d\d", x) for x in labels):
        dimension = "month"
    if not temporal and not re.search(rf"\b{re.escape(dimension)}s?\b", query, re.I):
        return None
    if re.search(r"\b(monthly|by month)\b", query, re.I) and dimension != "month":
        return None
    if re.search(r"\b(yearly|by year)\b", query, re.I) and not all(re.fullmatch(r"\d{4}", x) for x in labels):
        return None
    graph.title = f"{label.capitalize()} by {dimension}"
    graph.props["datasets"][0]["name"] = label.capitalize() + ("" if temporal else " (SUM)")
    unit = next((c.get("currency_symbol") for c in (profile or {}).get("columns", [])
                 if c.get("name") == name), None)
    if unit in ("₹", "$"):
        graph.props["currency"] = "INR" if unit == "₹" else "USD"
    else:
        unit = ""
    graph.provenance = {"intent": "grouped_total", "metric": name, "source_ids": ["rows"],
                        "computation_ids": ["sum"], "dimension": dimension}
    numbers = [Decimal(str(v)) for v in values]
    peak = max(numbers)
    if temporal:
        labels = [datetime.strptime(x, "%Y-%m").strftime("%B %Y") if len(x) == 7 else x for x in labels]
    winners = [x for x, n in zip(labels, numbers) if n == peak]

    def display(n):
        return unit + f"{n:,.10f}".rstrip("0").rstrip(".")

    if temporal:
        prep = "on" if len(labels[0]) == 10 and labels[0][4] == "-" else "in"
        summary = f"{label.capitalize()} went from {display(numbers[0])} {prep} {labels[0]} to {display(numbers[-1])} {prep} {labels[-1]}."
        if winners != [labels[-1]] or re.search(r"\b(busiest|peak|highest|maximum)\b", query, re.I):
            summary += f" The peak was {display(peak)} {prep} {', '.join(winners)}."
    else:
        combined = sum(numbers)
        if len(winners) == 1:
            summary = f"{winners[0]} had the highest {label}, accounting for {display(peak)} of {display(combined)}"
            if shape == "pie":
                summary += f" ({peak / combined:.1%})"
            summary += "."
        else:
            summary = f"{', '.join(winners)} tied for the highest {label} at {display(peak)} each."
    return PipelineOutput(
        followups=["How much did it change?"] if temporal else [],
        answer=summary, summary=summary, visuals=[graph], insights=[], recommendations=[],
        root_causes=[], news_context=[], anomalies=[], confidence=0.9,
        thinking=["Grouped uploaded rows in SQL", "Checked chart labels and values against the grouped result"],
    )


def chart_change(query):
    """Only a format change. Additional measures, filters or time ranges need a new plan."""
    match = re.fullmatch(
        r"(?:please )?(?:(?:show|display|plot|render|draw|convert|change|switch|make) "
        r"(?:me )?)?(?:(?:it|this|that|these results|the same data) )?"
        r"(?:as |in |to |into )?(?:a )?(?:(bar|line|pie) (?:chart|graph|plot)|(table))[.!?]?",
        " ".join(query.lower().split()),
    )
    return (match[1] or match[2]) if match else None


_PERIOD = r"(?:\d{4}(?:-\d{2}(?:-\d{2})?)?|[a-z]{3,9} \d{1,2}(?:,? \d{4})?)"


def change_periods(query):
    """Match a change in the displayed series only, never an added filter or measure."""
    match = re.fullmatch(
        rf"(?:how much did (?:it|that|this) change|what (?:is|was) the (?:absolute )?change|"
        rf"what (?:is|was) the (?:percentage|percent) change|how did it change)"
        rf"(?: (?:from|between) ({_PERIOD}) (?:to|and) ({_PERIOD}))?[?.!]?",
        " ".join(query.lower().split()),
    )
    return match.groups() if match else None


def _period_index(period, labels):
    if period in labels:
        return labels.index(period)
    # A month and day without a year must identify exactly one displayed observation.
    matches = []
    for index, label in enumerate(labels):
        if len(label) != 10:
            continue
        try:
            day = datetime.fromisoformat(label)
        except ValueError:
            return None
        forms = {f"{day.strftime(fmt).lower()} {day.day}" for fmt in ("%b", "%B")}
        if period.replace(",", "") in forms | {f"{form} {day.year}" for form in forms}:
            matches.append(index)
    return matches[0] if len(matches) == 1 else None


def series_change(payload, periods, percent=False):
    """Calculate from unrounded values in the last verified chart or table."""
    output = change_chart(payload, "line")
    if not output:
        return None
    visual = output.visuals[0]
    labels = visual.props["labels"]
    if len(set(labels)) != len(labels) or len(set(map(len, labels))) != 1:
        return None
    start, end = periods
    i = _period_index(start, labels) if start else 0
    j = _period_index(end, labels) if end else len(labels) - 1
    if i is None or j is None or i >= j:
        return None
    series = visual.props["datasets"][0]
    first, last = (Decimal(str(series["values"][k])) for k in (i, j))
    difference = last - first
    public = visual.provenance["intent"] == "public_series"
    if public and len(output.web_sources) != 1:
        return None
    unit = visual.provenance.get("units") or visual.props.get("currency") or ""
    subject = visual.title.partition(" by ")[0] if public else series["name"].removesuffix(" (SUM)")
    if public and " · " in subject:
        place, measure = subject.split(" · ", 1)
        subject = f"{measure} in {place}"
    if percent:
        if first <= 0:
            return None
        difference = difference / first * 100
        unit = "%"
    amount = f"{abs(difference):,.2f}".rstrip("0").rstrip(".")
    if difference and amount == "0":
        amount = "less than 0.01"
    suffix = (" " if unit and unit != "%" else "") + unit
    direction = "increased" if difference > 0 else "decreased"
    change = f"{direction} by {amount}{suffix}" if difference else "was unchanged"
    output.summary = f"{subject} {change} from {labels[i]} to {labels[j]}."
    output.answer = output.summary + (" [1]" if public else "")
    # Keep the user's selected view, even when the input was a table.
    output.visuals = PipelineOutput.model_validate(payload).visuals
    output.thinking = ["Calculated the change from the two original observations"]
    output.followups = []
    return output


def change_chart(payload, shape):
    """Redisplay one verified graph without regenerating its observations or citations."""
    if not payload or shape not in {"line", "bar", "pie", "table"} or len(payload.get("visuals") or []) != 1:
        return None
    try:
        output = PipelineOutput.model_validate(payload)
        visual = output.visuals[0]
        provenance = dict(visual.provenance or {})
        intent = provenance.get("intent")
        if (intent not in {"grouped_total", "public_series"}
                or output.confidence <= 0 or output.clarification):
            return None
        props = visual.props
        if visual.visual_type == "table" and provenance.get("series_name"):
            # Only round-trip tables created from a single verified series.
            labels, numbers = zip(*props["values"], strict=True)
            props = {"labels": list(labels), "datasets": [
                {"name": provenance.pop("series_name"), "values": list(numbers)}
            ]}
            if currency := provenance.pop("series_currency", None):
                props["currency"] = currency
        elif visual.visual_type != "graph":
            return None
        labels, datasets = props["labels"], props["datasets"]
        if len(datasets) != 1 or not labels or len(labels) != len(datasets[0]["values"]):
            return None
        values = [Decimal(str(n)) for n in datasets[0]["values"]]
        if not all(n.is_finite() for n in values):
            return None
        temporal = all(re.fullmatch(r"\d{4}(?:-\d\d(?:-\d\d)?)?", x) for x in labels)
        if shape == "line" and (not temporal or labels != sorted(labels)):
            return None
        if shape == "pie" and (intent != "grouped_total" or temporal or min(values) < 0 or not sum(values)):
            return None
        if shape == "table":
            name = datasets[0]["name"]
            provenance["series_name"] = name
            column = name.removesuffix(" (SUM)")
            if currency := props.get("currency"):
                provenance["series_currency"] = currency
                column += f" ({currency})"
            dimension = provenance.get("dimension") or visual.title.partition(" by ")[2] or "Group"
            visual.visual_type = "table"
            visual.props = {"columns": [dimension.capitalize(), column],
                            "values": [list(row) for row in zip(labels, datasets[0]["values"])]}
        else:
            visual.visual_type = "graph"
            visual.props = {**props, "chart_type": shape}
        visual.provenance = provenance
        output.query_log_id = None
        output.thinking = ["Reused the previous observations and sources in this conversation"]
        output.followups = ["How much did it change?"] if temporal else []
        if shape == "pie":
            largest = values.index(max(values))
            output.answer = output.summary = f"{labels[largest]} accounts for {max(values) / sum(values):.1%} of the displayed total."
        return output
    except (TypeError, ValueError, KeyError, ArithmeticError):
        return None
