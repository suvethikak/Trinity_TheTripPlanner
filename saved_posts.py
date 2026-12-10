"""Saved posts from TikTok and Instagram exports: link, save date, and caption. Nothing else.

Formats:
- TikTok's official data export (user_data_tiktok.json, or the .zip it comes in): favorites as
  {Date, Link} under "Favorite Videos". It has no captions.
- A MyFaveTT archive folder (data/.appdata/db_*.js): favorites with captions, no save dates.
- Instagram's export (saved_posts.json, or the .zip): URL, save time, caption, and hashtags.

TikTok captions come only from a MyFaveTT archive: TikTok's oEmbed no longer returns them, and we
don't scrape video pages. A TikTok favorite with no caption can't yield a place.

Exports hold private data. Only platform, post id, link, save date, and caption text (with hashtags)
leave this module. Owner names, other activity, and media are never read or kept, and nothing from an
export is ever logged or printed.
"""

import io
import json
import re
import unicodedata
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator

TIKTOK_ID = re.compile(r"/video/(\d+)")
INSTAGRAM_ID = re.compile(r"instagram\.com/(?:[^/]+/)?(?:p|reel|tv)/([\w-]+)")
INSTAGRAM_KIND = re.compile(r"^https://(?:www\.)?instagram\.com/(?:[^/]+/)?(p|reel|tv)/([\w-]+)/?$")
POST_ID = re.compile(r"^[\w-]{1,64}$")  # TikTok ids are digits, Instagram shortcodes letters, digits, - and _
MAX_CAPTION = 1000  # characters of a caption kept: enough for every place it names
MAX_MATCHING = 40  # saved posts that mention the destination, most recent first, sent to extraction
# A saved post that reads as news, crime, or an accident is not a place to go, even when it names one:
# it is left out before extraction. Words, not substrings ("shooting" yes, "photoshoot" no); any
# hashtag holding "news" (#breakingnews) counts too.
NEWS_WORDS = re.compile(
    r"\b(?:news|breaking|accidents?|crash(?:ed|es)?|collisions?|killed|died|deaths?|fatal(?:ly|ity|ities)?"
    r"|shootings?|shooter|gunman|gunfire|stabbings?|stabbed|murder(?:ed|s)?|homicide|assault(?:ed)?"
    r"|explosions?|injured|injur(?:y|ies)|victims?|tragic|tragedy|police|arrested|suspect|incident"
    r"|drowned|derailed|evacuated|cnn|abc7|nbc|cbs)\b|#\w*news",
    re.IGNORECASE,
)


class SavedPost(BaseModel):
    platform: Literal["tiktok", "instagram"]
    post_id: str
    link: str
    saved_at: datetime | None = None
    caption: str | None = None

    @model_validator(mode="after")
    def _safe(self):
        """Guardrail: the link is always rebuilt from the post id on the platform's own site, so an
        export (or a doctored saves.json) can't put another site, a javascript: link, or the post
        owner's username on the page. Long captions are cut."""
        if not POST_ID.match(self.post_id):
            raise ValueError("not a TikTok or Instagram post id")
        if self.platform == "tiktok":
            self.link = tiktok_link(self.post_id)
        else:
            m = INSTAGRAM_KIND.search(self.link or "")
            kind = m.group(1) if m and m.group(2) == self.post_id else "p"
            self.link = f"https://www.instagram.com/{kind}/{self.post_id}/"
        if self.caption and len(self.caption) > MAX_CAPTION:
            self.caption = self.caption[:MAX_CAPTION]
        return self


def tiktok_link(post_id: str) -> str:
    """TikTok's own share link, as in the official export. It carries no username."""
    return f"https://www.tiktokv.com/share/video/{post_id}/"


# --- Shared helpers ---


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


def _unzip(data: bytes, filename: str) -> bytes:
    """The named file (or, for TikTok, any .json) from a zip's bytes; other bytes pass through."""
    if data[:2] != b"PK":
        return data
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if n.lower().endswith("/" + filename) or n.lower() == filename]
        names = names or [n for n in z.namelist() if n.lower().endswith(".json")]
        if not names:
            raise ValueError(f"No {filename} in this zip. Choose JSON format when requesting the export.")
        return z.read(names[0])


# --- TikTok ---


