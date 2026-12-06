"""Weather sub-agent: daily weather for every trip day from Open-Meteo. Days within the next 16 days
(today included) use the forecast; later days use the average of the same calendar day over the
last 10 years of historical weather. Each day is labeled with its mode. All numbers are computed in
code; the model only picks the facts, and code fills the days (finish_weather). Missing data is
reported as missing."""

import json
from datetime import date, timedelta

from agents import Agent, RunContextWrapper, function_tool
from pydantic import BaseModel

from http_cache import NotFound, Unavailable, get_json
from llm import REPEAT_CALL, SETTINGS, SUBAGENT_MODEL, first_call, keep_tool_data
from schemas import Fact, TripRequest, WeatherDay, WeatherFindings

GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
DAILY = "temperature_2m_max,temperature_2m_min,precipitation_sum,weather_code"
# The forecast also has each day's chance of rain; the archive doesn't, so historical days get the
# share of past years that were wet on that date instead.
FORECAST_DAILY = DAILY + ",precipitation_probability_max"
FORECAST_DAYS = 16
HISTORY_YEARS = 10
# The archive lags a few days behind today: older samples only.
ARCHIVE_LAG_DAYS = 7
# A day with at least this much precipitation counts as wet.
WET_MM = 1.0
FORECAST_SOURCE = "Open-Meteo.com forecast (https://open-meteo.com/, CC BY 4.0)"
HISTORICAL_SOURCE = "Open-Meteo.com historical weather, {first}-{last} averages (https://open-meteo.com/, CC BY 4.0)"


def trip_days(request: TripRequest) -> list[date]:
    days, day = [], request.start_date
    while day <= request.end_date:
        days.append(day)
        day += timedelta(days=1)
    return days


def years_back(day: date, k: int) -> date:
    """The same calendar day k years earlier; Feb 29 becomes Feb 28 in other years."""
    try:
        return day.replace(year=day.year - k)
    except ValueError:
        return day.replace(year=day.year - k, day=28)


def weather_mode(request: TripRequest, today: date) -> tuple[str, date]:
    """Which kind of weather the trip gets: "forecast" (every day within the 16-day forecast),
    "historical" (every day beyond it), or "mixed". Also returns the last forecast day."""
    last_forecast_day = today + timedelta(days=FORECAST_DAYS - 1)
    if request.end_date <= last_forecast_day:
        return "forecast", last_forecast_day
    if request.start_date > last_forecast_day:
        return "historical", last_forecast_day
    return "mixed", last_forecast_day


async def geocode(destination: str, country_code: str) -> dict | None:
    """The destination's best match in its country, or None when Open-Meteo knows no such place."""
    data = await get_json(GEOCODING, {"name": destination, "count": 1, "countryCode": country_code.upper(),
                                      "language": "en", "format": "json"})
    results = data.get("results") or []
    return results[0] if results else None


def _daily(data: dict) -> dict[str, tuple]:
    """date string -> (high, low, precipitation, weather code, chance of rain %), any of which may be
    None (the archive has no chance of rain)."""
    d = data.get("daily") or {}
    n = len(d.get("time", []))
    col = lambda k: d.get(k) or [None] * n  # noqa: E731
    return {t: row[1:] for row in zip(d.get("time", []), col("temperature_2m_max"), col("temperature_2m_min"),
                                      col("precipitation_sum"), col("weather_code"),
                                      col("precipitation_probability_max")) for t in [row[0]]}


async def fetch_forecast(lat: float, lon: float, days: list[date]) -> dict[date, dict]:
    data = await get_json(FORECAST, {"latitude": lat, "longitude": lon, "daily": FORECAST_DAILY, "timezone": "auto",
                                     "start_date": days[0].isoformat(), "end_date": days[-1].isoformat()})
    out = {}
    for day in days:
        hi, lo, p, code, chance = _daily(data).get(day.isoformat(), (None,) * 5)
        if None not in (hi, lo, p):
            out[day] = {"high": round(hi, 1), "low": round(lo, 1), "precipitation": round(p, 1),
                        "weather_code": code, "rain_chance": chance}
    return out


async def fetch_history(lat: float, lon: float, days: list[date], today: date) -> tuple[dict[date, dict], str]:
    """Average high, low, and precipitation of each day's calendar date over the last HISTORY_YEARS
    years that the archive has. One archive call covers every sample. Returns (days, years used)."""
    newest = today - timedelta(days=ARCHIVE_LAG_DAYS)
    samples = {day: [s for k in range(1, HISTORY_YEARS + 6) if (s := years_back(day, k)) <= newest][:HISTORY_YEARS]
               for day in days}
    every = [s for ss in samples.values() for s in ss]
    data = await get_json(ARCHIVE, {"latitude": lat, "longitude": lon, "daily": DAILY, "timezone": "auto",
                                    "start_date": min(every).isoformat(), "end_date": max(every).isoformat()})
    daily = _daily(data)
    out, used = {}, set()
    for day, ss in samples.items():
        complete = [s for s in ss if None not in daily.get(s.isoformat(), (None,))[:3]]
        rows = [daily[s.isoformat()] for s in complete]
        if not rows:
            continue
        used.update(s.year for s in complete)
        n = len(rows)
        codes = [r[3] for r in rows if r[3] is not None]
        out[day] = {"high": round(sum(r[0] for r in rows) / n, 1), "low": round(sum(r[1] for r in rows) / n, 1),
                    "precipitation": round(sum(r[2] for r in rows) / n, 1),
                    "weather_code": typical_code(codes),  # rows run newest first
                    "rain_chance": round(100 * sum(r[2] >= WET_MM for r in rows) / n),
                    "years_averaged": n}
    span = f"{min(used)}-{max(used)}" if used else ""
    return out, span


