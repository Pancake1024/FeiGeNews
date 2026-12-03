from __future__ import annotations

import gzip
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from newsbot.compose import compose, plain_post, weighted_len
from newsbot.pipeline import choose, make_pending, next_publish_at, pending_usable, rank_limit
from newsbot.rss import Story, canonical_url, is_news_url, parse_date, parse_feed
from newsbot.store import State
from newsbot.summarize import SummaryError, probe, rank_important, summarize


RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <item>
      <title>Markets &amp; oil jump after talks</title>
      <link>https://www.BBC.com/news/world-1?utm_source=rss&amp;id=9&amp;maca=rss</link>
      <pubDate>Wed, 02 Dec 2026 06:00:00 GMT</pubDate>
    </item>
    <item>
      <title>Short</title>
      <link>https://www.bbc.com/news/too-short</link>
    </item>
  </channel>
</rss>
"""

ATOM = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Ports reopen across the region</title>
    <link rel="alternate" href="https://news.un.org/en/story/2026/12/example"/>
    <updated>2026-12-02T04:30:00Z</updated>
  </entry>
</feed>
"""

RDF = b"""<?xml version="1.0" encoding="UTF-8"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
         xmlns="http://purl.org/rss/1.0/"
         xmlns:dc="http://purl.org/dc/elements/1.1/">
  <item rdf:about="https://www.dw.com/en/story/a-1">
    <title>Ceasefire talks move to a second city</title>
    <dc:date>2026-12-02T05:00:00+00:00</dc:date>
  </item>
</rdf:RDF>
"""


class FeedTests(unittest.TestCase):
    def test_rss_strips_tracking_and_decodes_title(self):
        stories = parse_feed(RSS, "BBC", 0)
        self.assertEqual(len(stories), 1)
        self.assertEqual(stories[0].title, "Markets & oil jump after talks")
        self.assertEqual(stories[0].url, "https://www.bbc.com/news/world-1?id=9")
        self.assertEqual(stories[0].detail, "")
        self.assertEqual(stories[0].published, datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc))

    def test_atom_and_rdf_links(self):
        atom = parse_feed(ATOM, "UN News", 1)
        rdf = parse_feed(RDF, "DW", 2)
        self.assertEqual(atom[0].url, "https://news.un.org/en/story/2026/12/example")
        self.assertEqual(rdf[0].url, "https://www.dw.com/en/story/a-1")
        self.assertIsNotNone(parse_date("2026-12-02T05:00:00+0000"))

    def test_canonical_url_rejects_relative_links(self):
        self.assertEqual(canonical_url("/news/1"), "")

    def test_sports_items_and_gzip_bodies_are_handled(self):
        sports = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item>
    <title>Football highlights from the weekend</title>
    <link>https://www.france24.com/en/tv-shows/sports/20261202-football</link>
  </item>
  <item>
    <title>Border closes after the latest talks</title>
    <link>https://www.france24.com/en/europe/20261202-border</link>
  </item>
</channel></rss>
"""
        stories = parse_feed(gzip.compress(sports), "France 24", 0)
        self.assertEqual([story.title for story in stories], ["Border closes after the latest talks"])
        self.assertFalse(is_news_url("https://www.france24.com/en/tv-shows/sports/20261202-football"))

    def test_description_becomes_detail(self):
        raw = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
  <item>
    <title>Border closes after the latest talks</title>
    <link>https://www.bbc.com/news/world-border</link>
    <description><![CDATA[<p>Oil prices rose after the talks.</p>]]></description>
  </item>
</channel></rss>
"""
        stories = parse_feed(raw, "BBC", 0)
        self.assertEqual(stories[0].detail, "Oil prices rose after the talks.")