def parse_tiktok_official(data: bytes) -> list[SavedPost]:
    """Favorites from TikTok's official export: the JSON file's bytes, or the .zip holding it."""
    export = json.loads(_unzip(data, "user_data_tiktok.json"))
    section = _find_key(export, {"favoritevideos"})
    items = _find_key(section, {"favoritevideolist"}) if isinstance(section, dict) else section
    del export  # nothing but the favorites list survives
    if not isinstance(items, list):
        raise ValueError("No Favorite Videos list found in this export.")
    posts, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            continue
        link = _get(item, "link")
        m = TIKTOK_ID.search(link) if isinstance(link, str) else None
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        posts.append(SavedPost(platform="tiktok", post_id=m.group(1), link=link, saved_at=_parse_date(_get(item, "date"))))
    return posts


def _load_db(path: Path) -> dict:
    """A MyFaveTT db file: window.x=String.raw`{json}`."""
    m = re.search(r"String\.raw`(.*)`", path.read_text(encoding="utf-8"), re.S)
    if not m:
        raise ValueError(f"Unexpected format in {path.name}")
    return json.loads(m.group(1))


def _appdata(folder: Path) -> Path | None:
    for p in (folder / "data" / ".appdata", folder / ".appdata", folder):
        if (p / "db_bookmarked.js").exists():
            return p
    return None


def parse_myfavett(folder: str | Path) -> list[SavedPost]:
    """Favorites with captions from a MyFaveTT archive folder. Reads only the favorites list and the
    captions file: never authors, likes, follows, or media."""
    appdata = _appdata(Path(folder))
    if appdata is None:
        raise ValueError("No MyFaveTT archive here (data/.appdata/db_bookmarked.js not found).")
    ids = _load_db(appdata / "db_bookmarked.js")["officialList"]
    texts = _load_db(appdata / "db_texts.js") if (appdata / "db_texts.js").exists() else {}
    posts = [
        SavedPost(platform="tiktok", post_id=vid, link=tiktok_link(vid), caption=(texts.get(vid) or "").strip() or None)
        for vid in dict.fromkeys(ids) if isinstance(vid, str) and POST_ID.match(vid)
    ]
    del texts
    return posts


def merge_tiktok(official: list[SavedPost], archive: list[SavedPost]) -> list[SavedPost]:
    """The official export's favorites and dates, with captions from the archive where it has them.
    Favorites only in the archive are kept too."""
    captions = {p.post_id: p.caption for p in archive}
    merged = [p.model_copy(update={"caption": captions.get(p.post_id)}) for p in official]
    known = {p.post_id for p in official}
    return merged + [p for p in archive if p.post_id not in known]


# --- Instagram ---


def _fix_text(s: str) -> str:
    """Meta's exports write UTF-8 text as if it were Latin-1 ("Ã©" for "é"). Undo that when it applies."""
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def _label(item: dict, label: str):
    return next((lv for lv in item.get("label_values", []) if lv.get("label") == label), None)


def _hashtags(item: dict) -> list[str]:
    section = next((lv for lv in item.get("label_values", []) if lv.get("title") == "Hashtags"), None)
    tags = []
    for entry in (section or {}).get("dict", []):
        for field in entry.get("dict", []):
            if field.get("label") == "Name" and field.get("value"):
                tags.append(_fix_text(field["value"]).lstrip("#"))
    return tags


def parse_instagram(data: bytes) -> list[SavedPost]:
    """Saved posts from Instagram's export: saved_posts.json's bytes, or the .zip holding it.
    Keeps the URL, save time, and caption with hashtags; the owner section is never read."""
    items = json.loads(_unzip(data, "saved_posts.json"))
    if isinstance(items, dict):  # older exports wrap the list
        items = _find_key(items, {"saved_saved_media", "savedsavedmedia"}) or []
    if not isinstance(items, list):
        raise ValueError("No saved posts found in this export.")
    posts, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            continue
        url = (_label(item, "URL") or {}).get("href") or (_label(item, "URL") or {}).get("value") or ""
        m = INSTAGRAM_ID.search(url)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        caption = _fix_text((_label(item, "Caption") or {}).get("value") or "").strip()
        missing = [t for t in _hashtags(item) if "#" + t.casefold() not in caption.casefold()]
        caption = " ".join([caption] + ["#" + t for t in missing]).strip()
        ts = item.get("timestamp")
        posts.append(
            SavedPost(
                platform="instagram",
                post_id=m.group(1),
                link=url,
                saved_at=datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) if isinstance(ts, int) else None,
                caption=caption or None,
            )
        )
    del items
    return posts


