"""Guide data: Wikivoyage city sections with a country fallback. No network, no Gemini."""

import asyncio
from datetime import date

import wikivoyage
from http_cache import NotFound, Unavailable
from schemas import TripRequest
from subagents import guide

CITY = (
    "Kyoto is a city in Japan.\n== Get around ==\nBuses.\n=== By subway ===\nTwo lines.\n"
    "=== By bicycle ===\nRent one.\n== Buy ==\n=== Money ===\nATMs.\n== Eat ==\nTofu.\n== Get in ==\nTrain from KIX.\n"
)
COUNTRY = ("== Get around ==\nTrains.\n== Stay safe ==\nVery safe.\n== Respect ==\nBow.\n"
           "== Connect ==\nBuy a SIM at the airport.\n")


def wikivoyage_api(articles: dict):
    """Fake MediaWiki API: articles maps title to plain text; other titles are missing."""
    seen = []

    async def get_json(url, params=None):
        title = params["titles"]
        seen.append(title)
        if title not in articles:
            return {"query": {"pages": [{"title": title, "missing": True}]}}
        return {"query": {"pages": [{"title": title, "extract": articles[title]}]}}

    get_json.seen = seen
    return get_json


def run(coro):
    return asyncio.run(coro)


def test_city_sections_with_country_fallback(monkeypatch):
    api = wikivoyage_api({"Kyoto": CITY, "Japan": COUNTRY})
    monkeypatch.setattr(wikivoyage, "get_json", api)
    r = run(guide.fetch_guide_sections("Kyoto", "Japan"))
    assert list(r["sections"]) == ["Get in", "Get around", "Stay safe", "Respect"]
    assert r["sections"]["Get around"]["text"].startswith("Buses.")
    assert r["sections"]["Get around"]["source"].startswith("https://en.wikivoyage.org/wiki/Kyoto#Get_around")
    assert r["sections"]["Stay safe"] == {
        "text": "Very safe.",
        "source": "https://en.wikivoyage.org/wiki/Japan#Stay_safe (Wikivoyage, CC BY-SA 4.0)",
    }
    assert r["notes"] == []
    assert r["from_country"] == {"city": "Kyoto", "country": "Japan", "sections": ["Stay safe", "Respect"]}
    assert "SIM" not in str(r["sections"])  # Connect is not read
    assert "ATMs" not in str(r["sections"])  # Buy is never read: Money covers it
    assert "Tofu" not in str(r["sections"])  # nor Eat


def test_no_country_fetch_when_city_has_everything(monkeypatch):
    full = ("Paris, France.\n== Get in ==\ne\n== Get around ==\na\n== Stay safe ==\nc\n== Respect ==\nd\n"
            "== Connect ==\nf\n")
    api = wikivoyage_api({"Paris": full})
    monkeypatch.setattr(wikivoyage, "get_json", api)
    r = run(guide.fetch_guide_sections("Paris", "France"))
    assert api.seen == ["Paris"] and r["notes"] == []


def test_missing_city_uses_country(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api({"Japan": COUNTRY}))
    r = run(guide.fetch_guide_sections("Nowhereville", "Japan"))
    assert r["destination_article"] is None
    assert r["notes"][0] == ("Wikivoyage has no article named Nowhereville, so this guide is general advice for "
                             "Japan as a whole, not Nowhereville specifically.")
    assert r["sections"]["Get around"]["source"].startswith("https://en.wikivoyage.org/wiki/Japan#")
    assert "no Get in section" in r["notes"][-1]


def test_city_article_about_another_country_is_not_used(monkeypatch):
    uk = "Cambridge is a university city in England.\n== Get around ==\nPunts.\n"
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api({"Cambridge": uk, "United States": COUNTRY}))
    r = run(guide.fetch_guide_sections("Cambridge", "United States"))
    assert r["sections"]["Get around"]["text"] == "Trains."
    assert "does not mention United States" in r["notes"][0]
    assert "general advice for United States as a whole, not Cambridge specifically" in r["notes"][0]


