import asyncio
import json
import os
import uuid
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

import uvicorn
from agents import Agent, RunContextWrapper, Runner, function_tool, set_tracing_disabled
from fastapi import FastAPI
from pydantic import BaseModel
from fastapi.responses import FileResponse, StreamingResponse

from context_panel import AgentContexts, PanelHooks, add_context_panel
from public_holidays import load_holidays
from llm import MODEL, SETTINGS
from request_parser import STAY_FIELDS, TRIP_FIELDS, needs_more, parse_follow_up, parse_trip
from saved_posts import SavedPost, load_folder
from schemas import TOPICS, Fact, GuideFindings, Holiday, MoneyFindings, PlacesFindings, TripRequest, WeatherFindings
from subagents.guide import finish_guide, guide_agent, guide_groups
from subagents.money import conversion_facts, finish_money, local_amounts, money_agent
from subagents.places import Lookups, places_agent
from subagents.weather import day_facts, finish_weather, packing_hint, weather_agent, weather_mode
from writer import fact_book, focused, groups_of, log_line, write_briefing

# Traces upload to OpenAI by default, which needs an OpenAI key. We're on Gemini.
set_tracing_disabled(True)

# One call per sub-agent per run. Prompts ask for restraint; code enforces it.
MAX_SUBAGENTS = 4

# The sub-agents each topic needs. Holidays come from code; guide sends Guide (getting around, local
# tips) and Places (things to do).
TOPIC_SLOTS = {"weather": ["weather"], "holidays": [], "money": ["money"], "guide": ["guide", "places"]}
ALL_SLOTS = ("weather", "money", "guide", "places")


def wanted(request: TripRequest) -> list[str]:
    """The sub-agents this request needs, in a fixed order: all four for a full briefing."""
    slots = {slot for t in request.topics for slot in TOPIC_SLOTS[t]}
    return [slot for slot in ("weather", "money", "guide", "places") if slot in slots]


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
    lookups: Lookups = field(default_factory=Lookups)  # Places: map failures, see subagents/places.py
    tool_data: dict[str, dict] = field(default_factory=dict)  # each sub-agent tool's full data, see llm.keep_tool_data
    tool_calls: dict[str, int] = field(default_factory=dict)  # sub-agent tool calls, see llm.first_call
    called: set[str] = field(default_factory=set)  # sub-agents already sent this run
    today: date = field(default_factory=date.today)  # one "today" for the Lead's instructions and the weather data
    notes: list[str] = field(default_factory=list)  # the Parser's notes for the reader (e.g. a default currency)
    # A follow-up that moves the trip to another place waits for the traveler's yes: the question and the
    # Parser's reading of it, so saying yes costs no second Parser call
    pending: tuple[str, object] | None = None


# --- Sub-agent tools: one per sub-agent, each runs once per trip ---


# Code that fills each sub-agent's raw fields (days, rate series, sections) from its tool's data.
FINISH = {"weather": finish_weather, "money": finish_money, "guide": finish_guide}


async def send(ctx: RunContextWrapper[TripRun], agent: Agent, slot: str, focus: str) -> str:
    """Run one sub-agent in a fresh context, store its findings on the run, and return them."""
    run = ctx.context
    if slot in run.called:
        return f"{agent.name} already ran. Reply DONE."
    if slot not in wanted(run.request):
        return f"The traveler did not ask about this, so {agent.name} was not sent. Reply DONE."
    if len(run.called) >= MAX_SUBAGENTS:
        return "No sub-agents left. Reply DONE."
    run.called.add(slot)
    prompt = f"Trip: {run.request.model_dump_json()}\nFocus: {focus}"
    result = await Runner.run(agent, prompt, context=run, hooks=run.hooks, max_turns=6)
    findings = result.final_output
    if not isinstance(findings, BaseModel):  # Places hands in its findings on the run, not as output
        findings = getattr(run, slot)
    if slot in FINISH:  # code fills the raw fields from the tool's data
        findings = FINISH[slot](findings, run.tool_data.get(slot))
    setattr(run, slot, findings)
    show_findings(run)  # the page fills in this sub-agent's cards now, during the fan-out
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
    """Send the Guide sub-agent: arriving, getting around, staying safe, and local customs.

    Args:
        focus: What the traveler cares about from the guide, from their request.
    """
    return await send(ctx, guide_agent, "guide", focus)


