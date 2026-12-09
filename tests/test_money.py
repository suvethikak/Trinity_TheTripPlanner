"""Money data: Frankfurter rate and trend, Wikivoyage money sections. No network, no Gemini."""

import asyncio
from datetime import date

import wikivoyage
from http_cache import NotFound, Unavailable
from schemas import TripRequest
from subagents import money

TODAY = date(2026, 12, 3)

def frankfurter(rates):
    async def get_json(url, params=None):
        if rates is None:
            raise NotFound("404")
        return {"base": params["base"], "rates": rates}

    return get_json

def run(coro):
    return asyncio.run(coro)

def test_rate_and_trend(monkeypatch):
    rates = {"2026-09-04": {"JPY": 150.0}, "2026-10-01": {"JPY": 145.0}, "2026-12-03": {"JPY": 165.0}}
    monkeypatch.setattr(money, "get_json", frankfurter(rates))
    r = run(money.fetch_rate("usd", "jpy", TODAY))
    assert r["available"] and r["rate"] == 165.0 and r["date"] == "2026-12-03"
    assert r["trend"] == {"from_date": "2026-09-04", "from_rate": 150.0, "change_percent": 10.0,
                          "low": 145.0, "high": 165.0,
                          "series": [["2026-09-04", 150.0], ["2026-10-01", 145.0], ["2026-12-03", 165.0]]}

def test_rate_asks_for_90_days_from_home_currency(monkeypatch):
    seen = {}

    async def get_json(url, params=None):
        seen.update(url=url, params=params)
        return {"rates": {"2026-12-03": {"EUR": 0.9}}}

    monkeypatch.setattr(money, "get_json", get_json)
    run(money.fetch_rate("USD", "EUR", TODAY))
    assert seen["url"].endswith("/2026-09-04..")
    assert seen["params"] == {"base": "USD", "symbols": "EUR"}

def test_unsupported_currency_is_unavailable(monkeypatch):
    monkeypatch.setattr(money, "get_json", frankfurter(None))
    r = run(money.fetch_rate("USD", "PEN", TODAY))
    assert r["available"] is False and "PEN" in r["note"] and "rate" not in r

def test_rate_limited_rate_says_so(monkeypatch):
    async def busy(url, params=None):
        raise Unavailable("429")

    monkeypatch.setattr(money, "get_json", busy)
    r = run(money.fetch_rate("USD", "JPY", TODAY))
    assert r["available"] is False and "could not be reached" in r["note"]


def test_rate_limited_wikivoyage_says_so(monkeypatch):
    async def busy(url, params=None):
        raise Unavailable("429")

    monkeypatch.setattr(wikivoyage, "get_json", busy)
    r = run(money.fetch_money_sections("Japan"))
    assert r["sections"] == {} and "could not be reached" in r["note"]


def test_same_currency_needs_no_call(monkeypatch):
    async def fail(*a, **k):
        raise AssertionError("no API call expected")

    monkeypatch.setattr(money, "get_json", fail)
    r = run(money.fetch_rate("EUR", "EUR", TODAY))
    assert r["rate"] == 1.0 and "trend" not in r

def wikivoyage_api(extract, missing=False):
    async def get_json(url, params=None):
        page = {"title": params["titles"], **({"missing": True} if missing else {"extract": extract})}
        return {"query": {"pages": [page]}}

    return get_json

WITH_MONEY = "== Buy ==\n=== Money ===\nCards everywhere.\n=== Tipping ===\nRound up.\n== Eat ==\nx"
NO_MONEY = "== Buy ==\nYen.\n=== Cash ===\nCash is king.\n=== ATMs ===\nAt convenience stores.\n=== Tipping ===\nNone.\n"
NOTHING = "== Buy ==\nSouvenirs.\n=== Shopping ===\nMalls.\n"

def test_money_and_tipping_sections(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api(WITH_MONEY))
    r = run(money.fetch_money_sections("France"))
    assert r["sections"] == {"Buy > Money": "Cards everywhere.", "Buy > Tipping": "Round up."}
    assert r["money_section_missing"] is False and "note" not in r
    assert r["source"].startswith("https://en.wikivoyage.org/wiki/France#Buy") and "CC BY-SA 4.0" in r["source"]

def test_falls_back_and_says_money_is_missing(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api(NO_MONEY))
    r = run(money.fetch_money_sections("Japan"))
    assert list(r["sections"]) == ["Buy > Cash", "Buy > ATMs", "Buy > Tipping"]
    assert r["money_section_missing"] is True and "no Buy > Money" in r["note"]

