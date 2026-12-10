"""OpenStreetMap: things to do near the destination. Free, no API key. Plain code, no model calls.

Overpass finds places by tag (a museum, a ramen restaurant) or by name near the center. When
Overpass is busy, Nominatim (OSM's search) is the backup: it lists places of one kind in a box
around the center, or finds one place by name. Nominatim's usage policy applies (one request a
second for the whole app: public_holidays.nominatim_search). Overpass answers are cached on disk; errors
are never cached. The Nominatim backup is adapted from find_restaurants in Pam the Party Planner
(github.com/suvethikak/pam-the-party-planner).

Each place comes back as a small dict ("props"): name, place_id ("node/123"), lat, lon, and its OSM
tags. Its one-line description is Wikidata's when it has a Wikidata id ("Shinto shrine in
Fushimi-ku, Kyoto, Japan", one batched call), else OSM's own description tag, else its kind and
neighborhood ("Ramen restaurant in Nakagyo"). Nothing is made up.
"""

import asyncio
import json
import math
import os
import re
import tempfile
import unicodedata
import weakref
from dataclasses import dataclass
from pathlib import Path

import httpx

import public_holidays
import http_cache
from http_cache import get_json

OVERPASS_URL = os.environ.get("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
# Public mirror, used when the main server stays busy after one retry.
FALLBACK_URL = os.environ.get("OVERPASS_FALLBACK_URL", "https://overpass.private.coffee/api/interpreter")
RETRY_WAIT_SECONDS = 3.0
REQUEST_TIMEOUT = 30  # seconds per request; queries ask the server for at most 25
CACHE_FILE = Path(os.environ.get("CACHE_DIR", Path(tempfile.gettempdir()) / "trip-briefing")) / "overpass.json"
WIKIDATA_URL = "https://www.wikidata.org/w/api.php"
SOURCE = "OpenStreetMap contributors (ODbL), via Overpass and Nominatim"

NAMED_RADIUS_M = 25_000  # a place the traveler named may be further out
RADIUS_M = 5_000  # interests and top sights: around the center
PER_INTEREST = 5
TOP_SIGHTS = 6
TOP_SIGHTS_PER_KIND = 2  # a mix, not six temples
# Half the Nominatim backup's search box, lon and lat degrees: food about 2.5 km each way, sights about 5 km,
# a named place about 25 km.
FOOD_BOX_DEG, SIGHT_BOX_DEG, NAMED_BOX_DEG = (0.03, 0.025), (0.06, 0.05), (0.3, 0.25)


def _c(key: str, value: str, phrase: str | None = None, religion: tuple[str, ...] = ()) -> dict:
    """One interest category: its OSM tag, Nominatim's special phrase for it ("" if none), a religion filter."""
    return {"tag": (key, value), "phrase": value.replace("_", " ") if phrase is None else phrase, "religion": religion}


# Interest categories the Places agent picks from.
CATEGORIES: dict[str, dict] = {
    "sights": _c("tourism", "attraction"),
    "attraction": _c("tourism", "attraction"),
    "viewpoint": _c("tourism", "viewpoint"),
    "museum": _c("tourism", "museum"),
    "gallery": _c("tourism", "gallery"),
    "theatre": _c("amenity", "theatre"),
    "cinema": _c("amenity", "cinema"),
    "zoo": _c("tourism", "zoo"),
    "aquarium": _c("tourism", "aquarium"),
    "theme_park": _c("tourism", "theme_park"),
    "temple": _c("amenity", "place_of_worship", religion=("buddhist", "hindu", "jain")),
    "shrine": _c("amenity", "place_of_worship", religion=("shinto",)),
    "church": _c("amenity", "place_of_worship", religion=("christian",)),
    "place_of_worship": _c("amenity", "place_of_worship"),
    "castle": _c("historic", "castle"),
    "monument": _c("historic", "monument"),
    "ruins": _c("historic", "ruins"),
    "unesco": _c("heritage", "1", phrase=""),  # World Heritage: no Nominatim phrase
    "restaurant": _c("amenity", "restaurant"),
    "fast_food": _c("amenity", "fast_food"),
    "cafe": _c("amenity", "cafe"),
    "bar": _c("amenity", "bar"),
    "pub": _c("amenity", "pub"),
    "ice_cream": _c("amenity", "ice_cream"),
    "bakery": _c("shop", "bakery"),
    "marketplace": _c("amenity", "marketplace"),
    "mall": _c("shop", "mall"),
    "bookshop": _c("shop", "books", phrase="bookshop"),
    "park": _c("leisure", "park"),
    "garden": _c("leisure", "garden"),
    "public_bath": _c("amenity", "public_bath"),
    "hot_spring": _c("natural", "hot_spring"),
    "beach": _c("natural", "beach"),
    "mountain": _c("natural", "peak"),
}
FOOD = {"restaurant", "fast_food", "cafe", "bar", "pub", "ice_cream", "bakery"}
CUISINE_CATEGORIES = {"restaurant", "fast_food", "cafe"}
# Places to stay: OSM tourism=<kind>, with Nominatim's phrase for each (the backup).
LODGING = {"hotel": "hotel", "apartment": "apartment", "guest_house": "guest house", "hostel": "hostel", "motel": "motel"}
STAYS = 8
STAYS_PER_KIND = 4  # a mix of kinds, unless one is preferred
# Well-known sights: these kinds, with a Wikidata entry (a stand-in for "famous").
TOP_SIGHT_CATEGORIES = ("museum", "castle", "place_of_worship", "attraction")

POI_KEYS = ("tourism", "amenity", "shop", "historic", "leisure", "natural", "craft", "building")
# A bus stop or street named "Louvre" is not the Louvre.
NOT_A_PLACE_KEYS = ("highway", "railway", "public_transport", "route", "boundary", "place", "waterway")
NAME_KEYS = ("name", "name:en")  # fixed keys: Overpass can use its index, unlike a key regex
RELIGIONS = {"buddhist": "Buddhist temple", "shinto": "Shinto shrine", "christian": "church", "muslim": "mosque",
             "jewish": "synagogue", "hindu": "Hindu temple", "sikh": "gurdwara", "jain": "Jain temple"}
KIND_NAMES = {"guest_house": "guesthouse", "books": "bookshop", "mall": "shopping mall", "peak": "mountain", "hot_spring": "hot spring"}


class MapError(Exception):
    """Neither Overpass nor Nominatim could answer."""


class OverpassError(Exception):
    pass


# --- Overpass: HTTP and cache ---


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
    """After one Overpass failure in a run, its later queries go straight to the Nominatim backup: a
    failed query has already tried three times (up to ~90 s). Cached answers still count."""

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
            raise OverpassError(breaker.error)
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
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, headers={"User-Agent": http_cache.USER_AGENT}) as client:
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


