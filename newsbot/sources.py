from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from newsbot.paths import app_dir


@dataclass(frozen=True)
class Feed:
    name: str
    url: str


# Order is the tie-break when two outlets publish the same link.
BUILTIN_FEEDS: tuple[Feed, ...] = (
    Feed("BBC", "https://feeds.bbci.co.uk/news/world/rss.xml"),
    Feed("Guardian", "https://www.theguardian.com/world/rss"),
    Feed("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
    Feed("DW", "https://rss.dw.com/rdf/rss-en-world"),
    Feed("France 24", "https://www.france24.com/en/europe/rss"),
    Feed("France 24", "https://www.france24.com/en/africa/rss"),
    Feed("France 24", "https://www.france24.com/en/americas/rss"),
    Feed("France 24", "https://www.france24.com/en/middle-east/rss"),
    Feed("France 24", "https://www.france24.com/en/asia-pacific/rss"),
    Feed("UN News", "https://news.un.org/feed/subscribe/en/news/all/rss.xml"),
    Feed("NPR", "https://feeds.npr.org/1004/rss.xml"),
    Feed("ABC", "https://www.abc.net.au/news/feed/51120/rss.xml"),
    Feed("PBS", "https://www.pbs.org/newshour/feeds/rss/world"),
    Feed("Sky News", "https://feeds.skynews.com/feeds/rss/world.xml"),
    Feed("RTE", "https://www.rte.ie/feeds/rss/?index=/news/world/"),
    Feed("RFI", "https://www.rfi.fr/en/rss"),
    Feed("CNA", "https://www.channelnewsasia.com/api/v1/rss-outbound-feed?_format=xml"),
    Feed("RNZ", "https://www.rnz.co.nz/rss/world.xml"),
    Feed("NYT", "https://rss.nytimes.com/services/xml/rss/nyt/World.xml"),
    Feed("Washington Post", "https://feeds.washingtonpost.com/rss/world"),
    Feed("Spiegel", "https://www.spiegel.de/international/index.rss"),
    Feed("Le Monde", "https://www.lemonde.fr/en/rss/une.xml"),
    Feed("El Pais", "https://feeds.elpais.com/mrss-s/pages/ep/site/english.elpais.com/portada"),
    Feed("The Hindu", "https://www.thehindu.com/news/international/feeder/default.rss"),
    Feed("Japan Times", "https://www.japantimes.co.jp/feed/"),
    Feed("Mainichi", "https://mainichi.jp/rss/etc/english_latest.rss"),
    Feed("Yonhap", "https://en.yna.co.kr/RSS/news.xml"),
    Feed("SCMP", "https://www.scmp.com/rss/318206/feed"),
    Feed("BBC中文", "https://feeds.bbci.co.uk/zhongwen/simp/rss.xml"),
    Feed("DW中文", "https://rss.dw.com/rdf/rss-chi-all"),
    Feed("纽约时报中文", "https://cn.nytimes.com/rss/"),
    Feed("WHO", "https://www.who.int/rss-feeds/news-english.xml"),
)

FEEDS = BUILTIN_FEEDS


def feeds_path() -> Path:
    return app_dir() / "新闻源.json"


def load_feed_entries(path: Path | None = None) -> list[dict]:
    file = path or feeds_path()
    if not file.exists():
        return [_entry(feed, True) for feed in BUILTIN_FEEDS]
    try:
        payload = json.loads(file.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError:
        return [_entry(feed, True) for feed in BUILTIN_FEEDS]
    if not isinstance(payload, list):
        return [_entry(feed, True) for feed in BUILTIN_FEEDS]
    entries = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        entries.append(
            {
                "name": str(item.get("name") or "").strip(),
                "url": str(item.get("url") or "").strip(),
                "enabled": bool(item.get("enabled", True)),
            }
        )
    return entries


def save_feed_entries(entries: list[dict], path: Path | None = None) -> None:
    file = path or feeds_path()
    cleaned = [
        {
            "name": str(item.get("name") or "").strip(),
            "url": str(item.get("url") or "").strip(),
            "enabled": bool(item.get("enabled", True)),
        }
        for item in entries
    ]
    file.write_text(json.dumps(cleaned, ensure_ascii=False, indent=2), encoding="utf-8")


def load_feeds(path: Path | None = None) -> tuple[Feed, ...]:
    feeds = []
    for item in load_feed_entries(path):
        name = item["name"]
        url = item["url"]
        if item["enabled"] and name and url.startswith(("http://", "https://")):
            feeds.append(Feed(name, url))
    return tuple(feeds)


def _entry(feed: Feed, enabled: bool) -> dict:
    return {"name": feed.name, "url": feed.url, "enabled": enabled}
