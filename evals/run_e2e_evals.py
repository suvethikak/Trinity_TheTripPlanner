"""End-to-end eval: each case runs the whole trip_briefing flow (Parser, holidays, Lead, sub-agents,
Writer) on the final models, the same way GET /run does, and checks the result in code (no LLM judge).
The cases are the page's four example trips (index.html), with the same relative dates and text.

Must run with DEV_MODE off (the runner refuses otherwise): results go in DESIGN.md. Ask before running.

Model calls per case, when every agent behaves (a call is one model request; the SDK's own retries
on a 429 or timeout are not counted):
    Parser 1, Lead 2 (the tool calls, then DONE), Weather 2, Money 2, Guide 2 (each: its tool call,
    then its answer), Places 2 (its lookups, then finish), Writer 1, or 2 when the first draft fails
    the fact-ID check.
    Full briefing (Tokyo, Chennai, Rome): 12, or 13 with the Writer's retry.
    Focused on money and weather (Mexico City): Parser 1, Lead 2, Weather 2, Money 2, Writer 1 = 8, or 9.
    All 4 cases: 44, up to 48 with every Writer retry. A sub-agent that repeats a tool call adds one.
    No saved posts are loaded (as on Cloud Run today), so Places' caption-extraction call never runs.

    uv run python evals/run_e2e_evals.py --limit 4 [--save]
    uv run python evals/run_e2e_evals.py --match Rome   # one case, about 12 calls

Checks, every case: it finishes in under TIME_LIMIT seconds; the Writer passes the fact-ID check
within its one retry; no Writer sentence is dropped; every cited fact ID exists; the holidays match
Nager.Date for the trip's dates (python-holidays when Nager.Date has no data for the country, as the
app does). Per case (its "expect"): focused or full; a focused answer's topics, sub-agents, and no
headings; a full briefing's sub-agents and every section; the weather days' kind (forecast,
historical, mixed: a case whose dates can't give that kind today fails as "premise not met"); named
holidays, regional where said; a rate or a stated lack of one; a real place near the center that
matches an interest; places to stay for the guests; the Guide's Wikivoyage article.

Each case also records its time and each agent's model calls and input, output, and reasoning tokens
(for the token cost estimate). Output tokens already include the reasoning (thinking) tokens: LiteLLM
adds Gemini's thoughtsTokenCount into them, and both are billed as output. The reasoning column is
the part of output spent thinking, so don't add it on top."""

import argparse
import asyncio
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
import public_holidays  # noqa: E402
from context_panel import AgentContexts, PanelHooks  # noqa: E402
from http_cache import NotFound, Unavailable, get_json  # noqa: E402
from schemas import Fact, Holiday, TripRequest  # noqa: E402
from subagents.weather import weather_mode  # noqa: E402
from writer import PARTS, Briefing, fact_book, ids_in, writer_facts  # noqa: E402

from evals.record import save  # noqa: E402

TIME_LIMIT = 300  # seconds: graders wait up to 5 minutes per task
# A missing rate, as Money's M1 says it
NO_RATE = re.compile(r"\bno\b.*\brate\b|\brate\b.*\b(unavailable|not available|could not|couldn't)\b", re.I)


# --- What a case produced: plain data, so the checks can be tested with stubs ---


@dataclass
class Outcome:
    request: TripRequest | None
    briefing: Briefing | None = None
    groups: dict[str, list[Fact] | None] = field(default_factory=dict)  # what the Writer was given
    called: set[str] = field(default_factory=set)
    holidays: list[Holiday] = field(default_factory=list)
    holiday_facts: list[Fact] = field(default_factory=list)
    weather: object = None  # WeatherFindings
    money: object = None  # MoneyFindings
    places: object = None  # PlacesFindings
    guide_data: dict | None = None  # the Guide tool's data: which Wikivoyage articles it used
    center: tuple[float, float] | None = None  # the destination's center, from Nominatim
    seconds: float = 0.0
    today: date = field(default_factory=date.today)
    error: str | None = None  # the run crashed or timed out


