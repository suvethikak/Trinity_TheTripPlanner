"""Weather data from Open-Meteo: forecast vs historical per day. No network, no Gemini."""

import asyncio
from datetime import date, timedelta

from http_cache import Unavailable
from schemas import TripRequest
from subagents import weather

TODAY = date(2026, 12, 3)
PLACE = {"name": "Kyoto", "admin1": "Kyoto", "country": "Japan", "latitude": 35.0, "longitude": 135.75}


def trip(start, end):
    return TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=start, end_date=end,
                       home_currency="USD", local_currency="JPY", request_text="hi")


def daily_between(start: str, end: str, value):
    """An Open-Meteo daily block from start to end; value(day) -> (high, low, precipitation[, weather
    code[, chance of rain]])."""
    times, day = [], date.fromisoformat(start)
    while day <= date.fromisoformat(end):
        times.append(day)
        day += timedelta(days=1)
    rows = [value(d) for d in times]
    rows = [tuple(r) + (None,) * (5 - len(r)) for r in rows]
    daily = {"time": [d.isoformat() for d in times], "temperature_2m_max": [r[0] for r in rows],
             "temperature_2m_min": [r[1] for r in rows], "precipitation_sum": [r[2] for r in rows],
             "weather_code": [r[3] for r in rows]}
    if any(r[4] is not None for r in rows):
        daily["precipitation_probability_max"] = [r[4] for r in rows]
    return {"daily": daily}


def open_meteo(place=PLACE, archive_value=lambda d: (10.0 + d.year - 2016, 0.0, 2.0, 3), fail=()):
    calls = []

    async def get_json(url, params=None):
        calls.append((url, params))
        if any(f in url for f in fail):
            raise Unavailable("429")
        if url == weather.GEOCODING:
            return {"results": [place]} if place else {}
        if url == weather.FORECAST:
            return daily_between(params["start_date"], params["end_date"], lambda d: (15.0 + d.day % 3, 5.0, d.day / 10, 61, 40))
        if url == weather.ARCHIVE:
            return daily_between(params["start_date"], params["end_date"], archive_value)
        raise AssertionError(url)

    return get_json, calls


def run(coro):
    return asyncio.run(coro)


def test_trip_within_16_days_is_all_forecast(monkeypatch):
    get_json, calls = open_meteo()
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2026, 12, 5), date(2026, 12, 7)), TODAY))
    assert [d["mode"] for d in r["days"]] == ["forecast"] * 3
    assert r["days"][0] == {"date": "2026-12-05", "mode": "forecast", "high": 17.0, "low": 5.0, "precipitation": 0.5,
                            "weather_code": 61, "rain_chance": 40}
    assert weather.ARCHIVE not in [u for u, _ in calls]
    assert list(r["sources"]) == ["forecast"] and "historical_note" not in r and "note" not in r


def test_16th_day_is_forecast_17th_is_historical(monkeypatch):
    get_json, _ = open_meteo()
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2026, 12, 18), date(2026, 12, 19)), TODAY))
    assert [(d["date"], d["mode"]) for d in r["days"]] == [("2026-12-18", "forecast"), ("2026-12-19", "historical")]
    assert r["forecast_covers_through"] == "2026-12-18"
    assert r["historical_note"] == "Days after 2026-12-18 are historical averages, not a forecast."


def test_historical_is_average_of_last_10_years(monkeypatch):
    get_json, calls = open_meteo()
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2027, 3, 10), date(2027, 3, 11)), TODAY))
    # highs 10 + (year - 2016) for 2017..2026: mean of 11..20 = 15.5
    assert r["days"][0] == {"date": "2027-03-10", "mode": "historical", "high": 15.5, "low": 0.0,
                            "precipitation": 2.0, "weather_code": 3, "rain_chance": 100, "years_averaged": 10}
    archive = [p for u, p in calls if u == weather.ARCHIVE]
    assert len(archive) == 1 and archive[0]["start_date"] == "2017-03-10" and archive[0]["end_date"] == "2026-03-11"
    assert "2017-2026" in r["sources"]["historical"]
    assert r["historical_note"] == "These days are historical averages, not a forecast."  # no forecast days


def test_history_skips_dates_the_archive_does_not_have_yet(monkeypatch):
    get_json, calls = open_meteo()
    monkeypatch.setattr(weather, "get_json", get_json)
    # One year minus a day ahead: last year's same date is in the future, so 2016..2025 are used.
    r = run(weather.gather_weather(trip(date(2027, 12, 2), date(2027, 12, 2)), TODAY))
    archive = [p for u, p in calls if u == weather.ARCHIVE][0]
    assert archive["start_date"] == "2016-12-02" and archive["end_date"] == "2025-12-02"
    assert r["days"][0]["years_averaged"] == 10


