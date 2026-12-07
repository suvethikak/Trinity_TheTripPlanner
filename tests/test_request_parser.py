"""Parsing edge cases and the fan-out check. No network, no Gemini."""

import asyncio
from datetime import date
from types import SimpleNamespace

import app
import request_parser
from http_cache import Unavailable
from request_parser import Parsed, finalize, needs_more
from schemas import GuideFindings, MoneyFindings, ParsedRequest, PlacesFindings, TripRequest, WeatherFindings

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


# What each stub sub-agent returns: real, empty findings.
EMPTY = {"weather": WeatherFindings(days=[], facts=[]), "money": MoneyFindings(rate=None, rate_date=None, facts=[]),
         "guide": GuideFindings(facts=[]), "places": PlacesFindings(places=[], facts=[])}


def stub_pipeline(monkeypatch, lead_calls, problems=(), topics=None, written=None):
    """Parser, Lead, sub-agents, holidays, and Writer replaced by stubs. Returns the sub-agents that ran.
    topics makes the request focused on them. The Lead stub calls its tools through send(), so the
    code's refusals apply; written collects the groups each Writer call got."""
    scope = {"scope": "focused", "topics": topics} if topics else {}
    request = TripRequest(**KYOTO, start_date=date(2027, 3, 1), end_date=date(2027, 3, 5), home_currency="USD",
                          request_text="hi", **scope)
    ran = []

    async def parse_trip(form, hooks):
        return Parsed(request=None if problems else request, problems=list(problems), notes=["note"])

    async def run(agent, prompt, context=None, hooks=None, max_turns=None):
        if agent is app.lead:
            wrapper = app.RunContextWrapper(context=context)
            await asyncio.gather(*(app.send(wrapper, app.SLOTS[s], s, "focus") for s in lead_calls))
            return SimpleNamespace(raw_responses=[response(*lead_calls)])
        ran.append(agent.name.lower())
        return SimpleNamespace(final_output=EMPTY[agent.name.lower()])

    async def load_holidays(req):
        return [], []

    async def write_briefing(req, groups, hooks):
        if written is not None:
            written.append((req.scope, sorted(groups)))
        return SimpleNamespace(markdown="BRIEFING", cited="BRIEFING", first_problems=[], final_problems=[], added=[],
                               dropped=[])

    monkeypatch.setattr(app, "parse_trip", parse_trip)
    monkeypatch.setattr(app.Runner, "run", run)
    monkeypatch.setattr(app, "load_holidays", load_holidays)
    monkeypatch.setattr(app, "write_briefing", write_briefing)
    monkeypatch.setattr(app, "FINISH", {})
    return ran


def test_one_turn_fanout_runs_nothing_extra(monkeypatch, capsys):
    ran = stub_pipeline(monkeypatch, ["weather", "money", "guide", "places"])
    out, trip = asyncio.run(app.trip_briefing({}, None))
    assert sorted(ran) == ["guide", "money", "places", "weather"] and out["markdown"] == "_note_\n\nBRIEFING"
    assert trip.request.scope == "full"
    assert '"one_turn": true' in capsys.readouterr().out


def test_skipped_subagents_run_in_code(monkeypatch, capsys):
    ran = stub_pipeline(monkeypatch, ["weather", "money"])
    asyncio.run(app.trip_briefing({}, None))
    assert sorted(ran) == ["guide", "money", "places", "weather"]
    assert '"skipped": ["guide", "places"]' in capsys.readouterr().out


def test_incomplete_request_never_reaches_the_lead(monkeypatch):
    ran = stub_pipeline(monkeypatch, ["weather"], problems=["When is the trip? Give a start and an end date."])
    out, trip = asyncio.run(app.trip_briefing({}, None))
    assert ran == [] and out["markdown"].startswith("## I need a bit more") and trip is None


# --- Focused questions: scope and topics ---

def scoped(scope, topics, request="Any holidays?"):
    return finalize(ParsedRequest(**KYOTO, scope=scope, topics=topics), form(request=request), TODAY).request


def test_focused_question_keeps_its_topics_in_order():
    req = scoped("focused", ["money", "weather"], "Will it rain and do I need cash?")
    assert (req.scope, req.topics) == ("focused", ["weather", "money"])


def test_full_or_empty_scope_means_every_topic():
    assert (scoped("full", []).scope, scoped("full", []).topics) == ("full", ["weather", "holidays", "money", "guide"])
    assert scoped("focused", []).scope == "full"  # focused on nothing: brief everything
    assert scoped("focused", ["weather", "holidays", "money", "guide"]).scope == "full"
    assert scoped("focused", ["holidays"], request="").scope == "full"  # no question to focus on


