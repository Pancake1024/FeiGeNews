from __future__ import annotations

import unittest
from unittest.mock import patch

from pathlib import Path
from tempfile import TemporaryDirectory

from newsbot.compose import compose_repost, weighted_len
from newsbot.sources import load_feeds, save_feed_entries
from newsbot.watch import WatchAccount, is_valuable, list_following, parse_watch_config


SAMPLE = """
# 说明
排除: 抽奖, 广告

@Reuters | earthquake, ceasefire
BBCWorld
not a handle
Reuters | ignored because duplicate
"""


class WatchConfigTests(unittest.TestCase):
    def test_parse_accounts_keywords_and_excludes(self):
        config = parse_watch_config(SAMPLE)
        self.assertEqual([item.handle for item in config.accounts], ["Reuters", "BBCWorld"])
        self.assertEqual(config.accounts[0].keywords, ("earthquake", "ceasefire"))
        self.assertEqual(config.accounts[1].keywords, ())
        self.assertEqual(config.excludes, ("抽奖", "广告"))
        self.assertEqual(len(config.errors), 1)

    def test_keywords_and_excludes_decide_value(self):
        reuters = WatchAccount("Reuters", ("earthquake", "ceasefire"))
        open_account = WatchAccount("BBCWorld", ())
        excludes = ("抽奖",)
        self.assertTrue(is_valuable("A ceasefire is holding tonight", reuters, excludes))
        self.assertFalse(is_valuable("Markets close higher", reuters, excludes))
        self.assertFalse(is_valuable("抽奖 earthquake tonight", reuters, excludes))
        self.assertTrue(is_valuable("A full original report from the field", open_account, ()))
        self.assertFalse(is_valuable("Too short", open_account, ()))

    def test_disabled_feed_is_skipped(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "feeds.json"
            save_feed_entries(
                [
                    {"name": "BBC", "url": "https://feeds.bbci.co.uk/news/world/rss.xml", "enabled": False},
                    {"name": "DW", "url": "https://rss.dw.com/rdf/rss-en-world", "enabled": True},
                    {"name": "Bad", "url": "not-a-url", "enabled": True},
                ],
                path,
            )
            feeds = load_feeds(path)
        self.assertEqual([feed.name for feed in feeds], ["DW"])

    def test_repost_text_stays_within_limit(self):
        text = compose_repost("Reuters", "earthquake " * 80, "https://x.com/Reuters/status/1")
        self.assertLessEqual(weighted_len(text), 280)
        self.assertTrue(text.startswith("据Reuters报道"))
        self.assertNotIn("http", text)

    def test_list_following_pages_and_skips_self(self):
        def fake(method, path, params=None):
            self.assertEqual(method, "GET")
            if path == "/2/users/me":
                return {"data": {"id": "7", "username": "Me"}}
            if "pagination_token" not in (params or {}):
                return {
                    "data": [
                        {"username": "Me"},
                        {"username": "BBCWorld"},
                        {"username": "bad name"},
                        {"username": "BBCWorld"},
                    ],
                    "meta": {"next_token": "next"},
                }
            return {"data": [{"username": "Reuters"}], "meta": {}}

        with patch("newsbot.watch.request_json", side_effect=fake):
            handles, truncated = list_following()
        self.assertEqual(handles, ["BBCWorld", "Reuters"])
        self.assertFalse(truncated)


if __name__ == "__main__":
    unittest.main()
