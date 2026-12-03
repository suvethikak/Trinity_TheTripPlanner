"""Guide data: Wikivoyage city sections with a country fallback. No network, no Gemini."""

import asyncio
from datetime import date

import wikivoyage
from http_cache import NotFound, Unavailable
from schemas import TripRequest
from subagents import guide

CITY = (
    "Kyoto is a city in Japan.\n== Get around ==\nBuses.\n=== By subway ===\nTwo lines.\n"
    "=== By bicycle ===\nRent one.\n== Buy ==\n=== Money ===\nATMs.\n== Eat ==\nTofu.\n"
)
COUNTRY = "== Get around ==\nTrains.\n== Stay safe ==\nVery safe.\n== Respect ==\nBow.\n"


def wikivoyage_api(articles: dict):
    """Fake MediaWiki API: articles maps title to plain text; other titles are missing."""
    seen = []

    async def get_json(url, params=None):
        title = params["titles"]
        seen.append(title)
        if title not in articles:
            return {"query": {"pages": [{"title": title, "missing": True}]}}
        return {"query": {"pages": [{"title": title, "extract": articles[title]}]}}

    get_json.seen = seen
    return get_json


def run(coro):
    return asyncio.run(coro)


def test_city_sections_with_country_fallback(monkeypatch):
    api = wikivoyage_api({"Kyoto": CITY, "Japan": COUNTRY})
    monkeypatch.setattr(wikivoyage, "get_json", api)
    r = run(guide.fetch_guide_sections("Kyoto", "Japan"))
    assert list(r["sections"]) == ["Get around", "Eat", "Stay safe", "Respect"]
    assert r["sections"]["Get around"]["text"].startswith("Buses.")
    assert r["sections"]["Get around"]["source"].startswith("https://en.wikivoyage.org/wiki/Kyoto#Get_around")
    assert r["sections"]["Stay safe"] == {
        "text": "Very safe.",
        "source": "https://en.wikivoyage.org/wiki/Japan#Stay_safe (Wikivoyage, CC BY-SA 4.0)",
    }
    assert r["notes"] == ["Wikivoyage's Kyoto article has no Stay safe, Respect section, so that part comes from the Japan article."]
    assert "ATMs" not in str(r["sections"])  # Buy is never read: Money covers it


def test_no_country_fetch_when_city_has_everything(monkeypatch):
    full = "Paris, France.\n== Get around ==\na\n== Eat ==\nb\n== Stay safe ==\nc\n== Respect ==\nd\n"
    api = wikivoyage_api({"Paris": full})
    monkeypatch.setattr(wikivoyage, "get_json", api)
    r = run(guide.fetch_guide_sections("Paris", "France"))
    assert api.seen == ["Paris"] and r["notes"] == []


def test_missing_city_uses_country(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api({"Japan": COUNTRY}))
    r = run(guide.fetch_guide_sections("Nowhereville", "Japan"))
    assert r["destination_article"] is None
    assert "no article named Nowhereville" in r["notes"][0]
    assert r["sections"]["Get around"]["source"].startswith("https://en.wikivoyage.org/wiki/Japan#")
    assert "no Eat section" in r["notes"][-1]


def test_city_article_about_another_country_is_not_used(monkeypatch):
    uk = "Cambridge is a university city in England.\n== Get around ==\nPunts.\n"
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api({"Cambridge": uk, "United States": COUNTRY}))
    r = run(guide.fetch_guide_sections("Cambridge", "United States"))
    assert r["sections"]["Get around"]["text"] == "Trains."
    assert "does not mention United States" in r["notes"][0]


def test_destination_is_the_country(monkeypatch):
    api = wikivoyage_api({"Japan": COUNTRY})
    monkeypatch.setattr(wikivoyage, "get_json", api)
    r = run(guide.fetch_guide_sections("Japan", "Japan"))
    assert api.seen == ["Japan"] and "Stay safe" in r["sections"]


def test_api_error_counts_as_missing(monkeypatch):
    async def fail(url, params=None):
        raise NotFound("429")

    monkeypatch.setattr(wikivoyage, "get_json", fail)
    r = run(guide.fetch_guide_sections("Kyoto", "Japan"))
    assert r["sections"] == {} and "no Get around, Eat, Stay safe, Respect section" in r["notes"][-1]


def test_rate_limit_is_not_reported_as_a_missing_article(monkeypatch):
    async def busy(url, params=None):
        raise Unavailable("429")

    monkeypatch.setattr(wikivoyage, "get_json", busy)
    r = run(guide.fetch_guide_sections("Kyoto", "Japan"))
    assert r["sections"] == {} and r["notes"] == [
        "Wikivoyage could not be reached (rate limited or down), so there is no guide for this trip."]


def test_skim_keeps_every_subsection_within_budget():
    section = "Intro.\n" + "".join(f"=== By mode{i} ===\n{'x' * 5000}\n" for i in range(4))
    text = guide.skim(section)
    assert len(text) <= guide.MAX_SECTION_CHARS
    assert text.startswith("Intro.") and all(f"By mode{i}:" in text for i in range(4))


def test_skim_section_without_subsections_keeps_full_budget():
    assert len(guide.skim("y" * 5000)) == guide.MAX_SECTION_CHARS


def test_skim_short_section_unchanged():
    assert guide.skim("Walk.\n=== By bus ===\nCheap.") == "Walk.\n\nBy bus: Cheap."


def test_gather_uses_destination_and_country(monkeypatch):
    seen = []

    async def fake(destination, country):
        seen.append((destination, country))
        return {}

    monkeypatch.setattr(guide, "fetch_guide_sections", fake)
    day = date(2026, 12, 3)
    request = TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=day,
                          end_date=day, home_currency="USD", local_currency="JPY", request_text="hi")
    run(guide.gather_guide(request))
    assert seen == [("Kyoto", "Japan")]
