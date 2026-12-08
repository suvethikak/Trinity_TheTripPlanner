"""The end-to-end eval's checks (evals/run_e2e_evals.py), on stubbed briefings: no model or API calls."""

import json
from datetime import date
from pathlib import Path

import pytest

from evals.run_e2e_evals import (
    TIME_LIMIT, Outcome, check_common, check_expect, check_holidays, km_between, trip_dates)
from schemas import (Fact, GuideFindings, Holiday, MoneyFindings, Place, PlacesFindings, TripRequest,
                     WeatherDay, WeatherFindings)
from subagents.weather import weather_mode
from writer import Briefing

TODAY = date(2026, 12, 8)
ROME_CENTER = (41.8933, 12.4829)
FULL_TEXT = ("## Weather\n\n- Mild {W1}.\n\n## Holidays\n\n- Christmas {H1}.\n\n## Things to do\n\n- Colosseum {P1}.\n\n"
             "## Money\n\n- Rate {M1}.\n\n## Getting around and local tips\n\n- Metro {G1}.")


def rome(**update) -> TripRequest:
    fields = dict(destination="Rome", country="Italy", country_code="IT", start_date=date(2026, 12, 22),
                  end_date=date(2027, 1, 4), home_currency="USD", local_currency="EUR", request_text="Rome", guests=2)
    return TripRequest(**(fields | update))


def facts(*ids: str, source: str = "src") -> list[Fact]:
    return [Fact(id=i, text=f"fact {i}", source=source) for i in ids]


def place(name="Colosseum", why="You named it", lat=41.8902, lon=12.4922, stay=False, place_id="way/1") -> Place:
    return Place(name=name, city="Rome", country="Italy", type="sight", why=why, source="request",
                 lat=lat, lon=lon, place_id=place_id, stay=stay)


def full_outcome(**update) -> Outcome:
    """A clean full Rome briefing: every check passes."""
    christmas = Holiday(date=date(2026, 12, 25), name="Christmas Day", scope="national")
    stephen = Holiday(date=date(2026, 12, 26), name="St. Stephen's Day", scope="national")
    h_facts = [Fact(id="H1", text="2026-12-25 is Christmas Day, a public holiday nationwide in Italy.", source="Nager"),
               Fact(id="H2", text="2026-12-26 is St. Stephen's Day, a public holiday nationwide in Italy.", source="Nager")]
    days = [WeatherDay(date=date(2026, 12, 22 + i) if i < 10 else date(2027, 1, i - 9),
                       mode="forecast" if i < 2 else "historical", high=14, low=6, precipitation=1) for i in range(14)]
    guide = [Fact(id="G1", text="Take the metro.", source="https://en.wikivoyage.org/wiki/Rome#Get_around (Wikivoyage)")]
    groups = {"weather": facts("W1"), "holidays": h_facts, "places": facts("P1"), "money": facts("M1"), "guide": guide}
    out = Outcome(
        request=rome(),
        briefing=Briefing(markdown=FULL_TEXT.replace("{H1}", "{H1} {H2}"), cited=FULL_TEXT.replace("{H1}", "{H1, H2}")),
        groups=groups, called={"weather", "money", "guide", "places"}, holidays=[christmas, stephen],
        holiday_facts=h_facts, weather=WeatherFindings(days=days, facts=facts("W1")),
        money=MoneyFindings(rate=0.92, rate_date=TODAY, facts=facts("M1")),
        places=PlacesFindings(places=[place(), place("Bakery", why='Matches "bakeries"', place_id="node/2"),
                                      place("Hotel Roma", why="A place to stay near the center", stay=True, place_id="node/3")],
                              facts=facts("P1")),
        guide_data={"destination_article": "Rome", "from_country": None},
        center=ROME_CENTER, seconds=120, today=TODAY)
    for k, v in update.items():
        setattr(out, k, v)
    return out


ROME_EXPECT = {"scope": "full", "weather_mode": "mixed",
               "holidays_include": [{"name": "Christmas Day"}, {"name": "St. Stephen's Day"}],
               "stays_for_guests": 2, "guide_article": "Rome", "interest_place_km": 30}


