"""Offline eval for the Places sub-agent: run it on known trips and check what it chose to look up and
what it handed in. Calls Gemini: about 2 calls per case (the lookups, then finish), plus 1 for caption
extraction in a case with saved posts. Ask before running. Also calls OpenStreetMap (cached).

    uv run python evals/run_places_evals.py --limit 5 [--match TEXT] [--save]

The saved posts in places_cases.json are made up (no real export is used).

Checks on the model's choices (its only jobs):
- find_saved_places and find_stays once each; find_places once with every named place, written as
  signposted ("that famous fox shrine" -> Fushimi Inari); find_by_interest once per interest with an
  allowed category (and cuisine); find_top_sights only when nothing is named; no repeated call;
- every lookup in its first turn, then finish alone.
Checks on the handed-in findings (built in code from the lookups):
- facts are P1..Pn, each place has a fact, every source is OpenStreetMap or a saved post's link;
- the expected places were found, at least one place to stay, saved places carry their own post's
  link, and posts about another city, news posts, and a bar named only as a speakeasy's way in add
  nothing.
When OpenStreetMap could not be reached, the case fails with that reason."""

import argparse
import asyncio
import json
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents import Runner, set_tracing_disabled  # noqa: E402

import app  # noqa: E402
import osm  # noqa: E402
from saved_posts import SavedPost  # noqa: E402
from schemas import PlacesFindings, TripRequest  # noqa: E402
from subagents.places import category_key, places_agent  # noqa: E402

from evals.record import guarded, save  # noqa: E402

set_tracing_disabled(True)

LOOKUPS = {"find_saved_places", "find_places", "find_by_interest", "find_top_sights", "find_stays"}


def tool_turns(raw_responses) -> list[list[tuple[str, dict]]]:
    """The tools the agent called in each model turn, with their arguments."""
    turns = []
    for r in raw_responses:
        calls = [(item.name, json.loads(item.arguments or "{}")) for item in r.output
                 if getattr(item, "type", None) == "function_call"]
        if calls:
            turns.append(calls)
    return turns


def has(names: list[str], wanted: str) -> bool:
    """Whether any name contains wanted, or one of its "|"-separated alternatives."""
    return any(w.casefold() in n.casefold() for n in names for w in wanted.split("|"))


def check_calls(case: dict, turns: list[list[tuple[str, dict]]]) -> list[str]:
    fails, expect, trip = [], case["expect"], case["trip"]
    calls = [c for turn in turns for c in turn]
    count = {name: sum(1 for n, _ in calls if n == name) for name in LOOKUPS | {"finish"}}
    for name in ("find_saved_places", "find_stays", "finish"):
        if count[name] != 1:
            fails.append(f"{name} called {count[name]} times, expected once")

    named = trip.get("places", [])
    if named:
        if count["find_places"] != 1:
            fails.append(f"find_places called {count['find_places']} times, expected once")
        names = [n for name, args in calls if name == "find_places" for n in args.get("names", [])]
        for wanted in expect.get("place_names", []):
            if not has(names, wanted):
                fails.append(f"find_places names {names} have nothing like {wanted!r}")
    elif count["find_places"]:
        fails.append("find_places called though the trip names no places")

    by_interest = [args for name, args in calls if name == "find_by_interest"]
    for interest, rule in expect.get("interests", {}).items():
        mine = [a for a in by_interest if a.get("interest", "").casefold() == interest.casefold()]
        if not mine:
            if None not in rule["categories"]:
                fails.append(f"no find_by_interest for {interest!r}")
            continue
        if len(mine) > 1:
            fails.append(f"find_by_interest called {len(mine)} times for {interest!r}")
        got = mine[0]
        if category_key(got.get("category")) not in rule["categories"]:  # as the tool reads it ("museums" -> museum)
            fails.append(f"{interest!r} mapped to {got.get('category')!r}, expected one of {[c for c in rule['categories'] if c]}")
        if "cuisine" in rule and (got.get("cuisine") or "").casefold() != rule["cuisine"]:
            fails.append(f"{interest!r} has cuisine {got.get('cuisine')!r}, expected {rule['cuisine']!r}")
    known = {i.casefold() for i in trip.get("interests", [])}
    for a in by_interest:
        if a.get("interest", "").casefold() not in known:
            fails.append(f"find_by_interest for {a.get('interest')!r}, which the trip does not name")

    if expect.get("top_sights", False) != bool(count["find_top_sights"]):
        fails.append(f"find_top_sights called {count['find_top_sights']} times, expected {'once' if expect.get('top_sights') else 'never'}")
    elif count["find_top_sights"] > 1:
        fails.append(f"find_top_sights called {count['find_top_sights']} times, expected once")

    first = {name for name, _ in turns[0]} if turns else set()
    late = [name for turn in turns[1:] for name, _ in turn if name in LOOKUPS]
    if late:
        fails.append(f"lookups after the first turn: {late} (turns: {[[n for n, _ in t] for t in turns]})")
    if "finish" in first and len(turns[0]) > 1:
        fails.append("finish called in the same turn as the lookups")
    if turns and [n for n, _ in turns[-1]] != ["finish"]:
        fails.append(f"the last turn is {[n for n, _ in turns[-1]]}, expected finish alone")
    return fails