def trip_dates(spec: dict, today: date) -> tuple[date, date]:
    """The case's dates, as the page's example buttons pick them: days from today, or fixed month-days
    in the next stretch that has not started ("next": ["12-22", "01-04"] runs into the new year)."""
    if "days_from_today" in spec:
        a, b = spec["days_from_today"]
        return today + timedelta(days=a), today + timedelta(days=b)
    (m1, d1), (m2, d2) = (map(int, s.split("-")) for s in spec["next"])
    start = date(today.year, m1, d1)
    if start < today:
        start = date(today.year + 1, m1, d1)
    end = date(start.year, m2, d2)
    if end < start:
        end = date(start.year + 1, m2, d2)
    return start, end


def km_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance in km."""
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


# --- The checks: each returns failures as sentences (empty means passed) ---


def check_common(out: Outcome) -> list[str]:
    """Every case: time, the Writer's fact-ID check, no dropped sentences, every cited ID real."""
    if out.error:
        return [out.error]
    fails = []
    if out.seconds >= TIME_LIMIT:
        fails.append(f"took {out.seconds:.0f} s (limit {TIME_LIMIT} s)")
    if out.briefing is None:
        return fails + ["no briefing came back"]
    b = out.briefing
    if b.final_problems:
        fails.append(f"failed the fact-ID check after its retry: {b.final_problems}")
    if b.dropped:
        fails.append(f"code dropped {len(b.dropped)} Writer sentence(s): {[s[:80] for s in b.dropped]}")
    if b.added:
        fails.append(f"code had to add facts the Writer left out: {b.added}")
    book = fact_book(writer_facts(out.groups))
    unknown = sorted({i for i in ids_in(b.cited) if i not in book})
    if unknown:
        fails.append(f"cites fact IDs that don't exist: {unknown}")
    return fails


def check_holidays(out: Outcome, truth_source: str, truth: list[Holiday] | None) -> list[str]:
    """The run's holidays against the truth fetched separately: exactly Nager.Date's Public days in
    the trip's dates; with the library fallback, a subset of the library's days that keeps every
    national one (the app drops other states' regional days). One H fact per holiday, with its date."""
    if out.error or out.request is None:
        return []
    if truth is None:
        return [f"could not check holidays: {truth_source}"]
    fails = []
    got = {(h.date, h.name) for h in out.holidays}
    want = {(h.date, h.name) for h in truth}
    if truth_source == "Nager.Date":
        if got != want:
            fails.append(f"holidays differ from Nager.Date: missing {sorted(want - got)}, extra {sorted(got - want)}")
    else:
        national = {(h.date, h.name) for h in truth if h.scope == "national"}
        if not got <= want:
            fails.append(f"holidays not in python-holidays: {sorted(got - want)}")
        if not national <= got:
            fails.append(f"national holidays missing: {sorted(national - got)}")
    facts = out.holiday_facts
    if out.holidays:
        if len(facts) != len(out.holidays):
            fails.append(f"{len(out.holidays)} holidays but {len(facts)} H facts")
        for h, f in zip(out.holidays, facts):
            if h.date.isoformat() not in f.text and not f.text.startswith(h.name.removesuffix(public_holidays.ESTIMATED)):
                fails.append(f"{f.id} does not state {h.name} on {h.date}: {f.text[:80]}")
    elif len(facts) != 1 or "no public holidays" not in facts[0].text:
        fails.append(f"no holidays, but the H facts don't say so: {[f.text[:80] for f in facts]}")
    return fails


