import asyncio
import json
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import uvicorn
from agents import Agent, RunContextWrapper, Runner, function_tool, set_tracing_disabled
from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse

from context_panel import AgentContexts, PanelHooks, add_context_panel
from holidays import load_holidays
from llm import MODEL, SETTINGS
from request_parser import needs_more, parse_trip
from schemas import Fact, GuideFindings, Holiday, MoneyFindings, PlacesFindings, TripRequest, WeatherFindings
from subagents.guide import finish_guide, guide_agent
from subagents.money import finish_money, money_agent
from subagents.places import places_agent
from subagents.weather import finish_weather, weather_agent, weather_mode
from writer import groups_of, log_line, write_briefing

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
    weather: WeatherFindings | None = None
    money: MoneyFindings | None = None
    guide: GuideFindings | None = None
    places: PlacesFindings | None = None
    tool_data: dict[str, dict] = field(default_factory=dict)  # each sub-agent tool's full data, see llm.keep_tool_data
    tool_calls: dict[str, int] = field(default_factory=dict)  # sub-agent tool calls, see llm.first_call
    called: set[str] = field(default_factory=set)  # sub-agents already sent this run
    today: date = field(default_factory=date.today)  # one "today" for the Lead's instructions and the weather data


# --- Sub-agent tools: one per sub-agent, each runs once per trip ---


# Code that fills each sub-agent's raw fields (days, rate series, sections) from its tool's data.
FINISH = {"weather": finish_weather, "money": finish_money, "guide": finish_guide}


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
    if slot in FINISH:  # code fills the raw fields from the tool's data
        findings = FINISH[slot](findings, run.tool_data.get(slot))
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

def weather_brief(request: TripRequest, today: date) -> str:
    """What the Lead should ask Weather for, by which days the 16-day forecast covers."""
    mode, last = weather_mode(request, today)
    if mode == "forecast":
        return (f"Every trip day is within the 16-day forecast (it runs through {last}), so Weather returns a "
                "real forecast. Ask for the forecast for each day and the traveler's weather concerns.")
    if mode == "historical":
        return (f"The trip starts after {last}, the last day of the 16-day forecast, so Weather can only give "
                "averages of the same dates in past years. Ask for typical conditions and what to pack, not a "
                "forecast, and never call it a forecast.")
    return (f"Only trip days up to {last} have a forecast; later days get averages of past years. Ask Weather "
            "to keep the forecast days and the average days apart.")


def holiday_brief(holidays: list[Holiday]) -> str:
    """What the Lead should ask Places to check, by whether any public holiday falls in the trip."""
    if not holidays:
        return ("No public holidays fall in the trip, so ask Places for the opening hours of the traveler's "
                "places on the trip days.")
    days = ", ".join(sorted({f"{h.date} ({h.name})" for h in holidays}))
    return f"Public holidays fall in the trip on {days}. Ask Places whether each place is open on those dates."


def lead_instructions(ctx: RunContextWrapper[TripRun], agent: Agent) -> str:
    """Dynamic instructions: rebuilt from this run's dates and holidays every time the Lead is called."""
    run = ctx.context
    return f"""\
You lead a trip briefing team. You get a parsed trip request and its public holidays.

1. Call weather, money, guide, and places once each, all in the same turn, so the sub-agents work
   in parallel. Give each a short focus drawn from the traveler's request.
   - Weather: {weather_brief(run.request, run.today)}
   - Places: {holiday_brief(run.holidays)}
2. When they have all returned, reply DONE and nothing else: a writer writes the briefing."""


lead = Agent(
    name="Lead",
    instructions=lead_instructions,
    model=MODEL,
    model_settings=SETTINGS,
    tools=[weather, money, guide, places],
)

SLOTS = {"weather": weather_agent, "money": money_agent, "guide": guide_agent, "places": places_agent}


def fanout_turns(raw_responses) -> list[list[str]]:
    """The sub-agent tools the Lead called in each of its model turns, e.g. [["weather", "money", ...], []]."""
    return [[item.name for item in r.output if getattr(item, "type", None) == "function_call" and item.name in SLOTS]
            for r in raw_responses]


async def trip_briefing(form: dict, hooks: PanelHooks) -> str:
    # 1. Parse: the Parser reads the request (structured output), code fills gaps or asks for more
    parsed = await parse_trip(form, hooks)
    if parsed.request is None:
        return needs_more(parsed.problems)
    trip = TripRun(hooks=hooks, request=parsed.request)

    # 2. Holidays: fetched in code, before the fan-out
    trip.holidays, trip.holiday_facts = await load_holidays(trip.request)

    # 3. Fan out: the Lead sends all four sub-agents in one turn
    holidays = json.dumps([h.model_dump(mode="json") for h in trip.holidays])
    prompt = f"Trip: {trip.request.model_dump_json()}\nHolidays: {holidays}"
    result = await Runner.run(lead, prompt, context=trip, hooks=hooks, max_turns=6)
    turns = [t for t in fanout_turns(result.raw_responses) if t]
    # Code checks the fan-out: any sub-agent the Lead skipped runs now, all at once
    skipped = [slot for slot in SLOTS if slot not in trip.called]
    print("lead:", json.dumps({"fanout_turns": turns, "one_turn": len(turns) == 1 and not skipped,
                               "skipped": skipped}), flush=True)
    wrapper = RunContextWrapper(context=trip)
    await asyncio.gather(*(send(wrapper, SLOTS[slot], slot, "The traveler's request") for slot in skipped))

    # 4. Write: the Writer sees only the request and the facts, cites them by ID; code checks with one retry
    briefing = await write_briefing(trip.request, groups_of(trip), hooks)
    print("writer:", log_line(briefing), flush=True)  # check counts only: no trip details in the logs
    notes = "".join(f"_{n}_\n\n" for n in parsed.notes)
    return notes + briefing.markdown


# --- FastAPI App ---

HERE = Path(__file__).parent

# run_id -> every agent's context, in order. In-memory, single process. The context panel reads it.
sessions: dict[str, AgentContexts] = {}

app = FastAPI()
add_context_panel(app, sessions)


@app.get("/")
def index():
    # no-cache: browsers otherwise keep serving an old page after a redeploy
    return FileResponse(HERE / "index.html", headers={"Cache-Control": "no-cache"})


def as_date(value: str) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


@app.get("/run")
async def run(destination: str = "", start_date: str = "", end_date: str = "", home_currency: str = "",
              request: str = ""):
    """Brief one trip and stream what happens as Server-Sent Events."""
    run_id = str(uuid.uuid4())
    sessions[run_id] = AgentContexts()
    queue: asyncio.Queue = asyncio.Queue()
    hooks = PanelHooks(sessions[run_id], queue.put_nowait)

    async def work():
        try:
            # Every field may be empty: the Parser reads the request, and code asks for what is missing
            form = {
                "destination": destination,
                "start_date": as_date(start_date),
                "end_date": as_date(end_date),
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
