"""OpenStreetMap through the Overpass API: find places and read their opening_hours. No API key.

Everything here is plain code, no model calls. Overpass answers are cached on disk (outside the repo,
like oEmbed's) keyed by the query text; errors are never cached.

The holiday check reads only what opening_hours says about PH (public holidays):
"PH off" -> closed, "PH 10:00-14:00" -> open with those hours, nothing about PH -> unknown. Never guess.
"""

import asyncio
import json
import math
import os
import re
import tempfile
import weakref
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

import httpx

import holidays
import http_cache
from schemas import ClosureStatus, Holiday, Place

OVERPASS_URL = os.environ.get("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
# Public mirror, used when the main server stays busy after one retry.
FALLBACK_URL = os.environ.get("OVERPASS_FALLBACK_URL", "https://overpass.private.coffee/api/interpreter")
RETRY_WAIT_SECONDS = 3.0
REQUEST_TIMEOUT = 30  # seconds per request; queries ask the server for at most 25
CACHE_FILE = Path(os.environ.get("CACHE_DIR", Path(tempfile.gettempdir()) / "trip-briefing")) / "overpass.json"
USER_AGENT = http_cache.USER_AGENT
SOURCE = "OpenStreetMap contributors (ODbL), via the Overpass API"

NAMED_RADIUS_M = 25_000  # how far from the destination's center a named place may be
INTEREST_RADIUS_M = 5_000
INTEREST_LIMIT = 5  # places kept per interest
TOP_SIGHTS_LIMIT = 5  # well-known sights checked when the traveler names nothing

# Interest categories the Places agent may pick from. Each maps to one OSM tag.
INTEREST_TAGS: dict[str, tuple[str, str]] = {
    "museum": ("tourism", "museum"),
    "gallery": ("tourism", "gallery"),
    "attraction": ("tourism", "attraction"),
    "viewpoint": ("tourism", "viewpoint"),
    "zoo": ("tourism", "zoo"),
    "aquarium": ("tourism", "aquarium"),
    "theme_park": ("tourism", "theme_park"),
    "restaurant": ("amenity", "restaurant"),
    "fast_food": ("amenity", "fast_food"),
    "cafe": ("amenity", "cafe"),
    "bar": ("amenity", "bar"),
    "pub": ("amenity", "pub"),
    "ice_cream": ("amenity", "ice_cream"),
    "bakery": ("shop", "bakery"),
    "marketplace": ("amenity", "marketplace"),
    "mall": ("shop", "mall"),
    "bookshop": ("shop", "books"),
    "place_of_worship": ("amenity", "place_of_worship"),
    "theatre": ("amenity", "theatre"),
    "cinema": ("amenity", "cinema"),
    "library": ("amenity", "library"),
    "park": ("leisure", "park"),
    "garden": ("leisure", "garden"),
    "castle": ("historic", "castle"),
    "monument": ("historic", "monument"),
    "beach": ("natural", "beach"),
}
CUISINE_CATEGORIES = {"restaurant", "fast_food", "cafe"}
# The backup when Overpass is busy: Nominatim lists places of one kind by special phrase ("[museum]")
# in a box around the center. Adapted from find_restaurants in Pam the Party Planner
# (github.com/suvethikak/pam-the-party-planner). Each category's phrase:
PHRASES = {category: category.replace("_", " ") for category in INTEREST_TAGS} | {"bookshop": "bookshop"}
FOOD = {"restaurant", "fast_food", "cafe", "bar", "pub", "ice_cream", "bakery"}
# Half the backup search box, lon and lat degrees: food about 2.5 km each way, sights about 5 km.
FOOD_BOX_DEG = (0.03, 0.025)
SIGHT_BOX_DEG = (0.06, 0.05)
# What counts as a well-known sight: these categories, with a Wikidata entry (a stand-in for "famous").
TOP_SIGHT_CATEGORIES = ("museum", "castle", "place_of_worship", "attraction")
TOP_SIGHTS_PER_CATEGORY = 2

POI_KEYS = ("tourism", "amenity", "shop", "historic", "leisure", "natural", "craft", "building")
# A bus stop or street named "Louvre" is not the Louvre.
NOT_A_PLACE_KEYS = ("highway", "railway", "public_transport", "route", "boundary", "place", "waterway")
NAME_KEYS = ("name", "name:en")  # fixed keys: Overpass can use its index, unlike a key regex


class OverpassError(Exception):
    pass


# --- HTTP and cache ---


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_cache(cache: dict) -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache))
    tmp.replace(CACHE_FILE)  # atomic: parallel tool calls can't leave half a file


