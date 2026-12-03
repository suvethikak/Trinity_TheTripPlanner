"""Parsing edge cases and the fan-out check. No network, no Gemini."""

import asyncio
from datetime import date
from types import SimpleNamespace

import app
import request_parser
from http_cache import Unavailable
from request_parser import Parsed, finalize, needs_more
from schemas import ParsedRequest, TripRequest

TODAY = date(2026, 12, 3)
KYOTO = dict(destination="Kyoto", country="Japan", country_code="JP", local_currency="JPY")


def form(**kw):
    base = {"destination": "Kyoto", "start_date": date(2027, 3, 1), "end_date": date(2027, 3, 5),
            "home_currency": "USD", "request": "temples"}
    return {**base, **kw}


def test_complete_form_builds_a_request():
    out = finalize(ParsedRequest(**KYOTO), form(), TODAY)
    assert out.problems == [] and out.notes == []
    assert out.request.start_date == date(2027, 3, 1) and out.request.home_currency == "USD"


def test_form_wins_over_the_models_dates():
    parsed = ParsedRequest(**KYOTO, start_date=date(2027, 4, 1), end_date=date(2027, 4, 2))
    assert finalize(parsed, form(), TODAY).request.end_date == date(2027, 3, 5)


def test_dates_from_the_request_text_when_the_form_has_none():
    parsed = ParsedRequest(**KYOTO, start_date=date(2027, 5, 4), trip_days=5)
    out = finalize(parsed, form(start_date=None, end_date=None), TODAY)
    assert (out.request.start_date, out.request.end_date) == (date(2027, 5, 4), date(2027, 5, 8))


def test_missing_dates_ask_instead_of_guessing():
    out = finalize(ParsedRequest(**KYOTO), form(start_date=None, end_date=None), TODAY)
    assert out.request is None and out.problems == ["When is the trip? Give a start and an end date."]
    only_start = finalize(ParsedRequest(**KYOTO), form(end_date=None), TODAY)
    assert "When does the trip end?" in only_start.problems[0]


def test_bad_dates():
    backwards = finalize(ParsedRequest(**KYOTO), form(start_date=date(2027, 3, 5), end_date=date(2027, 3, 1)), TODAY)
    assert "before the start date" in backwards.problems[0]
    past = finalize(ParsedRequest(**KYOTO), form(start_date=date(2026, 11, 1), end_date=date(2026, 11, 3)), TODAY)
    assert "has passed" in past.problems[0]
    long = finalize(ParsedRequest(**KYOTO), form(end_date=date(2027, 5, 1)), TODAY)
    assert "at most 30" in long.problems[0]


def test_no_destination_or_no_country():
    nowhere = finalize(ParsedRequest(), form(destination=""), TODAY)
    assert nowhere.problems[0] == "Where are you going? Name a city or region."
    unsure = finalize(ParsedRequest(destination="Springfield"), form(destination="Springfield"), TODAY)
    assert "Which country is Springfield in?" in unsure.problems[0]


def test_missing_or_bad_home_currency_defaults_to_usd_with_a_note():
    out = finalize(ParsedRequest(**KYOTO), form(home_currency=""), TODAY)
    assert out.request.home_currency == "USD" and "No home currency was given" in out.notes[0]
    implied = finalize(ParsedRequest(**KYOTO, home_currency="gbp"), form(home_currency=""), TODAY)
    assert implied.request.home_currency == "GBP" and implied.notes == []
    junk = finalize(ParsedRequest(**KYOTO), form(home_currency="DOLLARS"), TODAY)
    assert junk.request.home_currency == "USD" and "'DOLLARS' is not a currency code" in junk.notes[0]


def test_destination_from_the_model_splits_off_the_country():
    out = finalize(ParsedRequest(**KYOTO), form(destination="Kyoto, Japan"), TODAY)
    assert out.request.destination == "Kyoto"


def geocoder(result):
    async def geocode(name, code):
        if isinstance(result, Exception):
            raise result
        return result
    return geocode


