"""Offline eval for the Guide sub-agent: run it on known trips and check its findings against the
Wikivoyage sections the tool returned. Calls Gemini (about 2 calls per case): ask before running.

    uv run python evals/run_guide_evals.py --limit 4 [--save]

Checks: facts are G1, G2, ... (3 to MAX_FACTS, plus the note as G1 when there is one), each cites one of the section URLs the tool returned,
getting around and staying safe are covered, nothing about money (Money covers it), every number in
a fact appears in the section it cites (a cheap check for made-up details), the right article was
used, and a fallback to the country article is stated when one happened. The findings checked are
what the app stores: the model's facts after finish_guide adds the tool's notes as G1. One check reads the model's own
facts before finish_guide: none mentions violent crime (the prompt's rule; the blocklist backstop
would hide a miss in the stored findings)."""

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

from schemas import GuideFindings, TripRequest  # noqa: E402
import subagents.guide as guide_module  # noqa: E402
from subagents.guide import _ABOUT_ARTICLES, MAX_FACTS, finish_guide, guide_agent, is_violent  # noqa: E402

from evals.record import LAST, capture, guarded, save  # noqa: E402

set_tracing_disabled(True)

# "tips" alone also matches food ("beef tips"), so only the money senses of tip count.
MONEY_WORDS = re.compile(r"\b(tipping|tipped|to tip|tips? (?:of|are|is)|gratuit\w*|atms?|credit cards?|debit cards?|exchange rates?|cash)\b",
                         re.IGNORECASE)
FALLBACK_WORDS = ("no article", "has no", "does not mention", "comes from", "missing", "instead", "as a whole")
NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


@dataclass
class EvalRun:
    request: TripRequest


def check(case: dict, out: GuideFindings, data: dict) -> list[str]:
    """Every failed check, as a sentence. Empty means the case passed."""
    fails, expect = [], case["expect"]
    ids = [f.id for f in out.facts]
    has_note = bool(out.facts) and bool(_ABOUT_ARTICLES.search(out.facts[0].text))
    tips = len(ids) - has_note  # the note code adds as G1 doesn't count
    if ids != [f"G{i}" for i in range(1, len(ids) + 1)] or not 3 <= tips <= MAX_FACTS:
        fails.append(f"fact ids should be G1..Gn with 3 to {MAX_FACTS} facts besides any note, got {ids}")
    urls = {s["source"].split(" ")[0]: s["text"] for s in data["sections"].values()}
    cited = set()
    for f in out.facts:
        url = next((u for u in urls if u in f.source), None)
        if url is None:
            fails.append(f"{f.id} cites a source the tool did not return: {f.source}")
            continue
        cited.add(url.split("#")[1])
        section = urls[url].replace(",", "")
        for n in NUMBER.findall(f.text):
            if n.replace(",", "") not in section:
                fails.append(f"{f.id} has the number {n}, which is not in {url}")
        if MONEY_WORDS.search(f.text):
            fails.append(f"{f.id} is about money, which Money covers: {f.text}")
    for anchor in ("Get_around", "Stay_safe"):
        if anchor in {u.split("#")[1] for u in urls} and anchor not in cited:
            fails.append(f"no fact cites {anchor.replace('_', ' ')}")
    if data["destination_article"] != expect["destination_article"]:
        fails.append(f"expected the {expect['destination_article']} article, the tool used {data['destination_article']}")
    fallback = bool(data["notes"] or data["from_country"])
    if fallback != expect["fallback_stated"]:
        fails.append(f"expected a fallback={expect['fallback_stated']}, the tool gave {data['notes']}, {data['from_country']}")
    # For the page's tip cards: each tip's section matches its source, and the country-wide flag its words
    for f in out.facts:
        if f.topic == "note":
            continue
        anchor = f.source.split("#")[1].split(" ")[0].replace("_", " ") if "#" in f.source else None
        if f.topic != anchor:
            fails.append(f"{f.id}'s section is {f.topic}, its source says {anchor}")
        wide = "as a whole" in f.text or data["destination_article"] is None
        if f.country_wide != wide:
            fails.append(f"{f.id}'s country_wide is {f.country_wide}, expected {wide}")
    text = " ".join(f.text for f in out.facts).lower()
    # Advice from the country article must say so: a whole-guide note, or a tag on each such tip
    # (when no tip uses a country-only section, there is nothing to say).
    if (data["notes"] or any(f.country_wide for f in out.facts)) and not any(w in text for w in FALLBACK_WORDS):
        fails.append("no fact states the tool's note about a missing article or section")
    return fails


async def run_case(case: dict) -> tuple[list[str], GuideFindings | None]:
    start = date.today() + timedelta(days=30)
    request = TripRequest(**case["trip"], start_date=start, end_date=start + timedelta(days=4),
                          request_text=f"Trip to {case['trip']['destination']}.")
    run = EvalRun(request)
    with capture(guide_module, "gather_guide") as seen:
        try:
            result = await Runner.run(guide_agent, f"Trip: {request.model_dump_json()}\nFocus: getting around and staying safe",
                                      context=run, max_turns=6)
        finally:
            LAST["tool_calls"] = getattr(run, "tool_calls", {})  # a repeat call shows here
    if "result" not in seen:
        return ["the agent never called its tool"], result.final_output
    data = seen["result"]
    out = finish_guide(result.final_output, data)  # what the app stores: the tool's notes as G1
    violent = [f"the model wrote a violent-crime fact (the blocklist dropped it): {f.text}"
               for f in result.final_output.facts if is_violent(f.text)]
    return check(case, out, data) + violent, out


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Run at most this many cases (default: all)")
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/<suite>.jsonl")
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "guide_cases.json").read_text())[: args.limit]
    passed = 0
    for case in cases:
        fails, out = await guarded(run_case(case))
        passed += not fails
        if args.save:
            save("guide", case["name"], fails, facts=len(out.facts) if out else None)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}")
        for f in fails:
            print(f"      - {f}")
        if out:
            for fact in out.facts:
                print(f"      {fact.id}: {fact.text} [{fact.source}]")
    print(f"\n{passed}/{len(cases)} passed")


if __name__ == "__main__":
    asyncio.run(main())
