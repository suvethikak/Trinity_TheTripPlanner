"""Data shapes shared by every part of the trip briefing."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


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


class Holiday(BaseModel):
    date: date
    name: str
    scope: Literal["national", "regional"]
    regions: list[str] = Field(default_factory=list, description="ISO 3166-2 codes, empty if national")


class Place(BaseModel):
    name: str
    city: str
    country: str
    region: str | None = Field(default=None, description="ISO 3166-2 code, to match regional holidays")
    type: str = Field(description="e.g. 'museum', 'restaurant', 'temple'")
    source: Literal["request", "tiktok"]
    lat: float | None = None
    lon: float | None = None
    osm_id: str | None = None
    tiktok_url: str | None = None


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
    too. At least one G (guide) fact is used; other M and G facts are optional."""

    id: str = Field(description="Source letter plus a number from 1, one of W, H, P, M, G: e.g. W1, M1. "
                                "M1 is always the exchange rate, or that there is none")
    text: str
    source: str = Field(description="URL or name of the data source")


class WeatherDay(BaseModel):
    date: date
    mode: Literal["forecast", "historical"] = Field(description="Forecast within 16 days, averages beyond")
    high: float = Field(description="Degrees Celsius")
    low: float = Field(description="Degrees Celsius")
    precipitation: float = Field(description="Millimeters")


class WeatherFindings(BaseModel):
    days: list[WeatherDay]
    facts: list[Fact]


class MoneyFindings(BaseModel):
    rate: float | None = Field(description="1 home_currency = rate local_currency; null when no rate is available")
    rate_date: date | None = Field(description="Date of the rate; null when no rate is available")
    facts: list[Fact]


class GuideFindings(BaseModel):
    facts: list[Fact]


class PlacesFindings(BaseModel):
    places: list[Place]
    closures: list[ClosureStatus]
    facts: list[Fact]
