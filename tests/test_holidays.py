"""Holidays from Nager.Date v4. No network, no Gemini."""

import asyncio
from datetime import date

import holidays
from http_cache import NotFound, Unavailable
from schemas import TripRequest


def trip(start, end, code="DE", country="Germany"):
    return TripRequest(destination="Munich", country=country, country_code=code, start_date=start, end_date=end,
                       home_currency="USD", local_currency="EUR", request_text="hi")


def nager(by_year, places=None):
    """Fake Nager.Date by year, and fake Nominatim: places maps a city to its address (none: unknown)."""
    seen = []

    async def get_json(url, params=None):
        seen.append(url)
        if url == holidays.NOMINATIM:
            address = (places or {}).get(params["q"])
            return [{"address": address}] if address else []
        return by_year[int(url.rsplit("/", 1)[1])]

    return get_json, seen


BAVARIA = {"Munich": {"state": "Bavaria", "ISO3166-2-lvl4": "DE-BY", "country_code": "de"}}
BERLIN = {"Munich": {"state": "Berlin", "ISO3166-2-lvl4": "DE-BE", "country_code": "de"}}


def h(day, name, national=True, regions=None, types=("Public",)):
    return {"date": day, "name": name, "countryCode": "DE", "nationalHoliday": national,
            "subdivisionCodes": regions, "holidayTypes": list(types)}


Y2026 = [
    h("2026-12-24", "Christmas Eve", types=("Bank",)),
    h("2026-12-25", "Christmas Day"),
    h("2026-12-26", "St. Stephen's Day"),
    h("2026-12-31", "New Year's Eve", national=False, regions=["DE-BY"], types=("Optional",)),
]
Y2027 = [
    h("2027-01-01", "New Year's Day"),
    h("2027-01-06", "Epiphany", national=False, regions=["DE-ST", "DE-BW", "DE-BY"]),
    h("2027-04-02", "Good Friday"),
]


def run(coro):
    return asyncio.run(coro)


def test_trip_across_new_year_calls_both_years_and_keeps_only_public_days_in_range(monkeypatch):
    get_json, seen = nager({2026: Y2026, 2027: Y2027})
    monkeypatch.setattr(holidays, "get_json", get_json)
    got = run(holidays.fetch_holidays(trip(date(2026, 12, 25), date(2027, 1, 6))))
    assert seen == [holidays.NAGER.format(country="DE", year=2026), holidays.NAGER.format(country="DE", year=2027)]
    assert [(x.date.isoformat(), x.name, x.scope, x.regions) for x in got] == [
        ("2026-12-25", "Christmas Day", "national", []),
        ("2026-12-26", "St. Stephen's Day", "national", []),
        ("2027-01-01", "New Year's Day", "national", []),
        ("2027-01-06", "Epiphany", "regional", ["DE-BW", "DE-BY", "DE-ST"]),
    ]


def test_facts_name_regions_and_number_from_h1(monkeypatch):
    get_json, _ = nager({2027: Y2027})
    monkeypatch.setattr(holidays, "get_json", get_json)
    request = trip(date(2027, 1, 1), date(2027, 1, 6))
    hols, facts = run(holidays.load_holidays(request))
    assert [f.id for f in facts] == ["H1", "H2"]
    assert facts[0].text == "2027-01-01 is New Year's Day, a public holiday nationwide in Germany."
    assert facts[1].text == "2027-01-06 is Epiphany, a public holiday only in some regions of Germany."
    assert facts[1].source == holidays.SOURCE  # the fake Nominatim doesn't know Munich
    assert all("Nager.Date" in f.source for f in facts)


def test_no_holidays_is_one_fact(monkeypatch):
    get_json, _ = nager({2027: Y2027})
    monkeypatch.setattr(holidays, "get_json", get_json)
    hols, facts = run(holidays.load_holidays(trip(date(2027, 2, 1), date(2027, 2, 5))))
    assert hols == [] and len(facts) == 1
    assert facts[0].id == "H1" and "no public holidays" in facts[0].text


def test_regional_flag_without_codes_counts_as_national(monkeypatch):
    get_json, _ = nager({2027: [h("2027-01-01", "New Year's Day", national=False, regions=None)]})
    monkeypatch.setattr(holidays, "get_json", get_json)
    got = run(holidays.fetch_holidays(trip(date(2027, 1, 1), date(2027, 1, 1))))
    assert got[0].scope == "national"


def test_unknown_country_says_holidays_are_unknown(monkeypatch):
    async def missing(url, params=None):
        raise NotFound("404")

    monkeypatch.setattr(holidays, "get_json", missing)
    hols, facts = run(holidays.load_holidays(trip(date(2027, 1, 1), date(2027, 1, 2), code="XK", country="Kosovo")))
    assert hols == [] and "no holiday data for country code XK" in facts[0].text and "unknown" in facts[0].text


