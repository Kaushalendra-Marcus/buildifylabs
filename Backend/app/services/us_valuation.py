"""Current US public-company revenue rankings joined to equity values by ticker."""
import asyncio
import re
from datetime import datetime, timezone
from decimal import Decimal
from html.parser import HTMLParser

import httpx

from app.services.llm.pipeline.models import PipelineOutput, VisualOutput, WebSource

BASE = "https://stockanalysis.com"
REVENUE = BASE + "/list/largest-companies-in-the-us-by-revenue/"
CAP = BASE + "/list/largest-us-companies/"
SCALE = {"M": 10**6, "B": 10**9, "T": 10**12}


def valuation_count(query):
    """Only a current, US-wide revenue ranking with requested market values."""
    q = re.sub(r"\bu\.s(?:\.?a)?\b\.?", "us", query.lower())
    # A clarification can repeat the initial request before the selected option.
    if " - " in q and "by revenue" in q.split(" - ")[-1]:
        q = q.split(" - ")[-1]
    if not re.search(r"\bmarket[- ](?:caps?|capitali[sz]ations?)\b", q):
        return None
    if not re.search(r"\b(?:by|ranked on) (?:total |annual |ttm )?revenue\b", q):
        return None
    if re.search(r"\b(?:20\d\d|last|past|historical|forecast|private|sector|industry|growth|profit|quarterly|stocks? price|excluding|except|technology|banks?|energy|healthcare|tech|retail|software|manufacturing|ai|financial|forecasted|years?|fiscal)\b", q):
        return None
    match = re.search(
        r"\b(?:top|largest)\s+(\d{1,2}|ten)\s+(?:largest )?(?:public(?:ly traded)? )?"
        r"(?:(?:us|usa|american|united states)[ -](?:based )?compan(?:y|ies)|"
        r"compan(?:y|ies) in (?:the )?(?:us|usa|united states))\b", q)
    if match:
        count = 10 if match[1] == "ten" else int(match[1])
        if 1 <= count <= 20:
            return count
    return None


class Ranking(HTMLParser):
    """Use the first table only. Never extract figures from surrounding prose."""
    def __init__(self):
        super().__init__()
        self.cells, self.symbol, self.company = [], "", ""
        self.rows = []
        self.active = False
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table" and not self.rows:
            self.active = True
        if not self.active:
            return
        if tag == "tr":
            self.cells, self.symbol, self.company = [], "", ""
        elif tag in ("td", "th"):
            self.cell = []
        elif tag == "a" and self.cell is not None:
            match = re.fullmatch(r"/stocks/([a-z0-9.-]+)/", dict(attrs).get("href") or "")
            if match:
                self.symbol = match[1].upper()
        elif tag == "div" and self.symbol and not self.company:
            self.company = dict(attrs).get("title") or ""

    def handle_data(self, data):
        if self.active and self.cell is not None:
            self.cell.append(data.strip())

    def handle_endtag(self, tag):
        if not self.active:
            return
        if tag == "table":
            self.active = False
        elif tag in ("td", "th") and self.cell is not None:
            self.cells.append(" ".join(filter(None, self.cell)))
            self.cell = None
        elif tag == "tr":
            self.rows.append((self.cells, self.symbol, self.company))


def ranking(html, metric):
    parser = Ranking()
    try:
        parser.feed(html)
    except (ValueError, AssertionError):
        return {}
    if not parser.rows or parser.rows[0][0][1:3] != ["Company", metric]:
        return {}
    result = {}
    last = Decimal("Infinity")
    for cells, ticker, name in parser.rows[1:]:
        if (len(cells) < 4 or cells[-1] != "United States" or not name or not ticker
                or ticker in result or cells[0] != str(len(result) + 1)
                or not cells[1].endswith(" " + ticker)):
            break
        amount = re.fullmatch(r"\$?(\d{1,6}(?:\.\d{1,6})?)([MBT])", cells[2])
        if not amount:
            break
        value = Decimal(amount[1]) * SCALE[amount[2]]
        if not 0 < value <= last:
            break
        last = value
        result[ticker] = (name, "$" + cells[2].lstrip("$"))
    return result


