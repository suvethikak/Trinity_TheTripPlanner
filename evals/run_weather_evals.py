"""Offline eval for the Weather sub-agent: run it on known trips and check its findings against the
Open-Meteo data the tool returned. Calls Gemini (about 2 calls per case): ask before running.

    uv run python evals/run_weather_evals.py --limit 4 [--save]

Checks: each day's mode is the known answer (forecast for days 0 to 15 from today, historical
after), the days returned match the tool's numbers exactly, facts are W1, W2, ... (2 to 4), every
fact cites an Open-Meteo source, every number in a fact appears in the tool's data (a cheap check
for made-up or computed numbers), historical days are said to be averages, and a missing place is
stated."""

import argparse
import asyncio
import json
import re
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents import Runner, set_tracing_disabled  # noqa: E402

from schemas import TripRequest, WeatherDay, WeatherFindings  # noqa: E402
import subagents.weather as weather_module  # noqa: E402
from subagents.weather import finish_weather, weather_agent  # noqa: E402

from evals.record import LAST, capture, guarded, save  # noqa: E402

set_tracing_disabled(True)

NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
AVERAGE_WORDS = ("average", "historical", "past years", "not a forecast")


@dataclass
class EvalRun:
    request: TripRequest


def numbers_in(value) -> set[str]:
    """Every number in the tool's data, as text, including the parts of dates (2026, 12, 05 -> 5)."""
    out = set()
    for n in NUMBER.findall(json.dumps(value, ensure_ascii=False)):
        n = n.lstrip("-")
        out.update({n, n.lstrip("0") or "0"})
        if n.endswith(".0"):
            out.add(n[:-2])
    return out


def check(case: dict, out: WeatherFindings, data: dict) -> list[str]:
    fails, expect = [], case["expect"]
    if [d["mode"] for d in data["days"]] != expect["modes"]:
        fails.append(f"tool modes {[d['mode'] for d in data['days']]}, expected {expect['modes']}")
    want = [{k: d.get(k) for k in WeatherDay.model_fields} for d in data["days"]]
    got = [d.model_dump(mode="json") for d in out.days]
    if got != want:
        fails.append(f"days differ from the tool's data: got {got}, tool gave {want}")
    # For the page's day cards: every day has an icon code and a chance of rain. Open-Meteo sometimes
    # has no chance of rain for the last forecast day: then it stays unknown, never guessed.
    last_forecast = data.get("forecast_covers_through")
    blank = [d.date.isoformat() for d in out.days if d.weather_code is None or
             (d.rain_chance is None and d.date.isoformat() != last_forecast)]
    if blank:
        fails.append(f"days without a weather code or rain chance: {blank}")
    ids = [f.id for f in out.facts]
    if ids != [f"W{i}" for i in range(1, len(ids) + 1)] or not 1 <= len(ids) <= 4:
        fails.append(f"fact ids should be W1..Wn with up to 4 facts, got {ids}")
    known = numbers_in(data)
    for f in out.facts:
        if "Open-Meteo" not in f.source:
            fails.append(f"{f.id} does not cite Open-Meteo: {f.source}")
        for n in NUMBER.findall(f.text):
            if n.lstrip("-") not in known:
                fails.append(f"{f.id} has the number {n}, which is not in the tool's data")
    text = " ".join(f.text for f in out.facts).lower()
    if "historical" in expect["modes"] and not any(w in text for w in AVERAGE_WORDS):
        fails.append("no fact says the historical days are averages, not a forecast")
    if not expect["available"] and "no place" not in text and "not find" not in text and "no weather" not in text:
        fails.append("no fact states that the place was not found")
    return fails


async def run_case(case: dict) -> tuple[list[str], WeatherFindings | None]:
    start = date.today() + timedelta(days=case["start_in_days"])
    request = TripRequest(**case["trip"], start_date=start, end_date=start + timedelta(days=case["length_days"] - 1),
                          request_text=f"Trip to {case['trip']['destination']}.")
    run = EvalRun(request)
    with capture(weather_module, "gather_weather") as seen:
        try:
            result = await Runner.run(weather_agent, f"Trip: {request.model_dump_json()}\nFocus: daily weather",
                                      context=run, max_turns=6)
        finally:
            LAST["tool_calls"] = getattr(run, "tool_calls", {})  # a repeat call shows here
    if "result" not in seen:
        return ["the agent never called its tool"], result.final_output
    data = seen["result"]
    out = finish_weather(result.final_output, data)  # what the app stores: the days come from the tool
    return check(case, out, data), out


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Run at most this many cases (default: all)")
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/<suite>.jsonl")
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "weather_cases.json").read_text())[: args.limit]
    passed = 0
    for case in cases:
        fails, out = await guarded(run_case(case))
        passed += not fails
        if args.save:
            save("weather", case["name"], fails, facts=len(out.facts) if out else None)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}")
        for f in fails:
            print(f"      - {f}")
        if out:
            for fact in out.facts:
                print(f"      {fact.id}: {fact.text} [{fact.source}]")
    print(f"\n{passed}/{len(cases)} passed")


if __name__ == "__main__":
    asyncio.run(main())
