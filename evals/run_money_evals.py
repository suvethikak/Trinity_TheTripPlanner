"""Offline eval for the Money sub-agent: run it on known trips and check its findings against
the APIs' own data. Calls Gemini (about 2 calls per case): ask before running.

    uv run python evals/run_money_evals.py --limit 4 [--save]

Rates move daily, so the known answers are checks, not fixed numbers: the rate must be within 0.5%
of Frankfurter's on the day (or null when Frankfurter has none), facts must be M1, M2, ... with a
Frankfurter or Wikivoyage source, tipping must be covered, and a missing Buy > Money section or a
missing rate must be stated."""

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents import Runner, set_tracing_disabled  # noqa: E402

from schemas import MoneyFindings, TripRequest  # noqa: E402
import subagents.money as money_module  # noqa: E402
from subagents.money import finish_money, money_agent  # noqa: E402

from evals.record import LAST, capture, guarded, save  # noqa: E402

set_tracing_disabled(True)

MISSING_WORDS = ("missing", "no buy > money", "not available", "unavailable", "no exchange rate", "does not have", "has no")


@dataclass
class EvalRun:
    request: TripRequest


def check(case: dict, out: MoneyFindings, rate: dict, advice: dict) -> list[str]:
    """Every failed check, as a sentence. Empty means the case passed."""
    fails, expect = [], case["expect"]
    text = " ".join(f.text for f in out.facts).lower()
    ids = [f.id for f in out.facts]
    if ids != [f"M{i}" for i in range(1, len(ids) + 1)] or not 3 <= len(ids) <= 6:
        fails.append(f"fact ids should be M1..Mn with 3 to 6 facts, got {ids}")
    for f in out.facts:
        if "frankfurter" not in f.source.lower() and "wikivoyage" not in f.source.lower():
            fails.append(f"{f.id} cites an unknown source: {f.source}")
    if rate["available"] != expect["rate_available"]:
        fails.append(f"expected rate_available={expect['rate_available']}, Frankfurter says {rate['available']}")
    if rate["available"]:
        if out.rate is None or abs(out.rate - rate["rate"]) / rate["rate"] > 0.005:
            fails.append(f"rate {out.rate} is not within 0.5% of Frankfurter's {rate['rate']}")
        if out.rate_date is None or out.rate_date.isoformat() != rate["date"]:
            fails.append(f"rate_date {out.rate_date} should be {rate['date']}")
    else:
        if out.rate is not None:
            fails.append(f"rate should be null when unavailable, got {out.rate}")
        if not any(w in text for w in MISSING_WORDS):
            fails.append("no fact says the rate is unavailable")
    if advice["money_section_missing"] != expect["money_section_missing"]:
        fails.append(f"expected money_section_missing={expect['money_section_missing']}, Wikivoyage says {advice['money_section_missing']}")
    if expect["money_section_missing"] and not any(w in text for w in MISSING_WORDS):
        fails.append("no fact says the Buy > Money section is missing")
    for word in expect["mentions"]:
        if word not in text:
            fails.append(f"no fact mentions '{word}'")
    # For the page's converter, sparkline, and tiles
    t = case["trip"]
    if (out.base, out.quote) != (t["home_currency"], t["local_currency"]):
        fails.append(f"currencies {out.base}/{out.quote}, expected {t['home_currency']}/{t['local_currency']}")
    if rate["available"] and (not out.trend or not out.trend.series or out.trend.series[-1].rate != out.rate):
        fails.append("the 90-day series is missing or does not end at the rate")
    if out.facts and out.facts[0].topic != "rate":
        fails.append(f"M1's topic should be rate, got {out.facts[0].topic}")
    if "tip" in expect["mentions"] and not any(f.topic == "tipping" for f in out.facts):
        fails.append("no fact has the topic tipping")
    return fails


async def run_case(case: dict) -> tuple[list[str], MoneyFindings | None]:
    start = date.today() + timedelta(days=30)
    request = TripRequest(**case["trip"], start_date=start, end_date=start + timedelta(days=4),
                          request_text=f"Trip to {case['trip']['destination']}.")
    run = EvalRun(request)
    with capture(money_module, "gather_money") as seen:
        try:
            result = await Runner.run(money_agent, f"Trip: {request.model_dump_json()}\nFocus: money",
                                      context=run, max_turns=6)
        finally:
            LAST["tool_calls"] = getattr(run, "tool_calls", {})  # a repeat call shows here
    if "result" not in seen:
        return ["the agent never called its tool"], result.final_output
    rate, advice = seen["result"]["rate"], seen["result"]["money_advice"]
    out = finish_money(result.final_output, seen["result"])  # what the app stores
    return check(case, out, rate, advice), out


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Run at most this many cases (default: all)")
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/<suite>.jsonl")
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "money_cases.json").read_text())[: args.limit]
    passed = 0
    for case in cases:
        fails, out = await guarded(run_case(case))
        passed += not fails
        if args.save:
            save("money", case["name"], fails, facts=len(out.facts) if out else None)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}")
        for f in fails:
            print(f"      - {f}")
        if out:
            print(f"      rate={out.rate} date={out.rate_date}")
            for fact in out.facts:
                print(f"      {fact.id}: {fact.text}")
    print(f"\n{passed}/{len(cases)} passed")


if __name__ == "__main__":
    asyncio.run(main())
