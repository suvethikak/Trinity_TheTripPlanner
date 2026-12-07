import pytest


@pytest.fixture(autouse=True)
def no_dev_cache(monkeypatch):
    """Tests never read or write the dev API cache."""
    monkeypatch.delenv("DEV_MODE", raising=False)


@pytest.fixture(autouse=True)
def fresh_wikivoyage_articles():
    """Each test fetches Wikivoyage articles from its own fake API, not an earlier test's."""
    import wikivoyage

    wikivoyage._articles.clear()
    yield
    wikivoyage._articles.clear()


@pytest.fixture(autouse=True)
def fresh_regions(monkeypatch):
    """Each test looks up regions from its own fake API, without waiting between lookups."""
    import public_holidays as holidays

    holidays._regions.clear()
    monkeypatch.setattr(holidays, "NOMINATIM_GAP_SECONDS", 0)
    monkeypatch.setattr(holidays, "_last_nominatim_call", 0.0)
    yield
    holidays._regions.clear()
