"""Public holidays for the trip, fetched in code before the fan-out. Stub: fake data for now."""

from datetime import timedelta

from schemas import Fact, Holiday, TripRequest


def fetch_holidays(request: TripRequest) -> list[Holiday]:
    """Holidays between the trip's start and end dates. Stub: one national, one regional."""
    return [
        Holiday(date=request.start_date + timedelta(days=1), name="Fake National Day", scope="national"),
        Holiday(
            date=request.start_date + timedelta(days=2),
            name="Fake Regional Festival",
            scope="regional",
            regions=[f"{request.country_code}-01"],
        ),
    ]


def holiday_facts(holidays: list[Holiday]) -> list[Fact]:
    """One citable fact per holiday, H1, H2, ..., so the Writer can cite them."""
    facts = []
    for i, h in enumerate(holidays, 1):
        where = "nationwide" if h.scope == "national" else "in " + ", ".join(h.regions)
        facts.append(Fact(id=f"H{i}", text=f"{h.date.isoformat()} is {h.name}, a public holiday {where}.", source="Nager.Date (stub)"))
    return facts
