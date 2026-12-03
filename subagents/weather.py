"""Weather sub-agent. Stub: its tool returns fake data."""

import json
from datetime import timedelta

from agents import Agent, RunContextWrapper, function_tool

from llm import SETTINGS, SUBAGENT_MODEL
from schemas import WeatherFindings


@function_tool
def get_weather(ctx: RunContextWrapper) -> str:
    """Get the daily weather for every day of the trip: a forecast within 16 days, historical averages after."""
    request = ctx.context.request
    days, day = [], request.start_date
    while day <= request.end_date:
        days.append({"date": day.isoformat(), "mode": "forecast", "high": 21.0, "low": 12.0, "precipitation": 1.5})
        day += timedelta(days=1)
    return json.dumps({"source": "Open-Meteo (stub)", "days": days})


weather_agent = Agent(
    name="Weather",
    instructions="""\
You report the weather for a trip. Call get_weather once, then return every day it gives you.
Add 2 to 4 facts a traveler needs, with ids W1, W2, ..., each citing the source the tool named.
State only facts in the tool's data; never add any from general knowledge.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_weather],
    output_type=WeatherFindings,
)
