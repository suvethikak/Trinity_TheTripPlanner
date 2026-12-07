"""Guide sub-agent: arriving, getting around, staying safe, local customs, and phones and Wi-Fi from
the destination's Wikivoyage article. Fixed sections looked up by heading, no semantic search.

Money reads the COUNTRY article's Buy sections, so Guide reads the CITY article and skips Buy.
A section the city article lacks is taken from the country article, and that is said in a note.
Missing data is reported as missing, never filled in: the tool's notes on a missing article or
section become fact G1 in code (finish_guide), since the model sometimes left them out.

Safety advice is limited to practical tips (scams, pickpockets, taxis): the prompt says so, and a
keyword blocklist (VIOLENT) drops violent-crime sentences from the sections before the model sees
them and drops any fact that still matches, so such text never reaches the page."""

import html
import json
import re

from agents import Agent, RunContextWrapper, function_tool

from http_cache import NotFound, Unavailable
from llm import REPEAT_CALL, SETTINGS, SUBAGENT_MODEL, first_call, keep_tool_data
from schemas import Fact, GuideFindings, TripRequest
from wikivoyage import ARTICLE_URL, LICENSE, fetch_article, find_section

# Top-level sections read, in order. Buy is left out: Money covers cash, cards, and tipping. Eat is
# left out too: its tips were mostly restaurant picks, and Places covers things to do.
GUIDE_SECTIONS = ("Get in", "Get around", "Stay safe", "Respect", "Connect")
# Long sections cost tokens: keep each one's intro and the start of each subsection, so a long
# "By metro" part doesn't crowd out taxis and buses. Subsections share what the intro leaves,
# at least MIN_SUBSECTION_CHARS each.
MAX_INTRO_CHARS = 800
MIN_SUBSECTION_CHARS = 400
MAX_SECTION_CHARS = 3000

_SUBHEADING = re.compile(r"^={3,6}\s*(.+?)\s*={3,6}\s*$", re.MULTILINE)


_SENTENCE_END = re.compile(r"""[.!?]["')\]]*(?=\s|$)""")


