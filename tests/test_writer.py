"""Writer: fact-ID checks, one retry, code repair, and rendering. The model is stubbed: no Gemini."""

import asyncio
from datetime import date
from types import SimpleNamespace

import writer
from schemas import Fact, TripRequest

REQ = TripRequest(destination="Munich", country="Germany", country_code="DE", start_date=date(2026, 12, 24),
                  end_date=date(2026, 12, 27), home_currency="USD", local_currency="EUR",
                  request_text="Christmas in Munich, will the Deutsches Museum be open?")
FORECAST = "Open-Meteo.com forecast (https://open-meteo.com/, CC BY 4.0)"
WV = "https://en.wikivoyage.org/wiki/Munich#Get_around (Wikivoyage, CC BY-SA 4.0)"
GROUPS = {
    "holidays": [Fact(id="H1", text="2026-12-25 is Christmas Day, a public holiday nationwide in Germany.", source="Nager.Date")],
    "weather": [Fact(id="W1", text="Highs of 2.4 to 5.1°C and 3.2 mm of rain from 2026-12-24 to 2026-12-27.", source=FORECAST)],
    "money": [Fact(id="M1", text="1 USD = 0.92 EUR on 2026-12-02.", source="Frankfurter"),
              Fact(id="M2", text="Cards are widely accepted.", source="https://en.wikivoyage.org/wiki/Germany#Buy")],
    "guide": [Fact(id="G1", text="The U-Bahn and S-Bahn cover the city.", source=WV)],
    "places": [Fact(id="P1", text="Deutsches Museum is closed on 2026-12-25 (PH off).", source="OpenStreetMap")],
}
GOOD = """## Weather

- Highs of 2.4 to 5.1°C with 3.2 mm of rain {W1}.

## Holidays and your places

- 2026-12-25 is Christmas Day {H1}. The Deutsches Museum is closed that day {P1}.

## Money

- 1 USD = 0.92 EUR {M1}.

## Getting around and local tips

- Take the U-Bahn or S-Bahn {G1}."""


def book():
    return writer.fact_book(GROUPS)


def test_good_draft_passes():
    assert writer.check(GOOD, book(), REQ) == []


def test_unknown_and_repeated_ids():
    text = GOOD.replace("{G1}", "{G7}").replace("{M1}", "{M1, W1}")
    problems = writer.check(text, book(), REQ)
    assert any("{G7} is not a fact ID" in p for p in problems)
    assert any("W1 is cited 2 times" in p for p in problems)
    assert any("G1 is missing" in p for p in problems)


def test_left_out_weather_is_a_problem():
    text = GOOD.split("## Holidays")[1]
    assert any(p.startswith("W1 is missing") for p in writer.check("## Holidays" + text, book(), REQ))


def test_typed_numbers_must_be_in_cited_facts():
    problems = writer.check(GOOD.replace("3.2 mm", "about 40 mm"), book(), REQ)
    assert any("has the number 40" in p for p in problems)
    # A rounded fact value is fine, and so are the trip's own dates and length.
    assert writer.check(GOOD.replace("2.4 to 5.1", "2 to 5"), book(), REQ) == []
    assert writer.check(GOOD + "\n\nYour 4-day trip starts 2026-12-24.", book(), REQ) == []
    uncited = writer.check(GOOD + "\n\nExpect 15 cm of snow.", book(), REQ)
    assert any("cites no fact" in p for p in uncited)


def test_square_bracket_ids_are_normalized():
    raw = GOOD.replace("{W1}.", ". [W1]")
    assert writer.check(writer.normalize(raw), book(), REQ) == []


def test_render_turns_ids_into_footnotes():
    md = writer.render(GOOD, book(), GROUPS)
    assert "{" not in md and "[W1]" not in md
    assert "rain [1]." in md
    assert "## Sources" in md and "1. " + FORECAST in md
    assert md.count("Wikivoyage, CC BY-SA") == 1


