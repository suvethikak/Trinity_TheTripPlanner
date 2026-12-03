"""GET JSON from the free APIs. With DEV_MODE=1, responses are cached on disk in .cache/ so
development reruns don't hit the APIs again. Only API results are cached, never model outputs."""

import hashlib
import json
import os
from pathlib import Path

import httpx

CACHE_DIR = Path(__file__).parent / ".cache"
# Wikimedia asks every client for a descriptive User-Agent.
HEADERS = {"User-Agent": "TripBriefingAgent/0.1 (student class project)"}


class NotFound(Exception):
    """The API answered 404 or similar: the thing asked for does not exist."""


def _cache_path(url: str, params: dict) -> Path:
    key = url + "?" + json.dumps(params, sort_keys=True)
    return CACHE_DIR / (hashlib.sha256(key.encode()).hexdigest()[:24] + ".json")


async def get_json(url: str, params: dict | None = None) -> dict:
    """GET url and return its JSON. Raises NotFound on a 4xx answer."""
    params = params or {}
    caching = bool(os.environ.get("DEV_MODE"))
    path = _cache_path(url, params)
    if caching and path.exists():
        return json.loads(path.read_text())

    async with httpx.AsyncClient(headers=HEADERS, timeout=20) as client:
        response = await client.get(url, params=params)
    if 400 <= response.status_code < 500:
        raise NotFound(f"{response.status_code} from {url}")
    response.raise_for_status()
    data = response.json()

    if caching:
        CACHE_DIR.mkdir(exist_ok=True)
        path.write_text(json.dumps(data))
    return data