# --- Elements and props ---


def _regex(text: str) -> str:
    """Overpass regex for a name, case-insensitive at the call site. Punctuation matches any char."""
    return re.sub(r"[^\w\s'&-]", ".", text.strip())


def _coords(el: dict) -> tuple[float | None, float | None]:
    if "lat" in el:
        return float(el["lat"]), float(el["lon"])
    center = el.get("center") or {}
    return center.get("lat"), center.get("lon")


def _distance_km(lat1, lon1, lat2, lon2) -> float:
    if None in (lat1, lon1, lat2, lon2):
        return math.inf
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def props_of(el: dict) -> dict:
    """An Overpass element (or a Nominatim result in its shape) as the props Places uses."""
    tags = el.get("tags", {})
    lat, lon = _coords(el)
    return {"name": tags.get("name:en") or tags.get("name"), "place_id": f"{el['type']}/{el['id']}",
            "lat": lat, "lon": lon, "tags": tags}


def _from_nominatim(r: dict) -> dict | None:
    """A Nominatim result as an Overpass-shaped element, or None if it has no name or isn't a place."""
    if not r.get("name") or r.get("osm_type") not in ("node", "way", "relation") or r.get("category") in NOT_A_PLACE_KEYS:
        return None
    tags = {**(r.get("extratags") or {}), "name": r["name"], r.get("category") or "place": r.get("type")}
    return {"type": r["osm_type"], "id": r["osm_id"], "lat": float(r["lat"]), "lon": float(r["lon"]), "tags": tags}