_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()


@dataclass
class Breaker:
    """One run's map lookups stop after the first failure: a failed query has already tried three
    times (up to ~90 s), and the next ones would wait as long. Cached answers still count."""

    error: str | None = None


async def overpass(query: str, breaker: Breaker | None = None) -> list[dict]:
    """Run one Overpass QL query and return its elements. Cached by query text.
    Queries run one at a time: Overpass allows few parallel requests per IP, and a query that
    another tool call just ran comes from the cache. With a tripped breaker, only the cache answers."""
    lock = _locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
    async with lock:  # checked inside the lock: calls queued behind a failure fail at once
        cache = _load_cache()
        if query in cache:
            return cache[query]
        if breaker and breaker.error:
            raise OverpassError(f"{breaker.error}; no more map lookups this run")
        try:
            return await _overpass(query)
        except OverpassError as e:
            if breaker:
                breaker.error = str(e)
            raise


class _Busy(OverpassError):
    """A failure worth trying again: timeouts, rate limits, an overloaded server."""


async def _post(client: httpx.AsyncClient, url: str, query: str) -> list[dict]:
    """One request to one server. Raises _Busy for failures worth retrying, OverpassError otherwise."""
    try:
        r = await client.post(url, data={"data": query})
    except httpx.HTTPError as e:
        raise _Busy(f"unreachable ({type(e).__name__})") from e
    if r.status_code in (429, 502, 503, 504):  # rate limited, or at capacity
        raise _Busy(f"HTTP {r.status_code}")
    if r.status_code != 200:  # 400: a bad query, which no retry fixes
        raise OverpassError(f"Overpass returned HTTP {r.status_code}")
    try:
        data = r.json()
    except ValueError as e:
        raise _Busy("answered with something other than JSON") from e
    remark = data.get("remark") or ""
    if "error" in remark.lower():  # timeouts and out-of-memory come back as 200 with a remark
        raise _Busy(f"runtime error: {remark[:200]}")
    return data.get("elements", [])


async def _overpass(query: str) -> list[dict]:
    """One query, not in the cache: the network, with retries, then saved to the cache."""
    # The main server, once more after a short wait, then the mirror once.
    attempts = [(OVERPASS_URL, 0.0), (OVERPASS_URL, RETRY_WAIT_SECONDS), (FALLBACK_URL, 0.0)]
    failures = []
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, headers={"User-Agent": USER_AGENT}) as client:
        for url, wait in attempts:
            if not url:
                continue
            await asyncio.sleep(wait)
            try:
                elements = await _post(client, url, query)
                break
            except _Busy as e:
                failures.append(f"{httpx.URL(url).host}: {e}")
        else:
            raise OverpassError("Overpass servers busy (" + "; ".join(failures) + ")")
    cache = _load_cache()  # re-read: another call may have written meanwhile
    cache[query] = elements
    _save_cache(cache)
    return elements


def _regex(text: str) -> str:
    """Overpass regex for a name, case-insensitive at the call site. Punctuation matches any char."""
    return re.sub(r"[^\w\s'&-]", ".", text.strip())


def _coords(el: dict) -> tuple[float | None, float | None]:
    if "lat" in el:
        return el["lat"], el["lon"]
    center = el.get("center") or {}
    return center.get("lat"), center.get("lon")


def _distance_km(lat1, lon1, lat2, lon2) -> float:
    if None in (lat1, lon1, lat2, lon2):
        return math.inf
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


# --- Destination ---


@dataclass
class Destination:
    name: str
    country: str
    lat: float
    lon: float
    regions: list[str] = field(default_factory=list)  # every ISO 3166-2 code the center lies in, broadest first

    @property
    def region(self) -> str | None:
        return self.regions[0] if self.regions else None


PLACE_RANK = {"city": 0, "town": 1, "municipality": 2, "village": 3}


