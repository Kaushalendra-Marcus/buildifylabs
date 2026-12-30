"""Fetch comparable observations directly from explicitly requested public datasets."""
import math
import re
from datetime import datetime, timezone

import httpx

from app.services.llm.pipeline.models import PipelineOutput, VisualOutput, WebSource
from app.services.us_valuation import Ranking

JPL = "https://ssd.jpl.nasa.gov/planets/phys_par.html"
WORLD_BANK = "https://api.worldbank.org/v2/country/{}/indicator/{}?format=json&per_page=100"
INDICATORS = {
    "population": ("SP.POP.TOTL", "Population", "people"),
    "life expectancy": ("SP.DYN.LE00.IN", "Life expectancy at birth", "years"),
    "gdp": ("NY.GDP.MKTP.CD", "GDP", "current USD"),
}
COUNTRIES = {
    "united states": "USA", "usa": "USA", "us": "USA", "canada": "CAN", "india": "IND",
    "brazil": "BRA", "china": "CHN", "japan": "JPN", "united kingdom": "GBR", "uk": "GBR",
    "germany": "DEU", "france": "FRA", "mexico": "MEX", "australia": "AUS", "italy": "ITA",
}
PLANETS = "mercury venus earth mars jupiter saturn uranus neptune".split()


def _one(query, choices):
    matches = [word for word in choices if re.search(r"\b" + word + r"\b", query)]
    return matches[0] if len(matches) == 1 else None


def _series(answer, title, measure, units, values, kind, provider, url):
    visual = VisualOutput(
        visual_type="graph", title=title, subtitle=f"{provider} · {units}",
        props={"chart_type": kind, "labels": list(values),
               "datasets": [{"name": measure, "values": list(values.values())}]},
        provenance={"intent": "public_series", "units": units, "source_ids": ["web:0"]},
    )
    source = WebSource(title=title, provider=provider, url=url,
                       retrieved_at=datetime.now(timezone.utc).isoformat())
    return PipelineOutput(answer=answer + " [1]", summary=answer, confidence=0.95,
                          visuals=[visual], web_sources=[source], insights=[], news_context=[],
                          root_causes=[], recommendations=[], anomalies=[])


def _bank(query):
    country, metric = _one(query, COUNTRIES), _one(query, INDICATORS)
    years = re.findall(r"\b(?:19|20)\d\d\b", query)
    if not country or not metric or len(years) != 2:
        return None
    start, end = map(int, years)
    if not (1960 <= start < end <= datetime.now(timezone.utc).year and end - start <= 30):
        return None
    # Don't reduce a compound question, regional breakdown or different
    # definition (e.g. real GDP per capita) to the national total.
    rest = re.sub(r"\b(" + country + "|" + metric + r"|world bank)\b", "", query)
    if set(re.findall(r"[a-z]+", rest)) - set(
        "show plot chart graph line bar annual annually yearly by year trend of the in for from "
        "to through using data according between and total a please over time s".split()
    ):
        return None
    return COUNTRIES[country], metric, start, end


def _bank_result(payload, request, url, kind):
    country, metric, start, end = request
    code, label, unit = INDICATORS[metric]
    rows = {}
    for row in payload[1]:
        year = int(row["date"])
        if not start <= year <= end:
            continue
        value = row["value"]
        if (row["countryiso3code"] != country or row["indicator"]["id"] != code
                or year in rows or type(value) not in (int, float) or not math.isfinite(value)):
            return None
        rows[year] = value
    if len(rows) != end - start + 1:
        return None
    values = {str(y): rows[y] for y in range(start, end + 1)}
    name = payload[1][0]["country"]["value"]
    def display(year):
        return f"{rows[year]:,.2f}".rstrip("0").rstrip(".")

    answer = f"{label} in {name} was {display(start)} {unit} in {start} and {display(end)} {unit} in {end}."
    result = _series(answer, f"{name} · {label} by year", label, unit, values, kind, "World Bank", url)
    result.followups = [f"How much did it change from {start} to {end}?"]
    return result


