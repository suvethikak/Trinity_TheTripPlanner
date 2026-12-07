"""Public holidays during the trip, fetched in code before the fan-out (Nager.Date API v4).

Only holidays of type "Public" count: Bank, School, Optional, and Observance days don't close places.
A regional holiday keeps its ISO 3166-2 codes, so Places can match it to where each place is.
A failed fetch is stated as a fact (holidays unknown), never as "no holidays".

A regional holiday's fact also says whether the destination's own region has it: lookup_region
asks OpenStreetMap's Nominatim which region (ISO 3166-2) a city is in. Places can reuse it to
fill Place.region. Nominatim's usage policy (https://operations.osmfoundation.org/policies/nominatim/):
at most 1 request per second for the whole app, an identifying User-Agent (http_cache.HEADERS),
results cached, light use only, and "© OpenStreetMap contributors" shown wherever its data is
used. So: one call per city per process (when the trip has a regional holiday, or when Places needs
the city's center), spaced at least NOMINATIM_GAP_SECONDS apart; a failed lookup keeps the
codes-only wording.

When Nager.Date has no data for a country (about 40, mostly in Asia: India, Thailand, the UAE, ...),
the python-holidays library (MIT, offline, no key) is the fallback: library_holidays. It names
regional holidays by subdivision, so they become ISO 3166-2 codes (IN-TN) like Nager.Date's. Lunar
dates (Eid, Diwali) outside the library's known tables carry "(estimated)" in their names; the fact
says so plainly instead of stating the date as certain. With the destination's region known, library
regional holidays elsewhere in the country are dropped, since some countries list dozens."""

import asyncio
import warnings
import time
from datetime import date

import holidays as holiday_library

from http_cache import NotFound, Unavailable, get_json
from schemas import Fact, Holiday, TripRequest

NAGER = "https://date.nager.at/api/v4/Holidays/{country}/{year}"
SOURCE = "Nager.Date (date.nager.at)"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
NOMINATIM_CREDIT = "destination's region from Nominatim, © OpenStreetMap contributors (ODbL)"
REGION_SOURCE = f"{SOURCE}; {NOMINATIM_CREDIT}"
LIBRARY_SOURCE = f"python-holidays library {holiday_library.__version__} (offline; Nager.Date has no data for this country)"
ESTIMATED = " (estimated)"  # the library's suffix for lunar dates it computes rather than looks up
NOMINATIM_GAP_SECONDS = 1.1  # the policy allows at most 1 request per second

_regions: dict[tuple[str, str], dict | None] = {}  # (city, country code) -> lookup_city, kept for the process
_locks: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}  # one per event loop (tests run several)
_last_nominatim_call = 0.0


def _level(key: str) -> int:
    """ISO3166-2-lvl4 -> 4: sort levels as numbers, so lvl10 comes after lvl4."""
    return int(key.rsplit("lvl", 1)[1]) if key.rsplit("lvl", 1)[-1].isdigit() else 99


async def _spaced_get(params: dict) -> list:
    """One Nominatim search, NOMINATIM_GAP_SECONDS after the last. Call it holding the lock."""
    global _last_nominatim_call
    wait = _last_nominatim_call + NOMINATIM_GAP_SECONDS - time.monotonic()
    if wait > 0:
        await asyncio.sleep(wait)
    try:
        return await get_json(NOMINATIM, params)
    finally:
        _last_nominatim_call = time.monotonic()


async def nominatim_search(params: dict) -> list:
    """A Nominatim search under the app-wide limit of one request per second (osm uses it when
    Overpass is busy). Raises NotFound or Unavailable from the API."""
    async with _locks.setdefault(asyncio.get_running_loop(), asyncio.Lock()):
        return await _spaced_get(params)


async def lookup_city(city: str, country_code: str) -> dict | None:
    """The city's center and region: {"lat": 48.1, "lon": 11.6, "region": lookup_region's dict or None},
    or None if Nominatim doesn't know the city. lat/lon are None when Nominatim gives none.
    Places reuses this for the destination's center. Raises NotFound or Unavailable from the API."""
    key = (city.strip().lower(), country_code.upper())
    if key in _regions:
        return _regions[key]
    lock = _locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
    async with lock:  # one request at a time, NOMINATIM_GAP_SECONDS apart
        if key in _regions:  # another call looked it up while this one waited
            return _regions[key]
        data = await _spaced_get({"q": city, "countrycodes": country_code.lower(), "format": "jsonv2",
                                  "addressdetails": 1, "limit": 1, "accept-language": "en"})
    found = None
    if data:
        address = data[0].get("address", {})
        levels = sorted((k for k in address if k.startswith("ISO3166-2-lvl")), key=_level)
        codes = [address[k] for k in levels]  # broadest first
        region = {"code": codes[0], "name": address.get("state") or address.get("region") or codes[0], "codes": codes} if codes else None
        lat, lon = data[0].get("lat"), data[0].get("lon")
        found = {"lat": float(lat) if lat is not None else None, "lon": float(lon) if lon is not None else None, "region": region}
    _regions[key] = found
    return found


async def lookup_region(city: str, country_code: str) -> dict | None:
    """The city's region as {"code": "DE-BY", "name": "Bavaria", "codes": [...every ISO 3166-2 level]},
    or None if Nominatim doesn't know the city. Raises NotFound or Unavailable from the API."""
    found = await lookup_city(city, country_code)
    return found["region"] if found else None


