"""What the page draws: the findings payload, the packing hint, and the section mappings. No Gemini."""

import json
from datetime import date
from types import SimpleNamespace

import app
from schemas import (ClosureStatus, Fact, GuideFindings, Holiday, MoneyFindings, Place, PlacesFindings, RatePoint,
                     RateTrend, TripRequest, WeatherDay, WeatherFindings)
from subagents.guide import guide_group, guide_groups
from subagents.money import local_amounts
from subagents.weather import packing_hint

XMAS, BOXING = date(2026, 12, 25), date(2026, 12, 26)


def day(d, low, high, rain=None, mm=0.0, mode="forecast"):
    return WeatherDay(date=date(2026, 12, d), mode=mode, low=low, high=high, precipitation=mm, rain_chance=rain)


# --- Packing hint ---

def test_packing_hint_cold_and_wet():
    assert packing_hint([day(24, -2, 4, rain=60)]) == "Pack a warm coat, hat, and gloves and an umbrella or rain jacket."


def test_packing_hint_hot_with_big_swing():
    hint = packing_hint([day(24, 14, 30), day(25, 15, 31)])
    assert hint == ("Pack a light jacket or sweater for the evenings, light, breathable clothes and sun protection, "
                    "and layers for big swings between day and night.")


def test_packing_hint_mild_dry_and_empty():
    assert packing_hint([day(24, 17, 24, rain=10)]) == "Pack light layers: it should be mild."
    assert packing_hint([]) is None


def test_packing_hint_uses_rainfall_when_the_chance_is_unknown():
    assert "umbrella" in packing_hint([day(24, 17, 24, mm=3.0, mode="historical")])
    assert "umbrella" not in packing_hint([day(24, 17, 24, rain=10, mm=3.0)])  # a known chance wins


# --- Section mappings ---

def test_guide_sections_map_to_card_groups():
    assert [guide_group(s) for s in ("Get around", "Eat", "Drink", "Respect", "Stay safe", "Stay healthy")] == \
        ["Getting around", "Eat", "Eat", "Respect", "Respect", "Respect"]
    assert [guide_group(s) for s in ("Understand", "See", "Buy", None)] == ["Other"] * 4


def test_guide_groups_keep_card_order_and_skip_notes():
    facts = [Fact(id="G1", text="n", source="s", topic="note"), Fact(id="G2", text="a", source="s", topic="Stay safe"),
             Fact(id="G3", text="b", source="s", topic="Get around"), Fact(id="G4", text="c", source="s", topic="See")]
    assert guide_groups(facts) == [{"name": "Getting around", "facts": ["G3"]}, {"name": "Respect", "facts": ["G2"]},
                                   {"name": "Other", "facts": ["G4"]}]


def test_writer_headings_split_into_topics():
    cited = ("## Weather\n\n- Cold {W1}.\n\n## Holidays and your places\n\n- Christmas {H1}.\n\n## Money\n\n"
             "- Rate {M1}.\n\n## Getting around and local tips\n\n- Trains {G1}.\n\n## Odd\n\n- x")
    assert app.split_sections(cited) == {"weather": "- Cold {W1}.", "holidays": "- Christmas {H1}.",
                                         "money": "- Rate {M1}.", "guide": "- Trains {G1}.", "other": "## Odd\n\n- x"}


def test_short_answer_is_all_intro():
    assert app.split_sections("It will be cold {W1}.") == {"intro": "It will be cold {W1}."}


def test_local_amounts_suit_the_currency():
    assert local_amounts(150.2) == [1000, 5000, 10000]  # USD -> JPY
    assert local_amounts(0.92) == [10, 50, 100]  # USD -> EUR
    assert local_amounts(0.0067) == [1, 5, 10]  # JPY -> USD: never below 1
    assert local_amounts(None) == []


# --- Holiday badges: closures only when Places reports one ---

def holiday(d, scope="national", reaches=None):
    return Holiday(date=d, name="h", scope=scope, regions=[] if scope == "national" else ["DE-BY"],
                   reaches_destination=reaches)


def test_closures_badge_only_for_a_closed_place():
    closures = [ClosureStatus(place="Museum", holiday_date=XMAS, status="closed"),
                ClosureStatus(place="Cafe", holiday_date=BOXING, status="unknown")]
    assert app.holiday_badge(holiday(XMAS), closures) == ("closures", ["Museum"])
    assert app.holiday_badge(holiday(BOXING), closures) == ("maybe", [])  # unknown is not closed