def test_trip_dates_relative_and_fixed():
    assert trip_dates({"days_from_today": [7, 13]}, TODAY) == (date(2026, 12, 15), date(2026, 12, 21))
    assert trip_dates({"next": ["12-22", "01-04"]}, TODAY) == (date(2026, 12, 22), date(2027, 1, 4))
    assert trip_dates({"next": ["01-13", "01-18"]}, TODAY) == (date(2027, 1, 13), date(2027, 1, 18))
    # Once the start has passed, the next year's
    assert trip_dates({"next": ["12-22", "01-04"]}, date(2026, 12, 23)) == (date(2027, 12, 22), date(2028, 1, 4))
    assert trip_dates({"next": ["01-13", "01-18"]}, date(2027, 1, 13)) == (date(2027, 1, 13), date(2027, 1, 18))


def test_cases_hold_their_premises_through_the_grading_window():
    """Each case's expected weather kind holds for a run any day from Dec 8 to Dec 19, 2026."""
    cases = json.loads((Path(__file__).parent.parent / "evals" / "e2e_cases.json").read_text())
    assert len(cases) == 4
    for day in range(8, 20):
        today = date(2026, 12, day)
        for case in cases:
            if "weather_mode" not in case["expect"]:
                continue
            start, end = trip_dates(case["form"]["dates"], today)
            req = rome(start_date=start, end_date=end)
            assert weather_mode(req, today)[0] == case["expect"]["weather_mode"], (case["name"], today)
    rome_case = next(c for c in cases if c["name"].startswith("Rome"))
    start, end = trip_dates(rome_case["form"]["dates"], TODAY)
    assert start <= date(2026, 12, 25) and date(2026, 12, 26) <= end
    assert "dec 20" not in rome_case["form"]["request"].lower()


def test_a_clean_full_briefing_passes():
    out = full_outcome()
    assert check_common(out) == []
    assert check_expect(out, ROME_EXPECT) == []


def test_common_checks_catch_time_retry_drops_and_unknown_ids():
    slow = full_outcome(seconds=TIME_LIMIT + 1)
    assert any("limit" in f for f in check_common(slow))
    b = Briefing(markdown="x", cited=FULL_TEXT + " Extra {W9}.", final_problems=["unknown ID W9"], dropped=["Bad {W9}."])
    fails = check_common(full_outcome(briefing=b))
    assert any("fact-ID check" in f for f in fails)
    assert any("dropped 1" in f for f in fails)
    assert any("W9" in f and "don't exist" in f for f in fails)
    assert check_common(full_outcome(error="did not finish within 300 s")) == ["did not finish within 300 s"]


def test_holidays_must_match_nager_date_exactly():
    out = full_outcome()
    truth = list(out.holidays)
    assert check_holidays(out, "Nager.Date", truth) == []
    extra = Holiday(date=date(2027, 1, 1), name="New Year's Day", scope="national")
    assert any("missing" in f for f in check_holidays(out, "Nager.Date", truth + [extra]))
    assert any("could not check" in f for f in check_holidays(out, "Nager.Date could not be reached", None))


def test_library_fallback_allows_dropped_regional_days_but_not_national_ones():
    req = rome(destination="Chennai", country="India", country_code="IN", start_date=date(2027, 1, 13),
               end_date=date(2027, 1, 18))
    pongal = Holiday(date=date(2027, 1, 15), name="Pongal", scope="regional", regions=["IN-TN"],
                     reaches_destination=True)
    elsewhere = Holiday(date=date(2027, 1, 14), name="Makar Sankranti", scope="regional", regions=["IN-GJ"])
    fact = Fact(id="H1", text="2027-01-15 is Pongal, a public holiday only in some regions of India.", source="lib")
    out = full_outcome(request=req, holidays=[pongal], holiday_facts=[fact])
    assert check_holidays(out, "python-holidays", [pongal, elsewhere]) == []
    national = Holiday(date=date(2027, 1, 16), name="Some National Day", scope="national")
    assert any("national holidays missing" in f for f in check_holidays(out, "python-holidays", [pongal, national]))


def test_holiday_facts_must_state_each_holiday():
    out = full_outcome()
    out.holiday_facts = out.holiday_facts[:1]
    assert any("2 holidays but 1 H facts" in f for f in check_holidays(out, "Nager.Date", out.holidays))


