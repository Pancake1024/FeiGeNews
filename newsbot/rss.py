from __future__ import annotations

import gzip
import html
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

from newsbot.sources import Feed

USER_AGENT = "WorldNewsBot/1.0"
MAX_BYTES = 5_000_000
# Path segments that are not international news. Matched as a whole section,
# so a world story that merely mentions sport in the slug still gets through.
SKIP_SEGMENTS = frozenset(
    {
        "sport",
        "sports",
        "football",
        "soccer",
        "tennis",
        "golf",
        "cricket",
        "rugby",
        "nba",
        "nfl",
        "f1",
        "formula-1",
        "entertainment",
        "lifestyle",
        "travel",
        "weather",
        "fashion",
        "music",
        "film",
        "films",
        "food",
        "style",
        "horoscope",
    }
)
DROP_QUERY = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "fbclid",
    "mc_cid",
    "mc_eid",
    "maca",
}


@dataclass(frozen=True)
class Story:
    source: str
    title: str
    url: str
    published: datetime | None
    priority: int
    kind: str = "news"
    source_tweet_id: str = ""
    detail: str = ""
    blurb: str = ""

    @property
    def id(self) -> str:
        import hashlib

        return hashlib.sha256(self.url.encode("utf-8")).hexdigest()[:20]

    @property
    def title_key(self) -> str:
        key = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", self.title.lower())
        return key[:160] if len(key) >= 12 else ""


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def clean_text(value: str) -> str:
    text = html.unescape(value or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return " ".join(text.split()).strip()


def is_news_url(url: str) -> bool:
    parts = [part for part in urlsplit(url).path.lower().split("/") if part]
    return not any(part in SKIP_SEGMENTS or part.startswith("sport") for part in parts)


def canonical_url(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    query = urlencode(
        [
            (key, val)
            for key, val in parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() not in DROP_QUERY
        ]
    )
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, query, ""))


def parse_date(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    if "T" in value:
        parsed = _parse_iso(value)
        if parsed:
            return parsed
    parsed = _parse_rfc822(value)
    if parsed:
        return parsed
    return _parse_iso(value)


def _parse_rfc822(value: str) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _parse_iso(value: str) -> datetime | None:
    text = value.strip().replace("Z", "+00:00")
    if re.search(r"[+-]\d{4}$", text):
        text = text[:-2] + ":" + text[-2:]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_feed(raw: bytes, source: str, priority: int) -> list[Story]:
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    root = _parse_xml(raw)
    stories: list[Story] = []
    for element in root.iter():
        if local_name(element.tag) not in {"item", "entry"}:
            continue
        title = clean_text(_child_text(element, "title"))
        url = canonical_url(_child_link(element))
        if len(title) < 8 or not url or not is_news_url(url):
            continue
        published = parse_date(
            _child_text(element, "pubDate")
            or _child_text(element, "published")
            or _child_text(element, "updated")
            or _child_text(element, "date")
        )
        stories.append(
            Story(
                source=source,
                title=title,
                url=url,
                published=published,
                priority=priority,
                detail=_detail(element, title),
            )
        )
    return stories


def _detail(element: ET.Element, title: str) -> str:
    raw = (
        _child_text(element, "description")
        or _child_text(element, "summary")
        or _child_text(element, "content")
    )
    text = clean_text(raw)
    if not text or text == title:
        return ""
    return text[:600]


def fetch_feed(feed: Feed, priority: int, timeout: float = 20) -> list[Story]:
    last_error: Exception | None = None
    for _ in range(2):
        try:
            return parse_feed(_download(feed.url, timeout), feed.name, priority)
        except (ET.ParseError, urllib.error.URLError, TimeoutError, gzip.BadGzipFile, OSError) as error:
            last_error = error
    assert last_error is not None
    raise last_error


def _download(url: str, timeout: float) -> bytes:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(MAX_BYTES)


def _parse_xml(raw: bytes) -> ET.Element:
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        text = raw.decode("utf-8", errors="replace")
        text = re.sub(r"&(?!#?\w+;)", "&amp;", text)
        return ET.fromstring(text.encode("utf-8"))


def _child_text(element: ET.Element, name: str) -> str:
    for child in list(element):
        if local_name(child.tag) == name and child.text:
            return child.text.strip()
    return ""


def _child_link(element: ET.Element) -> str:
    fallback = ""
    for child in list(element):
        if local_name(child.tag) != "link":
            continue
        href = (child.attrib.get("href") or "").strip()
        text = (child.text or "").strip()
        candidate = href or text
        if not candidate.startswith(("http://", "https://")):
            continue
        rel = child.attrib.get("rel", "alternate")
        if rel in {"alternate", ""}:
            return candidate
        fallback = fallback or candidate
    if fallback:
        return fallback
    for key, value in element.attrib.items():
        if local_name(key) == "about" and value.startswith(("http://", "https://")):
            return value.strip()
    return ""
