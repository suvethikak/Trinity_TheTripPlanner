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

import osm
import place_extraction
from saved_posts import SavedPost
from schemas import Holiday, PlacesFindings, TripRequest
from subagents.places import places_agent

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

        def handler(request):
            self.queries.append(request)
            return fake_overpass(request)

        patches = [
            mock.patch.object(osm, "CACHE_FILE", Path(self.tmp.name) / "overpass.json"),
            mock.patch.object(osm, "RETRY_WAIT_SECONDS", 0),
            mock.patch.object(osm.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)),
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
        self.assertIn("Fushimi Inari Taisha comes from a saved TikTok post the traveler kept.", texts)
        self.assertIn("Nowhere Cafe, from a saved Instagram post, was not found in OpenStreetMap near Kyoto.", texts)
        self.assertEqual(out.facts[1].source, "https://www.instagram.com/p/ig1/")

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
