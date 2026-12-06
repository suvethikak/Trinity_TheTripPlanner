"""Places (things to do) with Geoapify, with no network and no model calls: Geoapify, Wikidata, and
Nominatim answer from a fake get_json, and the agent runs on a scripted fake model."""

import asyncio
import json
import os
import unittest
from dataclasses import dataclass, field
from datetime import date
from unittest import mock

from agents import Model, ModelResponse, Runner, Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

import geoapify
import holidays
import place_extraction
from http_cache import Unavailable
from saved_posts import SavedPost
from schemas import Holiday, PlacesFindings, TripRequest
from subagents.places import Lookups, _pick_saved, places_agent

KYOTO = [{"lat": "35.01", "lon": "135.77", "address": {"state": "Kyoto Prefecture", "ISO3166-2-lvl4": "JP-26"}}]


def place(name, categories, place_id, distance=100, wikidata=None, **props):
    raw = {"wikidata": wikidata} if wikidata else {}
    return {"name": name, "categories": categories, "place_id": place_id, "distance": distance, "lat": 35.0, "lon": 135.7,
            "suburb": "Nakagyo Ward", "formatted": f"{name}, Kyoto, Japan", "datasource": {"raw": raw}, **props}


SHRINE = place("Fushimi Inari Taisha", ["tourism.sights.place_of_worship.shrine", "religion.place_of_worship.shinto"], "g1",
               wikidata="Q1", suburb="Fushimi Ward")
RAMEN = place("Menya Inoichi", ["catering.restaurant.ramen", "catering.restaurant"], "g2", distance=300)
RAMEN_FAR = place("Ramen Far", ["catering.restaurant.ramen"], "g3", distance=900)
MUSEUM = place("Kyoto National Museum", ["entertainment.museum"], "g4", distance=2000, wikidata="Q2")
CASTLE = place("Nijo Castle", ["tourism.sights.castle"], "g5", distance=500)
WIKIDATA = {"Q1": "Shinto shrine in Fushimi-ku, Kyoto, Japan", "Q2": "national museum in Kyoto, Japan"}


