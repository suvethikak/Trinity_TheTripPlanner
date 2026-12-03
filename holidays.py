"""Public holidays during the trip, fetched in code before the fan-out (Nager.Date API v4).

Only holidays of type "Public" count: Bank, School, Optional, and Observance days don't close places.
A regional holiday keeps its ISO 3166-2 codes, so Places can match it to where each place is.
A failed fetch is stated as a fact (holidays unknown), never as "no holidays"."""

from datetime import date

from http_cache import NotFound, Unavailable, get_json
from schemas import Fact, Holiday, TripRequest

NAGER = "https://date.nager.at/api/v4/Holidays/{country}/{year}"
SOURCE = "Nager.Date (date.nager.at)"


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


def holiday_facts(holidays: list[Holiday], request: TripRequest, error: str | None = None) -> list[Fact]:
    """One citable fact per holiday, H1, H2, ..., so the Writer can cite them. When there are none,
    or the fetch failed, a single H1 says so."""
    span = f"between {request.start_date.isoformat()} and {request.end_date.isoformat()}"
    if error:
        return [Fact(id="H1", text=f"{error} Public holidays {span} are unknown.", source=SOURCE)]
    if not holidays:
        return [Fact(id="H1", text=f"There are no public holidays in {request.country} {span}.", source=SOURCE)]
    facts = []
    for i, h in enumerate(holidays, 1):
        where = f"nationwide in {request.country}" if h.scope == "national" else "only in " + ", ".join(h.regions)
        facts.append(Fact(id=f"H{i}", text=f"{h.date.isoformat()} is {h.name}, a public holiday {where}.", source=SOURCE))
    return facts


async def load_holidays(request: TripRequest) -> tuple[list[Holiday], list[Fact]]:
    """The trip's holidays and their facts. A failed fetch gives no holidays and a fact saying why."""
    try:
        holidays = await fetch_holidays(request)
    except NotFound:
        return [], holiday_facts([], request, f"Nager.Date has no holiday data for country code {request.country_code}.")
    except Unavailable:
        return [], holiday_facts([], request, "Nager.Date could not be reached (rate limited or down).")
    return holidays, holiday_facts(holidays, request)