def test_destination_is_the_country(monkeypatch):
    api = wikivoyage_api({"Japan": COUNTRY})
    monkeypatch.setattr(wikivoyage, "get_json", api)
    r = run(guide.fetch_guide_sections("Japan", "Japan"))
    assert api.seen == ["Japan"] and "Stay safe" in r["sections"]


def test_api_error_counts_as_missing(monkeypatch):
    async def fail(url, params=None):
        raise NotFound("429")

    monkeypatch.setattr(wikivoyage, "get_json", fail)
    r = run(guide.fetch_guide_sections("Kyoto", "Japan"))
    assert r["sections"] == {} and "no Get in, Get around, Stay safe, Respect section" in r["notes"][-1]


def test_rate_limit_is_not_reported_as_a_missing_article(monkeypatch):
    async def busy(url, params=None):
        raise Unavailable("429")

    monkeypatch.setattr(wikivoyage, "get_json", busy)
    r = run(guide.fetch_guide_sections("Kyoto", "Japan"))
    assert r["sections"] == {} and r["notes"] == [
        "Wikivoyage could not be reached (rate limited or down), so there is no guide for this trip."]


def test_skim_keeps_every_subsection_within_budget():
    section = "Intro.\n" + "".join(f"=== By mode{i} ===\n{'x' * 5000}\n" for i in range(4))
    text = guide.skim(section)
    assert len(text) <= guide.MAX_SECTION_CHARS
    assert text.startswith("Intro.") and all(f"By mode{i}:" in text for i in range(4))


def test_skim_section_without_subsections_keeps_full_budget():
    assert len(guide.skim("y" * 5000)) == guide.MAX_SECTION_CHARS


def test_skim_short_section_unchanged():
    assert guide.skim("Walk.\n=== By bus ===\nCheap.") == "Walk.\n\nBy bus: Cheap."


def test_gather_uses_destination_and_country(monkeypatch):
    seen = []

    async def fake(destination, country):
        seen.append((destination, country))
        return {}

    monkeypatch.setattr(guide, "fetch_guide_sections", fake)
    day = date(2026, 12, 3)
    request = TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=day,
                          end_date=day, home_currency="USD", local_currency="JPY", request_text="hi")
    run(guide.gather_guide(request))
    assert seen == [("Kyoto", "Japan")]


def _facts(*texts, source="https://en.wikivoyage.org/wiki/Kyoto#Get_around (Wikivoyage, CC BY-SA 4.0)"):
    from schemas import Fact, GuideFindings

    return GuideFindings(facts=[Fact(id=f"G{i}", text=t, source=source) for i, t in enumerate(texts, 1)])


KYOTO_DATA = {
    "destination_article": "Kyoto",
    "sections": {
        "Get around": {"text": "Buses.", "source": "https://en.wikivoyage.org/wiki/Kyoto#Get_around (Wikivoyage, CC BY-SA 4.0)"},
        "Stay safe": {"text": "Very safe.", "source": "https://en.wikivoyage.org/wiki/Japan#Stay_safe (Wikivoyage, CC BY-SA 4.0)"},
    },
    "notes": [],
    "from_country": {"city": "Kyoto", "country": "Japan", "sections": ["Stay safe", "Respect"]},
}
TAG = " This is general advice for Japan as a whole, not Kyoto specifically."
SAFE = KYOTO_DATA["sections"]["Stay safe"]["source"]




def test_finish_without_notes_only_caps_and_renumbers():
    data = dict(KYOTO_DATA, from_country=None)
    out = guide.finish_guide(_facts("A", "B", "C", "D", "E", "F", "G"), data)
    assert [(f.id, f.text) for f in out.facts] == [(f"G{i}", t) for i, t in enumerate("ABCDEF", 1)]


def test_finish_when_wikivoyage_was_unreachable():
    data = {"destination_article": None, "sections": {}, "notes": ["Wikivoyage could not be reached."]}
    out = guide.finish_guide(_facts(), data)
    assert [(f.id, f.text) for f in out.facts] == [("G1", "Wikivoyage could not be reached.")]
    assert out.facts[0].source == "Wikivoyage (CC BY-SA 4.0)"