class GeoapifyCase(unittest.TestCase):
    """A fake get_json for Geoapify, Wikidata, and Nominatim. self.calls records (url, params)."""

    def setUp(self):
        self.calls, self.down = [], False
        self.named = {"Fushimi Inari Taisha": {**SHRINE, "result_type": "amenity"},
                      "Nishiki": {"name": "Nishiki", "result_type": "street"}}  # a street is not a place to visit

        async def get_json(url, params=None):
            self.calls.append((url, params))
            if url == holidays.NOMINATIM:
                return KYOTO
            if url == geoapify.WIKIDATA_URL:
                return {"entities": {q: {"descriptions": {"en": {"value": WIKIDATA[q]}}} for q in params["ids"].split("|")}}
            if self.down:
                raise Unavailable("503 from geoapify")
            if url == geoapify.PLACES_URL:
                by_category = {"catering.restaurant.ramen": [RAMEN_FAR, RAMEN, {"categories": ["catering"]}],  # unnamed: dropped
                               geoapify.TOP_SIGHT_CATEGORIES: [CASTLE, MUSEUM]}
                return {"features": [{"properties": p} for p in by_category.get(params["categories"], [])]}
            if url == geoapify.GEOCODE_URL:
                hit = self.named.get(params["text"])
                return {"results": [hit] if hit else []}
            raise AssertionError(url)

        for p in (mock.patch.object(geoapify, "get_json", get_json), mock.patch.object(holidays, "get_json", get_json),
                  mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": "test-key"})):
            p.start()
            self.addCleanup(p.stop)

    def geoapify_calls(self):
        return [(u, p) for u, p in self.calls if u in (geoapify.PLACES_URL, geoapify.GEOCODE_URL)]


def call(name: str, args: dict, n: int) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(type="function_call", id=f"fc{n}", call_id=f"c{n}", name=name, arguments=json.dumps(args))


def message(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(id="m1", type="message", role="assistant", status="completed",
                                 content=[ResponseOutputText(type="output_text", text=text, annotations=[])])


class ScriptedModel(Model):
    """Answers each turn with the next list of outputs. Records what the agent sent it."""

    def __init__(self, turns):
        self.turns, self.settings, self.inputs = list(turns), [], []

    async def get_response(self, system_instructions, input, model_settings, *args, **kwargs):
        self.settings.append(model_settings)
        self.inputs.append(input)
        return ModelResponse(output=self.turns.pop(0), usage=Usage(), response_id=None)

    def stream_response(self, *args, **kwargs):
        raise NotImplementedError


@dataclass
class FakeRun:
    request: TripRequest
    holidays: list[Holiday] = field(default_factory=list)
    places: PlacesFindings | None = None
    saves: list[SavedPost] = field(default_factory=list)
    lookups: Lookups = field(default_factory=Lookups)


def trip(**kw):
    return TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=date(2026, 12, 13),
                       end_date=date(2026, 12, 16), home_currency="USD", local_currency="JPY", request_text="Kyoto", **kw)


def run_places(turns, run):
    asyncio.run(Runner.run(places_agent.clone(model=ScriptedModel(turns)), "Trip: ...", context=run, max_turns=6))
    return run.places


class PlacesAgentTest(GeoapifyCase):
    def test_named_places_and_interests_with_descriptions(self):
        run = FakeRun(request=trip(places=["Fushimi Inari", "Nishiki"], interests=["ramen"]))
        out = run_places([[call("find_places", {"names": ["the Fushimi Inari Taisha", "Nishiki"]}, 1),
                           call("find_by_interest", {"interest": "ramen", "category": "restaurant", "cuisine": "Ramen"}, 2)],
                          [call("finish", {}, 3)]], run)
        self.assertEqual([(p.name, p.type, p.description, p.why) for p in out.places], [
            ("Fushimi Inari Taisha", "shrine", "Shinto shrine in Fushimi-ku, Kyoto, Japan", "You named it"),  # Wikidata's line
            ("Menya Inoichi", "ramen restaurant", "Ramen restaurant in Nakagyo Ward", 'Matches "ramen"'),  # nearest first
            ("Ramen Far", "ramen restaurant", "Ramen restaurant in Nakagyo Ward", 'Matches "ramen"'),
        ])
        searched = [p for u, p in self.geoapify_calls() if u == geoapify.PLACES_URL][0]
        self.assertEqual((searched["categories"], searched["filter"], searched["apiKey"]),
                         ("catering.restaurant.ramen", "circle:135.77,35.01,5000", "test-key"))
        self.assertEqual([(f.id, f.text) for f in out.facts], [
            ("P1", "Nishiki was not found near Kyoto."),
            ("P2", "Fushimi Inari Taisha: Shinto shrine in Fushimi-ku, Kyoto, Japan."),
            ("P3", 'Menya Inoichi: Ramen restaurant in Nakagyo Ward. Matches "ramen".'),
            ("P4", 'Ramen Far: Ramen restaurant in Nakagyo Ward. Matches "ramen".'),
        ])
        self.assertEqual(places_agent.model_settings.tool_choice, "required")

    def test_top_sights_with_wikidata_first(self):
        out = run_places([[call("find_top_sights", {}, 1)], [call("finish", {}, 2)]], FakeRun(request=trip()))
        self.assertEqual([(p.name, p.why, p.description) for p in out.places], [
            ("Kyoto National Museum", "A well-known sight", "National museum in Kyoto, Japan"),
            ("Nijo Castle", "A well-known sight", "Castle in Nakagyo Ward"),
        ])

    def test_unknown_category_is_refused(self):
        out = run_places([[call("find_by_interest", {"interest": "nightlife", "category": "clubs"}, 1)], [call("finish", {}, 2)]],
                         FakeRun(request=trip()))
        self.assertEqual((out.places, self.geoapify_calls()), ([], []))

    def test_no_key_says_so_once(self):
        with mock.patch.dict(os.environ, {"GEOAPIFY_API_KEY": ""}):
            out = run_places([[call("find_top_sights", {}, 1), call("find_by_interest", {"interest": "parks", "category": "park"}, 2)],
                              [call("finish", {}, 3)]], FakeRun(request=trip()))
        self.assertEqual([f.text for f in out.facts], ["Geoapify could not be reached, so some places could not be looked up."])
        self.assertEqual(self.geoapify_calls(), [])


class SavedPlacesTest(GeoapifyCase):
    def saved_run(self):
        return FakeRun(request=trip(), saves=[
            SavedPost(platform="tiktok", post_id="v1", link="https://www.tiktokv.com/share/video/v1/", caption="Fushimi Inari at dawn #kyoto"),
            SavedPost(platform="instagram", post_id="ig1", link="https://www.instagram.com/p/ig1/", caption="Kyoto cafe hopping: Nowhere Cafe"),
            SavedPost(platform="instagram", post_id="ig2", link="https://www.instagram.com/p/ig2/", caption="Paris bakeries"),
        ])

    def extract(self, run):
        extraction = ScriptedModel([[message(json.dumps({"places": [
            {"post_id": "v1", "name": "Fushimi Inari Taisha", "type": "shrine", "confidence": "high"},
            {"post_id": "v1", "name": "Secret Spot", "type": "cafe", "confidence": "low"},  # dropped: a guess
            {"post_id": "ig1", "name": "Nowhere Cafe", "type": "cafe", "confidence": "medium"},
        ]}))]])
        with mock.patch.object(place_extraction, "extractor", place_extraction.extractor.clone(model=extraction)):
            out = run_places([[call("find_saved_places", {}, 1)], [call("finish", {}, 2)]], run)
        sent = json.dumps(extraction.inputs[0], ensure_ascii=False)
        self.assertNotIn("Paris bakeries", sent)  # only captions that mention the destination
        return out

    def test_saved_posts_become_places_with_links(self):
        out = self.extract(self.saved_run())
        self.assertEqual([(p.name, p.source, p.tiktok_url) for p in out.places],
                         [("Fushimi Inari Taisha", "tiktok", "https://www.tiktokv.com/share/video/v1/")])
        self.assertEqual([(f.text, f.source) for f in out.facts], [
            ("Nowhere Cafe, from a saved Instagram post, was not found near Kyoto.", "https://www.instagram.com/p/ig1/"),
            ("Fushimi Inari Taisha: Shinto shrine in Fushimi-ku, Kyoto, Japan. From the traveler's saved TikTok post.",
             "https://www.tiktokv.com/share/video/v1/"),
        ])

    def test_saved_places_are_kept_when_geoapify_is_down(self):
        self.down = True
        out = self.extract(self.saved_run())
        self.assertEqual([(p.name, p.place_id, p.instagram_url) for p in out.places],
                         [("Fushimi Inari Taisha", None, None), ("Nowhere Cafe", None, "https://www.instagram.com/p/ig1/")])
        self.assertEqual(out.facts[0].text, "Fushimi Inari Taisha (shrine) could not be looked up: Geoapify could not be reached. "
                                            "From the traveler's saved TikTok post.")

    def test_no_saves_makes_no_calls(self):
        out = run_places([[call("find_saved_places", {}, 1)], [call("finish", {}, 2)]], FakeRun(request=trip()))
        self.assertEqual((out.places, self.calls), ([], []))


class DescribeTest(unittest.TestCase):
    def test_kind_of(self):
        cases = {
            ("catering.restaurant.ramen", "catering.restaurant"): "ramen restaurant",
            ("catering.cafe.coffee", "catering.cafe"): "cafe",
            ("religion.place_of_worship.buddhism", "building"): "Buddhist temple",
            ("tourism.sights.place_of_worship.temple", "religion.place_of_worship.buddhism"): "temple",
            ("tourism.sights.ruines",): "ruins",
            ("building", "wheelchair.yes"): "place",
        }
        for cats, kind in cases.items():
            with self.subTest(cats=cats):
                self.assertEqual(geoapify.kind_of({"categories": list(cats)}), kind)

    def test_category_for(self):
        self.assertEqual(geoapify.category_for("restaurant", "Ramen"), "catering.restaurant.ramen")
        self.assertEqual(geoapify.category_for("restaurant", "spicy food"), "catering.restaurant")  # not a Geoapify kind
        self.assertEqual(geoapify.category_for("museum", "ramen"), "entertainment.museum")

    def test_tool_lists_every_category(self):
        doc = places_agent.tools[2].params_json_schema["properties"]["category"]["description"]
        self.assertEqual([c for c in geoapify.CATEGORIES if c not in doc], [])


class PickSavedTest(unittest.TestCase):
    def test_recent_posts_first_each_name_once_and_capped(self):
        posts = [SavedPost(platform="tiktok", post_id=i, link=f"https://x/{i}", caption="c") for i in ("new", "old")]
        listicle = [place_extraction.CaptionPlace(post_id="old", name=f"Park {n}", type="park", confidence="high") for n in range(5)]
        recent = [place_extraction.CaptionPlace(post_id="new", name="the Park 0", type="park", confidence="high"),
                  place_extraction.CaptionPlace(post_id="new", name="Cafe", type="cafe", confidence="high")]
        picked = _pick_saved(listicle + recent, posts)
        self.assertEqual([(p.post_id, p.name) for p in picked],
                         [("new", "the Park 0"), ("new", "Cafe"), ("old", "Park 1"), ("old", "Park 2"), ("old", "Park 3")])
        with mock.patch("subagents.places.MAX_SAVED_PLACES", 2):
            self.assertEqual(len(_pick_saved(listicle + recent, posts)), 2)