def test_no_sections_at_all(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api(NOTHING))
    r = run(money.fetch_money_sections("Testland"))
    assert r["sections"] == {} and "no Buy > Money" in r["note"]

def test_missing_article(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api("", missing=True))
    r = run(money.fetch_money_sections("Narnia"))
    assert r["article_found"] is False and r["money_section_missing"] is True

def test_long_sections_are_cut(monkeypatch):
    long = "== Buy ==\n=== Money ===\n" + "a" * 10000 + "\n"
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api(long))
    r = run(money.fetch_money_sections("Testland"))
    assert len(r["sections"]["Buy > Money"]) == money.MAX_SECTION_CHARS

def test_gather_uses_home_currency_and_country(monkeypatch):
    seen = []

    async def fake_rate(home, local):
        seen.append((home, local))
        return {}

    async def fake_sections(country):
        seen.append(country)
        return {}

    monkeypatch.setattr(money, "fetch_rate", fake_rate)
    monkeypatch.setattr(money, "fetch_money_sections", fake_sections)
    request = TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=TODAY,
                          end_date=TODAY, home_currency="USD", local_currency="JPY", request_text="hi")
    run(money.gather_money(request))
    assert seen == [("USD", "JPY"), "Japan"]


CARDS_UNDER_SHOPPING = (
    "== Buy ==\n=== Money ===\nPesos.\n==== ATMs ====\nIn banks.\n=== Shopping ===\nMarkets.\n"
    "==== Credit and debit cards ====\nVisa works.\n==== Bargaining ====\nHaggle.\n=== Tipping ===\n10%.\n"
)


def test_cards_outside_money_are_added_without_shopping_or_repeats(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api(CARDS_UNDER_SHOPPING))
    r = run(money.fetch_money_sections("Mexico"))
    assert list(r["sections"]) == ["Buy > Money", "Buy > Credit and debit cards", "Buy > Tipping"]
    assert r["sections"]["Buy > Credit and debit cards"] == "Visa works."
    assert "Markets." not in str(r["sections"]) and "Haggle." not in str(r["sections"])


def test_model_does_not_see_the_series_and_finish_fills_the_numbers():
    from schemas import Fact

    data = {"rate": {"available": True, "base": "USD", "quote": "JPY", "rate": 165.0, "date": "2026-12-03",
                     "trend": {"from_date": "2026-09-04", "from_rate": 150.0, "change_percent": 10.0, "low": 145.0,
                               "high": 165.0, "series": [["2026-09-04", 150.0], ["2026-12-03", 165.0]]}},
            "money_advice": {}}
    assert "series" not in money.for_model(data)["rate"]["trend"] and "series" in data["rate"]["trend"]
    answer = money.MoneyAnswer(facts=[Fact(id="M1", text="1 USD = 165 JPY.", source="F", topic="rate"),
                                      Fact(id="M2", text="Tip nobody.", source="W", topic="Tipping advice")])
    out = money.finish_money(answer, data)
    assert (out.rate, str(out.rate_date), out.base, out.quote) == (165.0, "2026-12-03", "USD", "JPY")
    assert [(p.rate) for p in out.trend.series] == [150.0, 165.0] and out.trend.low == 145.0
    assert [f.topic for f in out.facts] == ["rate", "other"]


def test_finish_without_a_rate():
    data = {"rate": {"available": False, "base": "USD", "quote": "PEN", "note": "none"}, "money_advice": {}}
    out = money.finish_money(money.MoneyAnswer(facts=[]), data)
    assert out.rate is None and out.rate_date is None and out.trend is None and out.quote == "PEN"


def test_source_notes_become_note_topic():
    from schemas import Fact
    src = "https://en.wikivoyage.org/wiki/Japan#Buy"
    facts = [
        Fact(id="M1", text="1 USD = 150 JPY on Dec 9.", source="Frankfurter", topic="rate"),
        Fact(id="M2", text="Wikivoyage's Japan article has no Buy > Money section, so cash and card advice "
                           "comes from its Cash and ATMs sections.", source=src, topic="other"),
        Fact(id="M3", text="Many small shops take only cash.", source=src, topic="cash"),
        Fact(id="M4", text="Tipping is not customary.", source=src, topic="tips"),
    ]
    out = money.finish_money(money.MoneyAnswer(facts=facts), {"rate": {}})
    assert [f.topic for f in out.facts] == ["rate", "note", "cash", "other"]