async def fetch_holidays(request: TripRequest) -> list[Holiday]:
    """Public holidays between the trip's start and end dates, both included, sorted by date.
    One call per calendar year the trip touches. Raises NotFound or Unavailable from the API."""
    holidays = []
    for year in range(request.start_date.year, request.end_date.year + 1):
        data = await get_json(NAGER.format(country=request.country_code.upper(), year=year))
        for h in data:
            day = date.fromisoformat(h["date"])
            if "Public" not in (h.get("holidayTypes") or []) or not request.start_date <= day <= request.end_date:
                continue
            regions = sorted(h.get("subdivisionCodes") or [])
            national = h.get("nationalHoliday", False) or not regions
            holidays.append(Holiday(date=day, name=h["name"], scope="national" if national else "regional",
                                    regions=[] if national else regions))
    return sorted(holidays, key=lambda h: (h.date, h.scope != "national", h.name))


def library_holidays(request: TripRequest) -> list[Holiday]:
    """Public holidays between the trip's dates from the python-holidays library, in the same shape as
    fetch_holidays. A holiday only some subdivisions have is regional, with their ISO 3166-2 codes.
    Names are in English where the library has it. Raises NotFound if the library lacks the country."""
    code = request.country_code.upper()
    years = range(request.start_date.year, request.end_date.year + 1)
    try:
        cls = holiday_library.country_holidays(code).__class__
    except NotImplementedError as e:
        raise NotFound(f"python-holidays has no data for {code}") from e
    language = "en_US" if "en_US" in (getattr(cls, "supported_languages", ()) or ()) else None

    def table(subdiv=None) -> dict:
        with warnings.catch_warnings():  # years outside its range warn; estimated names already say so
            warnings.simplefilter("ignore")
            found = holiday_library.country_holidays(code, subdiv=subdiv, years=years, language=language)
        return {(day, name): None for day, names in found.items() for name in names.split("; ")}

    national = table()
    regional: dict[tuple[date, str], list[str]] = {}
    for sub in getattr(cls, "subdivisions", ()) or ():
        for key in table(sub).keys() - national.keys():
            regional.setdefault(key, []).append(f"{code}-{sub}")
    picked = [Holiday(date=d, name=n, scope="national") for d, n in national] + [
        Holiday(date=d, name=n, scope="regional", regions=sorted(r)) for (d, n), r in regional.items()]
    return sorted((h for h in picked if request.start_date <= h.date <= request.end_date),
                  key=lambda h: (h.date, h.scope != "national", h.name))


def _regional_where(h: Holiday, request: TripRequest, region: dict | None, source: str = SOURCE) -> tuple[str, str]:
    """Where a regional holiday applies, and the fact's source. With the destination's region known,
    say whether it is one of them. The text names regions in plain words, never by code (ES-AN, DE-BY):
    the codes stay on Holiday.regions for Places."""
    where = f"only in some regions of {request.country}"
    if region is None:
        return where, source
    with_region = source.replace(SOURCE, REGION_SOURCE) if source == SOURCE else f"{source}; {NOMINATIM_CREDIT}"
    if any(c in h.regions for c in region["codes"]):
        return f"{where}, including {region['name']}, where {request.destination} is", with_region
    return f"{where}, not in {region['name']}, where {request.destination} is", with_region


def holiday_facts(holidays: list[Holiday], request: TripRequest, error: str | None = None,
                  region: dict | None = None, source: str = SOURCE) -> list[Fact]:
    """One citable fact per holiday, H1, H2, ..., so the Writer can cite them. When there are none,
    or the fetch failed, a single H1 says so. region (from lookup_region) says whether a regional
    holiday reaches the destination. source is Nager.Date or, as the fallback, LIBRARY_SOURCE.
    A name ending in " (estimated)" (library lunar dates) becomes a plain "estimated date" note."""
    span = f"between {request.start_date.isoformat()} and {request.end_date.isoformat()}"
    if error:
        return [Fact(id="H1", text=f"{error} Public holidays {span} are unknown.", source=source)]
    if not holidays:
        return [Fact(id="H1", text=f"There are no public holidays in {request.country} {span}.", source=source)]
    facts = []
    for i, h in enumerate(holidays, 1):
        where, cite = (f"nationwide in {request.country}", source) if h.scope == "national" else _regional_where(h, request, region, source)
        name, estimated = (h.name.removesuffix(ESTIMATED), True) if h.name.endswith(ESTIMATED) else (h.name, False)
        day = h.date.isoformat()
        text = (f"{name} is estimated to fall on {day} (a lunar-calendar date that may shift by a day or two), "
                f"a public holiday {where}." if estimated else f"{day} is {name}, a public holiday {where}.")
        facts.append(Fact(id=f"H{i}", text=text, source=cite))
    return facts


async def load_holidays(request: TripRequest) -> tuple[list[Holiday], list[Fact]]:
    """The trip's holidays and their facts. A failed fetch gives no holidays and a fact saying why."""
    source = SOURCE
    try:
        holidays = await fetch_holidays(request)
    except NotFound:
        try:
            holidays, source = library_holidays(request), LIBRARY_SOURCE
        except NotFound:
            return [], holiday_facts([], request, f"Neither Nager.Date nor the python-holidays library has holiday data "
                                                  f"for country code {request.country_code}.")
    except Unavailable:
        return [], holiday_facts([], request, "Nager.Date could not be reached (rate limited or down).")
    region = None
    if any(h.scope == "regional" for h in holidays):
        try:
            region = await lookup_region(request.destination, request.country_code)
        except Exception:  # noqa: BLE001 - any lookup failure keeps the codes-only wording
            region = None
    if region:  # for the page's calendar: does each regional holiday reach the destination?
        holidays = [h.model_copy(update={"destination_region": region["name"],
                                         "reaches_destination": any(c in h.regions for c in region["codes"])})
                    if h.scope == "regional" else h for h in holidays]
        if source == LIBRARY_SOURCE:  # the library lists every state's own days (India has 36): keep the destination's
            holidays = [h for h in holidays if h.reaches_destination is not False]
    return holidays, holiday_facts(holidays, request, region=region, source=source)