# --- Loading and matching ---


SAVES_FILE = "saves.json"  # the trimmed file: only SavedPost fields, posts with captions


def write_saves(posts: list[SavedPost], path: str | Path) -> int:
    """Write the trimmed saves file: posts with a caption, SavedPost fields only. Returns the count."""
    kept = [p.model_dump(mode="json") for p in posts if p.caption]
    Path(path).write_text(json.dumps(kept, ensure_ascii=False))
    return len(kept)


def load_folder(folder: str | Path) -> list[SavedPost]:
    """Every saved post in a folder. A trimmed saves.json at its top wins (that's what Cloud Run
    reads from its storage bucket). Otherwise, raw exports in any subfolder: user_data_tiktok.json,
    a MyFaveTT archive, Instagram's saved_posts.json."""
    folder = Path(folder)
    if (folder / SAVES_FILE).exists():
        return [SavedPost.model_validate(p) for p in json.loads((folder / SAVES_FILE).read_text())]
    official, archive, instagram = [], [], []
    for path in folder.rglob("user_data_tiktok.json"):
        official = parse_tiktok_official(path.read_bytes())
        break
    for path in folder.rglob("db_bookmarked.js"):
        archive = parse_myfavett(path.parent)
        break
    for path in folder.rglob("saved_posts.json"):
        instagram = parse_instagram(path.read_bytes())
        break
    return merge_tiktok(official, archive) + instagram


def _normalize(text: str) -> str:
    """Casefolded, accents stripped: "Montréal" and "montreal" match."""
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def is_news(post: SavedPost) -> bool:
    """The post reads as news, crime, or an accident (NEWS_WORDS), not as a place worth going to."""
    return bool(NEWS_WORDS.search(_normalize(post.caption or "")))


def matching(posts: list[SavedPost], destination: str, limit: int = MAX_MATCHING) -> list[SavedPost]:
    """Saved posts whose caption mentions the destination as the traveler wrote it ("Kyoto, Japan"
    matches "kyoto" or "japan"), as a word or inside a hashtag (#newyorkfood), leaving out news
    posts (is_news). Posts that name the
    first term (the city) come first, so country-only posts ("#india") don't crowd out the city's
    places; most recent first within each group."""
    terms = [_normalize(t.strip()) for t in destination.split(",") if len(t.strip()) >= 3]
    if not terms:
        return []

    def mentions(text: str, wanted: list[str]) -> bool:
        if re.search(r"\b(?:" + "|".join(re.escape(t) for t in wanted) + r")\b", text):
            return True
        tags = re.findall(r"#(\w+)", text)
        return any(s and s in tag for tag in tags for s in (re.sub(r"\W", "", t) for t in wanted))

    city = _normalize(destination.split(",")[0].strip())
    found = []
    for post in posts:
        text = _normalize(post.caption or "")
        if post.caption and mentions(text, terms) and not is_news(post):
            found.append((city in terms and mentions(text, [city]), post))
    found.sort(key=lambda f: (f[0], f[1].saved_at or datetime.min), reverse=True)
    return [post for _, post in found[:limit]]


if __name__ == "__main__":
    # Trim raw exports to the one file the app needs:
    #   uv run python saved_posts.py "<folder with exports>" "<output saves.json, outside the repo>"
    # Prints counts only, never captions.
    import sys
    from collections import Counter

    if len(sys.argv) != 3:
        sys.exit(__doc__.splitlines()[0] + '\nUsage: uv run python saved_posts.py "<exports folder>" "<output saves.json>"')
    source, out = Path(sys.argv[1]), Path(sys.argv[2]).expanduser().resolve()
    if Path(__file__).parent.resolve() in out.parents:
        sys.exit("Write saves.json outside the repo: it holds your private saved posts.")
    posts = load_folder(source)
    n = write_saves(posts, out)
    kept = Counter(p.platform for p in posts if p.caption)
    print(f"Wrote {n} saved posts with captions ({dict(kept)}) of {len(posts)} to {out}")
