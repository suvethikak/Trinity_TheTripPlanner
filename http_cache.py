"""GET JSON from the free APIs. With DEV_MODE=1, responses are cached on disk in .cache/ so
development reruns don't hit the APIs again. Only API results are cached, never model outputs."""

import asyncio
import hashlib
import json
import os
from pathlib import Path

import httpx

CACHE_DIR = Path(__file__).parent / ".cache"
# Wikimedia's robot policy (https://w.wiki/4wJS) refuses clients (HTTP 403) whose User-Agent has no
# contact URL or email; OSM's Nominatim policy asks for an identifying one too.
USER_AGENT = "TripBriefingAgent/0.1 (https://github.com/suvethikak/Trinity_TheTripPlanner; class project)"
HEADERS = {"User-Agent": USER_AGENT}


# A rate limit (429) or server error (5xx) is retried this many times before giving up, waiting
# 1, 2, 4, then 8 s (or the API's Retry-After, up to MAX_WAIT_SECONDS).
RETRIES = 4
MAX_WAIT_SECONDS = 10


class NotFound(Exception):
    """The API answered 404 or similar: the thing asked for does not exist."""


class Unavailable(Exception):
    """The API kept answering 429 (rate limited) or 5xx: the data may exist but could not be fetched."""


def _wait(response: httpx.Response, attempt: int) -> float:
    """Seconds to wait before retrying: the API's Retry-After if it gives one, else 1, 2, ..."""
    try:
        wait = float(response.headers.get("Retry-After", ""))
    except ValueError:
        wait = 2.0**attempt
    return min(wait, MAX_WAIT_SECONDS)


def _cache_path(url: str, params: dict) -> Path:
    key = url + "?" + json.dumps(params, sort_keys=True)
    return CACHE_DIR / (hashlib.sha256(key.encode()).hexdigest()[:24] + ".json")


async def get_json(url: str, params: dict | None = None) -> dict:
    """GET url and return its JSON. Raises NotFound on a 4xx or empty answer, and Unavailable when a
    429 or 5xx answer persists after RETRIES retries or the answer is not JSON. Neither is cached."""
    params = params or {}
    caching = bool(os.environ.get("DEV_MODE"))
    path = _cache_path(url, params)
    if caching and path.exists():
        return json.loads(path.read_text())

    async with httpx.AsyncClient(headers=HEADERS, timeout=20) as client:
        for attempt in range(RETRIES + 1):
            response = await client.get(url, params=params)
            if response.status_code != 429 and response.status_code < 500:
                break
            if attempt < RETRIES:
                await asyncio.sleep(_wait(response, attempt))
        else:
            raise Unavailable(f"{response.status_code} from {url} after {RETRIES + 1} tries")
    if response.status_code in (401, 403):  # refused (e.g. a robot policy), not missing
        raise Unavailable(f"{response.status_code} (refused) from {url}")
    if 400 <= response.status_code < 500:
        raise NotFound(f"{response.status_code} from {url}")
    response.raise_for_status()
    # An empty answer means no data: Nager.Date answers 204 with no body for a country it doesn't cover
    # (India, for one)
    if response.status_code == 204 or not response.content.strip():
        raise NotFound(f"{response.status_code} with no data from {url}")
    try:
        data = response.json()
    except ValueError as e:
        raise Unavailable(f"{response.status_code} with something other than JSON from {url}") from e

    if caching:
        CACHE_DIR.mkdir(exist_ok=True)
        path.write_text(json.dumps(data))
    return data