def clip(text: str, limit: int) -> str:
    """text cut to at most limit characters at the last full sentence, so the model never copies a tip
    that stops mid-word. With no sentence end in the first third, cut at the last word and add "…"."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    ends = [m.end() for m in _SENTENCE_END.finditer(cut)]
    if ends and ends[-1] >= limit // 3:
        return cut[: ends[-1]]
    space = cut.rfind(" ")
    return (cut[:space] if space > 0 else cut[: limit - 1]).rstrip(" ,;:") + "…"


def skim(section: str) -> str:
    """The section's intro and the start of each subsection, at most MAX_SECTION_CHARS."""
    parts = _SUBHEADING.split(section)
    subs = [(name, body.strip()) for name, body in zip(parts[1::2], parts[2::2]) if body.strip()]
    out = [clip(parts[0].strip(), MAX_INTRO_CHARS if subs else MAX_SECTION_CHARS)]
    # each subsection's share, after the intro and the "Name: " labels and blank lines between parts
    overhead = len(out[0]) + sum(len(name) + 4 for name, _ in subs)
    each = max(MIN_SUBSECTION_CHARS, (MAX_SECTION_CHARS - overhead) // max(len(subs), 1))
    for name, body in subs:
        out.append(f"{name}: {clip(body, each)}")
    return clip("\n\n".join(p for p in out if p), MAX_SECTION_CHARS)


# Violent crime is not a practical tip a visitor acts on, and it alarms more than it helps. A backstop
# to the prompt: sentences with these words are dropped from the sections, and facts with them too.
VIOLENT = re.compile(
    r"\b(murder\w*|homicides?|rap(?:e|es|ed|ists?)|sexual(?:ly)? assault\w*|assault\w*|shootings?|shot dead|"
    r"gunfire|gunmen|gunpoint|stab(?:s|bed|bing|bings)?|kidnap\w*|terror\w*|gangs?|gang-related|armed robber\w*)\b",
    re.IGNORECASE)


def is_violent(text: str) -> bool:
    return bool(VIOLENT.search(text))


def drop_violent(section: str) -> str:
    """The section without its violent-crime sentences; headings and every other sentence kept."""
    lines = []
    for line in section.split("\n"):
        if _SUBHEADING.match(line) or not is_violent(line):
            lines.append(line)
            continue
        kept = [s for s in re.split(r"(?<=[.!?])\s+", line) if not is_violent(s)]
        if kept:
            lines.append(" ".join(kept))
    return "\n".join(lines)


def _names(items: list[str], word: str) -> str:
    """["Stay safe", "Respect"], "or" -> "Stay safe or Respect"; three or more get commas."""
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {word} {items[-1]}"


def _source(title: str, heading: str) -> str:
    anchor = heading.replace(" ", "_")
    return f"{ARTICLE_URL.format(title.replace(' ', '_'))}#{anchor} (Wikivoyage, {LICENSE})"


async def _article(title: str) -> tuple[str, str] | None:
    try:
        return await fetch_article(title)
    except NotFound:
        return None


async def fetch_guide_sections(destination: str, country: str) -> dict:
    """Guide sections and notes; if Wikivoyage can't be reached, no sections and a note saying so."""
    try:
        return await _fetch_guide_sections(destination, country)
    except Unavailable:
        return {"destination_article": None, "sections": {},
                "notes": ["Wikivoyage could not be reached (rate limited or down), so there is no guide for this trip."],
                "from_country": None}


async def _fetch_guide_sections(destination: str, country: str) -> dict:
    """Guide sections for the destination, as {heading: {"text", "source"}}, plus notes on gaps.

    The city article is used when it exists and mentions the country (so "Cambridge" for a trip to
    the United States is not read from the English town's article). Otherwise, and for any section
    the city article lacks, the country article is used."""
    notes = []
    city = None
    if destination.strip().lower() != country.strip().lower():
        city = await _article(destination)
        if city is None and "," in destination:  # "Kyoto, Japan": the article is "Kyoto"
            city = await _article(destination.split(",")[0].strip())
        if city is None:
            notes.append(f"Wikivoyage has no article named {destination}, so this guide is general advice for "
                         f"{country} as a whole, not {destination} specifically.")
        elif country.lower() not in city[1].lower():
            notes.append(
                f"Wikivoyage's {city[0]} article does not mention {country}, so it may be about another place; "
                f"this guide is general advice for {country} as a whole, not {destination} specifically."
            )
            city = None
    country_article = None
    sections, missing, from_country = {}, [], []
    for heading in GUIDE_SECTIONS:
        text = find_section(city[1], heading) if city else None
        title = city[0] if city else None
        if text is None:
            if country_article is None:
                country_article = await _article(country) or ("", "")
            text = find_section(country_article[1], heading) if country_article[1] else None
            title = country_article[0]
            if text is not None and city:
                from_country.append(heading)
        if text is None:
            missing.append(heading)
            continue
        sections[heading] = {"text": skim(drop_violent(text)), "source": _source(title, heading)}

    if missing:
        notes.append(f"Wikivoyage has no {', '.join(missing)} section for {destination} or {country}.")
    # Sections taken from the country article are flagged on each fact that uses one (country_tag):
    # a separate note about Respect advice reached a briefing that had no Respect fact.
    partial = {"city": city[0], "country": country, "sections": from_country} if from_country else None
    return {"destination_article": city[0] if city else None, "sections": sections, "notes": notes,
            "from_country": partial}


async def gather_guide(request: TripRequest) -> dict:
    return await fetch_guide_sections(request.destination, request.country)


@function_tool
async def get_guide_sections(ctx: RunContextWrapper) -> str:
    """Get the destination's Wikivoyage sections: Get in, Get around, Stay safe, Respect, and Connect."""
    if not first_call(ctx, "get_guide_sections"):
        return REPEAT_CALL
    data = await gather_guide(ctx.context.request)
    keep_tool_data(ctx, "guide", data)  # finish_guide adds its notes after the agent answers
    # Real characters, not \u00e9 escapes: given escapes, the model wrote HTML entities (Sacr&#233;-C&#339;ur).
    return json.dumps(data, ensure_ascii=False)


# Facts from the model, not counting the note code adds as G1. Limits are a judgment call (keep
# the briefing short), not a technical need: if eval results (the "facts" count in
# evals/results/*.jsonl) show a sub-agent often wanting more, raise its limit. Money allows 6.
MAX_FACTS = 6
# A fact that restates a note talks about Wikivoyage's articles, not the destination.
_ABOUT_ARTICLES = re.compile(r"wikivoyage|\barticle\b", re.IGNORECASE)


def _note_source(data: dict) -> str:
    """Cite a section the note is about: the first one from another article than the city's,
    else the first section; with no sections, Wikivoyage itself."""
    sources = [s["source"] for s in data["sections"].values()]
    city = data.get("destination_article")
    other = [s for s in sources if not city or f"/wiki/{city.replace(' ', '_')}#" not in s]
    return (other or sources or [f"Wikivoyage ({LICENSE})"])[0]


def _cites(fact: Fact, source: str) -> bool:
    """Whether the fact cites this section: its URL, whatever the model did with the rest."""
    return source.split(" ")[0] in fact.source


def section_of(data: dict, fact: Fact) -> str | None:
    """The Wikivoyage section a fact cites (Get in, Get around, Stay safe, Respect, Connect), for the page's
    tip cards; None if its source is none of the tool's sections."""
    return next((h for h, s in data.get("sections", {}).items() if _cites(fact, s["source"])), None)


def country_tag(data: dict, fact: Fact) -> str:
    """For a fact from a section the city article lacks (taken from the country article), the words
    saying it is country-wide advice; else "". Said on the fact itself, not in a separate note, so it
    can't reach the briefing without the advice it is about."""
    partial = data.get("from_country")
    if not partial:
        return ""
    sources = [data["sections"][h]["source"] for h in partial["sections"] if h in data["sections"]]
    if not any(_cites(fact, s) for s in sources):
        return ""
    return f" This is general advice for {partial['country']} as a whole, not {partial['city']} specifically."


def finish_guide(findings: GuideFindings, data: dict | None) -> GuideFindings:
    """The tool's notes (no city article, or one about another place, or Wikivoyage down) as G1,
    then the model's facts (any that restate a note or mention violent crime dropped, at most MAX_FACTS
    of them), numbered G1,
    G2, ... A fact from a section only the country article has says so itself (country_tag), and
    any HTML entity the model wrote is turned back into its character."""
    data = data or {}
    facts = [f for f in findings.facts if not is_violent(f.text)]
    if data.get("notes") or data.get("from_country"):
        facts = [f for f in facts if not _ABOUT_ARTICLES.search(f.text)]
    facts = facts[:MAX_FACTS]
    facts = [f.model_copy(update={"text": html.unescape(f.text) + country_tag(data, f), "topic": section_of(data, f),
                                  "country_wide": bool(country_tag(data, f)) or data.get("destination_article") is None})
             for f in facts]
    notes = data.get("notes") or []
    if notes:
        facts.insert(0, Fact(id="G1", text=" ".join(notes), source=_note_source(data), topic="note",
                             country_wide=data.get("destination_article") is None))
    return GuideFindings(facts=[f.model_copy(update={"id": f"G{i}"}) for i, f in enumerate(facts, 1)])


guide_agent = Agent(
    name="Guide",
    instructions="""\
You summarize the travel guide for a trip. Call get_guide_sections once.

Return 3 to 6 facts a traveler needs, never more than 6, with ids G1, G2, ... Each fact cites the
"source" of the section it came from, copied exactly. Sections can come from different articles
(Stay safe from the country article, say), so never build a source URL yourself.
If the tool gives notes (a missing article or a missing section), don't state them: code adds
them as G1, on top of your facts.
Cover getting around, arriving (Get in: how to get from the airport or station into town), and
staying safe first, then local customs and phones and Wi-Fi (Connect: SIM cards, eSIMs, free
Wi-Fi); favor what the Focus asks for. Prefer concrete facts: a transit pass and its price, an
airport train and how long it takes, a scam by name.
From Stay safe, take only practical tips a visitor acts on: scams, pickpocketing, taxi tricks,
areas to avoid at night, or the emergency number. Never violent crime (murder, assault, shootings,
terrorism, gangs) or crime statistics.
Leave out currency, cash, cards, ATMs, and tipping: another agent covers money.
State only facts in the tool's data; never add any from general knowledge.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_guide_sections],
    output_type=GuideFindings,
)


# --- The page's tip cards: Wikivoyage sections in four groups, and everything else in Other ---

GUIDE_GROUPS = {"Get in": "Arriving and getting around", "Get around": "Arriving and getting around",
                "Stay safe": "Stay safe", "Stay healthy": "Stay safe", "Respect": "Respect", "Connect": "Connect"}
GROUP_ORDER = ("Arriving and getting around", "Stay safe", "Respect", "Connect", "Other")


def guide_group(section: str | None) -> str:
    """The tip-card group for a Wikivoyage section (a fact's topic); Other for any other section."""
    return GUIDE_GROUPS.get(section or "", "Other")


def guide_groups(facts: list[Fact]) -> list[dict]:
    """The Guide's tips (not its notes about missing articles) by group, in card order, empty groups left out."""
    groups: dict[str, list[str]] = {name: [] for name in GROUP_ORDER}
    for f in facts:
        if f.topic != "note":
            groups[guide_group(f.topic)].append(f.id)
    return [{"name": name, "facts": ids} for name, ids in groups.items() if ids]
