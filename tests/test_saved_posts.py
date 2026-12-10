"""Export parsing and destination matching for saved posts. No network, no model calls."""

import io
import json
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path

from saved_posts import SavedPost, load_folder, write_saves, matching, merge_tiktok, parse_instagram, parse_myfavett, parse_tiktok_official

OFFICIAL = {
    "Profile": {"Profile Info": {"ProfileMap": {"userName": "private-name"}}},
    "Likes and Favorites": {
        "Favorite Videos": {
            "App": 1,
            "FavoriteVideoList": [
                {"Date": "2025-03-01 10:20:30", "Link": "https://www.tiktokv.com/share/video/7111111111111111111/"},
                {"Date": "2025-03-02 08:00:00", "Link": "https://www.tiktokv.com/share/video/7222222222222222222/"},
                {"Date": "2025-03-03 08:00:00", "Link": "https://www.tiktokv.com/share/video/7111111111111111111/"},
                {"Date": "bad date", "Link": "not a video link"},
            ],
        },
        "Like List": {"ItemFavoriteList": [{"date": "2025-01-01", "link": "private like"}]},
    },
}


def instagram_item(code, caption, ts=1735689600, hashtags=(), kind="p"):
    """One saved_posts.json entry in Instagram's current export shape."""
    return {
        "timestamp": ts,
        "media": [],
        "label_values": [
            {"label": "URL", "value": f"https://www.instagram.com/{kind}/{code}/", "href": f"https://www.instagram.com/{kind}/{code}/"},
            {"label": "Caption", "value": caption},
            {"label": "Title", "value": ""},
            {"title": "Owner", "dict": [{"dict": [{"label": "URL", "value": "x"}, {"label": "Name", "value": "Private Owner"},
                                                   {"label": "Username", "value": "private_owner"}], "title": ""}]},
            {"title": "Hashtags", "dict": [{"dict": [{"label": "Name", "value": h}], "title": ""} for h in hashtags]},
            {"title": "Brand partner", "dict": []},
        ],
    }


class TikTokOfficialTest(unittest.TestCase):
    def test_keeps_only_favorite_links_and_dates(self):
        posts = parse_tiktok_official(json.dumps(OFFICIAL).encode())
        self.assertEqual([p.post_id for p in posts], ["7111111111111111111", "7222222222222222222"])
        self.assertEqual(posts[0].saved_at.isoformat(), "2025-03-01T10:20:30")
        self.assertTrue(all(p.platform == "tiktok" and p.caption is None for p in posts))
        self.assertNotIn("private", json.dumps([p.model_dump(mode="json") for p in posts]))

    def test_reads_zip_and_lowercase_keys(self):
        export = {"Activity": {"Favorite Videos": {"FavoriteVideoList": [{"date": "2024-01-01", "link": "https://www.tiktokv.com/share/video/7333/"}]}}}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("user_data_tiktok.json", json.dumps(export))
        self.assertEqual(parse_tiktok_official(buf.getvalue())[0].post_id, "7333")

    def test_no_favorites_section(self):
        with self.assertRaises(ValueError):
            parse_tiktok_official(b'{"Profile": {}}')


def write_myfavett(root: Path, ids, texts):
    app = root / "data" / ".appdata"
    app.mkdir(parents=True)
    write = lambda name, var, obj: (app / name).write_text(f"window.{var}=String.raw`{json.dumps(obj)}`")
    write("db_bookmarked.js", "dbb", {"officialList": ids, "collections": []})
    write("db_texts.js", "dbvd", texts)
    (app / "db_authors.js").write_text("never read")


class MyFaveTTTest(unittest.TestCase):
    def test_captions_without_authors(self):
        with tempfile.TemporaryDirectory() as d:
            write_myfavett(Path(d), ["71", "72", "71"], {"71": "Nishiki Market in Kyoto ", "72": ""})
            posts = parse_myfavett(d)
        self.assertEqual([(p.post_id, p.caption) for p in posts], [("71", "Nishiki Market in Kyoto"), ("72", None)])
        self.assertEqual(posts[0].link, "https://www.tiktokv.com/share/video/71/")

    def test_merge_adds_archive_captions_to_official_dates(self):
        official = [SavedPost(platform="tiktok", post_id="1", link="l1", saved_at=datetime(2025, 1, 1)),
                    SavedPost(platform="tiktok", post_id="2", link="l2")]
        archive = [SavedPost(platform="tiktok", post_id="1", link="a1", caption="cap1"),
                   SavedPost(platform="tiktok", post_id="3", link="a3", caption="cap3")]
        merged = merge_tiktok(official, archive)
        self.assertEqual([(p.post_id, p.caption) for p in merged], [("1", "cap1"), ("2", None), ("3", "cap3")])
        self.assertEqual(merged[0].link, "https://www.tiktokv.com/share/video/1/")  # links are rebuilt from the id
        self.assertEqual(merged[0].saved_at, datetime(2025, 1, 1))


