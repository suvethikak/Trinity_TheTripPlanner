"""Places sub-agent (Person B). Stub: its tool returns fake places and closures."""

import json

from agents import Agent, RunContextWrapper, function_tool

from llm import SETTINGS, SUBAGENT_MODEL
from schemas import PlacesFindings


@function_tool
def get_places(ctx: RunContextWrapper) -> str:
    """Get the traveler's places, and whether each is open on each public holiday of the trip."""
    run = ctx.context
    city, country = run.request.destination, run.request.country_code
    names = run.request.places or ["Fake Museum", "Fake Noodle Bar"]
    places = [
        {"name": n, "city": city, "country": country, "region": f"{country}-01", "type": "museum", "source": "request"}
        for n in names
    ]
    statuses = ["closed", "open", "unknown"]
    closures = []
    for h in run.holidays:
        for i, n in enumerate(names):
            status = statuses[i % 3]
            closures.append(
                {
                    "place": n,
                    "holiday_date": h.date.isoformat(),
                    "status": status,
                    "hours": "10:00-17:00" if status == "open" else None,
                    "evidence": {"closed": "Mo-Su 10:00-17:00; PH off", "open": "Mo-Su 10:00-17:00; PH 10:00-17:00"}.get(status),
                }
            )
    return json.dumps({"source": "OpenStreetMap (stub)", "places": places, "closures": closures})


places_agent = Agent(
    name="Places",
    instructions="""\
You check the traveler's places against the trip's public holidays. Call get_places once, then return
its places and closures unchanged. Add one fact per closure that is closed or unknown, with ids
P1, P2, ..., each citing the source the tool named. Unknown means no holiday hours are listed: never guess.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_places],
    output_type=PlacesFindings,
)