class ComposeTests(unittest.TestCase):
    def test_url_and_cjk_weights(self):
        self.assertEqual(weighted_len("https://example.com/" + ("a" * 80)), 23)
        self.assertEqual(weighted_len("你" * 10), 20)
        self.assertEqual(weighted_len("a https://example.com/foo b"), 27)

    def test_long_title_stays_within_limit(self):
        title = "North sea routes " * 40
        text = compose("BBC", title, "https://www.bbc.com/news/world-long")
        self.assertLessEqual(weighted_len(text), 280)
        self.assertIn("https://www.bbc.com/news/world-long", text)
        self.assertTrue(text.startswith("【BBC】"))
        self.assertIn("…", text)

    def test_cjk_title_is_trimmed_by_weight(self):
        text = compose("DW", "停火" * 200, "https://www.dw.com/en/story/a-9")
        self.assertLessEqual(weighted_len(text), 280)
        self.assertIn("…", text)

    def test_plain_post_names_the_source_and_drops_links(self):
        text = plain_post("BBC", "北海航线因会谈出现变化。详情见 https://www.bbc.com/news/world-long")
        self.assertLessEqual(weighted_len(text), 280)
        self.assertEqual(text, "据BBC报道，北海航线因会谈出现变化。详情见")
        self.assertNotIn("http", text)
        self.assertNotIn("引自", text)


class ChooseTests(unittest.TestCase):
    def test_choose_skips_seen_old_and_duplicate_titles(self):
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        newest = _story("Fresh ceasefire talks start", "https://www.bbc.com/a", 1)
        older = _story("Earlier report from the port", "https://www.bbc.com/b", 5)
        stale = _story("This item is from last week already", "https://www.bbc.com/c", 48)
        same = _story("Fresh ceasefire talks start", "https://www.dw.com/other", 2)
        picked = choose(
            [older, stale, newest, same],
            blocked_ids={older.id},
            blocked_titles=set(),
            now=now,
            age=timedelta(hours=36),
        )
        self.assertEqual(picked.id, newest.id)
        watched = Story(
            source="@Reuters",
            title="Ceasefire talks resume after the overnight strikes",
            url="https://x.com/reuters/status/99",
            published=now - timedelta(hours=5),
            priority=0,
            kind="repost",
            source_tweet_id="99",
        )
        preferred = choose(
            [newest, watched],
            blocked_ids=set(),
            blocked_titles=set(),
            now=now,
            age=timedelta(hours=36),
        )
        self.assertEqual(preferred.source_tweet_id, "99")
        skipped = choose(
            [newest, same, older],
            blocked_ids=set(),
            blocked_titles={newest.title_key},
            now=now,
            age=timedelta(hours=36),
        )
        self.assertEqual(skipped.id, older.id)

    def test_pending_expires_after_twelve_hours(self):
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        pending = {
            "text": "【BBC】Hello world\n\nhttps://www.bbc.com/news/x",
            "url": "https://www.bbc.com/news/x",
            "created_at": (now - timedelta(hours=13)).isoformat(),
            "published": (now - timedelta(hours=2)).isoformat(),
        }
        self.assertFalse(pending_usable(pending, now, timedelta(hours=36)))
        pending["created_at"] = (now - timedelta(hours=1)).isoformat()
        self.assertTrue(pending_usable(pending, now, timedelta(hours=36)))

    def test_ai_rank_keeps_an_older_more_important_story(self):
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        newest = _story("Ferry delay at the local port today", "https://www.bbc.com/a", 1)
        older = _story("Major earthquake strikes the capital region", "https://www.bbc.com/b", 4)
        os.environ["AI_API_KEY"] = "secret"
        try:
            with patch("newsbot.pipeline.rank_important", return_value=(1, "首都地区发生强烈地震。")):
                picked = choose(
                    [newest, older],
                    blocked_ids=set(),
                    blocked_titles=set(),
                    now=now,
                    age=timedelta(hours=36),
                )
            self.assertEqual(picked.id, older.id)
            self.assertEqual(picked.blurb, "首都地区发生强烈地震。")
            with patch("newsbot.pipeline.rank_important", side_effect=SummaryError("失败")), patch(
                "newsbot.pipeline.log_event"
            ):
                fallback = choose(
                    [newest, older],
                    blocked_ids=set(),
                    blocked_titles=set(),
                    now=now,
                    age=timedelta(hours=36),
                )
            self.assertEqual(fallback.id, newest.id)
            self.assertEqual(fallback.blurb, "")
        finally:
            os.environ.pop("AI_API_KEY", None)

    def test_hot_keyword_puts_an_older_match_ahead(self):
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        newest = _story("Ferry delay at the local port today", "https://www.bbc.com/a", 1)
        older = _story("Major earthquake strikes the capital region", "https://www.bbc.com/b", 4)
        os.environ["HOT_KEYWORDS"] = "地震, earthquake"
        os.environ.pop("AI_API_KEY", None)
        try:
            picked = choose(
                [newest, older],
                blocked_ids=set(),
                blocked_titles=set(),
                now=now,
                age=timedelta(hours=36),
            )
            self.assertEqual(picked.id, older.id)
            os.environ["AI_API_KEY"] = "secret"
            seen: list[list[bool]] = []

            def capture(items):
                seen.append([bool(item.get("hot")) for item in items])
                return (0, "据BBC报道，首都地区发生强烈地震。")

            with patch("newsbot.pipeline.rank_important", side_effect=capture):
                ranked = choose(
                    [newest, older],
                    blocked_ids=set(),
                    blocked_titles=set(),
                    now=now,
                    age=timedelta(hours=36),
                )
            self.assertEqual(seen, [[True, False]])
            self.assertEqual(ranked.id, older.id)
        finally:
            os.environ.pop("HOT_KEYWORDS", None)
            os.environ.pop("AI_API_KEY", None)

    def test_next_publish_waits_for_the_interval_and_the_hourly_task(self):
        now = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
        last = now - timedelta(minutes=30)
        interval = timedelta(minutes=180)
        self.assertEqual(next_publish_at(last, interval, now, None), last + interval)
        self.assertEqual(next_publish_at(None, interval, now, None), now)
        task_next = now + timedelta(minutes=10)
        self.assertEqual(
            next_publish_at(last, interval, now, task_next),
            task_next + timedelta(hours=3),
        )
        later_task = last + interval + timedelta(minutes=5)
        self.assertEqual(next_publish_at(last, interval, now, later_task), later_task)

    def test_rank_limit_defaults_to_fifty_and_can_be_narrowed(self):
        os.environ.pop("AI_RANK_LIMIT", None)
        self.assertEqual(rank_limit(), 50)
        os.environ["AI_RANK_LIMIT"] = "0"
        self.assertEqual(rank_limit(), 50)
        os.environ["AI_RANK_LIMIT"] = "2"
        self.assertEqual(rank_limit(), 2)
        now = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
        stories = [
            _story(f"Regional bulletin number {index} from the wire", f"https://www.bbc.com/n{index}", index)
            for index in range(1, 5)
        ]
        os.environ["AI_API_KEY"] = "secret"
        seen: list[int] = []

        def capture(items):
            seen.append(len(items))
            return (0, "据BBC报道，第一条。")

        try:
            with patch("newsbot.pipeline.rank_important", side_effect=capture):
                choose(stories, blocked_ids=set(), blocked_titles=set(), now=now, age=timedelta(hours=36))
            self.assertEqual(seen, [2])
        finally:
            os.environ.pop("AI_API_KEY", None)
            os.environ.pop("AI_RANK_LIMIT", None)