class InstagramTest(unittest.TestCase):
    def test_caption_hashtags_and_no_owner(self):
        garbled = "CafÃ© KitsunÃ© in Paris ð\u009f\u0098\u008d"  # "Café Kitsuné in Paris 😍" as Meta writes it
        items = [instagram_item("ABC", garbled, hashtags=["paris", "parisfood"]),
                 instagram_item("XYZ", "", kind="reel"),
                 instagram_item("ABC", "duplicate")]
        posts = parse_instagram(json.dumps(items).encode())
        self.assertEqual([p.post_id for p in posts], ["ABC", "XYZ"])
        self.assertEqual(posts[0].caption, "Café Kitsuné in Paris 😍 #paris #parisfood")
        self.assertEqual(posts[0].link, "https://www.instagram.com/p/ABC/")
        self.assertEqual(posts[0].saved_at, datetime(2025, 1, 1))
        self.assertEqual(posts[1].caption, None)
        self.assertNotIn("private", json.dumps([p.model_dump(mode="json") for p in posts]).lower())

    def test_reads_zip(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("your_instagram_activity/saved/saved_collections.json", "[]")
            z.writestr("your_instagram_activity/saved/saved_posts.json", json.dumps([instagram_item("Q1", "hi")]))
        self.assertEqual(parse_instagram(buf.getvalue())[0].post_id, "Q1")


class LoadAndMatchTest(unittest.TestCase):
    def test_load_folder_reads_every_export(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "user_data_tiktok.json").write_text(json.dumps(OFFICIAL))
            write_myfavett(root / "Tik Tok Data", ["7111111111111111111"], {"7111111111111111111": "Kyoto ramen"})
            (root / "ig" / "saved").mkdir(parents=True)
            (root / "ig" / "saved" / "saved_posts.json").write_text(json.dumps([instagram_item("ABC", "Paris")]))
            posts = load_folder(d)
        self.assertEqual([(p.platform, p.post_id, p.caption) for p in posts],
                         [("tiktok", "7111111111111111111", "Kyoto ramen"), ("tiktok", "7222222222222222222", None), ("instagram", "ABC", "Paris")])

    def test_trimmed_saves_file_round_trip(self):
        posts = [SavedPost(platform="tiktok", post_id="1", link="l1", saved_at=datetime(2025, 1, 1), caption="Kyoto"),
                 SavedPost(platform="instagram", post_id="2", link="l2")]  # no caption: left out
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(write_saves(posts, Path(d) / "saves.json"), 1)
            (Path(d) / "user_data_tiktok.json").write_text(json.dumps(OFFICIAL))  # saves.json wins
            self.assertEqual(load_folder(d), posts[:1])
        self.assertEqual(load_folder("/no/such/folder"), [])

    def test_matching_words_hashtags_accents_and_order(self):
        post = lambda i, cap, day: SavedPost(platform="instagram", post_id=i, link=i, caption=cap, saved_at=datetime(2025, 1, day))
        posts = [
            post("a", "Best ramen in KYOTO!", 1),
            post("b", "weekend vibes #kyotofood", 3),
            post("c", "Tokyo eats", 2),
            post("d", "Kyotoite? no", 4),  # not the word Kyoto
            post("e", "Café in Montréal", 5),
            SavedPost(platform="tiktok", post_id="f", link="f", caption=None),
        ]
        self.assertEqual([p.post_id for p in matching(posts, "Kyoto")], ["b", "a"])
        self.assertEqual([p.post_id for p in matching(posts, "Kyoto, Japan")], ["b", "a"])
        self.assertEqual([p.post_id for p in matching(posts, "Montreal")], ["e"])
        self.assertEqual(len(matching(posts, "Kyoto", limit=1)), 1)
        self.assertEqual(matching(posts, "NY"), [])  # too short to match safely

    def test_city_posts_come_before_country_only_posts(self):
        post = lambda i, cap, day: SavedPost(platform="instagram", post_id=i, link=i, caption=cap, saved_at=datetime(2025, 1, day))
        posts = [post("old", "Dosa in Chennai", 1), post("new", "Goa beaches #india", 9), post("tag", "#chennaifood", 2)]
        self.assertEqual([p.post_id for p in matching(posts, "Chennai, India")], ["tag", "old", "new"])
        self.assertEqual([p.post_id for p in matching(posts, "Chennai, India", limit=2)], ["tag", "old"])

    def test_news_posts_are_left_out(self):
        post = lambda i, cap: SavedPost(platform="tiktok", post_id=i, link=i, caption=cap, saved_at=datetime(2025, 1, 1))
        posts = [post("a", "Man killed in stabbing near Union Station, Chicago police say"),
                 post("b", "Plane incident at O'Hare #Chicago #breakingnews"),
                 post("c", "Best deep dish in Chicago: Pequod's"),
                 post("d", "Chicago photoshoot spots at sunset")]  # "photoshoot" is not "shooting"
        self.assertEqual([p.post_id for p in matching(posts, "Chicago")], ["c", "d"])


if __name__ == "__main__":
    unittest.main()


class SavedPostGuardrailTest(unittest.TestCase):
    """An export can't put another site, a script link, or the owner's username on the page."""

    def test_links_are_rebuilt_from_the_id(self):
        cases = [
            ("tiktok", "123", "javascript:alert(1)", "https://www.tiktokv.com/share/video/123/"),
            ("tiktok", "123", "https://www.tiktok.com/@someone/video/123", "https://www.tiktokv.com/share/video/123/"),
            ("instagram", "ABC", "https://evil.example/p/ABC/", "https://www.instagram.com/p/ABC/"),
            ("instagram", "ABC", "https://www.instagram.com/someone/reel/ABC/", "https://www.instagram.com/reel/ABC/"),
            ("instagram", "ABC", "https://www.instagram.com/reel/XYZ/", "https://www.instagram.com/p/ABC/"),
        ]
        for platform, post_id, link, expected in cases:
            with self.subTest(link=link):
                self.assertEqual(SavedPost(platform=platform, post_id=post_id, link=link).link, expected)

    def test_bad_ids_and_long_captions(self):
        with self.assertRaises(ValueError):
            SavedPost(platform="instagram", post_id="../x\"<script>", link="")
        self.assertEqual(len(SavedPost(platform="tiktok", post_id="1", link="", caption="a" * 5000).caption), 1000)
