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
