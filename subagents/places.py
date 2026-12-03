"""Places sub-agent (Person B). Stub: its tool returns no places until the real one is built."""

import json

from agents import Agent, RunContextWrapper, function_tool

from llm import SETTINGS, SUBAGENT_MODEL
from schemas import PlacesFindings


# Until the real Places sub-agent lands, report no places. The old stub invented "Fake Museum" and
# random closures, which reached a test briefing as if they were real.
NOT_BUILT = "Checking your places against the trip's public holidays is not available yet."


@function_tool
def get_places(ctx: RunContextWrapper) -> str:
    """Get the traveler's places, and whether each is open on each public holiday of the trip."""
    named = ctx.context.request.places
    return json.dumps({"source": "Trip Briefing Agent (Places not built yet)", "places": [], "closures": [],
                       "note": NOT_BUILT if named else None})


places_agent = Agent(
    name="Places",
    instructions="""\
You check the traveler's places against the trip's public holidays. Call get_places once, then return
its places and closures unchanged. Add one fact per closure that is closed or unknown, with ids
P1, P2, ..., each citing the source the tool named. Unknown means no holiday hours are listed: never guess.
If the tool gives a note, state it as P1. With no closures and no note, return no facts.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_places],
    output_type=PlacesFindings,
)
