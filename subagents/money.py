"""Money sub-agent: exchange rate and 90-day trend (Frankfurter, from the traveler's home currency),
plus cash, cards, and tipping from the country's Wikivoyage "Buy" section. Missing data is reported
as missing, never filled in. The model writes the facts (each with a topic for the page's tiles);
code fills the rate, currencies, and 90-day series (finish_money)."""

import json
import re
import math
from datetime import date, timedelta

from agents import Agent, RunContextWrapper, function_tool
from pydantic import BaseModel

from http_cache import NotFound, Unavailable, get_json
from llm import REPEAT_CALL, SETTINGS, SUBAGENT_MODEL, first_call, keep_tool_data
from schemas import Fact, MoneyFindings, RatePoint, RateTrend, TripRequest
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
            "series": [[day, v] for day, v in series],  # for the page's sparkline: kept from the model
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
    data = await gather_money(ctx.context.request)
    keep_tool_data(ctx, "money", data)
    return json.dumps(for_model(data), ensure_ascii=False)  # real characters, not \u escapes


def for_model(data: dict) -> dict:
    """The tool's data without the 90-day series: ~60 numbers the model doesn't need."""
    if not isinstance(data.get("rate"), dict):
        return data
    rate = dict(data["rate"])
    if "trend" in rate:
        rate["trend"] = {k: v for k, v in rate["trend"].items() if k != "series"}
    return {**data, "rate": rate}


class MoneyAnswer(BaseModel):
    """What the model returns: only the facts. finish_money adds the numbers from the tool's data."""

    facts: list[Fact]


TOPICS = ("rate", "cash", "cards", "tipping", "other", "note")
# Words of the Wikivoyage notes (fetch_money_sections): a fact holding one is about the source, not a tip
NOTE_WORDS = ("buy > money", "wikivoyage could not be reached", "wikivoyage has no article")


def money_topic(fact: Fact) -> str:
    """The fact's topic: "note" for a note about where the advice comes from (kept for the record and
    the evals, but shown neither on the page's tiles nor to the Writer), else the model's topic, and
    "other" for a topic outside TOPICS."""
    if fact.topic != "rate" and any(w in fact.text.lower() for w in NOTE_WORDS):
        return "note"
    return fact.topic if fact.topic in TOPICS else "other"


def finish_money(answer: MoneyAnswer, data: dict | None) -> MoneyFindings:
    """The findings the run keeps: the model's facts (source notes get topic "note", a topic outside
    TOPICS becomes "other"), and the rate, its date, the currencies, and the 90-day trend exactly as
    Frankfurter gave them."""
    rate = (data or {}).get("rate") or {}
    facts = [f.model_copy(update={"topic": money_topic(f)}) for f in answer.facts]
    trend = rate.get("trend")
    return MoneyFindings(
        rate=rate.get("rate") if rate.get("available") else None,
        rate_date=rate.get("date") if rate.get("available") else None,
        facts=facts,
        base=rate.get("base"),
        quote=rate.get("quote"),
        trend=RateTrend(**{k: v for k, v in trend.items() if k != "series"},
                        series=[RatePoint(date=d, rate=v) for d, v in trend["series"]]) if trend else None,
    )