def check_expect(out: Outcome, expect: dict) -> list[str]:
    """The case's own expectations."""
    if out.error or out.request is None or out.briefing is None:
        return []
    req, b, fails = out.request, out.briefing, []
    if req.scope != expect["scope"]:
        fails.append(f"scope: expected {expect['scope']}, got {req.scope}")
    body = b.markdown.split("## Sources")[0]
    if expect["scope"] == "focused":
        if re.search(r"^\s*#", body, re.M):
            fails.append("a focused answer has a heading")
        topics = expect["topics"]
        if sorted(req.topics) != sorted(topics):
            fails.append(f"topics: expected {topics}, got {req.topics}")
        slots = {s for t in topics for s in app.TOPIC_SLOTS[t]}
        if out.called != slots:
            fails.append(f"sub-agents: expected {sorted(slots)}, got {sorted(out.called)}")
        if set(out.groups) != set(topics):
            fails.append(f"the Writer saw {sorted(out.groups)}, not only {topics}")
    else:
        if out.called != set(app.ALL_SLOTS):
            fails.append(f"a full briefing ran only {sorted(out.called)}")
        headings = set(re.findall(r"^## (.+?)\s*$", b.cited, re.M))
        missing = [h for _, h in PARTS.values() if h not in headings]
        if missing:
            fails.append(f"sections missing: {missing}")

    if "weather_mode" in expect:
        fails += check_weather(out, expect["weather_mode"])
    for want in expect.get("holidays_include", []):
        fails += check_holiday_named(out, want["name"], want.get("regional", False))
    if expect.get("rate_or_missing"):
        fails += check_rate(out)
    if "interest_place_km" in expect:
        fails += check_interest_place(out, expect["interest_place_km"])
    if "stays_for_guests" in expect:
        fails += check_stays(out, expect["stays_for_guests"])
    if "guide_article" in expect:
        fails += check_guide_article(out, expect["guide_article"])
    return fails


def check_weather(out: Outcome, mode: str) -> list[str]:
    """Every trip day is there, and its kind (forecast or historical) is what the case expects."""
    req = out.request
    possible, last = weather_mode(req, out.today)
    if possible != mode:
        return [f"premise not met: on {out.today} the trip {req.start_date} to {req.end_date} gets {possible} "
                f"weather, not {mode} (the forecast runs through {last})"]
    if out.weather is None:
        return ["Weather returned nothing"]
    days = out.weather.days
    fails = []
    want_days = (req.end_date - req.start_date).days + 1
    if len(days) != want_days:
        fails.append(f"{len(days)} weather days for a {want_days}-day trip")
    modes = {d.mode for d in days}
    expected = {"forecast": {"forecast"}, "historical": {"historical"}, "mixed": {"forecast", "historical"}}[mode]
    if modes != expected:
        fails.append(f"weather days are {sorted(modes)}, expected {sorted(expected)}")
    return fails


def check_holiday_named(out: Outcome, name: str, regional: bool) -> list[str]:
    """A holiday by name is in the run, regional and reaching the destination if asked, and cited."""
    found = [(h, f) for h, f in zip(out.holidays, out.holiday_facts) if name.casefold() in h.name.casefold()]
    if not found:
        return [f"{name} is not among the holidays: {[h.name for h in out.holidays]}"]
    h, f = found[0]
    fails = []
    if regional and (h.scope != "regional" or h.reaches_destination is not True):
        fails.append(f"{name} is not a regional holiday that reaches {out.request.destination} "
                     f"(scope {h.scope}, reaches {h.reaches_destination})")
    if f.id not in ids_in(out.briefing.cited):
        fails.append(f"{name} ({f.id}) is not in the briefing")
    return fails


def check_rate(out: Outcome) -> list[str]:
    """Money has an exchange rate, or M1 says there is none."""
    if out.money is None:
        return ["Money returned nothing"]
    m1 = next((f for f in out.money.facts if f.id == "M1"), None)
    if m1 is None:
        return ["Money has no M1"]
    if out.money.rate is None and not NO_RATE.search(m1.text):
        return [f"no rate, and M1 doesn't say so: {m1.text[:80]}"]
    return []


def interest_places(out: Outcome, max_km: float) -> list:
    """Places found by an interest search that are real OSM places within max_km of the center."""
    if out.places is None or out.center is None:
        return []
    return [p for p in out.places.places
            if not p.stay and p.place_id and p.lat is not None and p.lon is not None
            and (p.why or "").startswith("Matches") and km_between(out.center, (p.lat, p.lon)) <= max_km]


def check_interest_place(out: Outcome, max_km: float) -> list[str]:
    if out.places is None:
        return ["Places returned nothing"]
    if out.center is None:
        return ["could not check places: the destination's center is unknown"]
    if not interest_places(out, max_km):
        return [f"no real place within {max_km} km matches an interest: "
                f"{[(p.name, p.why) for p in out.places.places if not p.stay][:8]}"]
    return []


