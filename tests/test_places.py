"""OSM lookups, the holiday check, and the Places agent loop, with no network and no model calls:
Overpass runs against a fake transport, and the agent runs on a scripted fake model."""

import asyncio
import json
import tempfile
import unittest
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from unittest import mock

import httpx
from agents import Model, ModelResponse, Runner, Usage
from openai.types.responses import ResponseFunctionToolCall, ResponseOutputMessage, ResponseOutputText

import holidays
import osm
import place_extraction
from saved_posts import SavedPost
from schemas import Holiday, Place, PlacesFindings, TripRequest
from subagents.places import Lookups, _number_facts, _pick_saved, places_agent

KYOTO = {"type": "node", "id": 1, "lat": 35.0, "lon": 135.75, "tags": {"place": "city", "name": "京都市", "name:en": "Kyoto", "population": "1400000"}}
KYOTO_VILLAGE = {"type": "node", "id": 2, "lat": 36.0, "lon": 136.0, "tags": {"place": "village", "name:en": "Kyoto"}}
AREAS = [
    {"type": "area", "id": 3, "tags": {"admin_level": "7", "ISO3166-2": "JP-26-XX"}},
    {"type": "area", "id": 4, "tags": {"admin_level": "4", "ISO3166-2": "JP-26"}},
]
SHRINE = {"type": "way", "id": 10, "center": {"lat": 34.97, "lon": 135.77},
          "tags": {"name": "伏見稲荷大社", "name:en": "Fushimi Inari Taisha", "amenity": "place_of_worship", "wikidata": "Q1", "opening_hours": "24/7"}}
SHRINE_STOP = {"type": "node", "id": 11, "lat": 34.97, "lon": 135.77, "tags": {"name:en": "Fushimi Inari Taisha", "highway": "bus_stop"}}
MUSEUM = {"type": "node", "id": 20, "lat": 35.01, "lon": 135.76, "tags": {"name": "Kyoto National Museum", "tourism": "museum", "opening_hours": "Tu-Su 09:30-17:00; PH off"}}
MUSEUM_NO_HOURS = {"type": "node", "id": 21, "lat": 35.0, "lon": 135.75, "tags": {"name": "Tiny Museum", "tourism": "museum"}}


def fake_overpass(request: httpx.Request) -> httpx.Response:
    query = dict(httpx.QueryParams(request.content.decode()))["data"]
    if "busy" in query:
        return httpx.Response(429)
    if "is_in" in query:
        return httpx.Response(200, json={"elements": AREAS})
    if "place~" in query:
        return httpx.Response(200, json={"elements": [KYOTO_VILLAGE, KYOTO] if "Kyoto" in query else []})
    if "wikidata" in query:  # top sights
        return httpx.Response(200, json={"elements": [MUSEUM_NO_HOURS | {"tags": {**MUSEUM_NO_HOURS["tags"], "wikidata": "Q2"}},
                                                      MUSEUM | {"tags": {**MUSEUM["tags"], "wikidata": "Q3"}}]})
    if '"tourism"="museum"' in query:
        return httpx.Response(200, json={"elements": [MUSEUM_NO_HOURS, MUSEUM]})
    elements = [SHRINE_STOP, SHRINE] if "Fushimi" in query else []
    if "Kyoto National Museum" in query:
        elements.append(MUSEUM)
    return httpx.Response(200, json={"elements": elements})