# WMO weather codes grouped by kind of sky, mildest first (the same groups as the page's icons).
SKIES = [(0, 1, 2), (3,), (45, 48), (51, 53, 55, 56, 57), (61, 63, 65, 66, 67, 80, 81, 82),
         (71, 73, 75, 77, 85, 86), (95, 96, 99)]


def typical_code(codes: list[int]) -> int | None:
    """One sky for a date from its past years (newest first): the most common kind of sky, so clear
    years (codes 0, 1, and 2) count together and a couple of snowy years can't outvote them; a tie
    goes to the milder kind. Within that kind, the most common code (the newest year wins a tie)."""
    if not codes:
        return None
    kind = lambda c: next((i for i, g in enumerate(SKIES) if c in g), len(SKIES))  # noqa: E731
    kinds = [kind(c) for c in codes]
    best = min(set(kinds), key=lambda k: (-kinds.count(k), k))
    same = [c for c in codes if kind(c) == best]
    return max(same, key=same.count)


def fahrenheit(celsius: float) -> int:
    """Whole degrees Fahrenheit, so facts can give both units without the model converting."""
    return round(celsius * 9 / 5 + 32)


def summarize(days: list[dict]) -> dict:
    """Trip-wide numbers, computed here so the model never does arithmetic."""
    warmest = max(days, key=lambda d: d["high"])
    coolest = min(days, key=lambda d: d["low"])
    wettest = max(days, key=lambda d: d["precipitation"])
    return {
        "highest_high": {"date": warmest["date"], "celsius": warmest["high"],
                         "fahrenheit": fahrenheit(warmest["high"])},
        "lowest_low": {"date": coolest["date"], "celsius": coolest["low"],
                       "fahrenheit": fahrenheit(coolest["low"])},
        "wettest_day": {"date": wettest["date"], "mm": wettest["precipitation"]},
        "wet_days": sum(d["precipitation"] >= WET_MM for d in days),
        "wet_day_threshold_mm": WET_MM,
        "total_precipitation_mm": round(sum(d["precipitation"] for d in days), 1),
    }


async def gather_weather(request: TripRequest, today: date | None = None) -> dict:
    today = today or date.today()
    unreachable = "Open-Meteo could not be reached (rate limited or down), so there is no weather for this trip."
    try:
        place = await geocode(request.destination, request.country_code)
    except Unavailable:
        return {"available": False, "days": [], "note": unreachable}
    except NotFound:
        place = None
    if place is None:
        return {"available": False, "days": [],
                "note": f"Open-Meteo has no place named {request.destination} in {request.country}, so there is no weather."}

    lat, lon = place["latitude"], place["longitude"]
    days = trip_days(request)
    last_forecast_day = today + timedelta(days=FORECAST_DAYS - 1)
    near = [d for d in days if today <= d <= last_forecast_day]
    far = [d for d in days if d not in near]
    notes = []
    forecast, history, span = {}, {}, ""
    try:
        if near:
            forecast = await fetch_forecast(lat, lon, near)
        if far:
            history, span = await fetch_history(lat, lon, far, today)
    except (Unavailable, NotFound):
        notes.append(unreachable.replace("for this trip", "for some trip days"))

    out = []
    for day in days:
        if day in forecast:
            out.append({"date": day.isoformat(), "mode": "forecast", **forecast[day]})
        elif day in history:
            out.append({"date": day.isoformat(), "mode": "historical", **history[day]})
    missing = [d.isoformat() for d in days if d not in forecast and d not in history]
    if missing and not notes:
        notes.append(f"Open-Meteo returned no weather for {', '.join(missing)}.")

    result = {
        "available": bool(out),
        "place": ", ".join(p for p in (place.get("name"), place.get("admin1"), place.get("country")) if p),
        "today": today.isoformat(),
        "forecast_covers_through": last_forecast_day.isoformat(),
        "days": out,
        "sources": {},
    }
    if forecast:
        result["sources"]["forecast"] = FORECAST_SOURCE
    if history:
        result["sources"]["historical"] = HISTORICAL_SOURCE.format(first=span[:4], last=span[-4:])
        result["historical_note"] = (f"Days after {last_forecast_day.isoformat()} are historical averages, not a forecast."
                                     if forecast else "These days are historical averages, not a forecast.")
    if out:
        result["summary"] = summarize(out)
    if notes:
        result["note"] = " ".join(notes)
    return result