def test_render_notes_missing_findings():
    groups = dict(GROUPS, guide=None)
    text = GOOD.split("## Getting around")[0]
    md = writer.render(text, writer.fact_book(groups), groups)
    assert "No findings came back for: guide" in md


def test_repair_drops_bad_sentences_and_adds_missing_facts():
    out = writer.Briefing(markdown="")
    text = GOOD.replace("- Highs of 2.4 to 5.1°C with 3.2 mm of rain {W1}.", "- Expect 40 mm of rain {W1}.")
    text = text.replace(" The Deutsches Museum is closed that day {P1}.", "")
    fixed = writer.repair(text, book(), REQ, out)
    assert "40 mm" not in fixed
    assert out.added == ["W1", "P1"]
    assert "Deutsches Museum is closed on 2026-12-25 (PH off) {P1}." in fixed
    assert writer.check(fixed, book(), REQ) == []
    assert fixed.index("{W1}") < fixed.index("## Holidays")


def run_with(drafts, monkeypatch):
    prompts = []

    async def fake_run(agent, prompt, **kwargs):
        prompts.append(prompt)
        return SimpleNamespace(final_output=drafts[len(prompts) - 1])

    monkeypatch.setattr(writer.Runner, "run", fake_run)
    return asyncio.run(writer.write_briefing(REQ, GROUPS)), prompts


def test_no_retry_when_the_draft_passes(monkeypatch):
    out, prompts = run_with([GOOD], monkeypatch)
    assert len(prompts) == 1 and out.first_problems == []
    assert "[1]" in out.markdown


def test_one_retry_with_the_problems(monkeypatch):
    bad = GOOD.split("## Holidays")[0] + "## Money\n\n- 1 USD = 0.92 EUR {M1}.\n\n## Getting around\n\n- Trams {G1}."
    out, prompts = run_with([bad, GOOD], monkeypatch)
    assert len(prompts) == 2
    assert "H1 is missing" in prompts[1] and "P1 is missing" in prompts[1]
    assert out.final_problems == [] and out.added == []


def test_still_failing_after_retry_is_repaired(monkeypatch):
    bad = GOOD.replace("{W1}", "{W9}")
    out, prompts = run_with([bad, bad], monkeypatch)
    assert len(prompts) == 2
    assert out.final_problems and out.added == ["W1"]
    assert "{" not in out.markdown


def test_introduction_is_a_problem_and_repair_removes_it():
    text = "This trip looks great.\n\n" + GOOD
    assert any("Remove the introduction" in p for p in writer.check(text, book(), REQ))
    fixed = writer.repair(text, book(), REQ, writer.Briefing(markdown=""))
    assert fixed.startswith("## Weather")


def test_missing_section_is_made_in_order():
    text = GOOD.split("## Money")[0].strip()
    fixed = writer.repair(text, book(), REQ, writer.Briefing(markdown=""))
    assert fixed.index("## Money") < fixed.index("## Getting around")
    assert "\n\n## Money\n\n- 1 USD" in fixed


def test_abbreviations_do_not_split_sentences():
    line = "- 2026-12-26 is St. Stephen's Day {H1}. Museums close {P1}."
    assert writer.split_sentences(line) == ["- 2026-12-26 is St. Stephen's Day {H1}.", "Museums close {P1}."]


def test_g1_and_one_more_guide_fact_are_required():
    book = {
        "G1": Fact(id="G1", text="Wikivoyage's Kyoto article has no Stay safe section, so the Stay safe advice is for Japan as a whole, not Kyoto specifically.", source=WV),
        "G2": Fact(id="G2", text="Buses reach most temples.", source=WV),
    }
    assert writer.missing_ids(book, ["G2"]) == ["G1"]
    assert writer.missing_ids(book, ["G1"]) == ["G2"]  # a note alone is not a guide
    assert writer.missing_ids(book, ["G1", "G2"]) == []


def test_html_entities_are_unescaped():
    assert writer.normalize("St. Stephen&#39;s Day {H2}.") == "St. Stephen's Day {H2}."