def test_unreachable_says_holidays_are_unknown(monkeypatch):
    async def busy(url, params=None):
        raise Unavailable("429")

    monkeypatch.setattr(holidays, "get_json", busy)
    hols, facts = run(holidays.load_holidays(trip(date(2027, 1, 1), date(2027, 1, 2))))
    assert hols == [] and "could not be reached" in facts[0].text and "unknown" in facts[0].text


def regional_facts(monkeypatch, places):
    get_json, seen = nager({2027: Y2027}, places)
    monkeypatch.setattr(holidays, "get_json", get_json)
    _, facts = run(holidays.load_holidays(trip(date(2027, 1, 1), date(2027, 1, 7))))
    return facts, seen


def test_regional_holiday_names_the_destination_region_when_it_has_it(monkeypatch):
    facts, _ = regional_facts(monkeypatch, BAVARIA)
    assert facts[1].text == ("2027-01-06 is Epiphany, a public holiday only in some regions of Germany, "
                             "including Bavaria, where Munich is.")
    assert "OpenStreetMap contributors" in facts[1].source
    assert facts[0].source == holidays.SOURCE  # national holidays don't use Nominatim


def test_regional_holiday_says_when_the_destination_region_does_not_have_it(monkeypatch):
    facts, _ = regional_facts(monkeypatch, BERLIN)
    assert facts[1].text.endswith(", not in Berlin, where Munich is.")


def test_no_nominatim_call_without_a_regional_holiday(monkeypatch):
    get_json, seen = nager({2026: Y2026}, BAVARIA)
    monkeypatch.setattr(holidays, "get_json", get_json)
    run(holidays.load_holidays(trip(date(2026, 12, 25), date(2026, 12, 26))))
    assert holidays.NOMINATIM not in seen


def test_region_is_looked_up_once_per_city(monkeypatch):
    get_json, seen = nager({2027: Y2027}, BAVARIA)
    monkeypatch.setattr(holidays, "get_json", get_json)
    for _ in range(2):
        run(holidays.load_holidays(trip(date(2027, 1, 1), date(2027, 1, 7))))
    assert seen.count(holidays.NOMINATIM) == 1


def test_failed_region_lookup_keeps_the_codes(monkeypatch):
    get_nager, _ = nager({2027: Y2027})

    async def get_json(url, params=None):
        if url == holidays.NOMINATIM:
            raise Unavailable("429")
        return await get_nager(url, params)

    monkeypatch.setattr(holidays, "get_json", get_json)
    _, facts = run(holidays.load_holidays(trip(date(2027, 1, 1), date(2027, 1, 7))))
    assert facts[1].text.endswith("only in some regions of Germany.") and facts[1].source == holidays.SOURCE


def test_lookups_are_spaced_by_the_policy_gap(monkeypatch):
    monkeypatch.setattr(holidays, "NOMINATIM_GAP_SECONDS", 1.1)
    sleeps = []

    async def fake_sleep(s):
        sleeps.append(s)

    async def get_json(url, params=None):
        return [{"address": {"state": params["q"], "ISO3166-2-lvl4": "DE-XX"}}]

    monkeypatch.setattr(holidays.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(holidays, "get_json", get_json)

    async def two():
        await holidays.lookup_region("A", "DE")
        await holidays.lookup_region("B", "DE")

    run(two())
    assert len(sleeps) == 1 and 1.0 < sleeps[0] <= 1.1


def test_regional_holiday_fields_for_the_page(monkeypatch):
    get_json, _ = nager({2027: Y2027}, BAVARIA)
    monkeypatch.setattr(holidays, "get_json", get_json)
    hols, _ = run(holidays.load_holidays(trip(date(2027, 1, 1), date(2027, 1, 7))))
    assert [(h.name, h.destination_region, h.reaches_destination) for h in hols] == [
        ("New Year's Day", None, None), ("Epiphany", "Bavaria", True)]


def test_city_center_and_regions_broadest_first(monkeypatch):
    async def get_json(url, params=None):
        return [{"lat": "48.14", "lon": "11.58", "address": {"state": "Bavaria", "ISO3166-2-lvl10": "DE-X-1", "ISO3166-2-lvl4": "DE-BY"}}]

    monkeypatch.setattr(holidays, "get_json", get_json)
    city = run(holidays.lookup_city("Munich", "DE"))
    assert (city["lat"], city["lon"]) == (48.14, 11.58)
    assert city["region"] == {"code": "DE-BY", "name": "Bavaria", "codes": ["DE-BY", "DE-X-1"]}  # lvl4 before lvl10
    assert run(holidays.lookup_region("Munich", "DE")) == city["region"]  # cached: same answer, no second call
