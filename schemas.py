"""Data shapes shared by every part of the trip briefing."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

# What a request can ask about. Each topic is one sub-agent, except holidays: they come from code,
# and the Places sub-agent checks the traveler's places against them.
Topic = Literal["weather", "holidays", "money", "guide"]
TOPICS: tuple[str, ...] = ("weather", "holidays", "money", "guide")
SCOPE_HELP = ("focused: the request asks one or two specific questions and nothing more, so the answer "
              "is short; full: anything else (help planning, a general briefing, no question at all)")


class TripRequest(BaseModel):
    """What the Parser makes of the form and the free-text request."""

    destination: str = Field(description="City or region as the traveler wrote it, e.g. 'Kyoto'")
    country: str = Field(description="Destination country's common English name, e.g. 'Japan'")
    country_code: str = Field(description="ISO 3166-1 alpha-2 code of the destination, e.g. 'JP'")
    start_date: date
    end_date: date
    home_currency: str = Field(description="ISO 4217 code, e.g. 'USD'")
    local_currency: str = Field(description="ISO 4217 code used at the destination, e.g. 'JPY'")
    places: list[str] = Field(default_factory=list, description="Specific places the traveler named")
    request_text: str = Field(description="The traveler's request, word for word")
    interests: list[str] = Field(default_factory=list, description="Interests the traveler named, e.g. 'food'")
    # Optional, with defaults that mean a full briefing, so code that builds a TripRequest without
    # them (Places, tests) keeps working.
    scope: Literal["focused", "full"] = Field("full", description=SCOPE_HELP)
    topics: list[Topic] = Field(default_factory=lambda: list(TOPICS),
                                description="Topics to answer: all four for full, only the asked ones for focused")


class ParsedRequest(BaseModel):
    """The Parser's raw reading of the form and request. Anything the traveler did not give stays
    empty: code fills defaults, checks the result, and builds the TripRequest (or asks for more)."""

    destination: str | None = Field(None, description="City or region the traveler named, e.g. 'Kyoto'; empty if none")
    country: str | None = Field(None, description="Its country's common English name, e.g. 'Japan'; empty if unsure")
    country_code: str | None = Field(None, description="ISO 3166-1 alpha-2 code, e.g. 'JP'; empty if unsure")
    start_date: date | None = Field(None, description="First trip day, only if the traveler gave it")
    end_date: date | None = Field(None, description="Last trip day, only if the traveler gave it")
    trip_days: int | None = Field(None, description="Trip length in days, only if given without an end date")
    home_currency: str | None = Field(None, description="Traveler's ISO 4217 code, only if given or clearly implied")
    local_currency: str | None = Field(None, description="ISO 4217 code used at the destination, e.g. 'JPY'")
    places: list[str] = Field(default_factory=list, description="Specific places the traveler named")
    request_text: str = Field("", description="The traveler's request, word for word")
    interests: list[str] = Field(default_factory=list, description="Interests the traveler named, e.g. 'food'")
    scope: Literal["focused", "full"] = Field("full", description=SCOPE_HELP)
    topics: list[Topic] = Field(default_factory=list, description="For focused: the topics its questions need. "
                                "For full: leave empty (code fills all four)")


class Holiday(BaseModel):
    date: date
    name: str
    scope: Literal["national", "regional"]
    regions: list[str] = Field(default_factory=list, description="ISO 3166-2 codes, empty if national")
    # Regional holidays only, filled in code from the destination's region (holidays.lookup_region);
    # None when it is national or the region is unknown.
    destination_region: str | None = Field(default=None, description="Name of the destination's region, e.g. 'Bavaria'")
    reaches_destination: bool | None = Field(default=None, description="Whether the holiday applies at the destination")


class Place(BaseModel):
    name: str
    city: str
    country: str
    region: str | None = Field(default=None, description="ISO 3166-2 code, to match regional holidays")
    type: str = Field(description="e.g. 'museum', 'restaurant', 'temple'")
    source: Literal["request", "tiktok", "instagram"]
    lat: float | None = None
    lon: float | None = None
    osm_id: str | None = None
    tiktok_url: str | None = None
    instagram_url: str | None = None


class ClosureStatus(BaseModel):
    """One place on one holiday. Unknown when OSM has no public-holiday info: never guess."""

    place: str
    holiday_date: date
    status: Literal["closed", "open", "unknown"]
    hours: str | None = Field(default=None, description="Opening hours that day, only when open")
    evidence: str | None = Field(default=None, description="The opening_hours tag it came from")


class Fact(BaseModel):
    """One citable fact. The Writer cites facts by id; code checks every id exists.

    The Writer (writer.py) relies on the id letters: every W (weather), H (holiday), and P (places)
    fact must be in the briefing, so Places gives one P fact per place closed or unknown on a holiday,
    not one per closure row. M1 is always the exchange rate (or that there is none), and is required
    too. G1 is required: the Guide's note that its advice is for the whole country when there is
    one, else its top fact. Other M and G facts are optional."""

    id: str = Field(description="Source letter plus a number from 1, one of W, H, P, M, G: e.g. W1, M1. "
                                "M1 is always the exchange rate, or that there is none")
    text: str
    source: str = Field(description="URL or name of the data source")
    # For the page's tiles and cards. Money facts: rate, cash, cards, tipping, or other (the model
    # picks). Guide facts: the Wikivoyage section, and whether it is country-wide (filled in code).
    topic: str | None = Field(default=None, description="Money facts: rate, cash, cards, tipping, or other. "
                              "Guide facts: leave empty (code fills the Wikivoyage section, or 'note')")
    country_wide: bool | None = Field(default=None, description="Leave empty: filled in code")


class WeatherDay(BaseModel):
    date: date
    mode: Literal["forecast", "historical"] = Field(description="Forecast within 16 days, averages beyond")
    high: float = Field(description="Degrees Celsius")
    low: float = Field(description="Degrees Celsius")
    precipitation: float = Field(description="Millimeters")
    weather_code: int | None = Field(default=None, description="WMO weather code: forecast, or the most common over past years")
    rain_chance: int | None = Field(default=None, description="Percent: forecast chance, or share of past years that were wet")


class WeatherFindings(BaseModel):
    days: list[WeatherDay]
    facts: list[Fact]


class RatePoint(BaseModel):
    date: date
    rate: float


class RateTrend(BaseModel):
    """The last 90 days of the rate, for a sparkline. Filled in code from Frankfurter."""

    from_date: date
    from_rate: float
    change_percent: float
    low: float
    high: float
    series: list[RatePoint]


class MoneyFindings(BaseModel):
    rate: float | None = Field(description="1 home_currency = rate local_currency; null when no rate is available")
    rate_date: date | None = Field(description="Date of the rate; null when no rate is available")
    facts: list[Fact]
    # Filled in code (subagents/money.py finish_money), never by the model.
    base: str | None = Field(default=None, description="Home currency, ISO 4217")
    quote: str | None = Field(default=None, description="Local currency, ISO 4217")
    trend: RateTrend | None = None


class GuideFindings(BaseModel):
    facts: list[Fact]


class PlacesFindings(BaseModel):
    places: list[Place]
    closures: list[ClosureStatus]
    facts: list[Fact]