def _ranked(elements: list[dict], lat: float, lon: float, limit: int, per_kind: int | None = None) -> list[dict]:
    """Named places as props, each once, those with a Wikidata entry first, then nearest; at most
    per_kind of one kind."""
    out, seen, kinds = [], set(), {}

    def key(el):
        clat, clon = _coords(el)
        return ("wikidata" not in el.get("tags", {}), _distance_km(lat, lon, clat, clon))

    for el in sorted(elements, key=key):
        p = props_of(el)
        kind = kind_of(p)
        if not p["name"] or p["place_id"] in seen or (per_kind and kinds.get(kind, 0) >= per_kind):
            continue
        seen.add(p["place_id"])
        kinds[kind] = kinds.get(kind, 0) + 1
        out.append(p)
    return out[:limit]


def _box(lat: float, lon: float, deg: tuple[float, float]) -> str:
    dlon, dlat = deg
    return ",".join(f"{v:.5f}".rstrip("0").rstrip(".") for v in (lon - dlon, lat + dlat, lon + dlon, lat - dlat))


async def _nominatim(params: dict) -> list[dict]:
    try:
        return await public_holidays.nominatim_search({**params, "format": "jsonv2", "extratags": 1, "accept-language": "en"})
    except Exception as e:  # noqa: BLE001 - NotFound, Unavailable, network: no answer
        raise MapError(f"OpenStreetMap could not be reached ({type(e).__name__})") from e


# --- Things to do ---


def _cuisine(cuisine: str | None) -> str:
    """Letters only, as OSM writes it ("ice cream" -> "ice_cream"), so the model can't change a query."""
    return re.sub(r"[^a-z ]", "", (cuisine or "").lower()).strip().replace(" ", "_")


def _filters(category: str, cuisine: str | None) -> str:
    """Overpass tag filters for one category: its tag, a religion, a cuisine."""
    c = CATEGORIES[category]
    key, value = c["tag"]
    out = f'["{key}"="{value}"]["name"]'
    if c["religion"]:
        out += f'["religion"~"^({"|".join(c["religion"])})$"]'
    if (kind := _cuisine(cuisine)) and category in CUISINE_CATEGORIES:
        out += f'["cuisine"~"(^|;){kind}(;|$)",i]'
    return out


def _matches(el: dict, category: str, cuisine: str | None) -> bool:
    """Whether a Nominatim backup result fits the category (Nominatim can't filter by religion or cuisine)."""
    c, tags = CATEGORIES[category], el["tags"]
    key, value = c["tag"]
    if tags.get(key) != value or (c["religion"] and tags.get("religion") not in c["religion"]):
        return False
    kind = _cuisine(cuisine)
    return not (kind and category in CUISINE_CATEGORIES and kind not in tags.get("cuisine", "").lower().split(";"))


async def _nearby_backup(category: str, lat: float, lon: float, cuisine: str | None = None, notable: bool = False) -> list[dict]:
    """Nominatim lists up to 40 places of one kind in a box around the center; filters run here."""
    phrase = CATEGORIES[category]["phrase"]
    if not phrase:
        return []
    deg = FOOD_BOX_DEG if category in FOOD else SIGHT_BOX_DEG
    results = await _nominatim({"q": f"[{phrase}]", "viewbox": _box(lat, lon, deg), "bounded": 1, "limit": 40})
    elements = [el for el in map(_from_nominatim, results) if el and _matches(el, category, cuisine)]
    return [el for el in elements if "wikidata" in el["tags"]] if notable else elements


async def nearby(category: str, lat: float, lon: float, cuisine: str | None = None, breaker: Breaker | None = None,
                 limit: int = PER_INTEREST) -> list[dict]:
    """Up to limit named places of one category around a point, as props: Overpass, else Nominatim.
    Raises MapError when neither answers."""
    query = f"[out:json][timeout:25];\nnwr(around:{RADIUS_M},{lat},{lon}){_filters(category, cuisine)};\nout center tags 200;"
    try:
        elements = await overpass(query, breaker)
    except OverpassError:
        elements = await _nearby_backup(category, lat, lon, cuisine)
    return _ranked(elements, lat, lon, limit)