def test_named_places_or_interests_mean_a_full_briefing():
    text = ("First time in Kyoto. I want to visit Fushimi Inari and Nishiki Market, and I love food. "
            "What will the weather be?")
    parsed = ParsedRequest(**KYOTO, scope="focused", topics=["weather"],
                           places=["Fushimi Inari", "Nishiki Market"], interests=["food"])
    req = finalize(parsed, form(request=text), TODAY).request
    assert (req.scope, req.topics) == ("full", ["weather", "holidays", "money", "guide"])
    only_food = ParsedRequest(**KYOTO, scope="focused", topics=["weather"], interests=["food"])
    assert finalize(only_food, form(request=text), TODAY).request.scope == "full"
    assert scoped("focused", ["holidays"]).scope == "focused"  # "Any holidays?": no places or interests


def scope_with(topics, places=(), interests=(), request="?"):
    parsed = ParsedRequest(**KYOTO, scope="focused", topics=topics, places=list(places), interests=list(interests))
    req = finalize(parsed, form(request=request), TODAY).request
    return req.scope, req.topics


def test_places_or_interests_mean_a_full_briefing():
    assert scope_with(["holidays"])[0] == "focused"
    assert scope_with(["holidays"], ["Fushimi Inari"])[0] == "full"  # a place to visit: planning a trip
    assert scope_with(["weather"], ["Fushimi Inari"])[0] == "full"
    assert scope_with(["holidays"], interests=["food"])[0] == "full"


def test_trip_request_defaults_to_a_full_briefing():
    req = TripRequest(**KYOTO, start_date=date(2027, 3, 1), end_date=date(2027, 3, 5), home_currency="USD",
                      request_text="hi")
    assert req.scope == "full" and app.wanted(req) == ["weather", "money", "guide", "places"]


def test_guide_topic_sends_places_and_holidays_send_none():
    assert app.wanted(scoped("focused", ["holidays"])) == []  # holidays come from code
    assert app.wanted(scoped("focused", ["guide", "weather"])) == ["weather", "guide", "places"]


def test_focused_run_sends_only_the_needed_subagents(monkeypatch, capsys):
    written = []
    ran = stub_pipeline(monkeypatch, ["guide", "places"], topics=["guide"], written=written)
    _, trip = asyncio.run(app.trip_briefing({}, None))
    assert sorted(ran) == ["guide", "places"] and trip.called == {"guide", "places"}
    assert written == [("focused", ["guide", "places"])]  # the Writer sees only what was asked
    assert '"skipped": []' in capsys.readouterr().out


def test_holidays_question_skips_the_lead(monkeypatch):
    ran = stub_pipeline(monkeypatch, ["weather"], topics=["holidays"])  # the Lead stub would send weather
    _, trip = asyncio.run(app.trip_briefing({}, None))
    assert ran == [] and trip.called == set()


def test_code_refuses_a_subagent_the_question_does_not_need(monkeypatch):
    ran = stub_pipeline(monkeypatch, ["weather", "money", "guide", "places"], topics=["weather"])
    _, trip = asyncio.run(app.trip_briefing({}, None))
    assert ran == ["weather"] and trip.called == {"weather"}


def test_catch_up_runs_only_the_chosen_topics(monkeypatch, capsys):
    ran = stub_pipeline(monkeypatch, ["weather"], topics=["weather", "money"])
    asyncio.run(app.trip_briefing({}, None))
    assert sorted(ran) == ["money", "weather"]
    assert '"skipped": ["money"]' in capsys.readouterr().out


def test_full_briefing_reuses_findings_and_runs_only_the_rest(monkeypatch):
    written = []
    ran = stub_pipeline(monkeypatch, ["money"], topics=["money"], written=written)
    _, trip = asyncio.run(app.trip_briefing({}, None))
    asyncio.run(app.full_briefing(trip, None))
    assert ran == ["money", "weather", "guide", "places"]  # Money ran once, in the short answer
    assert trip.request.scope == "full" and trip.called == {"weather", "money", "guide", "places"}
    assert written[-1] == ("full", ["guide", "holidays", "money", "places", "weather"])


# --- Follow-up questions about a briefed trip ---

def ask_about(monkeypatch, topics, **changes):
    """The Parser stub now reads a follow-up question as focused on these topics (none: off-topic),
    with any changes to the trip."""
    trip = dict(KYOTO, start_date=date(2027, 3, 1), end_date=date(2027, 3, 5), home_currency="USD") | changes
    asked = TripRequest(**trip, request_text="q", scope="focused" if topics else "full",
                        topics=topics or ["weather", "holidays", "money", "guide"])

    async def parse_follow_up(current, question, hooks, today):
        assert current.destination == "Kyoto"
        return Parsed(request=asked, problems=[], notes=[]), ParsedRequest(scope="focused", topics=topics)

    monkeypatch.setattr(app, "parse_follow_up", parse_follow_up)


