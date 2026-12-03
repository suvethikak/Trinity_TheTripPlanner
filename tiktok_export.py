"""TikTok favorites: read an export, keep only each favorite's link and date, drop everything else.

Two formats:
- TikTok's official data export: user_data_tiktok.json, or the .zip it comes in.
  Favorites sit under a "Favorite Videos" section as a "FavoriteVideoList" of {Date, Link}.
- A MyFaveTT archive folder (data/.appdata/db_*.js). It has no favorite date: date is None.

Exports hold private data. Only video id, link, and favorite date leave this module; nothing else
is kept, and nothing from an export is ever logged or printed.
"""

import io
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

VIDEO_ID = re.compile(r"/video/(\d+)")


class FavoriteVideo(BaseModel):
    video_id: str
    link: str  # canonical https://www.tiktok.com/@user/video/<id>, or the export's link
    favorited_at: datetime | None = None


def video_id(link: str) -> str | None:
    """The numeric video id in a TikTok link (www.tiktok.com or tiktokv.com share links)."""
    m = VIDEO_ID.search(link)
    return m.group(1) if m else None


def _find_key(obj, wanted: set[str]):
    """Depth-first: the value of the first dict key whose normalized name is in wanted."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.replace(" ", "").lower() in wanted:
                return v
        for v in obj.values():
            found = _find_key(v, wanted)
            if found is not None:
                return found
    return None


def _get(item: dict, name: str):
    """A field by name, any case: exports have used both Date/Link and date/link."""
    for k, v in item.items():
        if k.lower() == name:
            return v
    return None


def _parse_date(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(value.strip(), fmt)
        except ValueError:
            pass
    return None


def parse_official(data: bytes) -> list[FavoriteVideo]:
    """Favorites from TikTok's official export: the JSON file's bytes, or the .zip holding it."""
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".json")]
            if not names:
                raise ValueError("The zip has no JSON file. Choose JSON format when requesting the export.")
            data = z.read(names[0])
    export = json.loads(data)
    section = _find_key(export, {"favoritevideos"})
    items = _find_key(section, {"favoritevideolist"}) if isinstance(section, dict) else section
    del export  # nothing but the favorites list survives
    if not isinstance(items, list):
        raise ValueError("No Favorite Videos list found in this export.")
    favorites, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            continue
        link = _get(item, "link")
        vid = video_id(link) if isinstance(link, str) else None
        if not vid or vid in seen:
            continue
        seen.add(vid)
        favorites.append(FavoriteVideo(video_id=vid, link=link, favorited_at=_parse_date(_get(item, "date"))))
    return favorites


def _load_db(path: Path) -> dict:
    """A MyFaveTT db file: window.x=String.raw`{json}`."""
    m = re.search(r"String\.raw`(.*)`", path.read_text(encoding="utf-8"), re.S)
    if not m:
        raise ValueError(f"Unexpected format in {path.name}")
    return json.loads(m.group(1))


def parse_myfavett(folder: str | Path) -> list[FavoriteVideo]:
    """Favorites from a MyFaveTT archive folder. Reads only the favorites list, video authors, and
    author usernames (to rebuild each link). Never opens captions, likes, follows, or media."""
    folder = Path(folder)
    appdata = next((p for p in (folder / "data" / ".appdata", folder / ".appdata", folder) if (p / "db_bookmarked.js").exists()), None)
    if appdata is None:
        raise ValueError("No MyFaveTT archive here (data/.appdata/db_bookmarked.js not found).")
    ids = _load_db(appdata / "db_bookmarked.js")["officialList"]
    videos = _load_db(appdata / "db_videos.js")
    authors = _load_db(appdata / "db_authors.js")
    favorites, seen = [], set()
    for vid in ids:
        if vid in seen:
            continue
        seen.add(vid)
        author = authors.get(videos.get(vid, {}).get("authorId", ""), {})
        user = (author.get("uniqueIds") or ["_"])[0]
        favorites.append(FavoriteVideo(video_id=vid, link=f"https://www.tiktok.com/@{user}/video/{vid}"))
    del videos, authors
    return favorites
