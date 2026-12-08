"""Offline eval for the Parser and its code checks: vague and incomplete requests. One Parser model
call per case (4 in all) plus an Open-Meteo geocoding call; the Lead and sub-agents never run.

    uv run python evals/run_parser_evals.py --limit 4 [--save]

Checks dates read from free text, that missing dates and unknown cities stop the run with a
question, that a home currency implied by the request is used without a default note, and the
answer's scope: a specific question is focused on its topics, anything else gets the full briefing.

    uv run python evals/run_parser_evals.py --match Scope   # only the scope cases (4 Parser calls)"""

import argparse
import asyncio
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from evals.record import guarded, save  # noqa: E402
from request_parser import parse_trip  # noqa: E402


def check(expect: dict, out) -> list[str]:
    fails = []
    req = out.request
    if "problem" in expect or "problem_any" in expect:
        wanted = expect.get("problem_any") or [expect["problem"]]
        if req is not None:
            fails.append(f"expected the run to stop, got a request for {req.destination}")
        if not any(w in p for p in out.problems for w in wanted):
            fails.append(f"expected a problem containing {wanted}, got {out.problems}")
        return fails
    if req is None:
        return [f"expected a request, got problems {out.problems}"]
    for key in ("start_date", "end_date", "country_code", "local_currency", "home_currency", "scope", "topics"):
        if key in expect and str(getattr(req, key)) != str(expect[key]):
            fails.append(f"{key}: expected {expect[key]}, got {getattr(req, key)}")
    if expect.get("no_notes") and out.notes:
        fails.append(f"expected no notes, got {out.notes}")
    return fails


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Run at most this many cases (default: all)")
    parser.add_argument("--match", default="", help="Only cases whose name contains this text")
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/<suite>.jsonl")
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "parser_cases.json").read_text())
    cases = [c for c in cases if args.match in c["name"]][: args.limit]
    passed = 0
    for case in cases:
        form = {k: (date.fromisoformat(v) if k.endswith("_date") and v else v) for k, v in case["form"].items()}
        async def run(form=form, expect=case["expect"]):
            out = await parse_trip(form)
            return check(expect, out), out

        fails, out = await guarded(run())
        passed += not fails
        if args.save:
            req = out.request if out else None
            save("parser", case["name"], fails, notes=out.notes if out else [], problems=out.problems if out else [],
                 scope=req.scope if req else None, topics=req.topics if req else None)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}")
        for f in fails:
            print(f"      - {f}")
    print(f"\n{passed}/{len(cases)} passed")


if __name__ == "__main__":
    asyncio.run(main())