def test_regional_holidays_badge_by_reach():
    assert app.holiday_badge(holiday(XMAS, "regional", True), []) == ("maybe", [])
    assert app.holiday_badge(holiday(XMAS, "regional", False), []) == (None, [])
    assert app.holiday_badge(holiday(XMAS, "regional", None), []) == (None, [])


# --- The payload ---

def trip(**found):
    request = TripRequest(destination="Munich", country="Germany", country_code="DE", start_date=date(2026, 12, 24),
                          end_date=date(2026, 12, 27), home_currency="USD", local_currency="EUR", request_text="hi")
    emitted = []
    run = app.TripRun(hooks=SimpleNamespace(emit=emitted.append), request=request,
                      holidays=[holiday(XMAS), holiday(BOXING)],
                      holiday_facts=[Fact(id="H1", text="Christmas", source="Nager.Date")], **found)
    return run, emitted


def test_payload_before_any_subagent():
    run, emitted = trip()
    app.show_findings(run)
    payload = emitted[0]["findings"]
    assert emitted[0]["type"] == "findings"
    assert payload["request"]["start_date"] == "2026-12-24" and payload["called"] == []
    assert payload["weather"] is None and payload["money"] is None and payload["guide"] is None
    assert payload["places"] is None and list(payload["facts"]) == ["H1"]
    assert [h["badge"] for h in payload["holidays"]] == ["maybe", "maybe"]


def test_payload_with_every_finding():
    trend = RateTrend(from_date=date(2026, 9, 25), from_rate=0.9, change_percent=3.1, low=0.88, high=0.93,
                      series=[RatePoint(date=date(2026, 9, 25), rate=0.9), RatePoint(date=date(2026, 12, 23), rate=0.93)])
    run, _ = trip(
        weather=WeatherFindings(days=[day(24, -2, 4, rain=60)], facts=[Fact(id="W1", text="Cold", source="Open-Meteo")]),
        money=MoneyFindings(rate=0.93, rate_date=date(2026, 12, 23), base="USD", quote="EUR", trend=trend,
                            facts=[Fact(id="M1", text="Rate", source="Frankfurter", topic="rate"),
                                   Fact(id="M2", text="Cards", source="WV", topic="cards")]),
        guide=GuideFindings(facts=[Fact(id="G1", text="Country note", source="WV", topic="note", country_wide=True),
                                   Fact(id="G2", text="U-Bahn", source="WV", topic="Get around")]),
        places=PlacesFindings(places=[Place(name="Museum", city="Munich", country="Germany", type="museum",
                                            source="request")],
                              closures=[ClosureStatus(place="Museum", holiday_date=XMAS, status="closed",
                                                      evidence="PH off")],
                              facts=[Fact(id="P1", text="Museum closed on Christmas", source="OSM")]))
    payload = json.loads(json.dumps(app.findings_payload(run)))  # what the page gets: plain JSON
    assert set(payload) == {"request", "called", "holidays", "weather", "money", "guide", "places", "facts"}
    assert list(payload["facts"]) == ["W1", "H1", "P1", "M1", "M2", "G1", "G2"]  # briefing order
    assert payload["facts"]["G1"]["country_wide"] is True and payload["facts"]["M2"]["topic"] == "cards"
    assert payload["weather"]["days"][0]["rain_chance"] == 60 and "warm coat" in payload["weather"]["packing"]
    money = payload["money"]
    assert (money["rate"], money["rate_date"], money["base"], money["quote"]) == (0.93, "2026-12-23", "USD", "EUR")
    assert money["trend"]["change_percent"] == 3.1 and len(money["trend"]["series"]) == 2
    assert money["local_amounts"] == [10, 50, 100]
    assert payload["guide"] == {"groups": [{"name": "Getting around", "facts": ["G2"]}], "notes": ["G1"]}
    assert payload["places"]["closures"][0]["status"] == "closed"
    xmas, boxing = payload["holidays"]
    assert (xmas["badge"], xmas["closed_places"]) == ("closures", ["Museum"]) and boxing["badge"] == "maybe"


def test_payload_facts_cover_only_the_asked_topics():
    run, _ = trip(weather=WeatherFindings(days=[], facts=[Fact(id="W1", text="Cold", source="Open-Meteo")]))
    run.request = run.request.model_copy(update={"scope": "focused", "topics": ["weather"]})
    assert list(app.findings_payload(run)["facts"]) == ["W1"]