def test_tool_keeps_its_data_on_the_run(monkeypatch):
    from types import SimpleNamespace

    async def fake(request):
        return KYOTO_DATA

    monkeypatch.setattr(guide, "gather_guide", fake)
    from agents.tool_context import ToolContext

    run = SimpleNamespace(request=None)
    ctx = ToolContext(context=run, tool_name="get_guide_sections", tool_call_id="c1", tool_arguments="{}")
    out = asyncio.run(guide.get_guide_sections.on_invoke_tool(ctx, "{}"))
    assert run.tool_data["guide"] is KYOTO_DATA and '"Kyoto"' in out


def test_finish_turns_html_entities_back_into_characters():
    out = guide.finish_guide(_facts("At Sacr&#233;-C&#339;ur, watch for string muggers."), dict(KYOTO_DATA, from_country=None))
    assert out.facts[0].text == "At Sacré-Cœur, watch for string muggers."


def test_tool_sends_real_characters(monkeypatch):
    from types import SimpleNamespace

    from agents.tool_context import ToolContext

    async def fake(request):
        return {"destination_article": "Paris", "sections": {"Eat": {"text": "Crêpes à Montréal", "source": "s"}}, "notes": []}

    monkeypatch.setattr(guide, "gather_guide", fake)
    ctx = ToolContext(context=SimpleNamespace(request=None), tool_name="get_guide_sections", tool_call_id="c1", tool_arguments="{}")
    out = asyncio.run(guide.get_guide_sections.on_invoke_tool(ctx, "{}"))
    assert "Crêpes à Montréal" in out


def test_one_missing_city_section_is_named_alone(monkeypatch):
    city = ("Kyoto is a city in Japan.\n== Get in ==\nTrain.\n== Get around ==\nBuses.\n== Respect ==\nBow.\n"
            "== Connect ==\nWi-Fi.\n")
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api({"Kyoto": city, "Japan": COUNTRY}))
    r = run(guide.fetch_guide_sections("Kyoto", "Japan"))
    assert r["from_country"]["sections"] == ["Stay safe"]


def test_names():
    assert guide._names(["A"], "or") == "A"
    assert guide._names(["A", "B"], "and") == "A and B"
    assert guide._names(["A", "B", "C"], "or") == "A, B or C"


def test_a_fact_from_a_country_section_says_so_itself():
    facts = _facts("Take the bus.", "Try tofu.")
    facts.facts.insert(1, facts.facts[0].model_copy(update={"text": "Pickpockets are rare.", "source": SAFE}))
    out = guide.finish_guide(facts, KYOTO_DATA)
    assert [(f.id, f.text) for f in out.facts] == [
        ("G1", "Take the bus."), ("G2", "Pickpockets are rare." + TAG), ("G3", "Try tofu.")]


def test_no_separate_note_for_sections_from_the_country_article():
    out = guide.finish_guide(_facts("Take the bus.", "Try tofu.", "Walk."), KYOTO_DATA)
    assert [f.text for f in out.facts] == ["Take the bus.", "Try tofu.", "Walk."]


def test_whole_guide_note_is_g1_and_a_restated_note_is_dropped():
    data = {"destination_article": None, "from_country": None,
            "sections": {"Get around": {"text": "Trains.", "source": "https://en.wikivoyage.org/wiki/Japan#Get_around (Wikivoyage, CC BY-SA 4.0)"}},
            "notes": ["Wikivoyage has no article named Nowhereville, so this guide is general advice for Japan as a whole, not Nowhereville specifically."]}
    out = guide.finish_guide(_facts("Wikivoyage has no Nowhereville article.", "A", "B", "C", "D", "E", "F", "G"), data)
    assert [f.text for f in out.facts] == [data["notes"][0], "A", "B", "C", "D", "E", "F"]
    assert out.facts[0].source == data["sections"]["Get around"]["source"]