def check_stays(out: Outcome, guests: int) -> list[str]:
    fails = []
    if out.request.guests != guests:
        fails.append(f"guests: expected {guests}, the Parser read {out.request.guests}")
    if out.places is None or not any(p.stay for p in out.places.places):
        fails.append("no places to stay came back")
    return fails


def check_guide_article(out: Outcome, title: str) -> list[str]:
    """The Guide used the destination's own Wikivoyage article, not only the country's. Sections the
    city article lacks may come from the country article (listed in the case notes, not a failure)."""
    data = out.guide_data or {}
    if data.get("destination_article") != title:
        return [f"the Guide used {data.get('destination_article') or 'no city article'}, not {title}"]
    anchor = f"/wiki/{title.replace(' ', '_')}#"
    facts = out.groups.get("guide") or []
    if not any(anchor in f.source for f in facts):
        return [f"no Guide fact cites the {title} article"]
    return []


def case_notes(out: Outcome, expect: dict) -> list[str]:
    """Things worth seeing that are not failures."""
    notes = []
    if out.briefing and out.briefing.first_problems:
        notes.append(f"Writer retried: {out.briefing.first_problems}")
    borrowed = ((out.guide_data or {}).get("from_country") or {}).get("sections")
    if borrowed:
        notes.append(f"Guide sections from the country article: {borrowed}")
    if "interest_place_km" in expect:
        found = interest_places(out, expect["interest_place_km"])
        if found:
            notes.append(f"interest places: {[p.name for p in found[:5]]}")
    return notes


# --- Running a case ---


class UsageHooks(PanelHooks):
    """The app's hooks, also counting each agent's model calls and tokens."""

    def __init__(self):
        super().__init__(AgentContexts(), lambda event: None)
        self.usage: dict[str, dict[str, int]] = {}

    async def on_llm_end(self, context, agent, response):
        await super().on_llm_end(context, agent, response)
        u = response.usage
        entry = self.usage.setdefault(agent.name, {"calls": 0, "input": 0, "output": 0, "reasoning": 0})
        entry["calls"] += 1
        entry["input"] += u.input_tokens or 0
        entry["output"] += u.output_tokens or 0
        entry["reasoning"] += getattr(u.output_tokens_details, "reasoning_tokens", 0) or 0


async def truth_holidays(request: TripRequest) -> tuple[str, list[Holiday] | None]:
    """Nager.Date's Public holidays in the trip's dates, fetched here, apart from the app; the
    python-holidays library when Nager.Date has no data for the country (as the app falls back)."""
    try:
        found = []
        for year in range(request.start_date.year, request.end_date.year + 1):
            data = await get_json(public_holidays.NAGER.format(country=request.country_code.upper(), year=year))
            for h in data:
                day = date.fromisoformat(h["date"])
                if "Public" in (h.get("holidayTypes") or []) and request.start_date <= day <= request.end_date:
                    found.append(Holiday(date=day, name=h["name"], scope="national"))
        return "Nager.Date", found
    except NotFound:
        try:
            return "python-holidays", public_holidays.library_holidays(request)
        except NotFound:
            return "neither Nager.Date nor python-holidays has this country", None
    except Unavailable as e:
        return f"Nager.Date could not be reached ({e})", None