def test_follow_up_runs_only_missing_subagents_and_writes_its_topics(monkeypatch):
    written = []
    ran = stub_pipeline(monkeypatch, ["weather"], topics=["weather"], written=written)
    _, trip = asyncio.run(app.trip_briefing({}, None))
    ask_about(monkeypatch, ["money"])
    out, kept = asyncio.run(app.follow_up(trip, "Do I need cash?", None))
    assert ran == ["weather", "money"] and kept is trip  # Weather is reused, only Money goes out
    assert written[-1] == ("focused", ["money"])  # the Writer sees only the question's topics
    assert trip.request.topics == ["weather", "money"] and trip.request.scope == "focused"
    assert out["question"] == "Do I need cash?" and out["findings"]["money"] is not None


def test_follow_up_on_known_topics_runs_no_subagents(monkeypatch):
    ran = stub_pipeline(monkeypatch, ["weather", "money", "guide", "places"])
    _, trip = asyncio.run(app.trip_briefing({}, None))
    ask_about(monkeypatch, ["money"])
    asyncio.run(app.follow_up(trip, "Do I need cash?", None))
    assert sorted(ran) == ["guide", "money", "places", "weather"]  # nothing ran twice


def test_follow_up_the_planner_cannot_answer_gets_no_facts(monkeypatch):
    written = []
    ran = stub_pipeline(monkeypatch, ["weather"], topics=["weather"], written=written)
    _, trip = asyncio.run(app.trip_briefing({}, None))
    ask_about(monkeypatch, [])  # "Book me a hotel"
    asyncio.run(app.follow_up(trip, "Book me a hotel", None))
    assert ran == ["weather"] and written[-1] == ("focused", [])


def test_follow_up_that_moves_the_dates_briefs_a_new_trip(monkeypatch):
    written = []
    ran = stub_pipeline(monkeypatch, ["weather", "money", "guide", "places"], written=written)
    _, trip = asyncio.run(app.trip_briefing({}, None))
    ask_about(monkeypatch, [], start_date=date(2027, 3, 8), end_date=date(2027, 3, 12))
    out, kept = asyncio.run(app.follow_up(trip, "What if I go a week later?", None))
    assert kept is not trip and kept.request.start_date == date(2027, 3, 8) and kept.request.scope == "full"
    assert out["retrip"] and out["findings"]["request"]["start_date"] == "2027-03-08"
    assert ran[4:] == ["weather", "places"]  # Money and Guide don't depend on the dates: reused
    assert written[-1][0] == "full" and kept.notes[0].startswith('You asked "What if I go a week later?"')


def test_follow_up_that_moves_the_dates_tells_the_page_a_new_trip_is_coming(monkeypatch):
    stub_pipeline(monkeypatch, ["weather", "money", "guide", "places"])
    _, trip = asyncio.run(app.trip_briefing({}, None))
    ask_about(monkeypatch, [], start_date=date(2027, 3, 8), end_date=date(2027, 3, 12))
    events = []
    asyncio.run(app.follow_up(trip, "A week later?", SimpleNamespace(emit=events.append, activity=lambda *a: None)))
    new = [e for e in events if e["type"] == "newtrip"]
    assert new == [{"type": "newtrip", "destination": "Kyoto", "country": "Japan", "moved": False,
                    "start_date": "2027-03-08", "end_date": "2027-03-12"}]


def test_follow_up_to_another_city_asks_first_then_reruns_the_guide(monkeypatch):
    ran = stub_pipeline(monkeypatch, ["weather", "money", "guide", "places"])
    _, trip = asyncio.run(app.trip_briefing({}, None))
    ask_about(monkeypatch, [], destination="Osaka")
    q = "What about Osaka instead?"
    out, kept = asyncio.run(app.follow_up(trip, q, None))
    assert out["confirm"] == {"destination": "Osaka", "country": "Japan"} and kept is trip and len(ran) == 4
    parsed = []

    async def no_second_parse(*args):
        parsed.append(args)
    monkeypatch.setattr(app, "parse_follow_up", no_second_parse)  # yes reuses the first reading
    _, kept = asyncio.run(app.follow_up(trip, q, None, new_trip=True))
    assert sorted(ran[4:]) == ["guide", "places", "weather"] and kept.request.destination == "Osaka"
    assert not parsed and trip.pending is None


def follow_up_parser(monkeypatch, raw):
    async def run(agent, prompt, context=None, hooks=None):
        return SimpleNamespace(final_output=raw)
    monkeypatch.setattr(request_parser.Runner, "run", run)


