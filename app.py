import asyncio
import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import uvicorn
from agents import Agent, RunContextWrapper, Runner, function_tool, set_tracing_disabled
from fastapi import FastAPI
from pydantic import BaseModel
from fastapi.responses import FileResponse, StreamingResponse

from context_panel import AgentContexts, PanelHooks, add_context_panel
from holidays import fetch_holidays, holiday_facts
from llm import MODEL, SETTINGS
from saved_posts import SavedPost, load_folder
from schemas import Fact, GuideFindings, Holiday, MoneyFindings, PlacesFindings, TripRequest, WeatherFindings
from subagents.guide import guide_agent
from subagents.money import money_agent
from subagents.places import places_agent
from subagents.weather import weather_agent

# Traces upload to OpenAI by default, which needs an OpenAI key. We're on Gemini.
set_tracing_disabled(True)

# One call per sub-agent per run. Prompts ask for restraint; code enforces it.
MAX_SUBAGENTS = 4


@dataclass
class TripRun:
    """One run's state, shared by every agent and tool in it. The model never sees it."""

    hooks: PanelHooks
    request: TripRequest
    holidays: list[Holiday] = field(default_factory=list)
    holiday_facts: list[Fact] = field(default_factory=list)  # H1, H2, ...: holidays come from code
    saves: list[SavedPost] = field(default_factory=list)  # the traveler's saved TikTok/Instagram posts
    weather: WeatherFindings | None = None
    money: MoneyFindings | None = None
    guide: GuideFindings | None = None
    places: PlacesFindings | None = None
    called: set[str] = field(default_factory=set)  # sub-agents already sent this run


# --- The parser: form + free text -> TripRequest, before holidays and the fan-out ---

parser = Agent(
    name="Parser",
    instructions="""\
Turn the traveler's form and request into a trip request. Keep the form's destination, dates, and
home currency. Fill in the destination's country code and local currency, copy the request text
word for word, and list any specific places and interests the request names.""",
    model=MODEL,
    model_settings=SETTINGS,
    output_type=TripRequest,
)


# --- Sub-agent tools: one per sub-agent, each runs once per trip ---


async def send(ctx: RunContextWrapper[TripRun], agent: Agent, slot: str, focus: str) -> str:
    """Run one sub-agent in a fresh context, store its findings on the run, and return them."""
    run = ctx.context
    if slot in run.called:
        return f"{agent.name} already ran. Reply DONE."
    if len(run.called) >= MAX_SUBAGENTS:
        return "No sub-agents left. Reply DONE."
    run.called.add(slot)
    prompt = f"Trip: {run.request.model_dump_json()}\nFocus: {focus}"
    result = await Runner.run(agent, prompt, context=run, hooks=run.hooks, max_turns=6)
    findings = result.final_output
    if not isinstance(findings, BaseModel):  # Places hands in its findings on the run, not as output
        findings = getattr(run, slot)
    setattr(run, slot, findings)
    return findings.model_dump_json()


@function_tool
async def weather(ctx: RunContextWrapper[TripRun], focus: str) -> str:
    """Send the Weather sub-agent: daily weather for every trip day.

    Args:
        focus: What the traveler cares about for weather, from their request.
    """
    return await send(ctx, weather_agent, "weather", focus)


@function_tool
async def money(ctx: RunContextWrapper[TripRun], focus: str) -> str:
    """Send the Money sub-agent: the exchange rate and money tips.

    Args:
        focus: What the traveler cares about for money, from their request.
    """
    return await send(ctx, money_agent, "money", focus)


@function_tool
async def guide(ctx: RunContextWrapper[TripRun], focus: str) -> str:
    """Send the Guide sub-agent: getting around, eating, and staying safe.

    Args:
        focus: What the traveler cares about from the guide, from their request.
    """
    return await send(ctx, guide_agent, "guide", focus)


@function_tool
async def places(ctx: RunContextWrapper[TripRun], focus: str) -> str:
    """Send the Places sub-agent: the traveler's places and whether each is open on each holiday.

    Args:
        focus: What the traveler cares about for their places, from their request.
    """
    return await send(ctx, places_agent, "places", focus)


# --- The lead: fans out to the four sub-agents in one turn ---

