"""The Writer: turns the findings into a short briefing that cites every fact by ID, checked in code.

Adapted from the fact-ID check in Person A's MLB project: the Writer cites facts as {W1} or {W1, M2},
code resolves each ID against the run's fact book, and collects the problems: unknown IDs, a fact
cited twice, a part of the findings left out, and numbers the Writer typed that no cited fact holds.
The Writer gets one retry with those problems. After it, code drops sentences that still fail, adds
any required fact the Writer still left out (in the fact's own words), and turns IDs into numbered
source footnotes, so no raw ID reaches the traveler.
"""

import html
import json
import re
from dataclasses import dataclass, field

from agents import Agent, RunContextWrapper, Runner

from llm import MODEL, SETTINGS
from schemas import Fact, TripRequest

# The briefing's parts, in order: findings group -> (ID prefix, section heading).
PARTS = {
    "weather": ("W", "Weather"),
    "holidays": ("H", "Holidays"),
    "places": ("P", "Things to do"),
    "money": ("M", "Money"),
    "guide": ("G", "Getting around and local tips"),
}
# Every fact of these groups must be in the briefing: the weather and the holidays. (Places' things to
# do are listed on the page, so the Writer picks a few.)
ALL_REQUIRED = ("W", "H")
# And these single facts: the exchange rate, and the guide's note or top fact.
REQUIRED_IDS = ("M1", "G1")

FACT_ID = r"[A-Z]\d+"
CITATION = re.compile(rf"\{{\s*({FACT_ID}(?:\s*,\s*{FACT_ID})*)\s*\}}")
ANY_BRACES = re.compile(r"\{[^{}\n]{0,60}\}")
RAW_ID = re.compile(rf"\[\s*({FACT_ID}(?:\s*,\s*{FACT_ID})*)\s*\]")  # [G1]: an ID written without braces
NUMBER = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
# A citation just after the full stop belongs to the sentence before it: move it inside.
CITATION_AFTER_STOP = re.compile(rf"([.!?])((?:\s*\{{\s*{FACT_ID}(?:\s*,\s*{FACT_ID})*\s*\}})+)")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
BARE_ANSWER = re.compile(r"\W*(yes|no|maybe|it depends|sometimes|not really)\W*", re.I)  # "It depends."
ABBREVIATION = re.compile(r"(?:\b[A-Z][a-z]{0,2}|\b[a-z]|\be\.g|\bi\.e|\bapprox)\.$")  # St. Dr. U.S. e.g.


# The rules both kinds of answer share: citations and numbers.
RULES = """\
- End every sentence that states a fact with the IDs of its facts in braces, before the full stop:
  "Highs of 4 to 7°C with light rain {W1}." Cite several facts as {W1, W2}. Cite each ID only once.
- Copy numbers and dates from the facts exactly, with their units (write temperatures as the
  facts do, e.g. "17.3°C (63°F)"). Do no arithmetic and no unit conversions, and add nothing
  from general knowledge. Weather from past years' averages is not a forecast: never call it one.
- A custom or practice from a fact is local: say where it applies, without adding to the fact.
  "In Italy, you usually can't add a tip to a card payment, so tips are left in cash," not
  "You can't add a tip to a card payment" alone."""

# What the planner can do, for a question it can't answer (booking a hotel, say)
CAN_DO = ("I can't help with that here. I can answer questions about this trip's weather, public "
          "holidays, things to do, exchange rate and money tips, and getting around and local customs.")

FULL = f"""\
Write a short trip briefing in markdown from the facts you're given, and nothing else.

- Use these sections, in this order, and leave out a section only when it has no facts:
  ## Weather, ## Holidays, ## Things to do, ## Money, ## Getting around and local tips.
  No introduction or summary: start with ## Weather.
- Short bullets, one or two sentences each. State each fact once in the whole briefing.
- Use every Weather fact, every holiday (H) fact, M1 (the exchange rate), G1, and at
  least one more Guide fact. G1 is the guide's top fact, or its note that the guide is general
  advice for the whole country, not the city; a Guide fact may also say it is country-wide advice.
  Keep that meaning plain. Answer the traveler's questions from the facts: a question about clothes
  is answered by the temperatures.
- Under ## Things to do, give 3 to 5 highlights from the Places (P) facts, one bullet each, with
  what the place is. Put places from the traveler's saved posts and places they named first. The
  page lists every place below the briefing. Places to stay (their fact says "A place to stay") are
  not things to do: if the traveler asked where to stay, give one bullet naming one or two of them,
  and say prices and amenities are checked on the booking sites the page links to.
- Under ## Getting around and local tips, give only 2 or 3 key points: G1 and the one or two
  most useful other Guide facts. The page lists every guide tip in cards below the briefing.
{RULES}"""