async def _read(client, url):
    try:
        response = await client.get(url)
        response.raise_for_status()
        return response.text
    except httpx.HTTPError:
        return ""


async def valuation_answer(count):
    sources = []
    now = datetime.now(timezone.utc)

    def cite(title, url):
        sources.append(WebSource(title=title, url=url, provider="Stock Analysis",
                                 retrieved_at=now.isoformat()))
        return f"[{len(sources)}]"

    async with httpx.AsyncClient(timeout=6) as client:
        revenue_page, cap_page = await asyncio.gather(_read(client, REVENUE), _read(client, CAP))
        leaders = list(ranking(revenue_page, "Revenue").items())[:count]
        if len(leaders) != count:
            answer = (f"I couldn’t verify the top {count} U.S. public companies by revenue. "
                      "A market-cap ranking would select a different group.")
            return PipelineOutput(answer=answer, summary=answer, confidence=0, visuals=[], insights=[],
                                  recommendations=[], root_causes=[], news_context=[], anomalies=[])
        rank_ref = cite("U.S. public companies by trailing 12-month revenue", REVENUE)
        caps = ranking(cap_page, "Market Cap")
        values = {ticker: caps[ticker][1] for ticker, (name, _) in leaders
                  if ticker in caps and caps[ticker][0] == name}
        refs = [cite("U.S. companies by market capitalization", CAP)] if values else []
        # A revenue leader may fall outside the first page by capitalization.
        missing = [ticker for ticker, _ in leaders if ticker not in values][:4]
        urls = [f"{BASE}/stocks/{t.lower()}/market-cap/" for t in missing]
        pages = await asyncio.gather(*(_read(client, url) for url in urls))
        for ticker, url, page in zip(missing, urls, pages):
            if f"({ticker}) stock" not in page:
                continue
            match = re.search(
                r"has a market cap or net worth of \$(\d{1,6}(?:\.\d{1,6})?) (million|billion|trillion) "
                r"as of ([A-Z][a-z]+ \d{1,2}, 20\d\d)\.", page)
            if not match:
                continue
            try:
                age = (now.date() - datetime.strptime(match[3], "%B %d, %Y").date()).days
            except ValueError:
                continue
            if 0 <= age <= 7:
                values[ticker] = "$" + match[1] + match[2][0].upper()
                refs.append(cite(f"{ticker} market capitalization · {match[3]}", url))

    rows = [[i, f"{name} ({t})", revenue, values.get(t, "—")]
            for i, (t, (name, revenue)) in enumerate(leaders, 1)]
    answer = f"**{leaders[0][1][0]}** ranked first with {leaders[0][1][1]} in trailing 12-month revenue {rank_ref}."
    if values:
        answer += f" Market caps are shown in revenue order {' '.join(refs)}."
    if len(values) < count:
        answer += " I couldn’t verify market caps for " + ", ".join(t for t, _ in leaders if t not in values) + "."
    table = VisualOutput(
        visual_type="table", title=f"Top {count} U.S. public companies by revenue",
        subtitle=f"USD · Revenue over the past 12 months · Retrieved {now:%b %d, %Y} UTC",
        props={"columns": ["Rank", "Company", "Revenue", "Market cap"], "values": rows},
        provenance={"intent": "us_revenue_valuation", "units": "USD",
                    "source_ids": [f"web:{i}" for i in range(len(sources))]},
    )
    return PipelineOutput(answer=answer, summary=answer, visuals=[table], web_sources=sources,
                          confidence=0.9 if len(values) == count else 0.6, insights=[],
                          root_causes=[], recommendations=[], news_context=[], anomalies=[],
                          thinking=["Checked U.S. revenue ranks", "Matched market caps by ticker"])