def test_unknown_city_stops_the_run(monkeypatch):
    monkeypatch.setattr(request_parser, "geocode", geocoder(None))
    out = asyncio.run(request_parser.check_destination(finalize(ParsedRequest(**KYOTO), form(), TODAY)))
    assert out.request is None and "could not find Kyoto in Japan" in out.problems[0]


def test_geocoder_down_does_not_stop_the_run(monkeypatch):
    monkeypatch.setattr(request_parser, "geocode", geocoder(Unavailable("503")))
    out = asyncio.run(request_parser.check_destination(finalize(ParsedRequest(**KYOTO), form(), TODAY)))
    assert out.request is not None


def test_parser_instructions_carry_today():
    text = request_parser.parser_instructions(SimpleNamespace(context=TODAY), request_parser.parser)
    assert "Today is 2026-12-03 (Thursday)" in text


def test_needs_more_lists_every_problem():
    assert needs_more(["A?", "B?"]).endswith("- A?\n- B?")


# --- The Lead's fan-out, checked in code ---

def response(*names):
    return SimpleNamespace(output=[SimpleNamespace(type="function_call", name=n) for n in names])


def test_fanout_turns_reads_each_lead_turn():
    raws = [response("weather", "money", "guide", "places"), SimpleNamespace(output=[SimpleNamespace(type="message")])]
    assert app.fanout_turns(raws) == [["weather", "money", "guide", "places"], []]


def stub_pipeline(monkeypatch, lead_calls, problems=()):
    """Parser, Lead, sub-agents, holidays, and Writer replaced by stubs. Returns the sub-agents that ran."""
    request = TripRequest(**KYOTO, start_date=date(2027, 3, 1), end_date=date(2027, 3, 5), home_currency="USD",
                          request_text="hi")
    ran = []

    async def parse_trip(form, hooks):
        return Parsed(request=None if problems else request, problems=list(problems), notes=["note"])

    async def run(agent, prompt, context=None, hooks=None, max_turns=None):
        if agent is app.lead:
            for slot in lead_calls:
                context.called.add(slot)
                ran.append(slot)
            return SimpleNamespace(raw_responses=[response(*lead_calls)])
        ran.append(agent.name.lower())
        return SimpleNamespace(final_output=SimpleNamespace(model_dump_json=lambda: "{}", facts=[]))

    async def load_holidays(req):
        return [], []

    async def write_briefing(req, groups, hooks):
        return SimpleNamespace(markdown="BRIEFING", first_problems=[], final_problems=[], added=[], dropped=[])

    monkeypatch.setattr(app, "parse_trip", parse_trip)
    monkeypatch.setattr(app.Runner, "run", run)
    monkeypatch.setattr(app, "load_holidays", load_holidays)
    monkeypatch.setattr(app, "write_briefing", write_briefing)
    return ran


def test_one_turn_fanout_runs_nothing_extra(monkeypatch, capsys):
    ran = stub_pipeline(monkeypatch, ["weather", "money", "guide", "places"])
    out = asyncio.run(app.trip_briefing({}, None))
    assert sorted(ran) == ["guide", "money", "places", "weather"] and out == "_note_\n\nBRIEFING"
    assert '"one_turn": true' in capsys.readouterr().out


def test_skipped_subagents_run_in_code(monkeypatch, capsys):
    ran = stub_pipeline(monkeypatch, ["weather", "money"])
    asyncio.run(app.trip_briefing({}, None))
    assert sorted(ran) == ["guide", "money", "places", "weather"]
    assert '"skipped": ["guide", "places"]' in capsys.readouterr().out


def test_incomplete_request_never_reaches_the_lead(monkeypatch):
    ran = stub_pipeline(monkeypatch, ["weather"], problems=["When is the trip? Give a start and an end date."])
    out = asyncio.run(app.trip_briefing({}, None))
    assert ran == [] and out.startswith("## I need a bit more")
