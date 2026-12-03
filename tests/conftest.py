import pytest


@pytest.fixture(autouse=True)
def no_dev_cache(monkeypatch):
    """Tests never read or write the dev API cache."""
    monkeypatch.delenv("DEV_MODE", raising=False)
