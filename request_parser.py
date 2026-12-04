"""The Parser: form + free text -> TripRequest, or a short list of what is missing.

The model only reads the request (ParsedRequest, structured output). Code then decides: form fields
win over the model's reading, a home currency defaults to USD with a note, dates and the
destination are checked, and the destination must exist in Open-Meteo's gazetteer (the same lookup
Weather uses). A trip that cannot be briefed stops here, before any sub-agent spends a call."""

import json
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from agents import Agent, RunContextWrapper, Runner

from http_cache import NotFound, Unavailable
from llm import MODEL, SETTINGS
from schemas import TOPICS, ParsedRequest, TripRequest
from subagents.weather import geocode

MAX_TRIP_DAYS = 30
DEFAULT_HOME_CURRENCY = "USD"
CURRENCY = re.compile(r"^[A-Z]{3}$")
COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")


@dataclass
class Parsed:
    """What parsing produced: a request to brief, or the problems that stop it, plus notes for the reader."""

    request: TripRequest | None = None
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def parser_instructions(ctx: RunContextWrapper[date], agent: Agent) -> str:
    """Dynamic: the Parser needs today's date to read "next Friday" or "in March"."""
    today = ctx.context
    return f"""\
Read a traveler's form and free-text request. Today is {today.isoformat()} ({today:%A}).

- destination: the city or region from the form, or else from the request. Leave it empty if
  neither names a place. Fill country, country_code, and local_currency for it.
- Dates: use the form's dates when given. Otherwise read them from the request, resolving words
  like "next weekend" or "March 3 to 7" against today (the next such date, never a past one). If
  the request gives a length but no end ("5 days in May starting the 4th"), set trip_days. Never
  invent dates the traveler did not give: leave them empty.
- home_currency: the form's, else one the request states or clearly implies ("I live in London"
  -> GBP). Leave it empty otherwise. Write currency codes in ISO 4217 ("dollars" from the US -> USD).
- Copy the request text word for word, and list any specific places and interests it names.
- scope and topics: how much the traveler wants to know.
  - "focused" when the request only asks one or two specific questions ("Any holidays?", "Will it
    rain and do I need cash?"). topics are the ones those questions need: weather (rain,
    temperature, clothes, packing), holidays (public holidays, whether places are open or closed),
    money (exchange rate, cash, cards, tipping), guide (getting around, food, safety, local tips).
  - "full" for anything else: help planning, a general briefing, interests or places to visit,
    or no request text at all. A request that names interests is always full, even if it also asks a
    question ("I want to visit Nishiki Market and I love food. What will the weather be?"):
    statements can ask for information too. So is one that names places, unless it asks whether
    they are open ("Will Fushimi Inari be open on New Year's Day?" is focused on holidays). Leave
    topics empty for full."""


parser = Agent(
    name="Parser",
    instructions=parser_instructions,
    model=MODEL,
    model_settings=SETTINGS,
    output_type=ParsedRequest,
)


def _code(value: str | None) -> str:
    return (value or "").strip().upper()


def scope_of(parsed: ParsedRequest, request_text: str) -> tuple[str, list[str]]:
    """The Parser's scope, checked: full (every topic) unless a focused request names some but not all
    topics. An empty request is always full: there is no question to focus on. So is one that names
    interests, or places outside a holidays question: the traveler is planning a trip, not asking one
    quick question. A holidays question is about whether places are open, so its places keep it short."""
    topics = [t for t in TOPICS if t in parsed.topics]
    planning = parsed.interests or (parsed.places and "holidays" not in topics)
    if parsed.scope != "focused" or not request_text.strip() or not topics or len(topics) == len(TOPICS) or planning:
        return "full", list(TOPICS)
    return "focused", topics


# Small words that stay lowercase inside a place name ("Rio de Janeiro", "Stratford-upon-Avon")
SMALL_WORDS = {"de", "del", "della", "di", "da", "do", "dos", "das", "du", "des", "la", "le", "les", "el", "los", "las",
               "y", "e", "of", "the", "and", "on", "upon", "am", "an", "im", "van", "von", "en", "sur"}