async def find_destination(destination: str, country_code: str, breaker: Breaker | None = None) -> Destination | None:
    """The destination's center (a city/town node in the country) and the regions it lies in."""
    name = destination.split(",")[0].strip().replace('"', "")
    cc = country_code.upper()
    spellings = dict.fromkeys([name, name.title()])  # exact matches only: fast, from the index
    parts = "\n".join(f'  node(area.c)["{key}"="{n}"][place~"^(city|town|municipality|village)$"];' for key in NAME_KEYS for n in spellings)
    query = f"""[out:json][timeout:25];
area["ISO3166-1"="{cc}"][admin_level=2]->.c;
(
{parts}
);
out body 20;"""  # body: tags plus the node's lat/lon
    elements = await overpass(query, breaker)
    if not elements:
        return None

    def rank(el):
        tags = el.get("tags", {})
        pop = re.sub(r"\D", "", tags.get("population", "")) or "0"
        return (PLACE_RANK.get(tags.get("place"), 9), -int(pop))

    best = min(elements, key=rank)
    lat, lon = _coords(best)
    if lat is None:
        return None
    areas = await overpass(f"""[out:json][timeout:25];
is_in({lat},{lon})->.a;
area.a["ISO3166-2"];
out tags;""", breaker)
    by_level = sorted(
        (a.get("tags", {}) for a in areas),
        key=lambda t: int(t["admin_level"]) if str(t.get("admin_level", "")).isdigit() else 99,
    )
    regions = [t["ISO3166-2"] for t in by_level if t.get("ISO3166-2", "").upper().startswith(cc + "-")]
    return Destination(name=name, country=cc, lat=lat, lon=lon, regions=regions)


# --- Places ---


def _display_name(tags: dict) -> str:
    return tags.get("name:en") or tags.get("name") or "?"


def _place_type(tags: dict) -> str:
    for key in POI_KEYS:
        if key in tags and tags[key] not in ("yes",):
            return tags[key].replace("_", " ")
    return "place"


def to_place(el: dict, dest: Destination, source: str = "request", link: str | None = None) -> Place:
    """A Place from an OSM element. A saved post's link goes in tiktok_url or instagram_url."""
    tags = el.get("tags", {})
    lat, lon = _coords(el)
    return Place(
        name=_display_name(tags),
        city=dest.name,
        country=dest.country,
        region=dest.region,
        type=_place_type(tags),
        source=source,
        lat=lat,
        lon=lon,
        osm_id=f"{el['type']}/{el['id']}",
        tiktok_url=link if source == "tiktok" else None,
        instagram_url=link if source == "instagram" else None,
    )


def _is_poi(tags: dict) -> bool:
    return not any(k in tags for k in NOT_A_PLACE_KEYS) or any(k in tags for k in POI_KEYS[:-1])


def best_match(name: str, elements: list[dict], dest: Destination) -> dict | None:
    """The element that best matches a traveler's place name, or None."""
    wanted = name.strip().casefold()
    pattern = re.compile(_regex(name), re.IGNORECASE)

    def names(tags):
        return [tags[k] for k in NAME_KEYS if k in tags]

    candidates = [el for el in elements if _is_poi(el.get("tags", {})) and any(pattern.search(n) for n in names(el.get("tags", {})))]
    if not candidates:
        return None

    def score(el):
        tags = el["tags"]
        exact = any(n.casefold() == wanted for n in names(tags))
        poi = any(k in tags for k in POI_KEYS)
        lat, lon = _coords(el)
        return (-(4 * exact + 3 * poi + 2 * ("wikidata" in tags) + ("opening_hours" in tags)), _distance_km(dest.lat, dest.lon, lat, lon))

    return min(candidates, key=score)


def clean_name(name: str) -> str:
    return re.sub(r"^the\s+", "", name.strip(), flags=re.IGNORECASE)


async def find_named(names: list[str], dest: Destination, breaker: Breaker | None = None) -> dict[str, dict | None]:
    """Each traveler-named place -> its best OSM element near the destination (None if not found).
    One Overpass query for all names."""
    names = [n for n in dict.fromkeys(clean_name(n) for n in names) if n]
    if not names:
        return {}
    parts = "\n".join(
        f'  nwr(around:{NAMED_RADIUS_M},{dest.lat},{dest.lon})["{key}"~"{_regex(n)}",i];' for n in names for key in NAME_KEYS
    )
    elements = await overpass(f"[out:json][timeout:25];\n(\n{parts}\n);\nout center tags 300;", breaker)
    return {n: best_match(n, elements, dest) for n in names}


async def find_interest(category: str, dest: Destination, cuisine: str | None = None, breaker: Breaker | None = None) -> list[dict]:
    """Up to INTEREST_LIMIT named places of one category around the destination's center.
    Prefers places whose opening_hours mention holidays, then any opening_hours, then notable ones."""
    key, value = INTEREST_TAGS[category]
    extra = ""
    if cuisine and category in CUISINE_CATEGORIES:
        extra = f'[cuisine~"(^|;){_cuisine(cuisine)}(;|$)",i]'
    query = f"""[out:json][timeout:25];
nwr(around:{INTEREST_RADIUS_M},{dest.lat},{dest.lon})["{key}"="{value}"]["name"]{extra};
out center tags 200;"""
    return sorted(await overpass(query, breaker), key=lambda el: _hours_first(el, dest))[:INTEREST_LIMIT]


