"""Offline eval for the Writer: give it fixed findings (no sub-agents, no APIs) and check the briefing.
Calls Gemini 1 or 2 times per case (2 when the first draft fails a check): ask before running.

    uv run python evals/run_writer_evals.py --limit 4 [--save]

Checks: the Writer's draft passes the code checks within its one retry (no unknown or repeated IDs,
every weather and holiday fact, M1, G1, and one more guide fact used, no typed number
that its cited facts don't hold); the briefing starts with a section, not a summary; no section
twice; no raw ID or brace in what the traveler sees; a Sources list with every cited source; and
the case's expected words appear, the case's expected fact IDs are cited (`cites`, and `opens_with` in the first sentence). A short-answer case (a focused question) instead has no headings
at all and stays under SHORT_WORDS words.

    uv run python evals/run_writer_evals.py --match "Short answer"   # only the short answers"""

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents import set_tracing_disabled  # noqa: E402

from schemas import Fact, TripRequest  # noqa: E402
from writer import Briefing, fact_book, ids_in, write_briefing  # noqa: E402

from evals.record import guarded, save  # noqa: E402

set_tracing_disabled(True)

SHORT_WORDS = 120  # a short answer's body, Sources list not counted


def check(case: dict, out: Briefing, groups: dict) -> list[str]:
    """Every failed check, as a sentence. Empty means the case passed."""
    fails = [f"still failing after the retry: {p}" for p in out.final_problems]
    if out.added:
        fails.append(f"code had to add facts the Writer left out: {out.added}")
    body = out.markdown.split("## Sources")[0]
    if case["expect"].get("short"):
        if re.search(r"^#", body, re.M):
            fails.append("a short answer has a heading")
        words = len(re.sub(r"\[\d+\]", "", body).split())
        if words > SHORT_WORDS:
            fails.append(f"a short answer runs {words} words (limit {SHORT_WORDS})")
    else:
        first = next(l for l in out.markdown.split("\n") if l.strip())
        if not first.startswith("## "):
            fails.append(f"starts with a summary instead of a section: {first[:80]}")
        headings = re.findall(r"^## (.+)$", out.markdown, re.M)
        if len(headings) != len(set(headings)):
            fails.append(f"a section appears twice: {headings}")
    if re.search(r"\{|\[[A-Z]\d+", body):
        fails.append("a raw fact ID or brace reaches the traveler")
    book = fact_book(groups)
    sources = {book[i].source for i in ids_in(out.cited) if i in book}
    listed = out.markdown.split("## Sources")[1] if "## Sources" in out.markdown else ""
    for s in sources:
        if s not in listed:
            fails.append(f"cited source missing from Sources: {s}")
    first = next((x for x in re.split(r"(?<=[.!?])\s+", out.cited.strip()) if x.strip()), "")
    lead = [i for i in case["expect"].get("opens_with", []) if i not in ids_in(first)]
    if lead:
        fails.append(f"the opening sentence does not cite {lead}: {first[:80]}")
    missing = [i for i in case["expect"].get("cites", []) if i not in ids_in(out.cited)]
    if missing:
        fails.append(f"does not cite {missing}, which bear on the question")
    for word in case["expect"]["mentions"]:
        if word.lower() not in out.markdown.lower():
            fails.append(f"does not mention {word!r}")
    return fails


async def run_case(case: dict) -> tuple[list[str], Briefing]:
    request = TripRequest(**case["trip"])
    groups = {k: None if v is None else [Fact(**f) for f in v] for k, v in case["groups"].items()}
    out = await write_briefing(request, groups)
    return check(case, out, groups), out


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Run at most this many cases (default: all)")
    parser.add_argument("--show", action="store_true", help="Print each briefing")
    parser.add_argument("--match", default="", help="Only cases whose name contains this text")
    parser.add_argument("--save", action="store_true", help="Append results to evals/results/<suite>.jsonl")
    args = parser.parse_args()
    cases = json.loads((Path(__file__).parent / "writer_cases.json").read_text())
    cases = [c for c in cases if args.match in c["name"]][: args.limit]
    passed = retried = 0
    for case in cases:
        fails, out = await guarded(run_case(case))
        passed += not fails
        if args.save:
            save("writer", case["name"], fails, first_problems=out.first_problems if out else [], added=out.added if out else [])
        first = out.first_problems if out else []
        retried += bool(first)
        print(f"{'PASS' if not fails else 'FAIL'}  {case['name']}  (first draft problems: {len(first)})")
        for f in fails:
            print(f"      - {f}")
        for p in first:
            print(f"      first draft: {p}")
        if args.show and out:
            print("\n" + out.markdown + "\n")
    print(f"\n{passed}/{len(cases)} passed, {retried} needed the retry")


if __name__ == "__main__":
    asyncio.run(main())