lead = Agent(
    name="Lead",
    instructions="""\
You lead a trip briefing team. You get a parsed trip request and its public holidays.

1. Call weather, money, guide, and places once each, all in the same turn, so the sub-agents work
   in parallel. Give each a short focus drawn from the traveler's request.
2. When they have all returned, reply DONE and nothing else: a writer writes the briefing.""",
    model=MODEL,
    model_settings=SETTINGS,
    tools=[weather, money, guide, places],
)

# --- The writer: one call, after the fan-out ends ---

writer = Agent(
    name="Writer",
    instructions="""\
Write a short report in markdown that answers the question, using only the findings you're given.

- Start with a one-paragraph answer, then a section per part of the question.
- Keep the links: end every sentence that states a fact with the link from its finding.
- If the findings don't answer part of the question, say so.
- Write plain, specific sentences. Don't claim more significance than the findings do: no
  "profoundly", "pivotal", "paving the way", or "it is worth noting".""",
    model=MODEL,
    model_settings=SETTINGS,
)


async def trip_briefing(form: dict, hooks: PanelHooks) -> str:
    # 1. Parse: the form and free text become a TripRequest (structured output)
    parsed = await Runner.run(parser, json.dumps(form), hooks=hooks)
    trip = TripRun(hooks=hooks, request=parsed.final_output, saves=SAVES)

    # 2. Holidays: fetched in code, before the fan-out
    trip.holidays = fetch_holidays(trip.request)
    trip.holiday_facts = holiday_facts(trip.holidays)

    # 3. Fan out: the Lead sends all four sub-agents in one turn
    holidays = json.dumps([h.model_dump(mode="json") for h in trip.holidays])
    prompt = f"Trip: {trip.request.model_dump_json()}\nHolidays: {holidays}"
    await Runner.run(lead, prompt, context=trip, hooks=hooks, max_turns=6)

    # 4. Write: one call, outside the loop. The Writer sees only the request and the findings.
    findings = [f"## Holidays\n{json.dumps([f.model_dump() for f in trip.holiday_facts])}"]
    for name in ("weather", "money", "guide", "places"):
        result = getattr(trip, name)
        findings.append(f"## {name.title()}\n{result.model_dump_json() if result else 'No findings.'}")
    prompt = f"Question: {trip.request.request_text}\n\nFindings:\n\n" + "\n\n---\n\n".join(findings)
    report = await Runner.run(writer, prompt, hooks=hooks)
    return str(report.final_output)


# --- FastAPI App ---

HERE = Path(__file__).parent

# Local development: SAVES_DIR points at a folder of real exports, read once into memory and never
# written anywhere. The deployed app will take uploads instead.
SAVES: list[SavedPost] = load_folder(os.environ["SAVES_DIR"]) if os.environ.get("SAVES_DIR") else []

# run_id -> every agent's context, in order. In-memory, single process. The context panel reads it.
sessions: dict[str, AgentContexts] = {}

app = FastAPI()
add_context_panel(app, sessions)


@app.get("/")
def index():
    # no-cache: browsers otherwise keep serving an old page after a redeploy
    return FileResponse(HERE / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/run")
async def run(destination: str, start_date: date, end_date: date, home_currency: str, request: str):
    """Brief one trip and stream what happens as Server-Sent Events."""
    run_id = str(uuid.uuid4())
    sessions[run_id] = AgentContexts()
    queue: asyncio.Queue = asyncio.Queue()
    hooks = PanelHooks(sessions[run_id], queue.put_nowait)

    async def work():
        try:
            form = {
                "destination": destination,
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat(),
                "home_currency": home_currency,
                "request": request,
            }
            report = await trip_briefing(form, hooks)
            queue.put_nowait({"type": "done", "markdown": report})
        except Exception as e:
            # Auth, quota, a model that won't stop: show it on the page, not as a dropped stream.
            queue.put_nowait({"type": "error", "message": f"{type(e).__name__}: {str(e)[:500]}"})

    task = asyncio.create_task(work())

    async def events():
        try:
            yield f"data: {json.dumps({'type': 'start', 'run_id': run_id})}\n\n"
            while True:
                event = await queue.get()
                yield f"data: {json.dumps(event, default=str)}\n\n"
                if event["type"] in ("done", "error"):
                    break
        finally:
            task.cancel()  # the page closed the stream: stop spending tokens

    return StreamingResponse(events(), media_type="text/event-stream")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