@function_tool
async def places(ctx: RunContextWrapper[TripRun], focus: str) -> str:
    """Send the Places sub-agent: things to do, from the traveler's saved posts, named places, and interests.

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


def places_brief(request: TripRequest) -> str:
    """What the Lead should ask Places for: things to do, from what the traveler named."""
    asks = [f"these places: {', '.join(request.places)}" if request.places else "",
            f"these interests: {', '.join(request.interests)}" if request.interests else ""]
    asks = [a for a in asks if a]
    if not asks:
        return "Ask Places for things to do: the traveler's saved posts and a few well-known sights."
    return f"Ask Places for things to do: the traveler's saved posts, {' and '.join(asks)}."


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + (", and " if len(names) > 2 else " and ") + names[-1]


def lead_instructions(ctx: RunContextWrapper[TripRun], agent: Agent) -> str:
    """Dynamic instructions: rebuilt from this run's scope, dates, and holidays every time the Lead is called."""
    run = ctx.context
    slots = wanted(run.request)
    if len(slots) == len(ALL_SLOTS):
        call = ("Call weather, money, guide, and places once each, all in the same turn, so the sub-agents work\n"
                "   in parallel.")
    elif len(slots) == 1:
        call = (f"The traveler asked a focused question that only {slots[0]} can answer. Call {slots[0]} once,\n"
                "   and no other tool.")
    else:
        call = (f"The traveler asked a focused question that only {_and(slots)} can answer. Call each of them\n"
                "   once, all in the same turn, so they work in parallel, and no other tool.")
    briefs = {"weather": f"   - Weather: {weather_brief(run.request, run.today)}",
              "places": f"   - Places: {places_brief(run.request)}"}
    lines = "\n".join(briefs[s] for s in slots if s in briefs)
    return f"""\
You lead a trip briefing team. You get a parsed trip request and its public holidays.

1. {call} Give each a short focus drawn from the traveler's request.
{lines}
2. When they have all returned, reply DONE and nothing else: a writer writes the answer."""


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


def focus_for(slot: str, run: TripRun) -> str:
    """The focus code gives a sub-agent the Lead did not send: the same brief the Lead was given."""
    if slot == "weather":
        return weather_brief(run.request, run.today)
    if slot == "places":
        return places_brief(run.request)
    return "The traveler's request"


async def send_all(trip: TripRun, slots: list[str]) -> None:
    """Run these sub-agents from code, all at once (the same send() the Lead's tools use)."""
    wrapper = RunContextWrapper(context=trip)
    await asyncio.gather(*(send(wrapper, SLOTS[slot], slot, focus_for(slot, trip)) for slot in slots))


def _next_id(facts: list[Fact] | None) -> int:
    return max((int(f.id[1:]) for f in facts or [] if f.id[1:].isdigit()), default=0) + 1


def answer_groups(trip: TripRun, asked: TripRequest) -> dict[str, list[Fact] | None]:
    """The facts for the Writer. A short answer also gets facts code works out for its question: each
    amount it names converted at the trip's rate, and each trip day's weather (so "will it rain on
    Good Friday?" has that day to cite). The Writer does no arithmetic, so code does."""
    groups = groups_of(replace(trip, request=asked))
    if not focused(asked):
        return groups
    if groups.get("money") and trip.money:
        groups["money"] = groups["money"] + conversion_facts(asked.request_text, trip.money, _next_id(groups["money"]))
    if groups.get("weather") and trip.weather:
        sources = (trip.tool_data.get("weather") or {}).get("sources") or {}
        groups["weather"] = groups["weather"] + day_facts(trip.weather.days, trip.holidays, sources,
                                                          _next_id(groups["weather"]))
    return groups


def payload_with(trip: TripRun, groups: dict[str, list[Fact] | None]) -> dict:
    """The findings for the page, with the facts code made for this answer, so their footnotes open."""
    payload = findings_payload(trip)
    payload["facts"] |= {f.id: f.model_dump(mode="json") for f in fact_book(groups).values()}
    return payload


async def write(trip: TripRun) -> dict:
    """The Writer sees only the request and the facts, cites them by ID; code checks with one retry.
    Returns the done event's fields: the rendered markdown, the checked text with its {W1}-style IDs
    split into the page's sections, and every finding."""
    groups = answer_groups(trip, trip.request)
    briefing = await write_briefing(trip.request, groups, trip.hooks)
    print("writer:", log_line(briefing), flush=True)  # check counts only: no trip details in the logs
    notes = "".join(f"_{n}_\n\n" for n in trip.notes)
    return {"markdown": notes + briefing.markdown, "cited": briefing.cited, "notes": trip.notes,
            "sections": split_sections(briefing.cited), "findings": payload_with(trip, groups)}


