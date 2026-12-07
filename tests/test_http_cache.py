"""http_cache: 4xx is NotFound, 429 and 5xx are retried then Unavailable. No network: httpx is mocked."""

import asyncio

import httpx
import pytest

import http_cache


def fake_client(monkeypatch, statuses):
    """Answer each GET with the next status in statuses; record the sleeps instead of sleeping."""
    calls, sleeps = [], []

    def handler(request):
        status = statuses[len(calls)]
        calls.append(status)
        return httpx.Response(status, json={"ok": True} if status == 200 else {}, headers={"Retry-After": "1"} if status == 429 else {})

    real = httpx.AsyncClient
    monkeypatch.setattr(http_cache.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def no_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(http_cache.asyncio, "sleep", no_sleep)
    return calls, sleeps


def get(url="https://example.test/api"):
    return asyncio.run(http_cache.get_json(url))


def test_rate_limit_is_retried_then_succeeds(monkeypatch):
    calls, sleeps = fake_client(monkeypatch, [429, 200])
    assert get() == {"ok": True}
    assert calls == [429, 200] and sleeps == [1.0]


def test_persistent_rate_limit_is_unavailable_not_notfound(monkeypatch):
    calls, _ = fake_client(monkeypatch, [429] * (http_cache.RETRIES + 1))
    with pytest.raises(http_cache.Unavailable):
        get()
    assert len(calls) == http_cache.RETRIES + 1


def test_server_error_is_retried(monkeypatch):
    calls, _ = fake_client(monkeypatch, [503, 200])
    assert get() == {"ok": True} and calls == [503, 200]


def test_404_is_notfound_without_retry(monkeypatch):
    calls, _ = fake_client(monkeypatch, [404])
    with pytest.raises(http_cache.NotFound):
        get()
    assert calls == [404]


def test_403_is_unavailable_not_notfound(monkeypatch):
    """A refusal (Wikimedia's robot policy answers 403) must not read as "no such article"."""
    calls, _ = fake_client(monkeypatch, [403])
    with pytest.raises(http_cache.Unavailable):
        get()
    assert calls == [403]


def test_user_agent_has_a_contact_url():
    assert "https://" in http_cache.HEADERS["User-Agent"]  # Wikimedia refuses agents without one


def test_empty_answer_is_notfound(monkeypatch):
    """Nager.Date answers 204 with no body for a country it doesn't cover; that is no data, not a crash."""
    real = httpx.AsyncClient
    monkeypatch.setattr(http_cache.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(204)), **kw))
    with pytest.raises(http_cache.NotFound):
        get()


def test_non_json_answer_is_unavailable(monkeypatch):
    real = httpx.AsyncClient
    monkeypatch.setattr(http_cache.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>busy</html>")), **kw))
    with pytest.raises(http_cache.Unavailable):
        get()