class StateTests(unittest.TestCase):
    def test_roundtrip_blocks_posted_items(self):
        with TemporaryDirectory() as folder:
            state = State(Path(folder) / "state.json")
            state.records.append({"id": "abc", "title_key": "titlekeyvalue", "status": "posted"})
            state.pending = {"id": "draft", "title_key": "drafttitlekey"}
            state.save()
            loaded = State(state.path)
            loaded.load()
            self.assertEqual(loaded.blocked_ids(), {"abc", "draft"})
            self.assertIn("titlekeyvalue", loaded.blocked_titles())


class SummaryTests(unittest.TestCase):
    def setUp(self):
        self.saved = {key: os.environ.get(key) for key in ("AI_API_KEY", "AI_BASE_URL", "AI_MODEL", "AI_LANGUAGE")}
        for key in self.saved:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_blank_key_keeps_the_original_title(self):
        story = _story("Border closes after the latest talks", "https://www.bbc.com/news/border", 1)
        with patch("newsbot.pipeline.summarize") as called:
            pending = make_pending(story, datetime(2026, 12, 2, 12, tzinfo=timezone.utc))
        called.assert_not_called()
        self.assertIn("据BBC报道", pending["text"])
        self.assertNotIn("http", pending["text"])
        self.assertFalse(pending["summarized"])

    def test_summary_replaces_the_title_in_the_draft(self):
        os.environ["AI_API_KEY"] = "secret"
        story = _story("Border closes after the latest talks", "https://www.bbc.com/news/border", 1)
        with patch("newsbot.pipeline.summarize", return_value="边境在最新会谈后关闭。"):
            pending = make_pending(story, datetime(2026, 12, 2, 12, tzinfo=timezone.utc))
        self.assertTrue(pending["summarized"])
        self.assertIn("据BBC报道，边境在最新会谈后关闭。", pending["text"])
        self.assertNotIn("http", pending["text"])
        self.assertNotIn("引自", pending["text"])

    def test_failed_summary_falls_back_to_the_title(self):
        os.environ["AI_API_KEY"] = "secret"
        story = _story("Border closes after the latest talks", "https://www.bbc.com/news/border", 1)
        with patch("newsbot.pipeline.summarize", side_effect=SummaryError("接口返回 401")), patch(
            "newsbot.pipeline.log_event"
        ):
            pending = make_pending(story, datetime(2026, 12, 2, 12, tzinfo=timezone.utc))
        self.assertFalse(pending["summarized"])
        self.assertIn(story.title, pending["text"])
        self.assertIn("注明来源", pending["summary_note"])
        self.assertNotIn("http", pending["text"])

    def test_summarize_reads_the_model_reply(self):
        os.environ["AI_API_KEY"] = "secret"
        os.environ["AI_BASE_URL"] = "https://example.test/v1"
        os.environ["AI_MODEL"] = "test-model"
        payload = json.dumps({"choices": [{"message": {"content": "「边境在最新会谈后关闭。」"}}]}).encode()

        class Response:
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with patch("newsbot.summarize.urllib.request.urlopen", return_value=Response()) as opened:
            text = summarize("BBC", "Border closes after the latest talks", "Oil prices rose.")
        self.assertEqual(text, "边境在最新会谈后关闭。")
        sent = json.loads(opened.call_args.args[0].data.decode("utf-8"))
        self.assertEqual(sent["model"], "test-model")
        self.assertIn("Border closes after the latest talks", sent["messages"][1]["content"])
        self.assertIn("Oil prices rose.", sent["messages"][1]["content"])

    def test_probe_confirms_a_reply(self):
        payload = json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode()

        class Response:
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with patch("newsbot.summarize.urllib.request.urlopen", return_value=Response()):
            text = probe("secret", "https://example.test/v1", "test-model")
        self.assertEqual(text, "连接成功。模型 test-model 有回复。")

    def test_probe_requires_a_key(self):
        with self.assertRaises(SummaryError) as caught:
            probe("  ", "https://example.test/v1", "test-model")
        self.assertIn("密钥", str(caught.exception))

    def test_rank_returns_the_chosen_summary(self):
        os.environ["AI_API_KEY"] = "secret"
        payload = json.dumps(
            {"choices": [{"message": {"content": '{"pick": 2, "summary": "首都地区发生强烈地震。"}'}}]}
        ).encode()

        class Response:
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with patch("newsbot.summarize.urllib.request.urlopen", return_value=Response()):
            index, summary = rank_important(
                [
                    {"source": "BBC", "title": "Ferry delay at the local port", "detail": ""},
                    {"source": "DW", "title": "Major earthquake strikes the capital", "detail": "Buildings collapsed."},
                ]
            )
        self.assertEqual(index, 1)
        self.assertEqual(summary, "首都地区发生强烈地震。")


def _story(title: str, url: str, hours_ago: int) -> Story:
    published = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc) - timedelta(hours=hours_ago)
    return Story(title=title, url=canonical_url(url), source="BBC", published=published, priority=0)


if __name__ == "__main__":
    unittest.main()