def test_finish_fills_section_and_country_wide():
    facts = _facts("Take the bus.")
    facts.facts.append(facts.facts[0].model_copy(update={"text": "Pickpockets are rare.", "source": SAFE}))
    out = guide.finish_guide(facts, KYOTO_DATA)
    assert [(f.topic, f.country_wide) for f in out.facts] == [("Get around", False), ("Stay safe", True)]


def test_whole_guide_from_the_country_is_all_country_wide():
    data = {"destination_article": None, "from_country": None,
            "sections": {"Get around": {"text": "Trains.", "source": "https://en.wikivoyage.org/wiki/Japan#Get_around (Wikivoyage, CC BY-SA 4.0)"}},
            "notes": ["Wikivoyage has no article named X, so this guide is general advice for Japan as a whole, not X specifically."]}
    out = guide.finish_guide(_facts("Trains run often.", source=data["sections"]["Get around"]["source"]), data)
    assert [(f.topic, f.country_wide) for f in out.facts] == [("note", True), ("Get around", True)]


def test_section_and_tag_match_by_url_when_the_model_trims_the_source():
    trimmed = SAFE.split(" ")[0]  # the model dropped " (Wikivoyage, CC BY-SA 4.0)"
    out = guide.finish_guide(_facts("Pickpockets are rare.", source=trimmed), KYOTO_DATA)
    assert out.facts[0].topic == "Stay safe" and out.facts[0].country_wide and out.facts[0].text.endswith(TAG)


def test_skim_cuts_at_a_sentence_end_not_mid_word():
    body = "Buses are cheap. " * 40 + "Taxis are everywhere but some drivers are slow."
    text = guide.skim(f"Intro.\n=== By bus ===\n{body}\n" + "".join(f"=== By mode{i} ===\n{body}\n" for i in range(5)))
    for part in text.split("\n\n")[1:]:
        assert part.endswith("."), part[-40:]  # every subsection ends on a full sentence
    assert len(text) <= guide.MAX_SECTION_CHARS


def test_clip_without_a_sentence_end_cuts_at_a_word():
    assert guide.clip("word " * 100, 23) == "word word word word…"
    assert guide.clip("Short.", 100) == "Short."


# --- Safety: practical tips only, never violent crime ---

def test_drop_violent_keeps_practical_tips():
    text = ("Pickpockets work the metro. There were two murders near the station last year. Use licensed taxis.\n"
            "=== Scams ===\nWatch for the string scam.\nArmed robbery is rare.")
    assert guide.drop_violent(text) == ("Pickpockets work the metro. Use licensed taxis.\n"
                                        "=== Scams ===\nWatch for the string scam.")


def test_violent_words_and_innocent_ones():
    for bad in ("Gang violence is rising.", "A tourist was stabbed.", "Terrorist attacks have happened.",
                "Shootings occur at night.", "Sexual assault is reported.", "Kidnappings for ransom."):
        assert guide.is_violent(bad), bad
    for ok in ("Use the gangway to board.", "Grapes are cheap.", "Photo shoots need a permit.",
               "Taxi drivers may overcharge.", "Watch for pickpockets.", "Stable prices."):
        assert not guide.is_violent(ok), ok


def test_violent_sentences_never_reach_the_model(monkeypatch):
    city = ("Lima is the capital of Peru.\n== Stay safe ==\nExpress kidnappings happen in taxis. "
            "Only take taxis booked by app.\n")
    monkeypatch.setattr(wikivoyage, "get_json", wikivoyage_api({"Lima": city, "Peru": COUNTRY}))
    r = run(guide.fetch_guide_sections("Lima", "Peru"))
    assert r["sections"]["Stay safe"]["text"] == "Only take taxis booked by app."


def test_finish_drops_a_violent_fact_the_model_wrote():
    out = guide.finish_guide(_facts("Take the bus.", "Murders are rare in the center.", "Bow."), dict(KYOTO_DATA, from_country=None))
    assert [(f.id, f.text) for f in out.facts] == [("G1", "Take the bus."), ("G2", "Bow.")]