async def top_sights(lat: float, lon: float, breaker: Breaker | None = None) -> list[dict]:
    """Up to TOP_SIGHTS well-known sights near a point (TOP_SIGHT_CATEGORIES with a Wikidata entry),
    at most TOP_SIGHTS_PER_KIND of one kind: Overpass, else Nominatim. Raises MapError when neither answers."""
    around = f"around:{RADIUS_M},{lat},{lon}"
    parts = "\n".join(f"  nwr({around}){_filters(c, None)}[\"wikidata\"];" for c in TOP_SIGHT_CATEGORIES)
    try:
        elements = await overpass(f"[out:json][timeout:25];\n(\n{parts}\n);\nout center tags 300;", breaker)
    except OverpassError:
        elements = []
        for category in TOP_SIGHT_CATEGORIES:
            elements += await _nearby_backup(category, lat, lon, notable=True)
    return _ranked(elements, lat, lon, TOP_SIGHTS, per_kind=TOP_SIGHTS_PER_KIND)


def is_stay(props: dict) -> bool:
    """Whether a place is somewhere to stay (a hotel, hostel, guesthouse, apartment, or motel)."""
    return (props.get("tags") or {}).get("tourism") in LODGING


async def stays(lat: float, lon: float, prefer: tuple[str, ...] = (), breaker: Breaker | None = None) -> list[dict]:
    """Up to STAYS named places to stay near a point, as props: the preferred LODGING kinds first (an
    apartment for a traveler who wants a washer), then nearest, at most STAYS_PER_KIND of the other
    kinds. Overpass, else Nominatim. Raises MapError when neither answers. OSM has no prices,
    availability, or in-room amenities: the booking sites check those."""
    kinds = "|".join(LODGING)
    query = f'[out:json][timeout:25];\nnwr(around:{RADIUS_M},{lat},{lon})["tourism"~"^({kinds})$"]["name"];\nout center tags 300;'
    try:
        elements = await overpass(query, breaker)
    except OverpassError:
        elements = []
        for kind in (*prefer, *(k for k in LODGING if k not in prefer))[:3]:  # one request a second: a few kinds
            results = await _nominatim({"q": f"[{LODGING[kind]}]", "viewbox": _box(lat, lon, FOOD_BOX_DEG), "bounded": 1, "limit": 20})
            elements += [el for el in map(_from_nominatim, results) if el and el["tags"].get("tourism") == kind]
    out, seen, per_kind = [], set(), {}

    def key(el):
        clat, clon = _coords(el)
        return (el["tags"].get("tourism") not in prefer, _distance_km(lat, lon, clat, clon))

    for el in sorted(elements, key=key):
        p = props_of(el)
        kind = p["tags"].get("tourism")
        if not p["name"] or p["place_id"] in seen or (kind not in prefer and per_kind.get(kind, 0) >= STAYS_PER_KIND):
            continue
        seen.add(p["place_id"])
        per_kind[kind] = per_kind.get(kind, 0) + 1
        out.append(p)
    return out[:STAYS]


def _is_poi(tags: dict) -> bool:
    return not any(k in tags for k in NOT_A_PLACE_KEYS) or any(k in tags for k in POI_KEYS[:-1])


def best_match(name: str, elements: list[dict], lat: float, lon: float) -> dict | None:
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
        clat, clon = _coords(el)
        return (-(4 * exact + 3 * poi + 2 * ("wikidata" in tags)), _distance_km(lat, lon, clat, clon))

    return min(candidates, key=score)


