"""Annual company revenue for a follow-up about a model leaderboard."""
import re
from dataclasses import dataclass
from datetime import date

from app.services.llm.pipeline.models import PipelineOutput, VisualOutput

_FAMILIES = {
    "Claude": "Anthropic", "GPT": "OpenAI", "Gemini": "Alphabet",
    "Grok": "xAI", "Llama": "Meta", "DeepSeek": "DeepSeek", "Qwen": "Alibaba",
}


def board_providers(visuals):
    companies = []
    for visual in visuals or []:
        if not isinstance(visual, dict) or (visual.get("provenance") or {}).get("intent") != "leaderboard":
            continue
        for label in visual.get("props", {}).get("labels", []):
            family = re.split(r"[\s\-‑]", str(label).strip())[0]
            provider = _FAMILIES.get(family)
            if provider and provider not in companies:
                companies.append(provider)
    return companies


def resolve_request(query, prior):
    """Use only the immediately preceding turn in the same conversation."""
    if not re.search(r"\brevenues?\b", query, re.I):
        return None
    span = re.search(r"\b(?:last|past|previous)\s+([2-9]|10)\s+years?\b", query, re.I)
    if not span or re.search(r"\b(monthly|quarterly|forecast|profit|growth|arr|per model)\b", query, re.I):
        return None
    named = [name for name in _FAMILIES.values() if re.search(rf"\b{name}\b", query, re.I)]
    if named:
        match = re.fullmatch(
            r"(?:compare\s+)?(?:annual\s+)?(?:company\s+)?revenues? (?:for|of) ([\w, ]+?) "
            r"(?:(?:over|in|for) )?(?:the )?(?:last|past|previous) \d+ years[.?]?", query.strip(), re.I,
        )
        if not match:
            return None
        names = re.sub(r",?\s+and\s+", ",", match[1], flags=re.I)
        if {c.strip().lower() for c in names.split(",")} != {c.lower() for c in named}:
            return None
        companies = named
    elif re.search(r"\b(these|those|their|them|above|same)\b", query, re.I) and not re.search(r"\b(?:model|api|product|segment|cloud|ai.only)\s+revenues?\b", query, re.I):
        companies = (prior or {}).get("model_providers") or []
    else:
        return None
    if not companies or any(c not in _FAMILIES.values() for c in companies):
        return None
    end = date.today().year
    return RevenueRequest(tuple(companies), tuple(range(end-int(span[1]), end)))


def _cells(line):
    return [cell.strip().strip("*") for cell in line.strip().strip("|").split("|")]


def annual_values(text, company, years):
    """Read only the revenue column, with explicit year and USD units."""
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        cols = [c.casefold() for c in _cells(line)]
        if cols[0] not in ("year", "fiscal year end", "fiscal year"):
            continue
        header = company.casefold() + " revenue"
        if header in cols:
            column = cols.index(header)
        elif "revenue" in cols and re.match(rf"^{company}\b", text.strip(), re.I):
            column = cols.index("revenue")
        else:
            continue
        if re.search(r"\b(annualized|run.rate|arr|monthly|segment)\b", " ".join(lines[max(0,idx-2):idx]), re.I):
            continue
        values = {}
        for row in lines[idx+1:]:
            if re.fullmatch(r"[\s|:-]+", row):
                continue
            if not row.strip().startswith("|"):
                break
            cells = _cells(row)
            if len(cells) != len(cols):
                break
            year = re.fullmatch(r"(?:Dec 31, |FY\s*)?(20\d\d)", cells[0])
            value = re.fullmatch(r"(\$)?(\d+(?:\.\d+)?)\s*(million|billion|M|B)", cells[column], re.I)
            if re.search(r"\b(projected|forecast|projection|monthly|quarterly|ARR|annualized)\b", row, re.I):
                continue
            if not year or int(year[1]) not in years or not value:
                continue
            if not value[1] and not re.search(r"\bUSD\b", text[:300]):
                continue
            amount = float(value[2])
            if amount > 1_000_000:
                continue
            values[int(year[1])] = round(amount * (1e6 if value[3].lower().startswith("m") else 1e9))
        if values:
            return values
    return {}


def format_usd(value):
    scale, unit = (1e9, "B") if value >= 1e9 else (1e6, "M")
    return "$" + f"{value/scale:,.3f}".rstrip("0").rstrip(".") + unit


@dataclass(frozen=True)
class RevenueRequest:
    companies: tuple[str, ...]
    years: tuple[int, ...]

    def queries(self):
        period = " ".join(map(str, self.years))
        return [f"{name} annual revenue by year {period} historical revenue table" for name in self.companies]

    def select(self, texts, sources):
        selected = {}
        for i, (text, source) in enumerate(zip(texts, sources)):
            if not str(source.get("url") or "").startswith(("https://", "http://")):
                continue
            for company in self.companies:
                amounts = annual_values(text, company, self.years)
                if not amounts:
                    continue
                # Prefer fiscal statements over equally complete statistics pages.
                if company in selected:
                    old, previous = selected[company]
                    if (len(amounts), "fiscal year" in text.lower()) <= (
                        len(previous), "fiscal year" in texts[old].lower()
                    ):
                        continue
                selected[company] = (i, amounts)
        return selected

    def answer(self, texts, sources):
        selected = self.select(texts, sources)
        rows = []
        for name in self.companies:
            index, values = selected.get(name, (-1, {}))
            label = f"{name} [{index+1}]" if values else name
            rows.append([label, *[format_usd(values[y]) if y in values else "—" for y in self.years]])
        available = sum(len(data) for _, data in selected.values())
        total = len(self.companies)*len(self.years)
        period = f"{self.years[0]}–{self.years[-1]}"
        answer = (f"For **{period}**, I found {available} of the {total} annual figures. "
                  "These are company-wide figures. Private company estimates may vary by source.")
        if "Alphabet" in self.companies:
            answer += " Alphabet is Google’s parent company."
        if not available:
            answer = f"I couldn’t verify annual revenue for {', '.join(self.companies)} in {period}."
        table = VisualOutput(
            visual_type="table", title="Annual company revenue",
            subtitle="USD · Dashes indicate missing figures. Monthly figures and projections are excluded.",
            props={"columns": ["Company", *map(str, self.years)], "values": rows},
            provenance={"intent": "annual_revenue", "metric": "revenue", "units": "USD",
                        "source_ids": [f"web:{i}" for i, _ in selected.values()]},
        )
        return PipelineOutput(answer=answer, summary=answer, visuals=[table] if available else [],
                              confidence=min(0.7, available/total), insights=[], root_causes=[],
                              recommendations=[], news_context=[], anomalies=[],
                              research_state={"model_providers": list(self.companies)})