def test_named_holiday_must_be_regional_and_cited():
    pongal = Holiday(date=date(2027, 1, 15), name="Pongal", scope="national")
    fact = Fact(id="H1", text="2027-01-15 is Pongal.", source="lib")
    out = full_outcome(holidays=[pongal], holiday_facts=[fact])
    expect = {"scope": "full", "holidays_include": [{"name": "Pongal", "regional": True}]}
    assert any("not a regional holiday" in f for f in check_expect(out, expect))
    out.briefing = Briefing(markdown=FULL_TEXT, cited=FULL_TEXT.replace("{H1}", ""))
    assert any("not in the briefing" in f for f in check_expect(out, {"scope": "full", "holidays_include": [{"name": "Pongal"}]}))
    assert any("not among" in f for f in check_expect(out, {"scope": "full", "holidays_include": [{"name": "Diwali"}]}))


def test_full_briefing_needs_every_section_and_sub_agent():
    out = full_outcome(briefing=Briefing(markdown="x", cited=FULL_TEXT.split("## Money")[0]), called={"weather"})
    fails = check_expect(out, {"scope": "full"})
    assert any("sections missing" in f and "Money" in f for f in fails)
    assert any("ran only" in f for f in fails)


def mexico(**update) -> Outcome:
    req = rome(destination="Mexico City", country="Mexico", country_code="MX", start_date=date(2026, 12, 13),
               end_date=date(2026, 12, 17), local_currency="MXN", scope="focused", topics=["weather", "money"])
    text = "Bring some cash for tips {M2}, and expect little rain {W1}."
    days = [WeatherDay(date=date(2026, 12, 13 + i), mode="forecast", high=22, low=8, precipitation=0) for i in range(5)]
    out = Outcome(request=req, briefing=Briefing(markdown=text + "\n\n## Sources\n\n1. x", cited=text),
                  groups={"weather": facts("W1"), "money": facts("M1", "M2")}, called={"weather", "money"},
                  weather=WeatherFindings(days=days, facts=facts("W1")),
                  money=MoneyFindings(rate=17.5, rate_date=TODAY, facts=facts("M1", "M2")), seconds=60, today=TODAY)
    for k, v in update.items():
        setattr(out, k, v)
    return out


MEXICO_EXPECT = {"scope": "focused", "topics": ["weather", "money"], "rate_or_missing": True}


def test_focused_answer_passes_and_catches_headings_and_extra_topics():
    assert check_common(mexico()) == []
    assert check_expect(mexico(), MEXICO_EXPECT) == []
    headed = mexico(briefing=Briefing(markdown="## Money\n\nCash {M2}.", cited="## Money\n\nCash {M2}."))
    assert any("heading" in f for f in check_expect(headed, MEXICO_EXPECT))
    wide = mexico(called={"weather", "money", "guide", "places"},
                  groups={"weather": [], "money": [], "holidays": []})
    wide.request = wide.request.model_copy(update={"topics": ["weather", "holidays", "money"]})
    fails = check_expect(wide, MEXICO_EXPECT)
    assert any(f.startswith("topics") for f in fails)
    assert any(f.startswith("sub-agents") for f in fails)
    assert any("Writer saw" in f for f in fails)


def test_rate_present_or_stated_missing():
    none = MoneyFindings(rate=None, rate_date=None, facts=[Fact(id="M1", text="There is no exchange rate for USD to XYZ.", source="F")])
    assert check_expect(mexico(money=none), MEXICO_EXPECT) == []
    silent = MoneyFindings(rate=None, rate_date=None, facts=[Fact(id="M1", text="Cards work.", source="F")])
    assert any("doesn't say so" in f for f in check_expect(mexico(money=silent), MEXICO_EXPECT))


def test_weather_kind_and_premise():
    out = full_outcome()
    assert check_expect(out, {"scope": "full", "weather_mode": "mixed"}) == []
    all_hist = WeatherFindings(days=[d.model_copy(update={"mode": "historical"}) for d in out.weather.days], facts=[])
    assert any("expected" in f for f in check_expect(full_outcome(weather=all_hist), {"scope": "full", "weather_mode": "mixed"}))
    short = WeatherFindings(days=out.weather.days[:3], facts=[])
    assert any("3 weather days" in f for f in check_expect(full_outcome(weather=short), {"scope": "full", "weather_mode": "mixed"}))
    late = full_outcome(today=date(2026, 12, 21))  # the forecast now covers the whole trip
    assert any(f.startswith("premise not met") for f in check_expect(late, {"scope": "full", "weather_mode": "mixed"}))


