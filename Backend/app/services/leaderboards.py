"""Keep model leaderboard rows together through search budgeting and display."""
import re

from app.services.llm.pipeline.models import PipelineOutput, VisualOutput

# Defaults only for open-ended model rankings. Named tests retain their own query.
TESTS = {
    "Coding": "SWE-bench Verified",
    "Reasoning": "GPQA Diamond",
}


def leaderboard_request(query):
    text = (query or "").lower()
    count = re.search(r"\btop\s+([2-9]|10|three|five)\b", text)
    if not count or not re.search(r"\b(?:models?|llms?)\b", text):
        return None
    if not re.search(r"\bcoding\b", text) or not re.search(r"\bre(?:a|sa|asa)?soning\b", text):
        return None
    if re.search(r"\b(?:price|cost|open.source|free|gpt|claude|gemini|bench|gpqa|humaneval|aime|20\d\d)\b", text):
        return None
    return int({"three": "3", "five": "5"}.get(count[1], count[1]))


def _cells(line):
    return [part.strip().strip("*").replace("\\#", "#") for part in line.strip().strip("|").split("|")]


def _rows(text, test, count):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not line.lstrip().startswith("|") or "model" not in line.lower():
            continue
        header = [cell.lower() for cell in _cells(line)]
        if "model" not in header:
            continue
        context = re.sub(r"[^a-z0-9]", "", " ".join(lines[max(0, i-6):i+1]).lower())
        if re.sub(r"[^a-z0-9]", "", test.lower()) not in context:
            continue
        score = next((header.index(key) for key in (test.lower(), "score", "% resolved", "accuracy")
                      if key in header), None)
        rank = next((header.index(key) for key in ("rank", "#") if key in header), None)
        if score is None or rank is None:
            continue
        rows = {}
        for raw in lines[i+1:]:
            if re.fullmatch(r"[\s|:-]+", raw):
                continue
            cells = _cells(raw)
            if len(cells) != len(header) or cells[rank].lstrip("#") != str(len(rows)+1):
                break
            name = cells[header.index("model")]
            if name in rows or not re.fullmatch(r"[\w .()/+:–‑-]{1,70}", name):
                break
            if not re.fullmatch(r"\d{1,3}(?:\.\d{1,4})?%?", cells[score]):
                break
            value = float(cells[score].rstrip("%"))
            if value > min(rows.values(), default=100):
                break
            rows[name] = value
            if len(rows) == count:
                stamp = re.search(
                    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
                    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?) 20\d\d\b",
                    " ".join(lines[max(0, i-2):i]),
                )
                return rows, stamp[0] if stamp else None
    return None


def select_boards(texts, sources, count):
    """Select a complete linked table per task before long unrelated pages crowd it out."""
    selected = {}
    for index, (text, source) in enumerate(zip(texts, sources)):
        url = source.get("url") or ""
        if not url.startswith(("https://", "http://")):
            continue
        for skill, test in TESTS.items():
            board = _rows(text, test, count)
            if board is None:
                continue
            rows, stamp = board
            priority = (str(source.get("published_date") or "")[:10], source.get("score") or 0)
            if skill not in selected or priority > selected[skill][0]:
                selected[skill] = (priority, index, rows, stamp)
    return selected


def leaderboard_answer(count, texts, sources):
    selected = select_boards(texts, sources, count)
    cards = []
    summary = []
    for skill, test in TESTS.items():
        if skill not in selected:
            summary.append(f"I couldn’t verify the top {count} on {test}.")
            continue
        _, index, rows, stamp = selected[skill]
        leader = next(iter(rows))
        summary.append(f"**{leader}** ranks first in this {test} table [{index+1}].")
        cards.append(VisualOutput(
            visual_type="graph", title=skill, subtitle=f"{test} · {stamp or 'Undated'}",
            props={"chart_type": "bar", "labels": list(rows),
                   "datasets": [{"name": test, "values": list(rows.values())}]},
            provenance={"metric": test, "units": "percent", "source_ids": [f"web:{index}"],
                        "entities": list(rows), "data_points": rows, "intent": "leaderboard"},
        ))
    if cards:
        summary.append("The sources don’t establish a current overall ranking.")
    answer = " ".join(summary)
    return PipelineOutput(answer=answer, summary=answer, visuals=cards,
                          confidence=0.5 if cards else 0, insights=[], root_causes=[],
                          recommendations=[], news_context=[], anomalies=[])