def test_parse_follow_up_keeps_what_the_question_does_not_change(monkeypatch):
    current = TripRequest(**KYOTO, start_date=date(2027, 3, 1), end_date=date(2027, 3, 5), home_currency="USD",
                          request_text="hi")
    follow_up_parser(monkeypatch, ParsedRequest(scope="focused", topics=["money"], request_text="cash?"))
    out, raw = asyncio.run(request_parser.parse_follow_up(current, "Do I need cash?", today=TODAY))
    r = out.request
    assert (r.destination, r.start_date, r.end_date, r.home_currency) == ("Kyoto", date(2027, 3, 1), date(2027, 3, 5), "USD")
    assert r.scope == "focused" and r.topics == ["money"] and raw.topics == ["money"]
    # a moved start keeps the trip's length
    follow_up_parser(monkeypatch, ParsedRequest(start_date=date(2027, 3, 8)))
    out, _ = asyncio.run(request_parser.parse_follow_up(current, "A week later?", today=TODAY))
    assert (out.request.start_date, out.request.end_date) == (date(2027, 3, 8), date(2027, 3, 12))


def test_ask_about_an_unknown_run_is_an_error_event():
    from fastapi.testclient import TestClient
    body = TestClient(app.app).get("/ask", params={"run_id": "nope", "question": "Do I need cash?"}).text
    assert '"type": "error"' in body and "no longer in memory" in body


def test_changed_trip_gets_a_new_run_id_and_the_old_one_stays(monkeypatch):
    # The page keeps the trip before a follow-up changed it, and may still ask about it
    import json
    from fastapi.testclient import TestClient
    old, new = SimpleNamespace(name="old"), SimpleNamespace(name="new", request=SimpleNamespace(scope="full"))

    async def follow_up(trip, question, hooks, new_trip):
        return {"question": question, "retrip": True}, new
    monkeypatch.setattr(app, "follow_up", follow_up)
    monkeypatch.setitem(app.trips, "r1", old)
    body = TestClient(app.app).get("/ask", params={"run_id": "r1", "question": "What about Osaka?"}).text
    done = [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")][-1]
    assert done["type"] == "done" and done["scope"] == "full" and done["run_id"] != "r1"
    assert app.trips["r1"] is old and app.trips[done["run_id"]] is new
    app.trips.pop(done["run_id"])


def test_lowercase_destination_is_capitalized():
    from request_parser import capitalized
    assert capitalized("madrid") == "Madrid" and capitalized("new york") == "New York"
    assert capitalized("rio de janeiro") == "Rio de Janeiro"
    assert capitalized("stratford-upon-avon") == "Stratford-upon-Avon"
    assert capitalized("McAllen") == "McAllen" and capitalized("Kyoto") == "Kyoto"  # mixed case stays
    lower = ParsedRequest(**{**KYOTO, "destination": "kyoto"})
    assert finalize(lower, form(destination="kyoto"), TODAY).request.destination == "Kyoto"


# --- Where to stay ---

def test_stay_fields_are_checked_and_kept():
    parsed = ParsedRequest(**KYOTO, guests=2, stay_budget=900, stay_needs=["Washer", "dryer", " washer "], stay_type="apartment")
    r = finalize(parsed, form(), TODAY).request
    assert (r.guests, r.stay_budget, r.stay_needs, r.stay_type) == (2, 900, ["washer", "dryer"], "apartment")
    # nonsense is dropped, not guessed
    odd = finalize(ParsedRequest(**KYOTO, guests=0, stay_budget=-5, stay_needs=["x" * 40]), form(), TODAY).request
    assert (odd.guests, odd.stay_budget, odd.stay_needs) == (None, None, [])
    assert finalize(ParsedRequest(**KYOTO), form(), TODAY).request.guests is None


def test_follow_up_keeps_stay_fields_unless_the_question_changes_them(monkeypatch):
    current = TripRequest(**KYOTO, start_date=date(2027, 3, 1), end_date=date(2027, 3, 5), home_currency="USD",
                          request_text="hi", guests=2, stay_budget=900, stay_needs=["washer"])
    follow_up_parser(monkeypatch, ParsedRequest(scope="focused", topics=["money"]))
    out, _ = asyncio.run(request_parser.parse_follow_up(current, "Do I need cash?", today=TODAY))
    assert (out.request.guests, out.request.stay_budget, out.request.stay_needs) == (2, 900, ["washer"])
    follow_up_parser(monkeypatch, ParsedRequest(scope="focused", topics=["guide"], guests=3))
    out, _ = asyncio.run(request_parser.parse_follow_up(current, "What about 3 people?", today=TODAY))
    assert (out.request.guests, out.request.stay_budget) == (3, 900)
