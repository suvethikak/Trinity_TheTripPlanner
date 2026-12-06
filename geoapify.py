"""Geoapify (https://www.geoapify.com): things to do near the destination. Plain code, no model calls.

Places API: places of a category near a point. Geocoding API: one place by its name near a point.
Free plan: 3,000 credits a day, no credit card (Places: 20 places per credit; geocoding: 1 per
request). The key comes from GEOAPIFY_API_KEY and is never committed or logged. Data is
OpenStreetMap's: credit "© OpenStreetMap contributors" with it.

A place's one-line description: Wikidata's description when the place has a Wikidata id
("Shinto shrine in Fushimi-ku, Kyoto, Japan", one batched call per lookup), else its kind and
neighborhood ("Ramen restaurant in Nakagyo Ward"). Nothing is made up.
"""

import asyncio
import os
import re

from http_cache import get_json

PLACES_URL = "https://api.geoapify.com/v2/places"
GEOCODE_URL = "https://api.geoapify.com/v1/geocode/search"
WIKIDATA_URL = "https://www.wikidata.org/w/api.php"
SOURCE = "Geoapify (geoapify.com), © OpenStreetMap contributors (ODbL)"

RADIUS_M = 5_000  # interests and top sights: around the center
NAMED_RADIUS_M = 25_000  # a place the traveler named may be further out
PER_INTEREST = 5
TOP_SIGHTS = 6
CONCURRENCY = 4  # name lookups at once: the free plan's per-second limit isn't documented

# Interest categories the Places agent picks from -> Geoapify category.
CATEGORIES: dict[str, str] = {
    "sights": "tourism.sights",
    "attraction": "tourism.attraction",
    "viewpoint": "tourism.attraction.viewpoint",
    "museum": "entertainment.museum",
    "gallery": "entertainment.culture.gallery",
    "theatre": "entertainment.culture.theatre",
    "cinema": "entertainment.cinema",
    "zoo": "entertainment.zoo",
    "aquarium": "entertainment.aquarium",
    "theme_park": "entertainment.theme_park",
    "temple": "tourism.sights.place_of_worship.temple",
    "shrine": "tourism.sights.place_of_worship.shrine",
    "church": "tourism.sights.place_of_worship.church",
    "place_of_worship": "tourism.sights.place_of_worship",
    "castle": "tourism.sights.castle",
    "monument": "tourism.sights.memorial.monument",
    "ruins": "tourism.sights.ruines",  # Geoapify's spelling
    "unesco": "heritage.unesco",
    "restaurant": "catering.restaurant",
    "fast_food": "catering.fast_food",
    "cafe": "catering.cafe",
    "bar": "catering.bar",
    "pub": "catering.pub",
    "ice_cream": "catering.ice_cream",
    "bakery": "commercial.food_and_drink.bakery",
    "marketplace": "commercial.marketplace",
    "mall": "commercial.shopping_mall",
    "bookshop": "commercial.books",
    "park": "leisure.park",
    "garden": "leisure.park.garden",
    "public_bath": "leisure.spa.public_bath",
    "hot_spring": "natural.water.hot_spring",
    "beach": "beach",
    "mountain": "natural.mountain.peak",
}
# Kinds Geoapify lists under a food category, e.g. catering.restaurant.ramen.
KINDS = {
    "restaurant": frozenset(
        "afghan african american arab argentinian asian austrian balkan barbecue bavarian beef_bowl belgian "
        "bolivian brazilian burger caribbean chicken chili chinese croatian cuban curry czech danish dumpling "
        "ethiopian european filipino fish fish_and_chips french friture georgian german greek hawaiian hungarian "
        "indian indonesian international irish italian jamaican japanese kebab korean latin_american lebanese "
        "malay malaysian mediterranean mexican moroccan nepalese noodle oriental pakistani persian peruvian pita "
        "pizza portuguese ramen regional russian sandwich seafood soup spanish steak_house sushi swedish syrian "
        "tacos taiwanese tapas tex-mex thai turkish ukrainian uzbek vietnamese western wings".split()),
    "cafe": frozenset("bubble_tea cake coffee coffee_shop crepe dessert donut frozen_yogurt ice_cream tea waffle".split()),
    "fast_food": frozenset(
        "burger fish_and_chips hot_dog kebab noodle pita pizza ramen salad sandwich soup tacos tapas wings".split()),
}
# Well-known sights: these categories, ranked with a Wikidata entry first.
TOP_SIGHT_CATEGORIES = "tourism.sights,tourism.attraction,entertainment.museum,heritage"
# Category groups that say what a place is (others, like "building" or "wheelchair", don't).
KIND_GROUPS = ("tourism", "entertainment", "catering", "commercial", "religion", "leisure", "heritage", "beach", "natural")
RELIGIONS = {"buddhism": "Buddhist temple", "shinto": "Shinto shrine", "christianity": "church", "islam": "mosque",
             "judaism": "synagogue", "hinduism": "Hindu temple", "sikhism": "gurdwara"}
NOT_A_PLACE = {"street", "postcode", "city", "county", "state", "country"}  # geocoding result types


class GeoapifyError(Exception):
    """Geoapify could not answer: no key, rate limited, down, or a bad request."""