FOCUSED = f"""\
The traveler asked a specific question. Answer it briefly in markdown from the facts you're given,
and nothing else: the facts were gathered for this question.

- Open with one sentence that gives the answer and its reason, citing the facts it rests on:
  "Yes, bring some cash: cards and ATMs work almost everywhere, but tips can't go on a card
  {{M2, M3}}." Never open with a bare "Yes.", "No.", or "It depends.". Then add any other facts
  that bear on it, in a few sentences or short bullets.
- The page shows the topic's cards (each day's weather, the cash, cards, and tipping tiles) right
  under your answer, so don't repeat them: sum up instead of going fact by fact. "Will it rain?"
  gets one sentence over the whole trip ("Little or no rain: under 15% chance every day {{W2, W6}}"),
  not a line per day. Never list every day. Keep the whole answer to about three sentences.
  No headings, no introduction, no closing summary. State each fact once, and say nothing about
  topics you have no facts for.
- Weigh every fact that bears on the question, including facts that point the other way, and cite
  the ones your answer rests on: "Do I need cash?" is answered by the facts on cards and ATMs as well as the
  fact on tipping. Leave out facts that don't bear on it: a tipping question gets the tipping
  fact, not the exchange rate. A question about one day is answered by that day's fact (a fact
  names each day's weekday and any holiday on it). A question about an amount of money is
  answered by the fact that converts it.
- A question that compares days ("Which day is best for being outside?", "Which day is driest?")
  is answered by comparing the day facts: name the best day or two and why (least rain, mildest
  temperatures, a holiday if that matters), citing only those days' facts, and mention a day to
  avoid if one stands out. Don't list every day. Comparing the facts you have is an answer, so
  never say you have no data for it.
- Cite a fact only for what it says. Never present a fact as the reason for something it doesn't
  say: a fact that tips can't go on a card supports "keep some cash for tips", not "you need cash".
- When a fact says several things, use the part that answers the question. A tipping fact that
  ends "you can't add tips to a card, so you will need cash" answers a cash question with that
  part, not with "tips are not customary".
- If no fact answers the question, say so plainly in one sentence with no citation, such as
  "I don't have data on hotel prices." If the question isn't about the trip's weather, holidays,
  things to do, money, or getting around (booking a hotel, flights), say only this, with no citation:
  "{CAN_DO}"
{RULES}"""


def writer_instructions(ctx: RunContextWrapper[TripRequest], agent: Agent) -> str:
    """Dynamic: a short answer for a focused question, the sectioned briefing otherwise."""
    return FOCUSED if focused(ctx.context) else FULL


writer = Agent(
    name="Writer",
    instructions=writer_instructions,
    model=MODEL,
    model_settings=SETTINGS,
)


def focused(request: TripRequest | None) -> bool:
    return getattr(request, "scope", "full") == "focused"


@dataclass
class Briefing:
    markdown: str  # what the traveler sees: footnotes, no IDs
    cited: str = ""  # the checked text, IDs still in braces (for evals and debugging)
    first_problems: list[str] = field(default_factory=list)  # the first draft's problems (sent to the retry)
    final_problems: list[str] = field(default_factory=list)  # still there after the retry: fixed in code
    added: list[str] = field(default_factory=list)  # required fact IDs code added because the Writer left them out
    dropped: list[str] = field(default_factory=list)  # sentences code dropped


def fact_book(groups: dict[str, list[Fact] | None]) -> dict[str, Fact]:
    """Every citable fact by ID, in briefing order. A group of None means its sub-agent returned nothing."""
    book = {}
    for name in PARTS:
        for f in groups.get(name) or []:
            book[f.id] = f
    return book