def test_interest_place_must_be_real_near_and_matching():
    expect = {"scope": "full", "interest_place_km": 30}
    assert check_expect(full_outcome(), expect) == []
    far = PlacesFindings(places=[place("Far bakery", why='Matches "bakeries"', lat=43.77, lon=11.25)], facts=[])  # Florence
    assert any("within 30 km" in f for f in check_expect(full_outcome(places=far), expect))
    unlooked = PlacesFindings(places=[place("Bakery", why='Matches "bakeries"', place_id=None)], facts=[])
    assert any("within 30 km" in f for f in check_expect(full_outcome(places=unlooked), expect))
    named_only = PlacesFindings(places=[place()], facts=[])
    assert any("within 30 km" in f for f in check_expect(full_outcome(places=named_only), expect))
    assert any("center is unknown" in f for f in check_expect(full_outcome(center=None), expect))
    assert 200 < km_between(ROME_CENTER, (43.77, 11.25)) < 260  # Rome to Florence


def test_stays_for_guests():
    expect = {"scope": "full", "stays_for_guests": 2}
    assert any("guests" in f for f in check_expect(full_outcome(request=rome(guests=None)), expect))
    no_stays = PlacesFindings(places=[place()], facts=[])
    assert any("no places to stay" in f for f in check_expect(full_outcome(places=no_stays), expect))


@pytest.mark.parametrize("data, sources, wanted", [
    ({"destination_article": None}, ["https://en.wikivoyage.org/wiki/Italy#Respect"], "no city article"),
    ({"destination_article": "Rome"}, ["https://en.wikivoyage.org/wiki/Italy#Respect"], "no Guide fact cites"),
])
def test_guide_must_use_the_city_article(data, sources, wanted):
    out = full_outcome(guide_data=data)
    out.groups = out.groups | {"guide": [Fact(id="G1", text="t", source=s) for s in sources]}
    assert any(wanted in f for f in check_expect(out, {"scope": "full", "guide_article": "Rome"}))


def test_guide_sections_borrowed_from_the_country_are_not_a_failure():
    out = full_outcome(guide_data={"destination_article": "Rome", "from_country": {"sections": ["Respect"]}})
    assert check_expect(out, {"scope": "full", "guide_article": "Rome"}) == []


def test_run_case_collects_the_run_and_each_agents_tokens(monkeypatch):
    """run_case with a fake trip_briefing: it sees the Writer's briefing, the run, and the hooks' token counts."""
    import asyncio
    from types import SimpleNamespace

    import app
    import public_holidays
    from evals import run_e2e_evals as e2e

    async def fake_trip_briefing(form, hooks):
        req = rome(start_date=form["start_date"], end_date=form["end_date"])
        trip = app.TripRun(hooks=hooks, request=req)
        trip.called = {"weather"}
        usage = SimpleNamespace(input_tokens=100, output_tokens=20, output_tokens_details=SimpleNamespace(reasoning_tokens=5))
        for name in ("Parser", "Writer", "Writer"):
            await hooks.on_llm_end(None, SimpleNamespace(name=name), SimpleNamespace(usage=usage, output=[]))
        await app.write_briefing(req, {"weather": facts("W1")}, hooks)
        return {}, trip

    async def fake_write(request, groups, hooks=None):
        return Briefing(markdown="m", cited="c {W1}.")

    async def fake_city(city, code):
        return {"lat": 41.9, "lon": 12.5, "region": None}

    monkeypatch.setattr(app, "trip_briefing", fake_trip_briefing)
    monkeypatch.setattr(app, "write_briefing", fake_write)
    monkeypatch.setattr(public_holidays, "lookup_city", fake_city)
    case = {"form": {"destination": "Rome, Italy", "dates": {"next": ["12-22", "01-04"]}, "home_currency": "USD", "request": "x"}}
    out, usage = asyncio.run(e2e.run_case(case, TODAY))
    assert out.error is None and out.briefing.cited == "c {W1}." and out.groups == {"weather": facts("W1")}
    assert out.request.start_date == date(2026, 12, 22) and out.called == {"weather"} and out.center == (41.9, 12.5)
    assert usage["Writer"] == {"calls": 2, "input": 200, "output": 40, "reasoning": 10}
    assert usage["Parser"]["calls"] == 1
    assert app.write_briefing is fake_write  # the runner put the Writer back