def _words(name: str) -> set[str]:
    """A name's words: casefolded, accents and punctuation dropped, without "the", "and", "of"."""
    text = unicodedata.normalize("NFKD", name.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return set(re.findall(r"\w+", text)) - {"the", "and", "of"}


def _named_match(name: str, elements: list[dict], lat: float, lon: float) -> dict | None:
    """Nominatim's free-text search returns near misses ("Bull Hill" -> "The Black Bull"): keep a
    result only if its name holds the name asked for (as best_match requires of Overpass), or if
    at least two thirds of the shorter name's words are in the other ("Sensō-ji" for "Senso-ji",
    "Frida Kahlo Museum" for "Museo Frida Kahlo"; "The Black Bull" shares one of "Bull Hill"'s two)."""
    exact = best_match(name, elements, lat, lon)
    if exact:
        return exact
    wanted = _words(name)

    def overlap(el) -> float:
        own = _words(el["tags"]["name"])
        shorter = min(len(wanted), len(own))
        return len(wanted & own) / shorter if shorter else 0

    best = max(elements, key=overlap, default=None)
    return best if best is not None and overlap(best) >= 2 / 3 else None


async def by_names(names: list[str], lat: float, lon: float, breaker: Breaker | None = None) -> dict[str, dict | None]:
    """Each name -> its place near a point as props (None if not found): one Overpass query for all
    names, else one Nominatim search per name. Raises MapError when neither answers."""
    names = [n for n in dict.fromkeys(n.strip() for n in names) if n]
    if not names:
        return {}
    parts = "\n".join(f'  nwr(around:{NAMED_RADIUS_M},{lat},{lon})["{key}"~"{_regex(n)}",i];' for n in names for key in NAME_KEYS)
    try:
        elements = await overpass(f"[out:json][timeout:25];\n(\n{parts}\n);\nout center tags 300;", breaker)
        found = {n: best_match(n, elements, lat, lon) for n in names}
    except OverpassError:
        found = {}
        for n in names:  # one at a time: Nominatim allows one request a second
            results = await _nominatim({"q": n, "viewbox": _box(lat, lon, NAMED_BOX_DEG), "bounded": 1, "limit": 3})
            found[n] = _named_match(n, [el for el in map(_from_nominatim, results) if el], lat, lon)
    return {n: props_of(el) if el else None for n, el in found.items()}


# --- What a place is ---


def wikidata_id(props: dict) -> str | None:
    qid = (props.get("tags") or {}).get("wikidata")
    return qid if isinstance(qid, str) and re.fullmatch(r"Q\d+", qid) else None


def kind_of(props: dict) -> str:
    """What a place is, in plain words, from its OSM tags: "ramen restaurant", "Shinto shrine", "museum"."""
    tags = props.get("tags") or {}
    if tags.get("amenity") == "place_of_worship":
        return RELIGIONS.get(tags.get("religion"), "place of worship")
    # Most telling first: a castle is also a tourist attraction; a museum may be a historic building
    picks = [("tourism", lambda v: v not in ("attraction", "yes")), ("historic", lambda v: v not in ("building", "yes")),
             ("amenity", lambda v: True), ("leisure", lambda v: True), ("shop", lambda v: v != "yes"),
             ("natural", lambda v: True), ("tourism", lambda v: v != "yes")]
    for key, ok in picks:
        value = tags.get(key)
        if value and ok(value):
            kind = KIND_NAMES.get(value, value.replace("_", " "))
            cuisine = tags.get("cuisine", "").split(";")[0].strip().replace("_", " ")
            if value in CUISINE_CATEGORIES and cuisine and cuisine.casefold() != kind:
                return f"{cuisine} {kind}"
            return kind
    return "place"


def describe(props: dict, wikidata: str | None = None, city: str | None = None) -> str:
    """One line on what a place is: Wikidata's description, else OSM's description tag, else its kind
    and neighborhood."""
    tags = props.get("tags") or {}
    text = wikidata or tags.get("description:en") or tags.get("description")
    if text and 8 <= len(text) <= 160:
        return text[0].upper() + text[1:]
    kind = kind_of(props)
    area = tags.get("addr:suburb") or tags.get("addr:district") or tags.get("addr:city") or city
    kind = kind[0].upper() + kind[1:]
    return f"{kind} in {area}" if area else kind


async def wikidata_descriptions(ids: list[str]) -> dict[str, str]:
    """English Wikidata descriptions by id, one call for up to 50 ids. {} if Wikidata can't answer."""
    ids = list(dict.fromkeys(ids))[:50]
    if not ids:
        return {}
    try:
        data = await get_json(WIKIDATA_URL, {"action": "wbgetentities", "ids": "|".join(ids), "props": "descriptions",
                                             "languages": "en", "format": "json"})
    except Exception:  # noqa: BLE001 - descriptions are a nice-to-have: fall back to the tags
        return {}
    out = {}
    for qid, entity in (data.get("entities") or {}).items():
        text = ((entity.get("descriptions") or {}).get("en") or {}).get("value")
        if text:
            out[qid] = text
    return out
