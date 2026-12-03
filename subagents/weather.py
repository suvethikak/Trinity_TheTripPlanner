"""Weather sub-agent: daily weather for every trip day from Open-Meteo. Days within the next 16 days
(today included) use the forecast; later days use the average of the same calendar day over the
last 10 years of historical weather. Each day is labeled with its mode. All numbers are computed in
code; the model only copies them and picks the facts. Missing data is reported as missing."""

import json
from datetime import date, timedelta

from agents import Agent, RunContextWrapper, function_tool

from http_cache import NotFound, Unavailable, get_json
from llm import REPEAT_CALL, SETTINGS, SUBAGENT_MODEL, first_call
from schemas import TripRequest, WeatherFindings

GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
DAILY = "temperature_2m_max,temperature_2m_min,precipitation_sum"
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
    """date string -> (high, low, precipitation), any of which may be None."""
    d = data.get("daily") or {}
    return {t: (hi, lo, p) for t, hi, lo, p in zip(d.get("time", []), d.get("temperature_2m_max", []),
                                                     d.get("temperature_2m_min", []), d.get("precipitation_sum", []))}


async def fetch_forecast(lat: float, lon: float, days: list[date]) -> dict[date, dict]:
    data = await get_json(FORECAST, {"latitude": lat, "longitude": lon, "daily": DAILY, "timezone": "auto",
                                     "start_date": days[0].isoformat(), "end_date": days[-1].isoformat()})
    out = {}
    for day in days:
        hi, lo, p = _daily(data).get(day.isoformat(), (None, None, None))
        if None not in (hi, lo, p):
            out[day] = {"high": round(hi, 1), "low": round(lo, 1), "precipitation": round(p, 1)}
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
        rows = [daily[s.isoformat()] for s in ss if None not in daily.get(s.isoformat(), (None,))]
        if not rows:
            continue
        used.update(s.year for s in ss if None not in daily.get(s.isoformat(), (None,)))
        n = len(rows)
        out[day] = {"high": round(sum(r[0] for r in rows) / n, 1), "low": round(sum(r[1] for r in rows) / n, 1),
                    "precipitation": round(sum(r[2] for r in rows) / n, 1), "years_averaged": n}
    span = f"{min(used)}-{max(used)}" if used else ""
    return out, span


def summarize(days: list[dict]) -> dict:
    """Trip-wide numbers, computed here so the model never does arithmetic."""
    warmest = max(days, key=lambda d: d["high"])
    coolest = min(days, key=lambda d: d["low"])
    wettest = max(days, key=lambda d: d["precipitation"])
    return {
        "highest_high": {"date": warmest["date"], "celsius": warmest["high"]},
        "lowest_low": {"date": coolest["date"], "celsius": coolest["low"]},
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
        result["historical_note"] = (f"Days after {last_forecast_day.isoformat()} are beyond the 16-day forecast: "
                                     f"their numbers are averages of the same date over {span}, not a forecast.")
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
    return json.dumps(await gather_weather(ctx.context.request, getattr(ctx.context, "today", None)))


weather_agent = Agent(
    name="Weather",
    instructions="""\
You report the weather for a trip. Call get_weather once.

Return every day in the tool's days list, copying date, mode, high, low, and precipitation exactly.
Then add 2 to 4 facts a traveler needs, with ids W1, W2, ..., each citing the tool's source for its
mode (forecast or historical):
1. The temperature range and rain for the trip, from the summary, with dates.
2. If any day is historical, a fact saying those days are averages of past years, not a forecast,
   using the tool's historical_note.
If the tool gives a note (no place, no data, unreachable), state it in a fact and return the days
it has (possibly none). Use only numbers and dates from the tool's data; never add any from
general knowledge, and do no arithmetic of your own.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_weather],
    output_type=WeatherFindings,
)
