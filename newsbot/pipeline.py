from __future__ import annotations

import hashlib
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from newsbot.compose import compose_repost, plain_post, weighted_len
from newsbot.paths import app_dir
from newsbot.rss import Story, canonical_url, fetch_feed, is_news_url
from newsbot.sources import Feed, load_feeds
from newsbot.store import State
from newsbot.summarize import SummaryError, ai_configured, rank_important, summarize

ROOT = app_dir()
DATA_DIR = ROOT / "data"
STATE_PATH = DATA_DIR / "state.json"
LOCK_PATH = DATA_DIR / ".lock"
PENDING_PATH = DATA_DIR / "pending.txt"
LOG_PATH = DATA_DIR / "log.txt"


def max_age() -> timedelta:
    hours = _positive_int("NEWS_MAX_AGE_HOURS", 36)
    return timedelta(hours=hours)


def min_interval() -> timedelta:
    minutes = _positive_int("X_MIN_INTERVAL_MINUTES", 60)
    return timedelta(minutes=minutes)


def post_interval_minutes() -> int:
    return int(min_interval().total_seconds() // 60)


def next_publish_at(
    last: datetime | None,
    interval: timedelta,
    now: datetime,
    task_next: datetime | None,
) -> datetime:
    """When the next post can go out. With an automatic task, align to its hourly runs."""
    now = _aware(now)
    allowed = now if last is None else max(now, _aware(last) + interval)
    if task_next is None:
        return allowed
    task_next = _aware(task_next)
    if task_next < now:
        task_next = now
    if task_next >= allowed:
        return task_next
    step = timedelta(hours=1)
    skips = math.ceil((allowed - task_next) / step)
    return task_next + step * skips


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def hot_keywords() -> tuple[str, ...]:
    raw = os.environ.get("HOT_KEYWORDS") or ""
    seen: list[str] = []
    folded: set[str] = set()
    for part in re.split(r"[,，、;；\n]+", raw):
        word = " ".join(part.split())
        key = word.casefold()
        if word and key not in folded:
            folded.add(key)
            seen.append(word)
    return tuple(seen)


def hot_hits(story: Story, keywords: tuple[str, ...] | None = None) -> int:
    words = hot_keywords() if keywords is None else keywords
    if story.kind == "repost" or not words:
        return 0
    text = f"{story.title}\n{story.detail}".casefold()
    return sum(1 for word in words if word.casefold() in text)


def rank_limit() -> int:
    return _positive_int("AI_RANK_LIMIT", 50)


def load_stories(
    feeds: tuple[Feed, ...] | None = None,
) -> tuple[list[Story], list[str]]:
    if feeds is None:
        feeds = load_feeds()
    if not feeds:
        return [], ["没有启用的新闻源。"]
    stories: list[Story] = []
    warnings: list[str] = []
    with ThreadPoolExecutor(max_workers=min(8, len(feeds))) as pool:
        futures = {
            pool.submit(fetch_feed, feed, index): feed for index, feed in enumerate(feeds)
        }
        for future in as_completed(futures):
            feed = futures[future]
            try:
                stories.extend(future.result())
            except Exception as error:
                detail = str(error).strip().splitlines()
                text = detail[0][:160] if detail else error.__class__.__name__
                warnings.append(f"{feed.name} 暂时读不到（{text}）")
    stories.sort(key=lambda story: story.priority)
    return _dedupe(stories), warnings


def choose(
    stories: list[Story],
    blocked_ids: set[str],
    blocked_titles: set[str],
    now: datetime,
    age: timedelta,
) -> Story | None:
    fresh: list[Story] = []
    for story in stories:
        if story.id in blocked_ids or (
            story.title_key and story.title_key in blocked_titles
        ):
            continue
        if story.published is not None:
            if story.published > now + timedelta(hours=3):
                continue
            if now - story.published > age:
                continue
        fresh.append(story)

    def sort_key(story: Story) -> tuple:
        stamp = story.published.timestamp() if story.published else float("-inf")
        return (-stamp, story.priority, story.title)

    fresh.sort(key=sort_key)
    reposts = [story for story in fresh if story.kind == "repost"]
    keywords = hot_keywords()
    if reposts:
        pool = reposts
    else:
        pool = sorted(fresh, key=lambda story: (-hot_hits(story, keywords),) + sort_key(story))
    if not pool:
        return None
    if reposts or not ai_configured():
        return pool[0]
    shortlist = pool[: rank_limit()]
    try:
        index, summary = rank_important(
            [
                {
                    "source": story.source,
                    "title": story.title,
                    "detail": story.detail,
                    "hot": hot_hits(story, keywords) > 0,
                }
                for story in shortlist
            ]
        )
    except SummaryError as error:
        log_event(f"rank failed {error}")
        return pool[0]
    if not 0 <= index < len(shortlist):
        log_event("rank failed 编号无效")
        return pool[0]
    return replace(shortlist[index], blurb=summary)


def pending_usable(pending: dict | None, now: datetime, age: timedelta) -> bool:
    if not pending or not pending.get("text") or not pending.get("url"):
        return False
    if pending.get("kind") != "repost" and not is_news_url(pending["url"]):
        return False
    created = _parse_stamp(pending.get("created_at"))
    if created is None or now - created > timedelta(hours=12):
        return False
    published = _parse_stamp(pending.get("published"))
    if published is not None and now - published > age:
        return False
    return weighted_len(pending["text"]) <= 280


def story_record(story: Story, text: str, status: str, now: datetime, tweet_id: str = "") -> dict:
    return {
        "id": story.id,
        "title_key": story.title_key,
        "source": story.source,
        "title": story.title,
        "url": story.url,
        "published": story.published.isoformat() if story.published else "",
        "text": text,
        "status": status,
        "at": now.isoformat(),
        "tweet_id": tweet_id,
        "kind": story.kind,
        "source_tweet_id": story.source_tweet_id,
    }


def normalize_pending(pending: dict) -> dict:
    cleaned = canonical_url(pending.get("url") or "")
    if not cleaned or cleaned == (pending.get("url") or ""):
        return pending
    updated = dict(pending)
    updated["url"] = cleaned
    updated["id"] = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()[:20]
    if pending.get("kind") == "repost":
        return updated
    body = updated.get("body") or updated.get("title") or ""
    source = updated.get("source") or ""
    updated["text"] = plain_post(source, body)
    return updated


def make_pending(story: Story, now: datetime) -> dict:
    note = ""
    summarized = False
    if story.kind == "repost":
        handle = story.source.lstrip("@")
        body = story.title
        text = compose_repost(handle, body, story.url)
    else:
        body = story.blurb or story.title
        if story.blurb:
            summarized = True
        elif ai_configured():
            try:
                body = summarize(story.source, story.title, story.detail)
                summarized = True
            except SummaryError as error:
                note = f"AI 总结失败，这条改为句中注明来源（{error}）"
                log_event(f"summary failed {error}")
                body = story.title
        text = plain_post(story.source, body)
    record = story_record(story, text, "pending", now)
    record["created_at"] = now.isoformat()
    record["body"] = body
    record["summarized"] = summarized
    if note:
        record["summary_note"] = note
    return record


def load_candidates() -> tuple[list[Story], list[str]]:
    from newsbot.watch import load_watched

    watched, watch_warnings = load_watched()
    stories, rss_warnings = load_stories()
    return watched + stories, watch_warnings + rss_warnings


def write_pending_file(pending: dict | None) -> None:
    PENDING_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not pending:
        PENDING_PATH.write_text("", encoding="utf-8")
        return
    PENDING_PATH.write_text(pending.get("text") or "", encoding="utf-8")


def log_event(message: str) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(f"{stamp} {message}\n")


def open_state() -> State:
    state = State(STATE_PATH)
    state.load()
    return state


def _dedupe(stories: list[Story]) -> list[Story]:
    seen: set[str] = set()
    unique: list[Story] = []
    for story in stories:
        if story.id in seen:
            continue
        seen.add(story.id)
        unique.append(story)
    return unique


def _parse_stamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _positive_int(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default