def _planet_request(query):
    names = list(dict.fromkeys(re.findall(r"\b(?:" + "|".join(PLANETS) + r")\b", query)))
    definition = _one(query, ["mean", "equatorial"])
    metric = _one(query, ["diameter", "diameters", "radius", "radii"])
    if not definition or not metric or len(names) < 2:
        return None
    if set(re.findall(r"[a-z]+", query)) - set(PLANETS) - set(
        "compare plot show a the and of in km kilometers kilometres using nasa jpl data bar chart "
        "graph mean equatorial diameter diameters radius radii for please s".split()
    ):
        return None
    return names, definition, "diameter" if metric.startswith("d") else "radius"


def _planet_result(html, request, task):
    names, definition, metric = request
    parser = Ranking()
    parser.feed(html)
    rows = [cells for cells, _, _ in parser.rows]
    column = 2 if definition == "mean" else 1
    if rows[0][:3] != ["Planet", "Equatorial Radius", "Mean Radius"] or rows[1][column] != "(km)":
        return None
    values = {}
    for cells in rows[2:]:
        if not cells or cells[0].lower() not in names:
            continue
        radius = float(cells[column].split()[0])
        if not math.isfinite(radius) or radius <= 0 or cells[0] in values:
            return None
        values[cells[0]] = round(radius * (2 if metric == "diameter" else 1), 4)
    if len(values) != len(names):
        return None
    label = f"{definition} {metric}"
    largest = max(values, key=values.get)
    answer = f"{largest} has the largest {label} of the selected planets at {values[largest]:,} km."
    if task:
        target = _one(task, names)
        if not target or not re.search(r"\b(closest|nearest)\b", task) or re.search(
            r"\b(mass|distance|orbit|temperature|miles|density|gravity|speed|percent)\b|%", task
        ):
            return None
        target = target.title()
        nearest = min(values.keys() - {target}, key=lambda n: abs(values[n] - values[target]))
        delta = values[nearest] - values[target]
        direction = "smaller" if delta < 0 else "larger"
        answer = (f"{nearest} is closest to {target} in {label}. "
                  f"It is about {abs(delta):,.1f} km {direction}.")
    return _series(answer, f"{label.capitalize()} by planet", label.capitalize(), "km",
                   values, "bar", "NASA JPL", JPL)


async def public_series(query):
    """Unsupported requests or incomplete series fall back to ordinary research."""
    task, sep, prior = query.lower().partition(" [previous question: ")
    text = (prior.removesuffix("]") if sep else task).replace("u.s.", "us").replace("u.k.", "uk")
    bank = _bank(text) if not sep and "world bank" in text else None
    planets = _planet_request(text) if re.search(r"\b(nasa|jpl)\b", text) else None
    if not bank and not planets:
        return None
    url = WORLD_BANK.format(bank[0], INDICATORS[bank[1]][0]) if bank else JPL
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            response = await client.get(url)
            response.raise_for_status()
            if bank:
                return _bank_result(response.json(), bank, url, "bar" if "bar" in text else "line")
            return _planet_result(response.text, planets, task if sep else "")
    except (httpx.HTTPError, ValueError, TypeError, IndexError, KeyError, AttributeError, OverflowError):
        return None


def series_followup(query, previous):
    """Replace one dimension of an already verified World Bank request."""
    prior = previous.lower().replace("u.s.", "us").replace("u.k.", "uk")
    if "world bank" not in prior or not _bank(prior):
        return None
    task = query.lower().strip().rstrip("?.!").replace("u.s.", "us").replace("u.k.", "uk")
    match = re.fullmatch(r"(?:what about|how about|and|now for|do the same for|show it for) (?:the )?(.+)", task)
    if not match:
        return None
    target = match[1]
    for options in (COUNTRIES, INDICATORS):
        if target in options:
            original = _one(prior, options)
            return re.sub(r"\b" + original + r"\b", target, prior)
    return None