# 3 to 6 facts: a judgment call to keep the briefing short, raised from 5 after a Japan eval run
# gave 6. If eval results (the "facts" count in evals/results/money.jsonl) keep hitting 6, raise it.
money_agent = Agent(
    name="Money",
    instructions="""\
You report on money for a trip. Call get_money_info once.

Return 3 to 6 facts, never more than 6, with ids M1, M2, ..., each citing the source the tool
named, and each with a topic: rate, cash, cards, tipping, other, or note (M1's topic is rate).
1. The rate (1 home currency = rate local currency, with its date) and its 90-day trend, or that
   no rate is available.
2. Cash, cards, and tipping, from the Wikivoyage sections.
If the tool's money_advice has a note (a missing article or a missing Buy > Money section), state
that note in one fact with topic note, and keep it out of the other facts. State only facts in the tool's data; never add any from general knowledge.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_money_info],
    output_type=MoneyAnswer,
)


def local_amounts(rate: float | None) -> list[float]:
    """Round amounts of the local currency for the page's reverse converter, sized to the rate: about
    what 10, 50, and 100 of the home currency buy (1,000 / 5,000 / 10,000 for JPY from USD). At least 1."""
    if not rate or rate <= 0:
        return []
    step = max(1, 10 ** round(math.log10(rate * 10)))
    return [step, 5 * step, 10 * step]


# --- Amounts the traveler asks about ("how much is 200 euros in dollars?"), converted in code ---

CONVERTED_SOURCE = FRANKFURTER_SOURCE + "; amount converted in code at that rate"
DOLLARS = ("USD", "CAD", "AUD", "NZD", "SGD", "HKD", "TWD", "MXN")
PESOS = ("MXN", "ARS", "CLP", "COP", "PHP", "UYU", "DOP", "CUP")
# A currency word or symbol -> the codes it can mean; the trip's own currencies pick among them
CURRENCY_WORDS = {
    "euro": ("EUR",), "euros": ("EUR",), "€": ("EUR",),
    "dollar": DOLLARS, "dollars": DOLLARS, "bucks": DOLLARS, "$": DOLLARS,
    "pound": ("GBP",), "pounds": ("GBP",), "quid": ("GBP",), "£": ("GBP",),
    "yen": ("JPY",), "¥": ("JPY", "CNY"), "yuan": ("CNY",), "rmb": ("CNY",),
    "peso": PESOS, "pesos": PESOS, "franc": ("CHF",), "francs": ("CHF",), "won": ("KRW",),
    "rupee": ("INR",), "rupees": ("INR",), "baht": ("THB",), "krona": ("SEK", "ISK"), "kronor": ("SEK",),
    "krone": ("NOK", "DKK"), "kroner": ("NOK", "DKK"), "zloty": ("PLN",), "real": ("BRL",), "reais": ("BRL",),
}
_NUM = r"(\d[\d,]*(?:\.\d+)?)\s*(k)?"
_WORD = r"([a-zA-Z]{3,7}|[€$£¥])"


def _code(word: str, base: str, quote: str) -> str | None:
    """Which of the trip's two currencies a word, symbol, or ISO code means, if either."""
    w = word.lower()
    options = CURRENCY_WORDS.get(w, (word.upper(),) if len(word) == 3 else ())
    return next((c for c in (base, quote) if c in options), None)


def asked_amounts(text: str, base: str, quote: str) -> list[tuple[float, str]]:
    """Amounts of the trip's home or local currency in the text, as (amount, ISO code): "€200",
    "200 euros", "50 USD", or a bare "200" with "in dollars" (then it is the other currency)."""
    found: list[tuple[float, str]] = []

    def amount(num: str, k: str | None) -> float:
        return float(num.replace(",", "")) * (1000 if k else 1)

    for m in re.finditer(rf"([€$£¥])\s?{_NUM}", text):
        if code := _code(m[1], base, quote):
            found.append((amount(m[2], m[3]), code))
    for m in re.finditer(rf"{_NUM}\s*{_WORD}\b", text):
        if code := _code(m[3], base, quote):
            found.append((amount(m[1], m[2]), code))
    if not found:  # "how much is 200 in dollars": 200 of the other currency
        target = re.search(rf"\bin(?:to)?\s+{_WORD}", text)
        bare = re.search(rf"(?<![\d.]){_NUM}(?![\d.%])", text)
        if target and bare and (to := _code(target[1], base, quote)):
            found.append((amount(bare[1], bare[2]), quote if to == base else base))
    return list(dict.fromkeys(found))


def _show(n: float) -> str:
    return f"{n:,.0f}" if n == int(n) else f"{n:,.2f}"


def conversion_facts(text: str, money: MoneyFindings, first_id: int) -> list[Fact]:
    """One fact per amount the question names, converted at the trip's rate: the Writer does no
    arithmetic, so code does it. None without a rate."""
    if not money.rate or not money.base or not money.quote:
        return []
    facts = []
    for amount, code in asked_amounts(text, money.base, money.quote):
        other, value = (money.quote, amount * money.rate) if code == money.base else (money.base, amount / money.rate)
        facts.append(Fact(id=f"M{first_id + len(facts)}", topic="rate", source=CONVERTED_SOURCE,
                          text=f"{_show(amount)} {code} is about {_show(round(value, 2))} {other} at the rate of "
                               f"1 {money.base} = {money.rate} {money.quote} on {money.rate_date}."))
    return facts