def capitalized(name: str) -> str:
    """A place name typed all in lowercase, capitalized: "madrid" -> "Madrid", "rio de janeiro" -> "Rio de
    Janeiro". A name with any capital letter is left as the traveler (or the model) wrote it."""
    if name != name.lower():
        return name

    def word(w: str, first: bool) -> str:
        parts = w.split("-")
        return "-".join(p if (i or not first) and p in SMALL_WORDS else p[:1].upper() + p[1:]
                        for i, p in enumerate(parts))

    return " ".join(word(w, i == 0) for i, w in enumerate(name.split(" ")))


def finalize(parsed: ParsedRequest, form: dict, today: date) -> Parsed:
    """Merge the form over the model's reading, fill defaults, and check everything. No I/O."""
    out = Parsed()
    # The model's reading first: it turns "Kyoto, Japan" into "Kyoto"
    destination = capitalized((parsed.destination or form.get("destination") or "").strip())
    start = form.get("start_date") or parsed.start_date
    end = form.get("end_date") or parsed.end_date
    if start and not end and parsed.trip_days:
        end = start + timedelta(days=parsed.trip_days - 1)

    if not destination:
        out.problems.append("Where are you going? Name a city or region.")
    elif not COUNTRY_CODE.match(_code(parsed.country_code)) or not parsed.country:
        out.problems.append(f"Which country is {destination} in? Add it, e.g. '{destination}, Japan'.")

    if not start and not end:
        out.problems.append("When is the trip? Give a start and an end date.")
    elif not start:
        out.problems.append("When does the trip start?")
    elif not end:
        out.problems.append("When does the trip end? Give an end date or the number of days.")
    elif end < start:
        out.problems.append(f"The end date {end} is before the start date {start}.")
    elif start < today:
        out.problems.append(f"The trip starts on {start}, which has passed. Pick dates from today on.")
    elif (end - start).days + 1 > MAX_TRIP_DAYS:
        out.problems.append(f"The trip is {(end - start).days + 1} days; briefings cover at most {MAX_TRIP_DAYS}.")

    home = _code(form.get("home_currency")) or _code(parsed.home_currency)
    if not CURRENCY.match(home):
        given = f" ('{home}' is not a currency code)" if home else ""
        out.notes.append(f"No home currency was given{given}, so money is shown against {DEFAULT_HOME_CURRENCY}.")
        home = DEFAULT_HOME_CURRENCY
    local = _code(parsed.local_currency)
    if destination and not CURRENCY.match(local):
        out.problems.append(f"Which currency is used in {destination}?")

    if not out.problems:
        text = form.get("request") or parsed.request_text
        scope, topics = scope_of(parsed, text)
        out.request = TripRequest(
            destination=destination, country=parsed.country, country_code=_code(parsed.country_code),
            start_date=start, end_date=end, home_currency=home, local_currency=local,
            places=parsed.places, request_text=text, interests=parsed.interests, scope=scope, topics=topics,
        )
    return out


async def check_destination(out: Parsed) -> Parsed:
    """The destination must be a place Open-Meteo knows in that country. If Open-Meteo is down, go on:
    Weather will say so."""
    request = out.request
    if request is None:
        return out
    try:
        place = await geocode(request.destination, request.country_code)
    except Unavailable:
        return out
    except NotFound:
        place = None
    if place is None:
        out.problems.append(f"I could not find {request.destination} in {request.country}. "
                            "Check the spelling, or name the nearest city.")
        out.request = None
    return out


async def parse_trip(form: dict, hooks=None, today: date | None = None) -> Parsed:
    """Run the Parser (one model call), then the code checks. form dates are date objects or None."""
    today = today or date.today()
    shown = {k: (v.isoformat() if isinstance(v, date) else v) for k, v in form.items() if v}
    result = await Runner.run(parser, json.dumps(shown), context=today, hooks=hooks)
    return await check_destination(finalize(result.final_output, form, today))


def needs_more(problems: list[str]) -> str:
    """The page's answer when a trip cannot be briefed yet."""
    return "## I need a bit more to brief this trip\n\n" + "\n".join(f"- {p}" for p in problems)