def _cuisine(cuisine: str) -> str:
    """Letters only, as OSM writes it ("ice cream" -> "ice_cream"), so the model can't change a query."""
    return re.sub(r"[^a-z ]", "", cuisine.lower()).strip().replace(" ", "_")


async def find_nearby(category: str, dest: Destination, cuisine: str | None = None, notable: bool = False) -> list[dict]:
    """The backup for find_interest when Overpass is busy: Nominatim lists up to 40 places of one kind
    in a box around the center, with their tags (opening_hours, cuisine, wikidata). It can't search by
    cuisine or fame, so those filters run here (notable: only places with a Wikidata entry). Elements
    come in Overpass's shape, best first. Raises http_cache.NotFound or Unavailable from the API."""
    dlon, dlat = FOOD_BOX_DEG if category in FOOD else SIGHT_BOX_DEG
    box = (dest.lon - dlon, dest.lat + dlat, dest.lon + dlon, dest.lat - dlat)
    results = await holidays.nominatim_search({
        "q": f"[{PHRASES[category]}]", "viewbox": ",".join(f"{v:.5f}".rstrip("0").rstrip(".") for v in box),
        "bounded": 1, "limit": 40, "format": "jsonv2", "extratags": 1, "accept-language": "en"})
    key, value = INTEREST_TAGS[category]
    elements = []
    for r in results:
        if not r.get("name") or r.get("type") != value or r.get("osm_type") not in ("node", "way", "relation"):
            continue
        tags = {**(r.get("extratags") or {}), "name": r["name"], key: value}
        elements.append({"type": r["osm_type"], "id": r["osm_id"], "lat": float(r["lat"]), "lon": float(r["lon"]), "tags": tags})
    if cuisine and category in CUISINE_CATEGORIES:
        wanted = _cuisine(cuisine)
        elements = [el for el in elements if wanted in el["tags"].get("cuisine", "").lower().split(";")]
    if notable:
        elements = [el for el in elements if "wikidata" in el["tags"]]
    return sorted(elements, key=lambda el: _hours_first(el, dest))[:INTEREST_LIMIT]


def _hours_first(el: dict, dest: Destination) -> tuple:
    """Places whose opening_hours mention holidays, then any opening_hours, then notable ones, then nearest."""
    tags = el["tags"]
    hours = tags.get("opening_hours", "")
    lat, lon = _coords(el)
    return (-(4 * bool(re.search(r"\bPH\b", hours)) + 2 * bool(hours) + ("wikidata" in tags)), _distance_km(dest.lat, dest.lon, lat, lon))


def category_of(tags: dict) -> str | None:
    """The INTEREST_TAGS category an element's tags belong to, if any."""
    return next((c for c, (k, v) in INTEREST_TAGS.items() if tags.get(k) == v), None)


def pick_top_sights(elements: list[dict], dest: Destination) -> list[dict]:
    """Best first, at most TOP_SIGHTS_PER_CATEGORY of one kind (a mix, not five temples), each once."""
    picked, per, seen = [], {}, set()
    for el in sorted(elements, key=lambda el: _hours_first(el, dest)):
        kind, key = category_of(el["tags"]), (el["type"], el["id"])
        if key in seen or per.get(kind, 0) >= TOP_SIGHTS_PER_CATEGORY:
            continue
        seen.add(key)
        per[kind] = per.get(kind, 0) + 1
        picked.append(el)
    return picked[:TOP_SIGHTS_LIMIT]


async def find_top_sights(dest: Destination, breaker: Breaker | None = None) -> list[dict]:
    """Up to TOP_SIGHTS_LIMIT well-known sights near the center (TOP_SIGHT_CATEGORIES with a Wikidata
    entry). Many lack holiday hours in OSM; those stay unknown."""
    around = f"around:{INTEREST_RADIUS_M},{dest.lat},{dest.lon}"
    parts = "\n".join(f'  nwr({around})["{INTEREST_TAGS[c][0]}"="{INTEREST_TAGS[c][1]}"]["name"]["wikidata"];' for c in TOP_SIGHT_CATEGORIES)
    return pick_top_sights(await overpass(f"[out:json][timeout:25];\n(\n{parts}\n);\nout center tags 300;", breaker), dest)