def _key() -> str:
    key = os.environ.get("GEOAPIFY_API_KEY")
    if not key:
        raise GeoapifyError("GEOAPIFY_API_KEY is not set")
    return key


async def _get(url: str, params: dict) -> dict:
    """One Geoapify GET. Errors carry the URL only, never the key."""
    try:
        return await get_json(url, {**params, "apiKey": _key()})
    except GeoapifyError:
        raise
    except Exception as e:  # noqa: BLE001 - NotFound, Unavailable, network errors: all mean no answer
        raise GeoapifyError(f"Geoapify could not be reached ({type(e).__name__})") from e


def category_for(category: str, cuisine: str | None = None) -> str:
    """The Geoapify category for an interest category, narrowed by a cuisine it lists ("ramen")."""
    kind = re.sub(r"[^a-z_ -]", "", (cuisine or "").lower()).strip().replace(" ", "_")
    return f"{CATEGORIES[category]}.{kind}" if kind in KINDS.get(category, ()) else CATEGORIES[category]


def wikidata_id(props: dict) -> str | None:
    raw = (props.get("datasource") or {}).get("raw") or {}
    qid = raw.get("wikidata")
    return qid if isinstance(qid, str) and re.fullmatch(r"Q\d+", qid) else None


def _ranked(found: list[dict], limit: int) -> list[dict]:
    """Named places, each once, those with a Wikidata entry first (a stand-in for well-known), then nearest."""
    seen, out = set(), []
    for p in sorted(found, key=lambda p: (wikidata_id(p) is None, p.get("distance", 0))):
        key = p.get("place_id") or p["name"].casefold()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out[:limit]


async def nearby(categories: str, lat: float, lon: float, limit: int = PER_INTEREST, radius_m: int = RADIUS_M) -> list[dict]:
    """Up to limit named places of these categories (comma-separated) around a point, as Geoapify properties."""
    data = await _get(PLACES_URL, {"categories": categories, "filter": f"circle:{lon},{lat},{radius_m}",
                                   "bias": f"proximity:{lon},{lat}", "limit": max(limit * 4, 20), "lang": "en"})
    found = [f.get("properties") or {} for f in data.get("features", [])]
    return _ranked([p for p in found if p.get("name")], limit)


async def by_name(name: str, lat: float, lon: float, radius_m: int = NAMED_RADIUS_M) -> dict | None:
    """The place a name refers to near a point (Geoapify geocoding), or None if it finds no such place."""
    data = await _get(GEOCODE_URL, {"text": name, "filter": f"circle:{lon},{lat},{radius_m}",
                                    "bias": f"proximity:{lon},{lat}", "format": "json", "limit": 1, "lang": "en"})
    results = [r for r in data.get("results", []) if r.get("name") and r.get("result_type") not in NOT_A_PLACE]
    return results[0] if results else None


async def by_names(names: list[str], lat: float, lon: float) -> dict[str, dict | None]:
    """by_name for each name, a few at a time. A failure raises GeoapifyError after the others finish."""
    gate = asyncio.Semaphore(CONCURRENCY)

    async def one(name):
        async with gate:
            return await by_name(name, lat, lon)

    results = await asyncio.gather(*(one(n) for n in names), return_exceptions=True)
    errors = [r for r in results if isinstance(r, Exception)]
    if errors:
        raise errors[0] if isinstance(errors[0], GeoapifyError) else GeoapifyError(str(errors[0]))
    return dict(zip(names, results))


def kind_of(props: dict) -> str:
    """What a place is, in plain words, from its most specific category: "ramen restaurant", "temple"."""
    cats = props.get("categories") or ([props["category"]] if props.get("category") else [])
    cats = [c for c in cats if c.split(".")[0] in KIND_GROUPS]
    if not cats:
        return "place"
    parts = max(cats, key=lambda c: c.count(".")).split(".")
    if parts[0] == "religion" and parts[-1] in RELIGIONS:
        return RELIGIONS[parts[-1]]
    if parts[0] == "catering" and len(parts) == 3 and parts[1] in ("restaurant", "fast_food"):
        return f"{parts[2].replace('_', ' ')} {'restaurant' if parts[1] == 'restaurant' else 'fast food'}"
    if parts[0] == "catering" and len(parts) == 3:  # catering.cafe.coffee -> cafe
        return parts[1].replace("_", " ")
    return {"ruines": "ruins", "unesco": "UNESCO World Heritage site"}.get(parts[-1], parts[-1].replace("_", " "))


def area_of(props: dict) -> str | None:
    return props.get("suburb") or props.get("district") or props.get("city")


def describe(props: dict, wikidata: str | None = None) -> str:
    """One line on what a place is and where: Wikidata's description if given, else kind and area."""
    if wikidata:
        return wikidata[0].upper() + wikidata[1:]
    kind, area = kind_of(props), area_of(props)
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
    except Exception:  # noqa: BLE001 - descriptions are a nice-to-have: fall back to kind and area
        return {}
    out = {}
    for qid, entity in (data.get("entities") or {}).items():
        text = ((entity.get("descriptions") or {}).get("en") or {}).get("value")
        if text:
            out[qid] = text
    return out
