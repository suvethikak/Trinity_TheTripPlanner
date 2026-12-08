"""Offline eval for the Lead's tool choice: which sub-agents it sends for a parsed request. The
sub-agents are stubbed (they never run and spend nothing), so each case costs only the Lead's own
model calls, usually 2 (the tool calls, then DONE).

    uv run python evals/run_lead_evals.py --limit 4 [--save]

Checks: the Lead calls exactly the sub-agents the request's topics need (all four for a full
briefing, Guide and Places for a things-to-do question; a holidays-only
question needs none, so the app skips the Lead and it has no case here), each once, all in its first turn, and no other tool."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import app  # noqa: E402
from schemas import Holiday, TripRequest  # noqa: E402

from evals.record import guarded, save  # noqa: E402


async def stub_send(ctx, agent, slot, focus):
    """Stands in for app.send: notes the call, runs no sub-agent."""
    ctx.context.called.add(slot)
    return json.dumps({"facts": []})


def check(expected: list[str], turns: list[list[str]]) -> list[str]:
    calls = [name for turn in turns for name in turn]
    fails = []
    if sorted(calls) != sorted(expected):
        fails.append(f"expected calls {expected}, got {calls}")
    if calls and (len(turns) != 1):
        fails.append(f"calls spread over {len(turns)} turns: {turns}")
    return fails


async def run_case(case: dict) -> tuple[list[str], list[list[str]]]:
    request = TripRequest(**case["trip"])
    trip = app.TripRun(hooks=None, request=request, holidays=[Holiday(**h) for h in case["holidays"]])
    holidays = json.dumps([h.model_dump(mode="json") for h in trip.holidays])
    prompt = f"Trip: {request.model_dump_json()}\nHolidays: {holidays}"
    result = await app.Runner.run(app.lead, prompt, context=trip, max_turns=6)
    turns = [t for t in app.fanout_turns(result.raw_responses) if t]
    return check(app.wanted(request), turns), turns


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Run at most this many cases (default: all)")
    parser.add_argument("--match", default="", help="Only cases whose name contains this text")
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/<suite>.jsonl")
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "lead_cases.json").read_text())
    cases = [c for c in cases if args.match in c["name"]][: args.limit]
    app.send = stub_send  # the Lead's tools look send() up at call time
    passed = 0
    for case in cases:
        fails, turns = await guarded(run_case(case))
        passed += not fails
        if args.save:
            save("lead", case["name"], fails, turns=turns)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}  {turns}")
        for f in fails:
            print(f"      - {f}")
    print(f"\n{passed}/{len(cases)} passed")


if __name__ == "__main__":
    asyncio.run(main())
