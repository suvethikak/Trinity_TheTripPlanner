"""The Lead's dynamic instructions change with the run's dates and holidays. No Gemini."""

from datetime import date
from types import SimpleNamespace

from app import TripRun, lead, lead_instructions
from schemas import Holiday, TripRequest
from subagents.weather import weather_mode

TODAY = date(2026, 12, 3)  # the 16-day forecast runs through 2026-12-18


def trip(start, end, **scope):
    return TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=start, end_date=end,
                       home_currency="USD", local_currency="JPY", request_text="hi", **scope)


def instructions(start, end, holidays=(), **scope):
    run = TripRun(hooks=None, request=trip(start, end, **scope), holidays=list(holidays), today=TODAY)
    return lead_instructions(SimpleNamespace(context=run), lead)


def test_mode_boundaries():
    assert weather_mode(trip(date(2026, 12, 3), date(2026, 12, 18)), TODAY)[0] == "forecast"
    assert weather_mode(trip(date(2026, 12, 19), date(2026, 12, 22)), TODAY)[0] == "historical"
    assert weather_mode(trip(date(2026, 12, 15), date(2026, 12, 22)), TODAY) == ("mixed", date(2026, 12, 18))


def test_lead_uses_dynamic_instructions():
    assert lead.instructions is lead_instructions


def test_forecast_trip_asks_for_a_forecast():
    text = instructions(date(2026, 12, 5), date(2026, 12, 8))
    assert "real forecast" in text and "averages" not in text


def test_historical_trip_never_promises_a_forecast():
    text = instructions(date(2027, 3, 1), date(2027, 3, 5))
    assert "after 2026-12-18" in text and "never call it a forecast" in text


def test_mixed_trip_keeps_the_two_apart():
    text = instructions(date(2026, 12, 15), date(2026, 12, 22))
    assert "up to 2026-12-18" in text and "apart" in text


def test_holidays_change_the_places_brief():
    none = instructions(date(2026, 12, 5), date(2026, 12, 8))
    assert "No public holidays" in none
    xmas = Holiday(date=date(2026, 12, 25), name="Christmas Day", scope="national")
    some = instructions(date(2026, 12, 20), date(2026, 12, 27), [xmas])
    assert "2026-12-25 (Christmas Day)" in some and "No public holidays" not in some


def test_full_briefing_fans_out_to_all_four():
    text = instructions(date(2026, 12, 5), date(2026, 12, 8))
    assert "Call weather, money, guide, and places once each, all in the same turn" in text


def test_focused_question_calls_only_its_subagent():
    text = instructions(date(2026, 12, 5), date(2026, 12, 8), scope="focused", topics=["holidays"])
    assert "only places can answer. Call places once" in text and "no other tool" in text
    assert "Places:" in text and "Weather:" not in text


def test_focused_question_with_two_topics_still_runs_in_parallel():
    text = instructions(date(2026, 12, 5), date(2026, 12, 8), scope="focused", topics=["weather", "money"])
    assert "only weather and money can answer" in text and "same turn" in text
    assert "Weather:" in text and "Places:" not in text
