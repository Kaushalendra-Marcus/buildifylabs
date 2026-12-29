"""Compare a single source's annual company series without mixing in run rates."""
import re
from datetime import date

from app.services.llm.pipeline.models import PipelineOutput, VisualOutput


def ranking_window(query):
    """Unspecified company cohort, ranked by AI segment revenue."""
    text = (query or "").lower()
    words = "two three four five six seven eight nine ten".split()
    text = re.sub(r"\b(" + "|".join(words) + r")\b", lambda m: str(words.index(m[0])+2), text)
    if not re.search(r"\b(?:ai|artificial intelligence)[ -]+(?:segment |related )?revenues?\b", text):
        if not (re.search(r"\bai companies\b", text) and re.search(r"\brevenues?\b", text)):
            return None
    if re.search(r"\b(?:countries|europe|india|china|uk|us|asia|within|based in|located in)\b", text):
        return None
    top = re.search(r"\btop\s+([2-9]|10)\s+(?:ai )?companies\b", text)
    span = re.search(r"\b(?:last|past|previous)\s+([2-9]|10)[ -]+years?\b", text)
    if not top or not span or re.search(r"\b(?:forecast|predict|quarterly|monthly|arr|projected)\b", text):
        return None
    return int(top[1]), int(span[1])


_MONEY = re.compile(r"\$(\d{1,6}(?:\.\d{1,6})?)\s*(M|B|million|billion)", re.I)


def _cells(line):
    return [part.strip().strip("*") for part in line.strip().strip("|").split("|")]


def _tables(text, count, span, end):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not re.match(r"^\s*\|\s*Company\s*\|", line, re.I):
            continue
        heading = " ".join(lines[max(0, i-3):i]).lower()
        if not re.search(r"\bai\b", heading) or "revenue" not in heading:
            continue
        if re.search(r"\b(?:arr|forecast|projected|annualized|run.rates?|valuation|market cap|total company)\b", heading):
            continue
        columns = _cells(line)[1:]
        years = [y for y in columns if re.fullmatch(r"20\d\d", y)]
        if len(years) < span or len(set(years)) != len(years):
            continue
        labels = sorted(y for y in years if int(y) <= end)[-span:]
        if len(labels) != span or any(int(y) != int(labels[0])+j for j, y in enumerate(labels)):
            continue
        rows = {}
        for row in lines[i+1:]:
            if re.fullmatch(r"[\s|:-]+", row):
                continue
            if not row.lstrip().startswith("|"):
                break
            cells = _cells(row.split("| [...]")[0])
            name = cells[0]
            if len(cells) != len(columns)+1 or not re.fullmatch(r"[\w .&'()-]{1,64}", name):
                break
            if name.lower() in {"total", "others", "other", "average"}:
                continue
            amounts = [_MONEY.fullmatch(cells[1+columns.index(y)]) for y in labels]
            if not all(amounts) or name in rows:
                continue
            rows[name] = [round(float(m[1]) * (1e9 if m[2].lower().startswith("b") else 1e6))
                          for m in amounts]
        if len(rows) >= count:
            ranked = sorted(rows.items(), key=lambda pair: pair[1][-1], reverse=True)
            yield labels, ranked[:count], not bool(re.search(r"\bai (?:segment|revenues?)\b", heading))


def annual_ranking(query, snippets, sources):
    window = ranking_window(query)
    if not window:
        return None
    count, span = window
    end = date.today().year - 1
    requested = f"{end-span+1}–{end}"
    candidates = (
        (labels, rows, ref, general)
        for ref, (text, source) in enumerate(zip(snippets, sources), 1)
        if str(source.get("url") or "").startswith(("https://", "http://"))
        for labels, rows, general in _tables(text, count, span, end)
    )
    best = max(candidates, key=lambda item: item[0][-1], default=None)
    visuals = []
    answer = (f"I couldn’t verify a top {count} for AI revenue in {requested}. "
              "A company’s total sales or current run rate can’t establish its annual AI revenue.")
    if best:
        labels, rows, ref, general = best
        period = f"{labels[0]}–{labels[-1]}"
        answer = (f"Among the companies in this source, **{rows[0][0]}** had the highest "
                  f"estimated AI revenue in {labels[-1]} [{ref}].")
        if int(labels[-1]) < end:
            answer = (f"I couldn’t verify a ranking for **{requested}**. "
                      f"The comparison below covers **{period}** only [{ref}].")
        if general:
            answer = (f"**{rows[0][0]}** leads this source’s {labels[-1]} estimates [{ref}]. "
                      "This comparison may include products and company-wide sales. These estimates "
                      "don’t establish a global ranking by AI segment revenue.")
            if int(labels[-1]) < end:
                answer = f"I couldn’t verify {requested}. " + answer
        visuals.append(VisualOutput(
            visual_type="graph", title=f"AI revenue estimates · {period}",
            subtitle=f"Top {count} in this source by {labels[-1]} revenue · USD",
            props={"chart_type": "line", "labels": labels, "currency": "USD",
                   "datasets": [{"name": name, "values": values} for name, values in rows]},
            provenance={"source_ids": [f"web:{ref-1}"], "units": "USD", "timeframe": period,
                        "metric": "AI revenue estimates", "entities": [name for name, _ in rows]},
        ))
    return PipelineOutput(
        answer=answer, summary=answer, visuals=visuals, confidence=0.45 if best else 0,
        insights=[], root_causes=[], recommendations=[], news_context=[], anomalies=[],
    )