async def find_top_sights_nearby(dest: Destination) -> list[dict]:
    """find_top_sights' backup through Nominatim: one search per category, at most 1 per second."""
    elements = []
    for category in TOP_SIGHT_CATEGORIES:
        elements += await find_nearby(category, dest, notable=True)
    return pick_top_sights(elements, dest)


# --- Holiday check ---

_DAY = r"(?:Mo|Tu|We|Th|Fr|Sa|Su|PH|SH)"
_DAYSEL = rf"{_DAY}(?:\[[^\]]*\])?(?:\s*-\s*{_DAY})?"
_SELECTOR = rf"{_DAYSEL}(?:\s*,\s*{_DAYSEL})*"
# A rule: weekday/holiday selector, then its value, up to the next ";", "||", or ", <day>" rule.
_RULE = re.compile(rf"(?:^|;|\|\||,)\s*(?P<sel>{_SELECTOR})\b\s*(?P<val>.*?)\s*(?=;|\|\||,\s*{_DAY}\b|$)")
_TIMES = re.compile(r"\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}\+?(?:\s*,\s*\d{1,2}:\d{2}\s*-\s*\d{1,2}:\d{2}\+?)*")


def holiday_hours(opening_hours: str | None) -> tuple[Literal["closed", "open", "unknown"], str | None]:
    """What an opening_hours value says about public holidays: (status, hours when open).
    Later rules override earlier ones, as in the opening_hours spec."""
    if not opening_hours:
        return "unknown", None
    text = opening_hours.strip()
    if text == "24/7":
        return "open", "00:00-24:00"
    result: tuple = ("unknown", None)
    for m in _RULE.finditer(text):
        if not re.search(r"\bPH\b", m["sel"]):
            continue
        val = re.sub(r'"[^"]*"', "", m["val"]).strip()  # drop comments
        if re.match(r"^[+-]\s*\d+\s*days?\b", val):  # "PH -1 day": the day before, not the holiday
            continue
        if re.match(r"^(off|closed)\b", val, re.IGNORECASE):
            result = ("closed", None)
        elif times := _TIMES.search(val):
            result = ("open", re.sub(r"\s+", "", times.group()))
        elif re.match(r"^open\b", val, re.IGNORECASE):
            result = ("open", None)
    return result


def applies(holiday: Holiday, regions: list[str]) -> bool:
    """National holidays apply everywhere; regional ones only in their regions. Unknown region: keep it."""
    if holiday.scope == "national" or not regions:
        return True
    return bool(set(holiday.regions) & set(regions))


def closures(place: Place, opening_hours: str | None, holidays: list[Holiday], regions: list[str]) -> list[ClosureStatus]:
    """One ClosureStatus per holiday that applies where the place is."""
    status, hours = holiday_hours(opening_hours)
    return [
        ClosureStatus(place=place.name, holiday_date=h.date, status=status, hours=hours, evidence=opening_hours)
        for h in holidays
        if applies(h, regions)
    ]


def place_text(rows: list[ClosureStatus], holiday_names: dict[date, str], note: str | None = None) -> str:
    """One sentence for one place over all of its holidays (the Writer needs one P fact per place,
    not one per holiday). A place's status is the same on every holiday: it comes from one PH rule.
    note, e.g. "from a saved TikTok post", says where the place came from."""
    c = rows[0]
    days = [f"{r.holiday_date.isoformat()} ({holiday_names.get(r.holiday_date, 'a public holiday')})" for r in rows]
    when = "on " + (days[0] if len(days) == 1 else ", ".join(days[:-1]) + " or " + days[-1])
    name = f"{c.place}, {note}," if note else c.place
    if c.status == "closed":
        return f'{name} is closed {when}: its OpenStreetMap hours say "{c.evidence}".'
    if c.status == "open":
        hours = f", {c.hours}" if c.hours else ""
        return f'{name} is open {when}{hours}: its OpenStreetMap hours say "{c.evidence}".'
    if c.evidence:
        return f'It is unknown whether {name} is open {when}: its OpenStreetMap hours ("{c.evidence}") say nothing about public holidays.'
    return f"It is unknown whether {name} is open {when}: OpenStreetMap lists no opening hours for it."


def holidays_by_date(holidays: list[Holiday]) -> dict[date, str]:
    return {h.date: h.name for h in holidays}
