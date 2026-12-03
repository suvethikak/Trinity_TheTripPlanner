"""Money sub-agent: exchange rate and 90-day trend (Frankfurter, from the traveler's home currency),
plus cash, cards, and tipping from the country's Wikivoyage "Buy" section. Missing data is reported
as missing, never filled in."""

import json
from datetime import date, timedelta

from agents import Agent, RunContextWrapper, function_tool

from http_cache import NotFound, Unavailable, get_json
from llm import REPEAT_CALL, SETTINGS, SUBAGENT_MODEL, first_call
from schemas import MoneyFindings, TripRequest
from wikivoyage import ARTICLE_URL, LICENSE, fetch_article, find_section, find_subsections

FRANKFURTER = "https://api.frankfurter.dev/v1"
FRANKFURTER_SOURCE = "Frankfurter (api.frankfurter.dev), European Central Bank reference rates"
TREND_DAYS = 90
# Long sections cost tokens and add little: keep the start of each.
MAX_SECTION_CHARS = 3000
# Subsections of Buy kept besides Money: a heading word starting with one of these.
MONEY_KEYWORDS = ("cash", "card", "credit", "atm", "tip")


async def fetch_rate(home: str, local: str, today: date | None = None) -> dict:
    """Latest rate for 1 home = x local, and its trend over the last 90 days."""
    home, local = home.upper(), local.upper()
    today = today or date.today()
    if home == local:
        return {"available": True, "base": home, "quote": local, "rate": 1.0, "date": today.isoformat(),
                "note": "Home and local currency are the same: no exchange needed.", "source": FRANKFURTER_SOURCE}
    start = (today - timedelta(days=TREND_DAYS)).isoformat()
    try:
        data = await get_json(f"{FRANKFURTER}/{start}..", {"base": home, "symbols": local})
    except NotFound:
        data = {}
    except Unavailable:
        return {"available": False, "base": home, "quote": local, "source": FRANKFURTER_SOURCE,
                "note": "Frankfurter could not be reached (rate limited or down), so there is no exchange rate today."}
    series = [(day, rates[local]) for day, rates in sorted(data.get("rates", {}).items()) if local in rates]
    if not series:
        return {"available": False, "base": home, "quote": local, "source": FRANKFURTER_SOURCE,
                "note": f"Frankfurter has no exchange rate for {home} to {local}."}
    (first_day, first), (last_day, last) = series[0], series[-1]
    values = [v for _, v in series]
    return {
        "available": True,
        "base": home,
        "quote": local,
        "rate": last,
        "date": last_day,
        "trend": {
            "from_date": first_day,
            "from_rate": first,
            "change_percent": round((last - first) / first * 100, 2),
            "low": min(values),
            "high": max(values),
        },
        "source": FRANKFURTER_SOURCE,
    }


async def fetch_money_sections(country: str) -> dict:
    """Cash, cards, and tipping text from the country's Wikivoyage article.

    Uses Buy > Money, plus any other subsection under Buy whose heading is about cash, cards, ATMs,
    or tipping (Mexico keeps cards under Buy > Shopping). Subsections inside Money are not repeated."""
    try:
        article = await fetch_article(country)
    except Unavailable:
        return {"article_found": False, "money_section_missing": True, "sections": {},
                "note": "Wikivoyage could not be reached (rate limited or down), so there is no cash, card, or tipping advice."}
    if not article:
        return {"article_found": False, "money_section_missing": True, "sections": {},
                "note": f"Wikivoyage has no article named {country}."}
    title, text = article
    source = f"{ARTICLE_URL.format(title.replace(' ', '_'))}#Buy (Wikivoyage, {LICENSE})"
    sections = {}
    money = find_section(text, "Buy > Money")
    if money:
        sections["Buy > Money"] = money
    for name, body in find_subsections(text, "Buy", MONEY_KEYWORDS, skip=("Money",)).items():
        sections[f"Buy > {name}"] = body
    sections = {k: v[:MAX_SECTION_CHARS] for k, v in sections.items()}

    result = {"article_found": True, "money_section_missing": money is None, "source": source, "sections": sections}
    if not sections:
        result["note"] = f"Wikivoyage's {title} article has no Buy > Money section and no section on cash, cards, ATMs, or tipping."
    elif money is None:
        used = ", ".join(k.removeprefix("Buy > ") for k in sections if not k.lower().startswith("buy > tip"))
        result["note"] = f"Wikivoyage's {title} article has no Buy > Money section, so cash and card advice comes from its {used} sections."
    return result


async def gather_money(request: TripRequest) -> dict:
    return {
        "rate": await fetch_rate(request.home_currency, request.local_currency),
        "money_advice": await fetch_money_sections(request.country),
    }


@function_tool
async def get_money_info(ctx: RunContextWrapper) -> str:
    """Get today's exchange rate from the traveler's home currency, its 90-day trend, and the
    country's Wikivoyage advice on cash, cards, and tipping."""
    if not first_call(ctx, "get_money_info"):
        return REPEAT_CALL
    return json.dumps(await gather_money(ctx.context.request), ensure_ascii=False)  # real characters, not \u escapes


# 3 to 6 facts: a judgment call to keep the briefing short, raised from 5 after a Japan eval run
# gave 6. If eval results (the "facts" count in evals/results/money.jsonl) keep hitting 6, raise it.
money_agent = Agent(
    name="Money",
    instructions="""\
You report on money for a trip. Call get_money_info once.

Return the rate and its date exactly as the tool gives them; if the rate is not available, return
null for both. Then add 3 to 6 facts, never more than 6, with ids M1, M2, ..., each citing the
source the tool named:
1. The rate (1 home currency = rate local currency, with its date) and its 90-day trend, or that
   no rate is available.
2. Cash, cards, and tipping, from the Wikivoyage sections.
If the tool's money_advice has a note (a missing article or a missing Buy > Money section), state
that note in a fact. State only facts in the tool's data; never add any from general knowledge.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_money_info],
    output_type=MoneyFindings,
)