def writer_facts(groups: dict[str, list[Fact] | None]) -> dict[str, list[Fact] | None]:
    """The groups the Writer sees: without the Weather note that the days are historical averages,
    which the page's caption under the day cards already says (weather.is_historical_note), and
    without the Money note on where its advice comes from (money.money_topic), which is for us, not
    the traveler."""
    return {name: [f for f in facts if not (f.id[0] in "WM" and f.topic == "note")] if facts else facts
            for name, facts in groups.items()}


def writer_prompt(request: TripRequest, groups: dict[str, list[Fact] | None]) -> str:
    lines = [f"Traveler's request: {request.request_text}",
             f"Trip: {request.destination}, {request.country}, {request.start_date} to {request.end_date}", "", "Facts:"]
    for name, (_, heading) in PARTS.items():
        if name not in groups:  # not asked about: a focused question
            continue
        facts = groups.get(name)
        if name == "places" and facts == []:  # Places ran and found nothing: the page's card says so
            continue
        lines.append(f"\n{name.title()}" + ("" if focused(request) else f" ({heading})") + ":")
        if not facts:
            lines.append("No findings.")
        for f in facts or []:
            lines.append(f"- {f.id}: {f.text}")
    return "\n".join(lines)


# --- Checks ---


def ids_in(text: str) -> list[str]:
    return [i.strip() for m in CITATION.finditer(text) for i in m[1].split(",")]


def sentences(text: str) -> list[tuple[int, int, str]]:
    """(line index, sentence index, sentence) for every sentence of every non-heading line."""
    out = []
    for li, line in enumerate(text.split("\n")):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        for si, s in enumerate(split_sentences(line)):
            out.append((li, si, s))
    return out


def split_sentences(line: str) -> list[str]:
    """Split at a full stop and a space, but not after an abbreviation or before a lowercase word."""
    parts = []
    for piece in SENTENCE_END.split(line):
        if parts and (ABBREVIATION.search(parts[-1]) or not piece[:1].isupper()):
            parts[-1] += " " + piece
        else:
            parts.append(piece)
    return parts


def _numbers(text: str) -> set[float]:
    return {float(n.replace(",", "")) for n in NUMBER.findall(text)}


def allowed_numbers(request: TripRequest) -> set[float]:
    """Numbers any sentence may use without a fact: the trip's own dates, its length, and the request."""
    days = (request.end_date - request.start_date).days + 1
    return _numbers(f"{request.start_date} {request.end_date} {days} {request.request_text}")


def unbacked_numbers(sentence: str, book: dict[str, Fact], free: set[float]) -> list[str]:
    """Numbers in a sentence that none of its cited facts hold (a rounded fact value counts)."""
    backed = set(free)
    for i in ids_in(sentence):
        if i in book:
            vals = _numbers(book[i].text)
            backed |= vals | {float(round(v)) for v in vals}
    plain = ANY_BRACES.sub("", sentence)
    return [n for n in NUMBER.findall(plain) if float(n.replace(",", "")) not in backed]


def missing_ids(book: dict[str, Fact], cited: list[str]) -> list[str]:
    """Facts the briefing must have but doesn't: every W, H, and P fact, M1 (the exchange rate, or
    that there is none), and G1 (the guide's note that its advice is for the whole country, when
    there is one: see finish_guide in subagents/guide.py; else its top fact), plus one more G fact
    when there is one, so a note never stands without any guide advice."""
    cited = [i for i in cited if i in book]
    missing = [i for i in book if (i[0] in ALL_REQUIRED or i in REQUIRED_IDS) and i not in cited]
    # G1 may be only a note about where the guide comes from: also use one real guide tip.
    tips = [i for i in book if i[0] == "G" and i != "G1"]
    if tips and not any(i in tips for i in cited):
        missing.append(tips[0])
    return sorted(missing, key=list(book).index)