async def run_case(case: dict, today: date) -> tuple[Outcome, dict]:
    """Run one trip through app.trip_briefing as GET /run does, and collect what it produced."""
    start, end = trip_dates(case["form"]["dates"], today)
    form = {"destination": case["form"]["destination"], "start_date": start, "end_date": end,
            "home_currency": case["form"]["home_currency"], "request": case["form"]["request"]}
    hooks = UsageHooks()
    seen: dict = {}
    original = app.write_briefing

    async def watched(request, groups, hooks=None):
        seen["groups"] = groups
        seen["briefing"] = await original(request, groups, hooks)
        return seen["briefing"]

    app.write_briefing = watched  # app.write() looks it up at call time
    began = time.monotonic()
    try:
        _, trip = await asyncio.wait_for(app.trip_briefing(form, hooks), timeout=TIME_LIMIT)
        error = None if trip else "the Parser stopped the run (needs more information)"
    except TimeoutError:
        trip, error = None, f"did not finish within {TIME_LIMIT} s"
    except Exception as e:  # noqa: BLE001 - a model or API error fails this case, not the run
        trip, error = None, f"error: {type(e).__name__}: {str(e).splitlines()[0][:200] if str(e) else ''}"
    finally:
        app.write_briefing = original
    seconds = time.monotonic() - began
    out = Outcome(request=trip.request if trip else None, seconds=seconds, today=today, error=error)
    if trip:
        out.briefing, out.groups = seen.get("briefing"), seen.get("groups") or {}
        out.called, out.holidays, out.holiday_facts = set(trip.called), trip.holidays, trip.holiday_facts
        out.weather, out.money, out.places = trip.weather, trip.money, trip.places
        out.guide_data = trip.tool_data.get("guide")
        try:
            city = await public_holidays.lookup_city(trip.request.destination, trip.request.country_code)
            out.center = (city["lat"], city["lon"]) if city and city["lat"] is not None else None
        except Exception:  # noqa: BLE001
            out.center = None
    return out, hooks.usage


def check(out: Outcome, expect: dict, truth_source: str, truth: list[Holiday] | None) -> list[str]:
    return check_common(out) + check_holidays(out, truth_source, truth) + check_expect(out, expect)


def usage_lines(usage: dict[str, dict[str, int]]) -> list[str]:
    order = ["Parser", "Lead", "Weather", "Money", "Guide", "Places", "Caption places", "Writer"]
    names = sorted(usage, key=lambda n: order.index(n) if n in order else len(order))
    return [f"{n:<15}{u['calls']:>6}{u['input']:>10}{u['output']:>10}{u['reasoning']:>12}" for n, u in
            ((n, usage[n]) for n in names)]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Run at most this many cases (default: all)")
    parser.add_argument("--match", default="", help="Only cases whose name contains this text")
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/e2e.jsonl")
    parser.add_argument("--show", action="store_true", help="Print each briefing")
    args = parser.parse_args()
    if os.environ.get("DEV_MODE"):
        sys.exit("DEV_MODE is set: the end-to-end eval must run on the final models. Unset it and run again.")
    if app.SAVES:
        print("Ignoring SAVES_DIR: the eval runs without saved posts, as the deployed app does.")
        app.SAVES = []
    cases = json.loads((Path(__file__).parent / "e2e_cases.json").read_text())
    cases = [c for c in cases if args.match in c["name"]][: args.limit]
    today = date.today()
    passed, calls, totals = 0, 0, {"input": 0, "output": 0, "reasoning": 0}
    for case in cases:  # one at a time, so each case's time is its own
        out, usage = await run_case(case, today)
        truth_source, truth = await truth_holidays(out.request) if out.request else ("no request", None)
        fails = check(out, case["expect"], truth_source, truth)
        notes = case_notes(out, case["expect"])
        passed += not fails
        case_calls = sum(u["calls"] for u in usage.values())
        calls += case_calls
        for k in totals:
            totals[k] += sum(u[k] for u in usage.values())
        if args.save:
            save("e2e", case["name"], fails, seconds=round(out.seconds, 1), model_calls=case_calls, tokens=usage,
                 notes=notes, holiday_source=truth_source)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}  ({out.seconds:.0f} s, {case_calls} model calls)")
        for f in fails:
            print(f"      - {f}")
        for n in notes:
            print(f"      note: {n}")
        print(f"      {'agent':<15}{'calls':>6}{'input':>10}{'output':>10}{'(reasoning)':>12}")
        for line in usage_lines(usage):
            print(f"      {line}")
        if args.show and out.briefing:
            print("\n" + out.briefing.markdown + "\n")
    print(f"\n{passed}/{len(cases)} passed, {calls} model calls, tokens: {totals['input']} in, "
          f"{totals['output']} out (of which {totals['reasoning']} reasoning)")


if __name__ == "__main__":
    asyncio.run(main())