def show_findings(trip: TripRun) -> None:
    """Send the page everything found so far, so its cards fill in as each part arrives."""
    if trip.hooks is not None:
        trip.hooks.emit({"type": "findings", "findings": findings_payload(trip)})


async def trip_briefing(form: dict, hooks: PanelHooks) -> tuple[dict, TripRun | None]:
    """The done event's fields (see write), and the run (kept so a short answer can grow into a full briefing)."""
    # 1. Parse: the Parser reads the request (structured output), code fills gaps or asks for more
    parsed = await parse_trip(form, hooks)
    if parsed.request is None:
        return {"markdown": needs_more(parsed.problems)}, None
    trip = TripRun(hooks=hooks, request=parsed.request, notes=parsed.notes, saves=SAVES)

    # 2. Holidays: fetched in code, before the fan-out
    trip.holidays, trip.holiday_facts = await load_holidays(trip.request)
    show_findings(trip)  # the page draws its sections (loading) and the holiday calendar now

    # 3. Fan out: the Lead sends the sub-agents the request needs (all four for a full briefing) in one
    #    turn. A holidays-only question needs none (holidays come from code), so the Lead isn't called.
    turns = []
    if wanted(trip.request):
        holidays = json.dumps([h.model_dump(mode="json") for h in trip.holidays])
        prompt = f"Trip: {trip.request.model_dump_json()}\nHolidays: {holidays}"
        result = await Runner.run(lead, prompt, context=trip, hooks=hooks, max_turns=6)
        turns = [t for t in fanout_turns(result.raw_responses) if t]
    # Code checks the fan-out: any needed sub-agent the Lead skipped runs now, all at once
    skipped = [slot for slot in wanted(trip.request) if slot not in trip.called]
    print("lead:", json.dumps({"scope": trip.request.scope, "topics": trip.request.topics, "fanout_turns": turns,
                               "one_turn": len(turns) == 1 and not skipped, "skipped": skipped}), flush=True)
    await send_all(trip, skipped)

    # 4. Write: a short answer for a focused question, else the full briefing
    return await write(trip), trip


async def full_briefing(trip: TripRun, hooks: PanelHooks) -> dict:
    """Grow a short answer into a full briefing: run only the sub-agents that have not run yet (in
    parallel, from code: the choice is fixed, so the Lead is not asked), keep the findings already in
    hand, and write the full briefing."""
    trip.hooks = hooks
    trip.request = trip.request.model_copy(update={"scope": "full", "topics": list(TOPICS)})
    missing = [slot for slot in wanted(trip.request) if slot not in trip.called]
    print("full briefing:", json.dumps({"reused": sorted(trip.called), "ran": missing}), flush=True)
    show_findings(trip)  # every section now, the missing ones loading
    await send_all(trip, missing)
    return await write(trip)


async def follow_up(trip: TripRun, question: str, hooks: PanelHooks, new_trip: bool = False) -> tuple[dict, TripRun]:
    """Answer a follow-up question about a briefed trip, and return the run to keep. The Parser reads
    the question (one model call) for its topics, and for any change to the trip.

    A question that changes the dates or the destination ("what if I go a week later?") makes a new
    trip (retrip). Otherwise only the sub-agents the question's topics need that have not run yet go
    out, in parallel from code, and the Writer gives a short answer from the asked topics' facts plus
    the facts code works out for it (answer_groups). A question that needs nothing new costs the
    Parser and the Writer; one the planner can't answer ("book me a hotel") gets no facts at all.

    A change of place is a new trip, so it first asks: the answer carries "confirm" (the new place) and
    nothing runs. Asked again with new_trip, it briefs the new place from the kept reading."""
    trip.hooks = hooks
    r = trip.request
    if new_trip and trip.pending and trip.pending[0] == question:
        parsed, raw = trip.pending[1]
    else:
        parsed, raw = await parse_follow_up(r, question, hooks, trip.today)
    trip.pending = None
    if parsed.request is None:  # the new dates or place don't work: say why, keep the trip
        text = " ".join(parsed.problems)
        return {"question": question, "markdown": text, "cited": text, "sections": {"intro": text},
                "findings": findings_payload(trip)}, trip
    new = parsed.request
    if (new.destination, new.country) != (r.destination, r.country) and not new_trip:
        trip.pending = (question, (parsed, raw))
        return {"question": question, "confirm": {"destination": new.destination, "country": new.country},
                "findings": findings_payload(trip)}, trip
    if any(getattr(new, k) != getattr(r, k) for k in TRIP_FIELDS):
        return await retrip(trip, new, question, parsed.notes, hooks)
    off_topic = raw.scope == "focused" and not raw.topics
    topics = [] if off_topic else new.topics
    # The trip now covers these topics too, so send() lets their sub-agents go and the page shows their cards
    # A follow-up may change who is staying and the lodging budget or needs ("what about 3 people?"):
    # the page's Where to stay links follow them.
    trip.request = r.model_copy(update={"topics": [t for t in TOPICS if t in r.topics or t in topics],
                                        **{k: getattr(new, k) for k in STAY_FIELDS}})
    asked = trip.request.model_copy(update={"scope": "focused", "topics": topics, "request_text": question})
    missing = [slot for slot in wanted(asked) if slot not in trip.called]
    print("follow-up:", json.dumps({"topics": topics, "reused": sorted(trip.called), "ran": missing}), flush=True)
    show_findings(trip)
    await send_all(trip, missing)
    groups = answer_groups(trip, asked)
    briefing = await write_briefing(asked, groups, hooks)
    print("writer:", log_line(briefing), flush=True)
    return {"question": question, "markdown": briefing.markdown, "cited": briefing.cited,
            "sections": split_sections(briefing.cited), "findings": payload_with(trip, groups)}, trip