def check_findings(case: dict, out: PlacesFindings, run) -> list[str]:
    fails, expect = [], case["expect"]
    if run.lookups.missed or run.lookups.error:
        fails.append(f"OpenStreetMap could not be reached: {run.lookups.error}")
    ids = [f.id for f in out.facts]
    if ids != [f"P{i}" for i in range(1, len(ids) + 1)]:
        fails.append(f"fact ids should be P1..Pn, got {ids}")
    texts = [f.text for f in out.facts]
    for p in out.places:
        if not any(t.startswith(p.name) for t in texts):
            fails.append(f"{p.name} has no fact")
    links = {s["link"] for s in case.get("saves", [])}
    for f in out.facts:
        if f.source != osm.SOURCE and f.source not in links:
            fails.append(f"{f.id} cites {f.source}, not OpenStreetMap or a saved post")
    names = [p.name for p in out.places]
    for wanted in expect.get("found", []):
        if not has(names, wanted):
            fails.append(f"{wanted!r} was not found (places: {names})")
    if not run.lookups.missed and not any(p.stay for p in out.places):
        fails.append("no place to stay")
    saved = {p.name: p.tiktok_url or p.instagram_url for p in out.places if p.tiktok_url or p.instagram_url}
    for wanted in expect.get("saved", []):
        hit = next((n for n in saved if wanted.casefold() in n.casefold()), None)
        if hit is None:
            fails.append(f"no place from the saved post about {wanted!r} (saved places: {list(saved)})")
            continue
        post = next(s for s in case["saves"] if wanted.casefold() in s["caption"].casefold())
        if saved[hit] != post["link"]:
            fails.append(f"{hit} links to {saved[hit]}, not its post {post['link']}")
    for unwanted in expect.get("not_saved", []):
        if has(names, unwanted):
            fails.append(f"{unwanted!r} should not be a place (another city's post, news, or a landmark)")
    return fails


async def run_case(case: dict) -> tuple[list[str], PlacesFindings | None, list]:
    start = date.today() + timedelta(days=30)
    request = TripRequest(**case["trip"], start_date=start, end_date=start + timedelta(days=4),
                          request_text=f"Trip to {case['trip']['destination']}.")
    run = app.TripRun(hooks=None, request=request, saves=[SavedPost(**s) for s in case.get("saves", [])])
    prompt = f"Trip: {request.model_dump_json()}\nFocus: {app.places_brief(request)}"
    result = await Runner.run(places_agent, prompt, context=run, max_turns=6)
    turns = tool_turns(result.raw_responses)
    out = result.final_output  # like app.send: Places hands in its findings on the run
    if not isinstance(out, PlacesFindings):
        out = run.places
    if out is None:
        return check_calls(case, turns) + ["the agent never called finish"], None, turns
    return check_calls(case, turns) + check_findings(case, out, run), out, turns


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Run at most this many cases (default: all)")
    parser.add_argument("--match", default="", help="Only cases whose name contains this text")
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/<suite>.jsonl")
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "places_cases.json").read_text())
    cases = [c for c in cases if args.match in c["name"]][: args.limit]
    passed = 0
    for case in cases:
        result = await guarded(run_case(case))
        fails, out, turns = result if len(result) == 3 else (*result, [])
        passed += not fails
        calls = [[f"{n}({json.dumps(a, ensure_ascii=False)})" if a else n for n, a in t] for t in turns]
        if args.save:
            save("places", case["name"], fails, calls=calls, places=len(out.places) if out else None)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}")
        for f in fails:
            print(f"      - {f}")
        for t in calls:
            print(f"      turn: {', '.join(t)}")
        if out:
            for fact in out.facts:
                print(f"      {fact.id}: {fact.text}")
    print(f"\n{passed}/{len(cases)} passed")


if __name__ == "__main__":
    asyncio.run(main())