def test_feb_29_uses_feb_28_in_other_years():
    assert weather.years_back(date(2028, 2, 29), 1) == date(2027, 2, 28)
    assert weather.years_back(date(2028, 2, 29), 4) == date(2024, 2, 29)


def test_missing_archive_values_are_left_out_of_the_average(monkeypatch):
    get_json, _ = open_meteo(archive_value=lambda d: (None, None, None) if d.year < 2025 else (20.0, 10.0, 1.0))
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2027, 3, 10), date(2027, 3, 10)), TODAY))
    assert r["days"][0]["high"] == 20.0 and r["days"][0]["years_averaged"] == 2
    assert "2025-2026" in r["sources"]["historical"]


def test_summary_is_computed_in_code(monkeypatch):
    get_json, _ = open_meteo()
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2026, 12, 9), date(2026, 12, 11)), TODAY))
    # highs 15 + day % 3: 9 -> 15, 10 -> 16, 11 -> 17; precipitation day / 10
    assert r["summary"] == {"highest_high": {"date": "2026-12-11", "celsius": 17.0, "fahrenheit": 63},
                            "lowest_low": {"date": "2026-12-09", "celsius": 5.0, "fahrenheit": 41},
                            "wettest_day": {"date": "2026-12-11", "mm": 1.1},
                            "wet_days": 2, "wet_day_threshold_mm": 1.0, "total_precipitation_mm": 3.0}


def test_unknown_place_says_so(monkeypatch):
    get_json, _ = open_meteo(place=None)
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2026, 12, 5), date(2026, 12, 6)), TODAY))
    assert r["available"] is False and r["days"] == [] and "no place named Kyoto" in r["note"]


def test_geocode_asks_within_the_country(monkeypatch):
    get_json, calls = open_meteo()
    monkeypatch.setattr(weather, "get_json", get_json)
    run(weather.gather_weather(trip(date(2026, 12, 5), date(2026, 12, 5)), TODAY))
    assert calls[0][1]["name"] == "Kyoto" and calls[0][1]["countryCode"] == "JP"


def test_unreachable_archive_keeps_forecast_days_and_says_so(monkeypatch):
    get_json, _ = open_meteo(fail=("archive-api",))
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2026, 12, 18), date(2026, 12, 20)), TODAY))
    assert [d["mode"] for d in r["days"]] == ["forecast"]
    assert "could not be reached" in r["note"]


def test_unreachable_geocoding_says_so(monkeypatch):
    get_json, _ = open_meteo(fail=("geocoding",))
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2026, 12, 5), date(2026, 12, 6)), TODAY))
    assert r["available"] is False and "could not be reached" in r["note"]


def test_historical_rain_chance_is_share_of_wet_years_and_code_is_most_common(monkeypatch):
    # 2017..2026: wet (2 mm) in odd years only; code 61 in 6 of the 10 years, 3 in the rest
    value = lambda d: (10.0, 0.0, 2.0 if d.year % 2 else 0.0, 61 if d.year <= 2022 else 3)  # noqa: E731
    get_json, _ = open_meteo(archive_value=value)
    monkeypatch.setattr(weather, "get_json", get_json)
    r = run(weather.gather_weather(trip(date(2027, 3, 10), date(2027, 3, 10)), TODAY))
    assert r["days"][0]["rain_chance"] == 50 and r["days"][0]["weather_code"] == 61


def test_finish_weather_fills_days_from_the_tool():
    from schemas import Fact

    data = {"days": [{"date": "2026-12-05", "mode": "forecast", "high": 17.0, "low": 5.0, "precipitation": 0.5,
                      "weather_code": 61, "rain_chance": 40}]}
    out = weather.finish_weather(weather.WeatherAnswer(facts=[Fact(id="W1", text="Mild.", source="O")]), data)
    assert out.days[0].model_dump(mode="json") == data["days"][0] and out.facts[0].id == "W1"
    assert weather.finish_weather(weather.WeatherAnswer(facts=[]), None).days == []


def test_typical_code_groups_skies_before_counting():
    # Madrid, Mar 16 over 2026-2017 (newest first): 0, 3, and snow 73 twice each; clear skies count 4
    assert weather.typical_code([2, 73, 3, 3, 0, 51, 73, 1, 53, 0]) == 0
    # a tie between kinds goes to the milder one
    assert weather.typical_code([73, 61]) == 61
    assert weather.typical_code([71, 73, 73]) == 73
    assert weather.typical_code([]) is None
