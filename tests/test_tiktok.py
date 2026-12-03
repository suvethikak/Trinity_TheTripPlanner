"""Export parsing and oEmbed, with no network: oEmbed runs against a fake transport."""

import asyncio
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import httpx

import oembed
from tiktok_export import FavoriteVideo, parse_myfavett, parse_official, video_id

OFFICIAL = {
    "Profile": {"Profile Info": {"ProfileMap": {"userName": "private-name"}}},
    "Your Activity": {
        "Favorite Videos": {
            "FavoriteVideoList": [
                {"Date": "2025-03-01 10:20:30", "Link": "https://www.tiktokv.com/share/video/7111111111111111111/"},
                {"Date": "2025-03-02 08:00:00", "Link": "https://www.tiktok.com/@a/video/7222222222222222222"},
                {"Date": "2025-03-03 08:00:00", "Link": "https://www.tiktokv.com/share/video/7111111111111111111/"},
                {"Date": "bad date", "Link": "not a video link"},
            ]
        },
        "Search History": {"SearchList": [{"SearchTerm": "private search"}]},
    },
}


class OfficialExportTest(unittest.TestCase):
    def test_keeps_only_links_and_dates(self):
        favs = parse_official(json.dumps(OFFICIAL).encode())
        self.assertEqual([f.video_id for f in favs], ["7111111111111111111", "7222222222222222222"])
        self.assertEqual(favs[0].favorited_at.isoformat(), "2025-03-01T10:20:30")
        dumped = json.dumps([f.model_dump(mode="json") for f in favs])
        self.assertNotIn("private", dumped)

    def test_reads_zip_and_lowercase_keys(self):
        export = {"Activity": {"Favorite Videos": {"FavoriteVideoList": [{"date": "2024-01-01", "link": "https://www.tiktokv.com/share/video/7333/"}]}}}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("user_data_tiktok.json", json.dumps(export))
        favs = parse_official(buf.getvalue())
        self.assertEqual(favs[0].video_id, "7333")

    def test_no_favorites_section(self):
        with self.assertRaises(ValueError):
            parse_official(b'{"Profile": {}}')

    def test_video_id(self):
        self.assertEqual(video_id("https://www.tiktok.com/@x/video/123?lang=en"), "123")
        self.assertIsNone(video_id("https://www.tiktok.com/@x"))


class MyFaveTTTest(unittest.TestCase):
    def test_rebuilds_links_without_reading_captions(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / "data" / ".appdata"
            app.mkdir(parents=True)
            write = lambda name, var, obj: (app / name).write_text(f"window.{var}=String.raw`{json.dumps(obj)}`")
            write("db_bookmarked.js", "dbb", {"officialList": ["71", "72", "71"], "collections": []})
            write("db_videos.js", "dbv", {"71": {"authorId": "9"}, "72": {"authorId": "missing"}})
            write("db_authors.js", "dba", {"9": {"uniqueIds": ["travelfan"], "nicknames": ["Private Nick"]}})
            (app / "db_texts.js").write_text("this file must never be read")
            favs = parse_myfavett(d)
        self.assertEqual([f.link for f in favs], ["https://www.tiktok.com/@travelfan/video/71", "https://www.tiktok.com/@_/video/72"])
        self.assertIsNone(favs[0].favorited_at)


def fake_tiktok(request: httpx.Request) -> httpx.Response:
    url = request.url.params["url"]
    if url.endswith("/1"):
        return httpx.Response(200, json={"title": "Best ramen in Kyoto #japan", "author_unique_id": "foodie"})
    if url.endswith("/2"):
        return httpx.Response(400, json={"code": 400, "message": "Something went wrong"})
    return httpx.Response(500)


class OEmbedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        real_client = httpx.AsyncClient
        patches = [
            mock.patch.object(oembed, "CACHE_FILE", Path(self.tmp.name) / "oembed.json"),
            mock.patch.object(oembed.httpx, "AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(fake_tiktok), **kw)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_statuses_and_cache(self):
        favs = [FavoriteVideo(video_id=i, link=f"https://www.tiktok.com/@u/video/{i}") for i in ("1", "2", "3")]
        saved = asyncio.run(oembed.fetch_captions(favs, delay=0))
        self.assertEqual([s.status for s in saved], ["ok", "unavailable", "error"])
        self.assertEqual((saved[0].caption, saved[0].author), ("Best ramen in Kyoto #japan", "foodie"))
        cache = json.loads(oembed.CACHE_FILE.read_text())
        self.assertEqual(set(cache), {"1", "2"})  # transient errors aren't cached


if __name__ == "__main__":
    unittest.main()
