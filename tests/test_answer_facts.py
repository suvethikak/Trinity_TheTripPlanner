"""Facts code works out for a short answer: amounts converted at the rate, and each day's weather."""

from datetime import date

from schemas import Holiday, MoneyFindings, WeatherDay
from subagents.money import asked_amounts, conversion_facts
from subagents.weather import day_facts

EUR = MoneyFindings(rate=0.9258, rate_date=date(2026, 12, 4), facts=[], base="USD", quote="EUR")


def test_amounts_in_a_question():
    assert asked_amounts("how much is 200 euros in dollars", "USD", "EUR") == [(200.0, "EUR")]
    assert asked_amounts("Is €1,500 a lot? And $20?", "USD", "EUR") == [(1500.0, "EUR"), (20.0, "USD")]
    assert asked_amounts("what is 50 USD", "USD", "EUR") == [(50.0, "USD")]
    assert asked_amounts("how much is 200 in dollars", "USD", "EUR") == [(200.0, "EUR")]
    assert asked_amounts("will it rain on the 20th?", "USD", "EUR") == []
    assert asked_amounts("10,000 yen", "USD", "EUR") == []  # not one of the trip's currencies


def test_conversion_fact():
    [f] = conversion_facts("how much is 200 euros in dollars", EUR, 7)
    assert f.id == "M7" and f.text.startswith("200 EUR is about 216.03 USD at the rate of 1 USD = 0.9258 EUR")
    assert conversion_facts("200 euros", EUR.model_copy(update={"rate": None}), 7) == []


def test_day_facts_name_the_weekday_and_holiday():
    days = [WeatherDay(date=date(2027, 3, 26), mode="historical", high=16.1, low=8.3, precipitation=1.2, rain_chance=20),
            WeatherDay(date=date(2026, 12, 10), mode="forecast", high=10.0, low=2.0, precipitation=0.0, rain_chance=5)]
    good_friday = Holiday(date=date(2027, 3, 26), name="Good Friday", scope="national")
    a, b = day_facts(days, [good_friday], {"historical": "hist"}, 3)
    assert a.id == "W3" and a.source == "hist"
    assert a.text.startswith("2027-03-26 (Friday, Good Friday) has averaged a high of 16.1°C (61°F)")
    assert "rained on this date in 20% of past years" in a.text and "not a forecast" in a.text
    assert b.id == "W4" and "forecast" in b.text and "5% chance of rain" in b.text
