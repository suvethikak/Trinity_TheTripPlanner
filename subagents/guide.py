"""Guide sub-agent. Stub: its tool returns fake data."""

import json

from agents import Agent, RunContextWrapper, function_tool

from llm import SETTINGS, SUBAGENT_MODEL
from schemas import GuideFindings


@function_tool
def get_guide_sections(ctx: RunContextWrapper) -> str:
    """Get the destination's travel guide sections: Get around, Eat, Stay safe."""
    destination = ctx.context.request.destination
    return json.dumps(
        {
            "source": f"Wikivoyage: {destination} (stub), CC BY-SA 4.0",
            "sections": {
                "Get around": f"{destination} has a fake metro with three lines; a day pass costs 800 units.",
                "Eat": "Fake street food stalls open after 18:00 near the central market.",
                "Stay safe": "Fake advice: watch for bicycles on the sidewalks.",
            },
        }
    )


guide_agent = Agent(
    name="Guide",
    instructions="""\
You summarize the travel guide for a trip. Call get_guide_sections once.
Return 3 to 5 facts a traveler needs, with ids G1, G2, ..., each citing the source the tool named.
State only facts in the tool's data; never add any from general knowledge.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_guide_sections],
    output_type=GuideFindings,
)
