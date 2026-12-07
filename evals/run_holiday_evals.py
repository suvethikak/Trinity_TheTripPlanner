"""Offline eval for the holidays fetch: known trips, known public holidays. No model calls (code
only, one or two Nager.Date calls per case), so it is free to run.

    uv run python evals/run_holiday_evals.py [--save]

Checks each case's holidays (date, name, national or regional, regions) against the expected list,
and that the facts are H1..Hn, one per holiday, or a single H1 saying there are none."""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from public_holidays import load_holidays  # noqa: E402
from schemas import TripRequest  # noqa: E402
from evals.record import save  # noqa: E402


def check(case: dict, holidays, facts) -> list[str]:
    fails = []
    got = [[h.date.isoformat(), h.name, h.scope, h.regions] for h in holidays]
    if got != case["expect"]:
        fails.append(f"expected {case['expect']}, got {got}")
    ids = [f.id for f in facts]
    if ids != [f"H{i}" for i in range(1, max(len(holidays), 1) + 1)]:
        fails.append(f"fact ids should be H1..H{max(len(holidays), 1)}, got {ids}")
    # For the page's calendar: each regional holiday knows whether it reaches the destination
    for h in holidays:
        if h.scope == "regional" and h.reaches_destination is None:
            fails.append(f"{h.name} has no reaches_destination")
    if "region" in case and holidays:
        got_region = next(([h.destination_region, h.reaches_destination] for h in holidays if h.scope == "regional"), None)
        if got_region != case["region"]:
            fails.append(f"expected the destination's region {case['region']}, got {got_region}")
    if not holidays and facts and "no public holidays" not in facts[0].text:
        fails.append(f"H1 should say there are no public holidays: {facts[0].text}")
    return fails


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/<suite>.jsonl")
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "holiday_cases.json").read_text())
    passed = 0
    for case in cases:
        request = TripRequest(**case["trip"], home_currency="USD", local_currency="EUR", request_text="eval")
        holidays, facts = await load_holidays(request)
        fails = check(case, holidays, facts)
        passed += not fails
        if args.save:
            save("holiday", case["name"], fails)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}")
        for f in fails:
            print(f"      - {f}")
        for fact in facts:
            print(f"      {fact.id}: {fact.text}")
    print(f"\n{passed}/{len(cases)} passed")


if __name__ == "__main__":
    asyncio.run(main())