@function_tool
async def get_weather(ctx: RunContextWrapper) -> str:
    """Get the daily weather for every day of the trip: a forecast within 16 days, historical averages after."""
    if not first_call(ctx, "get_weather"):
        return REPEAT_CALL
    # The run's own today, so the data matches the mode the Lead's instructions announced
    data = await gather_weather(ctx.context.request, getattr(ctx.context, "today", None))
    keep_tool_data(ctx, "weather", data)
    return json.dumps(data, ensure_ascii=False)


class WeatherAnswer(BaseModel):
    """What the model returns: only the facts. finish_weather adds the days from the tool's data."""

    facts: list[Fact]


def finish_weather(answer: WeatherAnswer, data: dict | None) -> WeatherFindings:
    """The findings the run keeps: the model's facts, and every day exactly as the tool computed it."""
    fields = WeatherDay.model_fields
    days = [WeatherDay(**{k: v for k, v in d.items() if k in fields}) for d in (data or {}).get("days", [])]
    note = (data or {}).get("historical_note")
    return WeatherFindings(days=days, facts=[f.model_copy(update={"topic": "note"}) if is_historical_note(f, note) else f
                                             for f in answer.facts])


def is_historical_note(fact: Fact, note: str | None) -> bool:
    """The fact that only says the days are historical averages. The page's caption under the day
    cards says it, so the Writer leaves it out (writer.writer_facts)."""
    text = fact.text.strip()
    return bool(note) and (text == note or ("not a forecast" in text.lower() and "°" not in text))


weather_agent = Agent(
    name="Weather",
    instructions="""\
You report the weather for a trip. Call get_weather once.

Return 2 to 4 facts a traveler needs, with ids W1, W2, ..., each citing the tool's source for its
mode (forecast or historical):
1. The temperature range and rain for the trip, from the summary, with dates. Give every
   temperature with both units from the summary, Celsius first: "17.3°C (63°F)".
2. If any day is historical, a fact that is the tool's historical_note word for word.
If the tool gives a note (no place, no data, unreachable), state it in a fact. Code adds the days
themselves, so don't list them. Use only numbers and dates from the tool's data; never add any from
general knowledge, and do no arithmetic of your own.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_weather],
    output_type=WeatherAnswer,
)


# --- The page's packing hint: a rule on the days' numbers, never a model ---

WET_CHANCE = 40  # percent: a day this likely to rain calls for an umbrella
WET_DAY_MM = 2.0  # or this much rain on average, when the chance is unknown


def packing_hint(days: list[WeatherDay]) -> str | None:
    """One plain sentence of what to pack, from the trip's coldest low, warmest high, and rain
    (thresholds in Celsius). None with no days."""
    if not days:
        return None
    low, high = min(d.low for d in days), max(d.high for d in days)
    items = []
    if low <= 0:
        items.append("a warm coat, hat, and gloves")
    elif low < 10:
        items.append("a warm jacket")
    elif low < 16:
        items.append("a light jacket or sweater for the evenings")
    if high >= 28:
        items.append("light, breathable clothes and sun protection")
    if high - low >= 12:
        items.append("layers for big swings between day and night")
    if any((d.rain_chance or 0) >= WET_CHANCE or (d.rain_chance is None and d.precipitation >= WET_DAY_MM)
           for d in days):
        items.append("an umbrella or rain jacket")
    if not items:
        return "Pack light layers: it should be mild."
    if len(items) > 1:
        items[-1] = "and " + items[-1]
    return "Pack " + (", " if len(items) > 2 else " ").join(items) + "."


# --- One fact per day, for a question about a single day ("will it rain on Good Friday?") ---


def day_facts(days: list[WeatherDay], holidays: list, sources: dict, first_id: int) -> list[Fact]:
    """Each trip day's numbers as a fact (W5, W6, ...), named with its weekday and any public holiday,
    so a short answer can cite the very day asked about. Built in code from the days, never a model."""
    names: dict = {}
    for h in holidays:
        names.setdefault(h.date, []).append(h.name)
    facts = []
    for i, d in enumerate(days):
        label = ", ".join([d.date.strftime("%A")] + names.get(d.date, []))
        if d.mode == "forecast":
            chance = "" if d.rain_chance is None else f", a {d.rain_chance}% chance of rain"
            text = (f"{d.date.isoformat()} ({label}) forecast: high {d.high}°C ({fahrenheit(d.high)}°F), "
                    f"low {d.low}°C ({fahrenheit(d.low)}°F), {d.precipitation} mm of rain{chance}.")
        else:
            wet = "" if d.rain_chance is None else f", and it rained on this date in {d.rain_chance}% of past years"
            text = (f"{d.date.isoformat()} ({label}) has averaged a high of {d.high}°C ({fahrenheit(d.high)}°F), a low "
                    f"of {d.low}°C ({fahrenheit(d.low)}°F), and {d.precipitation} mm of rain{wet} (an average, not a forecast).")
        facts.append(Fact(id=f"W{first_id + i}", text=text, source=sources.get(d.mode) or "Open-Meteo.com (https://open-meteo.com/, CC BY 4.0)"))
    return facts