class OverpassCase(unittest.TestCase):
    """Overpass behind a fake transport, its cache in a temp dir. self.queries counts real requests."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queries = []
        real_client = httpx.AsyncClient

        self.down = False  # every Overpass server busy

        def handler(request):
            self.queries.append(request)
            return httpx.Response(429) if self.down else fake_overpass(request)

        self.nominatim = []  # Nominatim answers for the destination: none by default, so Overpass finds it
        self.nearby, self.nearby_params = [], []  # Nominatim's "[restaurant]" search, the backup for food

        async def fake_nominatim(url, params=None):
            if params["q"].startswith("["):
                self.nearby_params.append(params)
                return self.nearby
            return self.nominatim

        patches = [
            mock.patch.object(osm, "CACHE_FILE", Path(self.tmp.name) / "overpass.json"),
            mock.patch.object(osm, "RETRY_WAIT_SECONDS", 0),
            mock.patch.object(osm.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)),
            mock.patch.object(holidays, "get_json", fake_nominatim),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)


class HolidayHoursTest(unittest.TestCase):
    def test_rules(self):
        cases = {
            "Mo-Su 10:00-17:00; PH off": ("closed", None),
            "Su,PH closed": ("closed", None),
            "Mo-Fr 09:00-12:00,13:00-17:00, PH off": ("closed", None),
            "Mo-Fr 09:00-17:00; Sa,Su,PH 10:00-16:00": ("open", "10:00-16:00"),
            'PH 10:00-14:00 "holiday hours"': ("open", "10:00-14:00"),
            "Mo-Fr 10:00-18:00 || PH open": ("open", None),
            "24/7": ("open", "00:00-24:00"),
            "PH 10:00-14:00; PH off": ("closed", None),  # later rules win
            "Tu-Su 09:00-18:00": ("unknown", None),  # no PH info: never guess
            "Mo-Sa 08:00-20:00; PH -1 day 08:00-14:00": ("unknown", None),  # the day before, not the holiday
            "": ("unknown", None),
            None: ("unknown", None),
        }
        for hours, expected in cases.items():
            with self.subTest(hours=hours):
                self.assertEqual(osm.holiday_hours(hours), expected)

    def test_regional_holidays_only_where_the_place_is(self):
        national = Holiday(date=date(2026, 12, 31), name="New Year's Eve", scope="national")
        here = Holiday(date=date(2027, 1, 1), name="Here Day", scope="regional", regions=["JP-26"])
        elsewhere = Holiday(date=date(2027, 1, 2), name="Elsewhere Day", scope="regional", regions=["JP-13"])
        place = osm.to_place(MUSEUM, osm.Destination("Kyoto", "JP", 35.0, 135.75, ["JP-26"]))
        out = osm.closures(place, "PH off", [national, here, elsewhere], ["JP-26", "JP-26-XX"])
        self.assertEqual([c.holiday_date.day for c in out], [31, 1])
        self.assertTrue(all(c.status == "closed" and c.evidence == "PH off" for c in out))
        # Region unknown: keep the regional holiday rather than drop it.
        self.assertEqual(len(osm.closures(place, None, [elsewhere], [])), 1)


class LookupTest(OverpassCase):
    def test_destination_prefers_city_and_reads_regions(self):
        dest = asyncio.run(osm.find_destination("Kyoto, Japan", "jp"))
        self.assertEqual((dest.lat, dest.lon, dest.country), (35.0, 135.75, "JP"))
        self.assertEqual(dest.regions, ["JP-26", "JP-26-XX"])  # broadest first
        self.assertEqual(dest.region, "JP-26")

    def test_destination_not_found(self):
        self.assertIsNone(asyncio.run(osm.find_destination("Atlantis", "JP")))

    def test_named_skips_bus_stops_and_reports_misses(self):
        dest = osm.Destination("Kyoto", "JP", 35.0, 135.75, ["JP-26"])
        found = asyncio.run(osm.find_named(["the Fushimi Inari Taisha", "Nowhere Cafe"], dest))
        self.assertEqual(found["Fushimi Inari Taisha"]["id"], 10)
        self.assertIsNone(found["Nowhere Cafe"])
        self.assertEqual(len(self.queries), 1)  # one query for every name

    def test_interest_prefers_holiday_hours(self):
        dest = osm.Destination("Kyoto", "JP", 35.0, 135.75)
        found = asyncio.run(osm.find_interest("museum", dest))
        self.assertEqual([el["id"] for el in found], [20, 21])

    def test_cache_and_errors(self):
        asyncio.run(osm.overpass("[out:json]; node(1); out;"))
        asyncio.run(osm.overpass("[out:json]; node(1); out;"))
        self.assertEqual(len(self.queries), 1)
        with self.assertRaises(osm.OverpassError):
            asyncio.run(osm.overpass("busy"))
        self.assertNotIn("busy", json.loads(osm.CACHE_FILE.read_text()))  # errors aren't cached


class RetryTest(unittest.TestCase):
    """The main server, one retry after a wait, then the mirror. Each test scripts the responses."""

    def run_with(self, responses):
        self.hosts = []
        responses = list(responses)

        def handler(request):
            self.hosts.append(request.url.host)
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        real_client = httpx.AsyncClient
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(osm, "CACHE_FILE", Path(d) / "overpass.json"), \
                mock.patch.object(osm, "RETRY_WAIT_SECONDS", 0), \
                mock.patch.object(osm.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)):
            try:
                return asyncio.run(osm.overpass("[out:json]; node(1); out;"))
            finally:
                self.cached = json.loads(osm.CACHE_FILE.read_text()) if osm.CACHE_FILE.exists() else {}

    OK = httpx.Response(200, json={"elements": [{"id": 1}]})
    MAIN, MIRROR = httpx.URL(osm.OVERPASS_URL).host, httpx.URL(osm.FALLBACK_URL).host

    def test_retry_succeeds_on_main_server(self):
        self.assertEqual(self.run_with([httpx.Response(504), self.OK]), [{"id": 1}])
        self.assertEqual(self.hosts, [self.MAIN, self.MAIN])

    def test_falls_back_to_mirror(self):
        timeout = httpx.ReadTimeout("slow")
        self.assertEqual(self.run_with([timeout, httpx.Response(429), self.OK]), [{"id": 1}])
        self.assertEqual(self.hosts, [self.MAIN, self.MAIN, self.MIRROR])
        self.assertEqual(len(self.cached), 1)

    def test_runtime_error_remark_counts_as_busy(self):
        busy = httpx.Response(200, json={"elements": [], "remark": "runtime error: Query timed out"})
        self.assertEqual(self.run_with([busy, self.OK]), [{"id": 1}])

    def test_all_busy_raises_and_caches_nothing(self):
        with self.assertRaises(osm.OverpassError) as e:
            self.run_with([httpx.Response(502)] * 3)
        self.assertIn(self.MIRROR, str(e.exception))
        self.assertEqual(self.cached, {})

    def test_bad_query_is_not_retried(self):
        with self.assertRaises(osm.OverpassError):
            self.run_with([httpx.Response(400)])
        self.assertEqual(self.hosts, [self.MAIN])


# --- The agent loop on a scripted model ---


def call(name: str, args: dict, n: int) -> ResponseFunctionToolCall:
    return ResponseFunctionToolCall(type="function_call", id=f"fc{n}", call_id=f"c{n}", name=name, arguments=json.dumps(args))


class ScriptedModel(Model):
    """Answers each turn with the next list of tool calls. Records what the agent sent it."""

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


class PlacesAgentTest(OverpassCase):
    def test_tools_collect_and_finish_hands_in(self):
        model = ScriptedModel([
            [
                call("find_places", {"names": ["Fushimi Inari Taisha", "Kyoto National Museum", "Nowhere Cafe"]}, 1),
                call("find_by_interest", {"interest": "museums", "category": "museum"}, 2),
            ],
            [call("finish", {}, 3)],
        ])
        run = FakeRun(
            request=TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=date(2026, 12, 30), end_date=date(2027, 1, 3),
                                home_currency="USD", local_currency="JPY", request_text="Fushimi Inari, museums",
                                places=["Fushimi Inari"], interests=["museums"]),
            holidays=[Holiday(date=date(2027, 1, 1), name="New Year's Day", scope="national")],
        )
        agent = places_agent.clone(model=model)
        result = asyncio.run(Runner.run(agent, "Trip: ...", context=run, max_turns=6))

        out = run.places  # finish hands in the findings built on the run
        self.assertIsInstance(out, PlacesFindings)
        # The museum came from both tools but is listed once; the bus stop is skipped.
        self.assertEqual([p.osm_id for p in out.places], ["way/10", "node/20", "node/21"])
        self.assertEqual(out.places[0].name, "Fushimi Inari Taisha")
        self.assertEqual(out.places[0].region, "JP-26")
        self.assertEqual([(c.place, c.status) for c in out.closures],
                         [("Fushimi Inari Taisha", "open"), ("Kyoto National Museum", "closed"), ("Tiny Museum", "unknown")])
        self.assertEqual([f.id for f in out.facts], ["P1", "P2", "P3", "P4"])
        self.assertIn("Nowhere Cafe was not found", out.facts[0].text)
        self.assertIn("closed on 2027-01-01 (New Year's Day)", out.facts[2].text)
        self.assertTrue(all(s.tool_choice == "required" for s in model.settings))

    def test_unknown_category_is_refused(self):
        model = ScriptedModel([[call("find_by_interest", {"interest": "nightlife", "category": "clubs"}, 1)], [call("finish", {}, 2)]])
        run = FakeRun(request=TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=date(2026, 12, 30), end_date=date(2027, 1, 3),
                                          home_currency="USD", local_currency="JPY", request_text="nightlife"))
        result = asyncio.run(Runner.run(places_agent.clone(model=model), "Trip: ...", context=run, max_turns=6))
        self.assertEqual(run.places.places, [])
        self.assertEqual(self.queries, [])  # refused before any Overpass call


def message(text: str) -> ResponseOutputMessage:
    return ResponseOutputMessage(id="m1", type="message", role="assistant", status="completed",
                                 content=[ResponseOutputText(type="output_text", text=text, annotations=[])])


class SavedPlacesTest(OverpassCase):
    """find_saved_places: code filters captions, one scripted extraction call, OSM lookup."""

    def test_saved_posts_become_places_with_links(self):
        extraction = ScriptedModel([[message(json.dumps({"places": [
            {"post_id": "v1", "name": "Fushimi Inari Taisha", "type": "shrine", "confidence": "high"},
            {"post_id": "v1", "name": "Secret Spot", "type": "cafe", "confidence": "low"},  # dropped: a guess
            {"post_id": "ig1", "name": "Nowhere Cafe", "type": "cafe", "confidence": "medium"},
            {"post_id": "made-up", "name": "Kyoto National Museum", "type": "museum", "confidence": "high"},  # dropped: no such post
        ]}))]])
        places = ScriptedModel([[call("find_saved_places", {}, 1)], [call("finish", {}, 2)]])
        run = FakeRun(
            request=TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=date(2026, 12, 30), end_date=date(2027, 1, 3),
                                home_currency="USD", local_currency="JPY", request_text="Kyoto trip"),
            holidays=[Holiday(date=date(2027, 1, 1), name="New Year's Day", scope="national")],
            saves=[
                SavedPost(platform="tiktok", post_id="v1", link="https://www.tiktokv.com/share/video/v1/", caption="Fushimi Inari at dawn #kyoto"),
                SavedPost(platform="instagram", post_id="ig1", link="https://www.instagram.com/p/ig1/", caption="Kyoto cafe hopping: Nowhere Cafe"),
                SavedPost(platform="instagram", post_id="ig2", link="https://www.instagram.com/p/ig2/", caption="Paris bakeries"),
                SavedPost(platform="tiktok", post_id="v2", link="https://www.tiktokv.com/share/video/v2/"),
            ],
        )
        with mock.patch.object(place_extraction, "extractor", place_extraction.extractor.clone(model=extraction)):
            asyncio.run(Runner.run(places_agent.clone(model=places), "Trip: ...", context=run, max_turns=6))
            out = run.places

        sent = json.dumps(extraction.inputs[0], ensure_ascii=False)
        self.assertIn("Nowhere Cafe", sent)
        self.assertNotIn("Paris bakeries", sent)  # only captions that mention the destination
        self.assertEqual([(p.osm_id, p.source, p.tiktok_url) for p in out.places],
                         [("way/10", "tiktok", "https://www.tiktokv.com/share/video/v1/")])
        self.assertEqual([(c.place, c.status) for c in out.closures], [("Fushimi Inari Taisha", "open")])
        texts = [f.text for f in out.facts]
        # One fact per place: the saved place's holiday check says where it came from and cites the post.
        self.assertEqual(texts, [
            "Nowhere Cafe, from a saved Instagram post, was not found in OpenStreetMap near Kyoto.",
            'Fushimi Inari Taisha, from a saved TikTok post, is open on 2027-01-01 (New Year\'s Day), 00:00-24:00: '
            'its OpenStreetMap hours say "24/7".',
        ])
        self.assertEqual([f.source for f in out.facts], ["https://www.instagram.com/p/ig1/", "https://www.tiktokv.com/share/video/v1/"])

    def test_no_saves_makes_no_calls(self):
        places = ScriptedModel([[call("find_saved_places", {}, 1)], [call("finish", {}, 2)]])
        run = FakeRun(request=TripRequest(destination="Kyoto", country="Japan", country_code="JP", start_date=date(2026, 12, 30), end_date=date(2027, 1, 3),
                                          home_currency="USD", local_currency="JPY", request_text="Kyoto trip"))
        asyncio.run(Runner.run(places_agent.clone(model=places), "Trip: ...", context=run, max_turns=6))
        out = run.places
        self.assertEqual(out.places, [])
        self.assertEqual(self.queries, [])


if __name__ == "__main__":
    unittest.main()


class PlaceFactsTest(unittest.TestCase):
    """The Writer must use every P fact, so each place gets one fact over all of its holidays."""

    def run_facts(self, holidays):
        museum = Place(name="Kyoto National Museum", city="Kyoto", country="Japan", type="museum", source="request", osm_id="node/20")
        saved = Place(name="Nishiki Market", city="Kyoto", country="Japan", type="marketplace", source="instagram",
                      instagram_url="https://www.instagram.com/p/ig1/", osm_id="way/30")
        found = PlacesFindings(places=[museum, saved], closures=[], facts=[])
        for place, hours in ((museum, "Tu-Su 09:30-17:00; PH off"), (saved, "Mo-Su 09:00-18:00")):
            found.closures += osm.closures(place, hours, holidays, [])
        run = FakeRun(request=None, holidays=holidays, places=found)
        run.lookups.hours = {"node/20": "Tu-Su 09:30-17:00; PH off", "way/30": None}
        return _number_facts(run).facts

    def test_one_fact_per_place_over_its_holidays(self):
        facts = self.run_facts([Holiday(date=date(2027, 1, 1), name="New Year's Day", scope="national"),
                                Holiday(date=date(2027, 1, 2), name="Bank Holiday", scope="national")])
        self.assertEqual([f.id for f in facts], ["P1", "P2"])
        self.assertEqual(facts[0].text, "Kyoto National Museum is closed on 2027-01-01 (New Year's Day) or 2027-01-02 "
                                        '(Bank Holiday): its OpenStreetMap hours say "Tu-Su 09:30-17:00; PH off".')
        self.assertEqual(facts[0].source, osm.SOURCE)
        self.assertTrue(facts[1].text.startswith("It is unknown whether Nishiki Market, from a saved Instagram post, is open"))
        self.assertEqual(facts[1].source, "https://www.instagram.com/p/ig1/")

    def test_no_holidays_every_place_is_a_thing_to_do(self):
        facts = self.run_facts([])
        self.assertEqual([(f.id, f.text) for f in facts], [
            ("P1", 'Kyoto National Museum (museum) in Kyoto: its OpenStreetMap hours are "Tu-Su 09:30-17:00; PH off".'),
            ("P2", "Nishiki Market (marketplace), from a saved Instagram post: OpenStreetMap lists no opening hours for it."),
        ])


KYOTO_TRIP = dict(destination="Kyoto", country="Japan", country_code="JP", start_date=date(2026, 12, 30), end_date=date(2027, 1, 3),
                  home_currency="USD", local_currency="JPY")
NEW_YEAR = Holiday(date=date(2027, 1, 1), name="New Year's Day", scope="national")
NOMINATIM_KYOTO = [{"lat": "35.02", "lon": "135.76", "address": {"state": "Kyoto Prefecture", "ISO3166-2-lvl4": "JP-26"}}]


class LookupLimitsTest(OverpassCase):
    """The destination from Nominatim, one outage per run, saved places kept, top sights."""

    def run_places(self, turns, run):
        asyncio.run(Runner.run(places_agent.clone(model=ScriptedModel(turns)), "Trip: ...", context=run, max_turns=6))
        return run.places

    def overpass_queries(self):
        return [dict(httpx.QueryParams(r.content.decode()))["data"] for r in self.queries]

    def test_center_and_region_come_from_nominatim(self):
        self.nominatim = NOMINATIM_KYOTO
        run = FakeRun(request=TripRequest(**KYOTO_TRIP, request_text="Fushimi Inari", places=["Fushimi Inari"]), holidays=[NEW_YEAR])
        out = self.run_places([[call("find_places", {"names": ["Fushimi Inari Taisha"]}, 1)], [call("finish", {}, 2)]], run)
        self.assertEqual((out.places[0].region, out.places[0].city), ("JP-26", "Kyoto"))
        queries = self.overpass_queries()
        self.assertEqual(len(queries), 1)  # only the place: no Overpass lookup for the city
        self.assertIn("around:25000,35.02,135.76", queries[0])

    def test_lookups_stop_after_the_first_failure(self):
        self.nominatim, self.down = NOMINATIM_KYOTO, True
        run = FakeRun(request=TripRequest(**KYOTO_TRIP, request_text="Fushimi Inari, museums", places=["Fushimi Inari"],
                                          interests=["museums"]), holidays=[NEW_YEAR])
        out = self.run_places([[call("find_places", {"names": ["Fushimi Inari Taisha"]}, 1),
                                call("find_by_interest", {"interest": "museums", "category": "museum"}, 2)],
                               [call("finish", {}, 3)]], run)
        self.assertEqual(len(self.queries), 3)  # one query's three tries; the second query never goes out
        self.assertEqual([f.id for f in out.facts], ["P1"])  # the museum backup (Nominatim) found nothing either
        self.assertTrue(out.facts[0].text.startswith("OpenStreetMap's map search could not be reached"))

    def test_saved_places_are_kept_with_links_when_the_map_is_down(self):
        self.nominatim, self.down = NOMINATIM_KYOTO, True
        extraction = ScriptedModel([[message(json.dumps({"places": [
            {"post_id": "v1", "name": "Fushimi Inari Taisha", "type": "shrine", "confidence": "high"}]}))]])
        run = FakeRun(request=TripRequest(**KYOTO_TRIP, request_text="Kyoto trip"), holidays=[NEW_YEAR],
                      saves=[SavedPost(platform="tiktok", post_id="v1", link="https://www.tiktokv.com/share/video/v1/", caption="Fushimi Inari #kyoto")])
        with mock.patch.object(place_extraction, "extractor", place_extraction.extractor.clone(model=extraction)):
            out = self.run_places([[call("find_saved_places", {}, 1)], [call("finish", {}, 2)]], run)
        self.assertEqual([(p.name, p.type, p.tiktok_url, p.osm_id) for p in out.places],
                         [("Fushimi Inari Taisha", "shrine", "https://www.tiktokv.com/share/video/v1/", None)])
        self.assertEqual([(f.id, f.text, f.source) for f in out.facts], [
            ("P1", "Fushimi Inari Taisha, from a saved TikTok post, could not be looked up: OpenStreetMap could not be reached.",
             "https://www.tiktokv.com/share/video/v1/")])

    def test_top_sights_when_nothing_is_named(self):
        self.nominatim = NOMINATIM_KYOTO
        run = FakeRun(request=TripRequest(**KYOTO_TRIP, request_text="Any closures on New Year's Day?"), holidays=[NEW_YEAR])
        out = self.run_places([[call("find_top_sights", {}, 1)], [call("finish", {}, 2)]], run)
        self.assertEqual([p.name for p in out.places], ["Kyoto National Museum", "Tiny Museum"])  # holiday hours first
        self.assertEqual(out.facts[0].text, "Kyoto National Museum, a well-known sight near the center of Kyoto, is closed on "
                                            '2027-01-01 (New Year\'s Day): its OpenStreetMap hours say "Tu-Su 09:30-17:00; PH off".')
        self.assertTrue(out.facts[1].text.startswith("It is unknown whether Tiny Museum, a well-known sight"))

    def test_top_sights_without_holidays_are_things_to_do(self):
        self.nominatim = NOMINATIM_KYOTO
        run = FakeRun(request=TripRequest(**KYOTO_TRIP, request_text="Kyoto"))
        out = self.run_places([[call("find_top_sights", {}, 1)], [call("finish", {}, 2)]], run)
        self.assertEqual(out.facts[0].text, "Kyoto National Museum (museum), a well-known sight near the center of Kyoto: "
                                            'its OpenStreetMap hours are "Tu-Su 09:30-17:00; PH off".')

    def test_top_sights_backup_when_the_map_is_down(self):
        self.nominatim, self.down = NOMINATIM_KYOTO, True
        self.nearby = [nearby(5, "Nijo Castle", kind="castle", wikidata="Q1", opening_hours="Mo-Su 08:45-16:00"),
                       nearby(6, "Small Shrine", kind="castle")]  # no Wikidata entry: not well-known
        run = FakeRun(request=TripRequest(**KYOTO_TRIP, request_text="Kyoto"))
        out = self.run_places([[call("find_top_sights", {}, 1)], [call("finish", {}, 2)]], run)
        self.assertEqual([p.name for p in out.places], ["Nijo Castle"])
        self.assertEqual([p["q"] for p in self.nearby_params], ["[museum]", "[castle]", "[place of worship]", "[attraction]"])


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


def nearby(osm_id, name, kind="restaurant", **tags):
    return {"osm_type": "node", "osm_id": osm_id, "lat": "35.01", "lon": "135.76", "name": name, "category": "amenity",
            "type": kind, "extratags": tags}


class FoodBackupTest(OverpassCase):
    """Food interests fall back to Nominatim's nearby search when Overpass is down."""

    def run_interest(self, args):
        run = FakeRun(request=TripRequest(**KYOTO_TRIP, request_text="ramen", interests=["ramen"]), holidays=[NEW_YEAR])
        model = ScriptedModel([[call("find_by_interest", args, 1)], [call("finish", {}, 2)]])
        asyncio.run(Runner.run(places_agent.clone(model=model), "Trip: ...", context=run, max_turns=6))
        return run.places

    def test_ramen_from_the_backup_search(self):
        self.nominatim, self.down = NOMINATIM_KYOTO, True
        self.nearby = [nearby(1, "Pizza Place", cuisine="pizza"),
                       nearby(2, "Ramen Ya", cuisine="Ramen;japanese", opening_hours="Mo-Su 11:00-22:00; PH off"),
                       nearby(3, "Ramen Bus Stop", kind="bus_stop", cuisine="ramen"),
                       nearby(4, "Noodle Bar", cuisine="ramen")]
        out = self.run_interest({"interest": "ramen", "category": "restaurant", "cuisine": "ramen"})
        self.assertEqual([(p.name, p.osm_id) for p in out.places], [("Ramen Ya", "node/2"), ("Noodle Bar", "node/4")])
        self.assertEqual(self.nearby_params[0]["q"], "[restaurant]")
        self.assertEqual(self.nearby_params[0]["viewbox"], "135.73,35.045,135.79,34.995")
        self.assertIn('Ramen Ya, a match for "ramen", is closed on 2027-01-01', " ".join(f.text for f in out.facts))

    def test_every_category_has_the_backup(self):
        self.nominatim, self.down = NOMINATIM_KYOTO, True
        self.nearby = [nearby(7, "Kyoto Botanical Garden", kind="garden")]
        out = self.run_interest({"interest": "gardens", "category": "garden"})
        self.assertEqual([p.name for p in out.places], ["Kyoto Botanical Garden"])
        self.assertEqual(self.nearby_params[0]["q"], "[garden]")
