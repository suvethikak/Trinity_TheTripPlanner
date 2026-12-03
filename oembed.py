"""TikTok oEmbed: caption ("title") and author for a favorited video. No API key.

Results are cached on disk, outside the repo (they come from a private favorites list), and
requests are spaced out. Deleted or private videos come back as status "unavailable".
"""

import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel

OEMBED_URL = "https://www.tiktok.com/oembed"
CACHE_FILE = Path(os.environ.get("CACHE_DIR", Path(tempfile.gettempdir()) / "trip-briefing")) / "oembed.json"
DELAY_SECONDS = 1.0  # between uncached requests


class SavedVideo(BaseModel):
    video_id: str
    link: str
    status: Literal["ok", "unavailable", "error"]
    caption: str | None = None
    author: str | None = None  # author_unique_id, the @handle


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_cache(cache: dict) -> None:
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache))


async def fetch_one(client: httpx.AsyncClient, video_id: str, link: str) -> SavedVideo:
    try:
        r = await client.get(OEMBED_URL, params={"url": link})
    except httpx.HTTPError:
        return SavedVideo(video_id=video_id, link=link, status="error")
    if r.status_code in (400, 404):  # deleted, private, or region-blocked
        return SavedVideo(video_id=video_id, link=link, status="unavailable")
    if r.status_code != 200:
        return SavedVideo(video_id=video_id, link=link, status="error")
    data = r.json()
    if "title" not in data and "author_unique_id" not in data:
        return SavedVideo(video_id=video_id, link=link, status="unavailable")
    return SavedVideo(
        video_id=video_id,
        link=link,
        status="ok",
        caption=data.get("title") or "",
        author=data.get("author_unique_id") or data.get("author_name"),
    )


async def fetch_captions(favorites, delay: float = DELAY_SECONDS) -> list[SavedVideo]:
    """Caption and author for each favorite (anything with video_id and link), in order.
    Cached results are reused; transient errors are not cached, so a later run retries them."""
    cache = _load_cache()
    results, first = [], True
    async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
        for fav in favorites:
            if fav.video_id in cache:
                results.append(SavedVideo(**cache[fav.video_id]))
                continue
            if not first:
                await asyncio.sleep(delay)
            first = False
            saved = await fetch_one(client, fav.video_id, fav.link)
            if saved.status != "error":
                cache[fav.video_id] = saved.model_dump()
                _save_cache(cache)
            results.append(saved)
    return results