def check(text: str, book: dict[str, Fact], request: TripRequest) -> list[str]:
    """Every problem in a draft, as an instruction the Writer can act on. Empty means it passed."""
    problems = []
    cited = ids_in(text)
    intro = text.split("## ")[0].strip()
    if focused(request):
        heads = [l.strip() for l in text.split("\n") if l.lstrip().startswith("#")]
        if heads:
            problems.append(f'Remove the heading "{heads[0]}": a short answer has no headings.')
        first = sentences(text)[:1]
        if first and BARE_ANSWER.fullmatch(first[0][2]):
            problems.append(f'"{first[0][2].strip()}" gives no answer on its own: open with one sentence that '
                            "states the answer and its reason, citing the facts it rests on.")
    elif intro:
        problems.append(f'Remove the introduction before the first section ("{intro[:60]}"): start with ## Weather.')
    for m in RAW_ID.finditer(text):
        problems.append(f"{m[0]} is written in square brackets: cite facts in braces, like {{{m[1]}}}.")
    for m in ANY_BRACES.finditer(text):
        if not CITATION.fullmatch(m[0]):
            problems.append(f"{m[0]} is not a citation: cite fact IDs from the list, like {{W1}}.")
    for i in dict.fromkeys(cited):
        if i not in book:
            problems.append(f"{{{i}}} is not a fact ID from the list: use a listed ID or remove the sentence.")
        elif cited.count(i) > 1:
            problems.append(f"{i} is cited {cited.count(i)} times: state each fact once and cite it once.")
    for i in [] if focused(request) else missing_ids(book, cited):  # a short answer uses only what it needs
        problems.append(f"{i} is missing: add it ({book[i].text}).")
    free = allowed_numbers(request)
    for _, _, s in sentences(text):
        bad = unbacked_numbers(s, book, free)
        if bad and not ids_in(s):
            problems.append(f'"{s.strip()}" has the number {bad[0]} but cites no fact: cite the fact it comes from.')
        elif bad:
            problems.append(f'"{s.strip()}" has the number {bad[0]}, which none of its cited facts '
                            f"({', '.join(ids_in(s))}) has: copy the number from the fact or remove it.")
    return list(dict.fromkeys(problems))


# --- After the retry: fix in code what the Writer still got wrong ---


def normalize(text: str) -> str:
    """Citations after the full stop move inside it; [W1] becomes {W1}. HTML entities the model
    sometimes writes (St. Stephen&#39;s Day) become real characters."""
    text = html.unescape(text)
    text = RAW_ID.sub(lambda m: "{" + m[1] + "}", text)
    return CITATION_AFTER_STOP.sub(lambda m: m[2] + m[1], text)


def repair(text: str, book: dict[str, Fact], request: TripRequest, out: Briefing) -> str:
    """Drop sentences that cite unknown IDs or hold numbers no cited fact has, drop repeat citations,
    then add any required fact still missing, in its own words."""
    if focused(request):  # a short answer has no headings
        text = "\n".join(l for l in text.split("\n") if not l.lstrip().startswith("#"))
    elif "## " in text:  # no introduction: the briefing starts at its first section
        text = text[text.index("## "):]
    free, seen, lines = allowed_numbers(request), set(), text.split("\n")
    kept: dict[int, list[str]] = {}
    for n, (li, _, s) in enumerate(sentences(text)):
        ids = ids_in(s)
        if n == 0 and focused(request) and BARE_ANSWER.fullmatch(s):  # "It depends." says nothing
            out.dropped.append(s.strip())
            continue
        if any(i not in book for i in ids) or unbacked_numbers(s, book, free):
            out.dropped.append(s.strip())
            continue
        if ids and all(i in seen for i in ids):  # says again what an earlier sentence said
            out.dropped.append(s.strip())
            continue
        s = CITATION.sub(lambda m: "{" + ", ".join(i for i in ids_in(m[0]) if i not in seen) + "}"
                         if any(i not in seen for i in ids_in(m[0])) else "", s)
        seen |= set(ids)
        kept.setdefault(li, []).append(s)
    result = []
    for li, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):
            result.append(line)
        elif li in kept:
            result.append(" ".join(kept[li]))
        # a line whose sentences all went is left out
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(result)).strip()

    out.added = [] if focused(request) else missing_ids(book, ids_in(text))
    for i in out.added:
        bullet = f"- {book[i].text.rstrip('.')} {{{i}}}."
        if focused(request):
            text = text.rstrip() + "\n" + bullet
        else:
            heading = next(h for p, h in PARTS.values() if p == i[0])
            text = add_to_section(text, heading, bullet)
    return text