async def retrip(old: TripRun, new: TripRequest, question: str, notes: list[str], hooks: PanelHooks) -> tuple[dict, TripRun]:
    """Brief the changed trip as a new run with the old one's scope, topics, and request, so the page
    redraws every card for it. Findings that don't depend on what changed are reused: Money when the
    currencies are the same (the rate is today's), Guide when the place is. Holidays, Weather, and
    Places always run again. Sub-agents go out from code, so this costs no Lead call."""
    r = old.request
    same_place = (new.destination, new.country_code) == (r.destination, r.country_code)
    if hooks is not None:  # the page says a new trip is on its way before the sub-agents go out
        hooks.emit({"type": "newtrip", "destination": new.destination, "country": new.country, "moved": not same_place,
                    "start_date": str(new.start_date), "end_date": str(new.end_date)})
    request = r.model_copy(update={k: getattr(new, k) for k in (*TRIP_FIELDS, *STAY_FIELDS, "country_code", "local_currency")}
                           | ({} if same_place else {"places": []}))
    trip = TripRun(hooks=hooks, request=request, today=old.today, saves=old.saves,
                   notes=[f'You asked "{question}", so this briefing is for the changed trip.', *notes])
    reuse = {"money": (new.home_currency, new.local_currency) == (r.home_currency, r.local_currency),
             "guide": same_place}
    for slot, ok in reuse.items():
        if ok and slot in old.called:
            setattr(trip, slot, getattr(old, slot))
            trip.called.add(slot)
            if slot in old.tool_data:
                trip.tool_data[slot] = old.tool_data[slot]
    trip.holidays, trip.holiday_facts = await load_holidays(request)
    missing = [slot for slot in wanted(request) if slot not in trip.called]
    print("retrip:", json.dumps({"reused": sorted(trip.called), "ran": missing}), flush=True)
    show_findings(trip)
    await send_all(trip, missing)
    return {"question": question, "retrip": True, **await write(trip)}, trip


# --- What the page draws: findings as data, and the Writer's text split by section ---

# A Writer heading -> the topic whose cards go under it (writer.PARTS has the headings).
HEADING_TOPICS = (("things to do", "todo"), ("weather", "weather"), ("holiday", "holidays"), ("money", "money"),
                  ("getting around", "guide"), ("tips", "guide"), ("guide", "guide"))


def heading_topic(heading: str) -> str | None:
    words = heading.lower()
    return next((topic for key, topic in HEADING_TOPICS if key in words), None)


def split_sections(cited: str) -> dict[str, str]:
    """The Writer's checked text by topic, split on its ## headings. Text before the first heading (all
    of a short answer, which has none) is "intro"; a section under a heading no topic matches keeps
    its heading and goes to "other"."""
    out: dict[str, list[str]] = {}
    key = "intro"
    for line in cited.split("\n"):
        if line.startswith("## "):
            topic = heading_topic(line[3:])
            key = topic or "other"
            if topic is None:
                out.setdefault(key, []).append(line)
            continue
        out.setdefault(key, []).append(line)
    return {k: "\n".join(v).strip() for k, v in out.items() if "\n".join(v).strip()}