# --- Focused questions: a short answer, no headings, facts only from the topics asked ---

SHORT = REQ.model_copy(update={"scope": "focused", "topics": ["holidays"], "request_text": "Any holidays?"})
HOLIDAY_GROUPS = {"holidays": GROUPS["holidays"], "places": GROUPS["places"]}
ANSWER = ("Yes: 2026-12-25 is Christmas Day {H1}. The Deutsches Museum is closed that day {P1}.")


def test_writer_instructions_follow_the_scope():
    assert writer.writer.instructions is writer.writer_instructions
    short = writer.writer_instructions(SimpleNamespace(context=SHORT), writer.writer)
    full = writer.writer_instructions(SimpleNamespace(context=REQ), writer.writer)
    assert "No headings" in short and "## Weather" not in short and "## Weather" in full


def test_short_answer_needs_only_the_facts_of_its_topics():
    book = writer.fact_book(HOLIDAY_GROUPS)
    assert writer.check(ANSWER, book, SHORT) == []  # no M1 or G1 needed: Money and Guide did not run
    assert writer.check("Yes, one {P1}.", book, SHORT) == []  # a short answer uses only what it needs
    assert writer.check(writer.CAN_DO, book, SHORT) == []  # an off-topic ask: no citations


def test_short_answer_has_no_headings():
    book = writer.fact_book(HOLIDAY_GROUPS)
    problems = writer.check("## Holidays and your places\n\n" + ANSWER, book, SHORT)
    assert any("Remove the heading" in p for p in problems)
    out = writer.Briefing(markdown="")
    fixed = writer.repair("## Holidays\n\nIt is Christmas Day {H1}.", book, SHORT, out)
    assert "#" not in fixed and out.added == [] and fixed == "It is Christmas Day {H1}."


def test_prompt_and_render_leave_out_topics_not_asked():
    prompt = writer.writer_prompt(SHORT, HOLIDAY_GROUPS)
    assert "Weather" not in prompt and "Money" not in prompt and "H1:" in prompt
    md = writer.render(ANSWER, writer.fact_book(HOLIDAY_GROUPS), HOLIDAY_GROUPS)
    assert "No findings came back" not in md and "Christmas Day [1]" in md


def test_groups_of_follows_the_topics():
    find = lambda *ids: SimpleNamespace(facts=[Fact(id=i, text="t", source="s") for i in ids])
    run = SimpleNamespace(request=SHORT, holiday_facts=GROUPS["holidays"], weather=find("W1"), money=None,
                          guide=None, places=find("P1"))
    assert sorted(writer.groups_of(run)) == ["holidays", "places"]
    run.request = REQ
    assert writer.groups_of(run)["money"] is None and sorted(writer.groups_of(run)) == sorted(writer.PARTS)


def test_empty_places_is_left_out_of_the_prompt():
    # Places ran and found nothing: no Places line for the Writer to echo, and no P facts required
    groups = {**GROUPS, "places": []}
    prompt = writer.writer_prompt(REQ, groups)
    assert "Places" not in prompt and "No findings." not in prompt and "H1:" in prompt
    draft = GOOD.replace(" The Deutsches Museum is closed that day {P1}.", "")
    assert writer.check(draft, writer.fact_book(groups), REQ) == []
    # A sub-agent that returned nothing still gets the "No findings." line
    assert "No findings." in writer.writer_prompt(REQ, {**GROUPS, "money": None})


def test_the_historical_note_is_left_to_the_page():
    from subagents.weather import finish_weather, WeatherAnswer
    note = "These days are historical averages, not a forecast."
    w = finish_weather(WeatherAnswer(facts=[Fact(id="W1", text="Highs of 17.2°C (63°F).", source="s"),
                                            Fact(id="W2", text=note, source="s")]),
                       {"days": [], "historical_note": note})
    assert [f.topic for f in w.facts] == [None, "note"]
    assert [f.id for f in writer.writer_facts({"weather": w.facts})["weather"]] == ["W1"]