def add_to_section(text: str, heading: str, bullet: str) -> str:
    """Append a bullet at the end of a section, making the section (in briefing order) if it's missing."""
    lines = text.split("\n")
    order = list(dict.fromkeys(h for _, h in PARTS.values()))
    at = next((i for i, l in enumerate(lines) if l.strip() == f"## {heading}"), None)
    if at is None:
        later = order[order.index(heading) + 1:]
        before = next((i for i, l in enumerate(lines) if l.strip() in {f"## {h}" for h in later}), len(lines))
        lines[before:before] = ["", f"## {heading}", "", bullet, ""]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    end = next((i for i in range(at + 1, len(lines)) if lines[i].lstrip().startswith("#")), len(lines))
    while end > at + 1 and not lines[end - 1].strip():
        end -= 1
    lines.insert(end, bullet)
    return "\n".join(lines)


# --- Rendering: IDs become numbered source footnotes ---


def render(text: str, book: dict[str, Fact], groups: dict[str, list[Fact] | None]) -> str:
    """{W1, M2} -> [1][2], one number per distinct source in order of first use, and a Sources list.
    Parts with no findings get one plain line saying so."""
    numbers: dict[str, int] = {}

    def marks(m: re.Match) -> str:
        out = []
        for i in ids_in(m[0]):
            n = numbers.setdefault(book[i].source, len(numbers) + 1)
            if f"[{n}]" not in out:
                out.append(f"[{n}]")
        return "".join(out)

    body = CITATION.sub(lambda m: marks(m) if all(i in book for i in ids_in(m[0])) else "", text)
    body = re.sub(r"\s+(\[\d+\])", r" \1", body)
    absent = [name for name in PARTS if name in groups and groups[name] is None]  # sent, but nothing came back
    if absent:
        body += "\n\n*No findings came back for: " + ", ".join(absent) + ".*"
    if numbers:
        body += "\n\n## Sources\n\n" + "\n".join(f"{n}. {source}" for source, n in numbers.items())
    return body


async def write_briefing(request: TripRequest, groups: dict[str, list[Fact] | None], hooks=None) -> Briefing:
    """One Writer call, code checks, at most one retry with the problems, then code repairs and renders."""
    groups = writer_facts(groups)
    book = fact_book(groups)
    prompt = writer_prompt(request, groups)
    result = await Runner.run(writer, prompt, context=request, hooks=hooks)
    draft = normalize(str(result.final_output))
    out = Briefing(markdown="")
    out.first_problems = check(draft, book, request)
    if out.first_problems:
        fix = (f"{prompt}\n\nYour draft:\n\n{draft}\n\nRewrite the draft to fix these problems and keep "
               "everything else as it is:\n- " + "\n- ".join(out.first_problems))
        result = await Runner.run(writer, fix, context=request, hooks=hooks)
        draft = normalize(str(result.final_output))
        out.final_problems = check(draft, book, request)
    out.cited = repair(draft, book, request, out) if out.final_problems else draft
    out.markdown = render(out.cited, book, groups)
    return out


def groups_of(run) -> dict[str, list[Fact] | None]:
    """A TripRun's facts by group, only for the topics its request asks about (all of them for a full
    briefing). None for a sub-agent that returned nothing. Places (things to do) go with the guide topic."""
    topics = run.request.topics
    groups = {}
    if "holidays" in topics:
        groups["holidays"] = run.holiday_facts
    for name, topic in (("weather", "weather"), ("money", "money"), ("guide", "guide"), ("places", "guide")):
        if topic in topics:
            findings = getattr(run, name)
            groups[name] = findings.facts if findings else None
    return groups


def log_line(b: Briefing) -> str:
    return json.dumps({"first_problems": len(b.first_problems), "final_problems": len(b.final_problems),
                       "added": b.added, "dropped": len(b.dropped)})