def findings_payload(trip: TripRun) -> dict:
    """Everything found so far, as plain data for the page's cards and charts (nothing parsed from
    prose). A sub-agent that has not run yet is null; facts are keyed by ID, in briefing order."""
    holidays = [h.model_dump(mode="json") for h in trip.holidays]
    w, m, g, p = trip.weather, trip.money, trip.guide, trip.places
    return {
        "request": trip.request.model_dump(mode="json"),
        "called": sorted(trip.called),
        "holidays": holidays,
        "weather": w and {"days": [d.model_dump(mode="json") for d in w.days], "packing": packing_hint(w.days)},
        "money": m and {**m.model_dump(mode="json", include={"rate", "rate_date", "base", "quote", "trend"}),
                        "local_amounts": local_amounts(m.rate)},
        "guide": g and {"groups": guide_groups(g.facts), "notes": [f.id for f in g.facts if f.topic == "note"]},
        "places": p and {"places": [x.model_dump(mode="json") for x in p.places]},
        "facts": {f.id: f.model_dump(mode="json") for f in fact_book(groups_of(trip)).values()},
    }


# --- FastAPI App ---

HERE = Path(__file__).parent

# SAVES_DIR points at a folder of saved posts, read once into memory and never written anywhere:
# real exports in local development, or the private bucket's trimmed saves.json on Cloud Run.
SAVES: list[SavedPost] = load_folder(os.environ["SAVES_DIR"]) if os.environ.get("SAVES_DIR") else []

# run_id -> every agent's context, in order. In-memory, single process. The context panel reads it.
sessions: dict[str, AgentContexts] = {}
# run_id -> each finished run, so "Full briefing" and follow-up questions can reuse its findings. Same process.
trips: dict[str, TripRun] = {}
MAX_TRIPS = 100  # keep only the newest runs' findings in memory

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
            answer, trip = await trip_briefing(form, hooks)
            scope = trip.request.scope if trip else None
            if trip is not None:
                trips[run_id] = trip
                while len(trips) > MAX_TRIPS:
                    trips.pop(next(iter(trips)))
            queue.put_nowait({"type": "done", **answer, "scope": scope})
        except Exception as e:
            # Auth, quota, a model that won't stop: show it on the page, not as a dropped stream.
            queue.put_nowait({"type": "error", "message": f"{type(e).__name__}: {str(e)[:500]}"})

    return stream(run_id, queue, asyncio.create_task(work()))


def stream(run_id: str, queue: asyncio.Queue, task: asyncio.Task) -> StreamingResponse:
    """Server-Sent Events from the queue until the run is done or fails."""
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


@app.get("/full")
async def full(run_id: str):
    """Grow a run's short answer into a full briefing, reusing its findings. Streams like /run."""
    queue: asyncio.Queue = asyncio.Queue()
    trip = trips.get(run_id)

    async def work():
        try:
            if trip is None:
                raise LookupError("This answer is no longer in memory (the server restarted?). Run it again.")
            if trip.request.scope == "full":  # once: a second click has nothing left to add
                raise LookupError("This trip already has a full briefing.")
            hooks = PanelHooks(sessions.setdefault(run_id, AgentContexts()), queue.put_nowait)
            queue.put_nowait({"type": "done", **await full_briefing(trip, hooks), "scope": "full"})
        except Exception as e:
            queue.put_nowait({"type": "error", "message": f"{type(e).__name__}: {str(e)[:500]}"})

    return stream(run_id, queue, asyncio.create_task(work()))


@app.get("/ask")
async def ask(run_id: str, question: str = "", new_trip: bool = False):
    """Answer a follow-up question about a finished run, reusing its findings. Streams like /run."""
    queue: asyncio.Queue = asyncio.Queue()
    trip = trips.get(run_id)

    async def work():
        try:
            if trip is None:
                raise LookupError("This trip is no longer in memory (the server restarted?). Plan it again.")
            if not question.strip():
                raise ValueError("Type a question first.")
            hooks = PanelHooks(sessions.setdefault(run_id, AgentContexts()), queue.put_nowait)
            answer, kept = await follow_up(trip, question.strip(), hooks, new_trip)
            if answer.get("retrip"):
                # A changed trip is a new run with its own id, so the page can keep the old one as an
                # earlier trip and still ask about it; the context panel carries over
                new_id = str(uuid.uuid4())
                trips[new_id] = kept
                sessions[new_id] = sessions[run_id]
                while len(trips) > MAX_TRIPS:
                    trips.pop(next(iter(trips)))
                queue.put_nowait({"type": "done", **answer, "run_id": new_id, "scope": kept.request.scope})
            else:
                trips[run_id] = kept
                queue.put_nowait({"type": "done", **answer, "scope": "focused"})
        except Exception as e:
            queue.put_nowait({"type": "error", "message": f"{type(e).__name__}: {str(e)[:500]}"})

    return stream(run_id, queue, asyncio.create_task(work()))


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
