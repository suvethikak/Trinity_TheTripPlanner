"""Wikivoyage helper: section lookup by heading. No network: get_json is mocked."""

import asyncio

import pytest

import wikivoyage
from http_cache import Unavailable

ARTICLE = """Intro text.

== Understand ==
About the country.

== Buy ==
Currency intro.

=== Money ===
Cards are widely accepted.

==== ATMs ====
ATMs are everywhere.

=== Shopping ===
Markets.

==== Tips ====
Tip 10%.

=== Tipping ===
Not expected.

== Eat ==
Food.
"""

def test_section_includes_subsections_and_stops_at_sibling():
    text = wikivoyage.find_section(ARTICLE, "Buy > Money")
    assert "Cards are widely accepted." in text
    assert "ATMs are everywhere." in text
    assert "Markets." not in text

def test_top_level_section_runs_to_next_top_level():
    text = wikivoyage.find_section(ARTICLE, "Buy")
    assert text.startswith("Currency intro.")
    assert "Not expected." in text
    assert "Food." not in text

def test_path_may_skip_a_level_and_ignores_case():
    assert wikivoyage.find_section(ARTICLE, "buy > tips") == "Tip 10%."

def test_missing_section_or_wrong_parent_is_none():
    assert wikivoyage.find_section(ARTICLE, "Buy > Costs") is None
    assert wikivoyage.find_section(ARTICLE, "Eat > Money") is None

def fake_api(extract, title="Testland", missing=False):
    async def get_json(url, params=None):
        page = {"title": title, "missing": True} if missing else {"title": title, "extract": extract}
        return {"query": {"pages": [page]}}

    return get_json

def test_get_section_fetches_article(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", fake_api(ARTICLE))
    assert asyncio.run(wikivoyage.get_section("Testland", "Buy > Tipping")) == "Not expected."

def test_get_section_missing_article(monkeypatch):
    monkeypatch.setattr(wikivoyage, "get_json", fake_api("", missing=True))
    assert asyncio.run(wikivoyage.get_section("Nowhere", "Buy > Money")) is None


def test_subsections_by_keyword_any_depth_without_parent_text():
    found = wikivoyage.find_subsections(ARTICLE, "Buy", ("tip", "atm"))
    assert found == {"ATMs": "ATMs are everywhere.", "Tips": "Tip 10%.", "Tipping": "Not expected."}


def test_subsections_skip_and_word_start_only():
    found = wikivoyage.find_subsections(ARTICLE, "Buy", ("atm", "ping"), skip=("Money",))
    assert found == {}  # ATMs is inside Money; "ping" is not at a word start in "Shopping"


def test_article_is_fetched_once_even_when_asked_at_the_same_time(monkeypatch):
    calls = []

    async def get_json(url, params=None):
        calls.append(params["titles"])
        await asyncio.sleep(0)
        return {"query": {"pages": [{"title": "Japan", "extract": "== Buy ==\nYen."}]}}

    monkeypatch.setattr(wikivoyage, "get_json", get_json)

    async def both():
        return await asyncio.gather(wikivoyage.fetch_article("Japan"), wikivoyage.fetch_article("Japan"))

    a, b = asyncio.run(both())
    assert a == b == ("Japan", "== Buy ==\nYen.")
    assert calls == ["Japan"]


def test_failed_fetch_is_tried_again(monkeypatch):
    calls = []

    async def get_json(url, params=None):
        calls.append(1)
        if len(calls) == 1:
            raise Unavailable("429")
        return {"query": {"pages": [{"title": "Japan", "extract": "Text."}]}}

    monkeypatch.setattr(wikivoyage, "get_json", get_json)
    with pytest.raises(Unavailable):
        asyncio.run(wikivoyage.fetch_article("Japan"))
    assert asyncio.run(wikivoyage.fetch_article("Japan")) == ("Japan", "Text.")
    assert len(calls) == 2
