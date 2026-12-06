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

from schemas import ClosureStatus, Holiday, Place

OVERPASS_URL = os.environ.get("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
# Public mirror, used when the main server stays busy after one retry.
FALLBACK_URL = os.environ.get("OVERPASS_FALLBACK_URL", "https://overpass.private.coffee/api/interpreter")
RETRY_WAIT_SECONDS = 3.0
REQUEST_TIMEOUT = 30  # seconds per request; queries ask the server for at most 25
CACHE_FILE = Path(os.environ.get("CACHE_DIR", Path(tempfile.gettempdir()) / "trip-briefing")) / "overpass.json"
USER_AGENT = "trip-briefing-agent/0.1 (class project)"
SOURCE = "OpenStreetMap contributors (ODbL), via the Overpass API"

NAMED_RADIUS_M = 25_000  # how far from the destination's center a named place may be
INTEREST_RADIUS_M = 5_000
INTEREST_LIMIT = 5  # places kept per interest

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


async def overpass(query: str) -> list[dict]:
    """Run one Overpass QL query and return its elements. Cached by query text.
    Queries run one at a time: Overpass allows few parallel requests per IP, and a query that
    another tool call just ran comes from the cache."""
    lock = _locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
    async with lock:
        return await _overpass(query)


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
    cache = _load_cache()
    if query in cache:
        return cache[query]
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


async def find_destination(destination: str, country_code: str) -> Destination | None:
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
    elements = await overpass(query)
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
out tags;""")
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


async def find_named(names: list[str], dest: Destination) -> dict[str, dict | None]:
    """Each traveler-named place -> its best OSM element near the destination (None if not found).
    One Overpass query for all names."""
    names = [n for n in dict.fromkeys(clean_name(n) for n in names) if n]
    if not names:
        return {}
    parts = "\n".join(
        f'  nwr(around:{NAMED_RADIUS_M},{dest.lat},{dest.lon})["{key}"~"{_regex(n)}",i];' for n in names for key in NAME_KEYS
    )
    elements = await overpass(f"[out:json][timeout:25];\n(\n{parts}\n);\nout center tags 300;")
    return {n: best_match(n, elements, dest) for n in names}


async def find_interest(category: str, dest: Destination, cuisine: str | None = None) -> list[dict]:
    """Up to INTEREST_LIMIT named places of one category around the destination's center.
    Prefers places whose opening_hours mention holidays, then any opening_hours, then notable ones."""
    key, value = INTEREST_TAGS[category]
    extra = ""
    if cuisine and category in CUISINE_CATEGORIES:
        extra = f'[cuisine~"(^|;){re.sub(r"[^a-z_]", "", cuisine.lower())}(;|$)"]'
    query = f"""[out:json][timeout:25];
nwr(around:{INTEREST_RADIUS_M},{dest.lat},{dest.lon})["{key}"="{value}"]["name"]{extra};
out center tags 200;"""
    elements = await overpass(query)

    def score(el):
        tags = el["tags"]
        hours = tags.get("opening_hours", "")
        lat, lon = _coords(el)
        return (-(4 * bool(re.search(r"\bPH\b", hours)) + 2 * bool(hours) + ("wikidata" in tags)), _distance_km(dest.lat, dest.lon, lat, lon))

    return sorted(elements, key=score)[:INTEREST_LIMIT]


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


def closure_text(c: ClosureStatus, holiday_name: str) -> str:
    when = f"on {c.holiday_date.isoformat()} ({holiday_name})"
    if c.status == "closed":
        return f'{c.place} is closed {when}: its OpenStreetMap hours say "{c.evidence}".'
    if c.status == "open":
        hours = f", {c.hours}" if c.hours else ""
        return f'{c.place} is open {when}{hours}: its OpenStreetMap hours say "{c.evidence}".'
    if c.evidence:
        return f'It is unknown whether {c.place} is open {when}: its OpenStreetMap hours ("{c.evidence}") say nothing about public holidays.'
    return f"It is unknown whether {c.place} is open {when}: OpenStreetMap lists no opening hours for it."


def holidays_by_date(holidays: list[Holiday]) -> dict[date, str]:
    return {h.date: h.name for h in holidays}
