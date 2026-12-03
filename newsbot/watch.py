from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from newsbot.paths import app_dir
from newsbot.rss import Story, canonical_url, parse_date
from newsbot.xpost import (
    ApiError,
    CredentialsError,
    DependencyError,
    credential_flags,
    request_json,
)

ROOT = app_dir()
WATCH_PATH = ROOT / "关注账号.txt"
ID_CACHE = ROOT / "data" / "watch_ids.json"
HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
MIN_SUBSTANCE = 12


@dataclass(frozen=True)
class WatchAccount:
    handle: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class WatchConfig:
    accounts: tuple[WatchAccount, ...]
    excludes: tuple[str, ...]
    errors: tuple[str, ...]


def load_watch_config(path: Path = WATCH_PATH) -> WatchConfig:
    if not path.exists():
        return WatchConfig((), (), ())
    return parse_watch_config(path.read_text(encoding="utf-8-sig"))


def parse_watch_config(text: str) -> WatchConfig:
    accounts: list[WatchAccount] = []
    excludes: list[str] = []
    errors: list[str] = []
    seen: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        normalized = line.replace("：", ":").replace("，", ",")
        lowered = normalized.casefold()
        if lowered.startswith("排除:") or lowered.startswith("exclude:"):
            excludes.extend(_keywords(normalized.split(":", 1)[1]))
            continue
        handle_text, _, keyword_text = normalized.partition("|")
        handle = handle_text.strip().lstrip("@")
        if not HANDLE_RE.fullmatch(handle):
            errors.append(f"无法识别的关注账号：{raw_line.strip()}")
            continue
        key = handle.casefold()
        if key in seen:
            continue
        seen.add(key)
        accounts.append(WatchAccount(handle, tuple(_keywords(keyword_text))))
    return WatchConfig(tuple(accounts), tuple(dict.fromkeys(excludes)), tuple(errors))


def is_valuable(text: str, account: WatchAccount, excludes: tuple[str, ...]) -> bool:
    folded = (text or "").casefold()
    if any(word.casefold() in folded for word in excludes if word):
        return False
    if account.keywords:
        return any(word.casefold() in folded for word in account.keywords)
    return len(_substance(text)) >= MIN_SUBSTANCE


def list_following(limit: int = 5000) -> tuple[list[str], bool]:
    """Usernames the signed-in account follows. The second value is true when the list was cut off."""
    me = request_json("GET", "/2/users/me")
    user_id = str((me.get("data") or {}).get("id") or "").strip()
    myself = str((me.get("data") or {}).get("username") or "").strip().casefold()
    if not user_id:
        raise ApiError(0, "没有读到当前账号。", True)
    handles: list[str] = []
    seen: set[str] = set()
    token = ""
    truncated = False
    while len(handles) < limit:
        params = {"max_results": "1000", "user.fields": "username"}
        if token:
            params["pagination_token"] = token
        payload = request_json("GET", f"/2/users/{user_id}/following", params=params)
        for item in payload.get("data") or []:
            if not isinstance(item, dict):
                continue
            handle = str(item.get("username") or "").strip().lstrip("@")
            key = handle.casefold()
            if not HANDLE_RE.fullmatch(handle) or key == myself or key in seen:
                continue
            seen.add(key)
            handles.append(handle)
            if len(handles) >= limit:
                break
        token = str((payload.get("meta") or {}).get("next_token") or "").strip()
        if not token:
            break
        if len(handles) >= limit:
            truncated = True
            break
    return handles, truncated


def load_watched() -> tuple[list[Story], list[str]]:
    config = load_watch_config()
    warnings = list(config.errors)
    if not config.accounts:
        return [], warnings
    if not all(credential_flags().values()):
        warnings.append(
            f"已配置 {len(config.accounts)} 个关注账号。填好 Client ID、Client Secret、Access Token 和 Refresh Token 后才能读取他们的推文。"
        )
        return [], warnings

    stories: list[Story] = []
    try:
        for index, account in enumerate(config.accounts):
            try:
                stories.extend(_fetch_account(account, config.excludes, index))
            except ApiError as error:
                warnings.append(f"@{account.handle} 暂时读不到（{error}）")
    except CredentialsError:
        warnings.append("X 密钥还不能用，关注账号这一轮先跳过。")
    except DependencyError as error:
        warnings.append(str(error))
    return stories, warnings


def _fetch_account(
    account: WatchAccount,
    excludes: tuple[str, ...],
    priority: int,
) -> list[Story]:
    user_id = _user_id(account.handle)
    payload = request_json(
        "GET",
        f"/2/users/{user_id}/tweets",
        params={
            "max_results": 5,
            "exclude": "retweets,replies",
            "tweet.fields": "created_at,text",
        },
    )
    stories: list[Story] = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict):
            continue
        tweet_id = str(item.get("id") or "").strip()
        text = " ".join(str(item.get("text") or "").split())
        if not tweet_id or not text or text.startswith("RT @"):
            continue
        if not is_valuable(text, account, excludes):
            continue
        url = canonical_url(f"https://x.com/{account.handle}/status/{tweet_id}")
        stories.append(
            Story(
                source=f"@{account.handle}",
                title=text,
                url=url,
                published=parse_date(str(item.get("created_at") or "")),
                priority=priority,
                kind="repost",
                source_tweet_id=tweet_id,
            )
        )
    return stories


def _user_id(handle: str) -> str:
    cache = _read_cache()
    key = handle.casefold()
    if cache.get(key):
        return cache[key]
    payload = request_json("GET", f"/2/users/by/username/{handle}")
    user_id = str((payload.get("data") or {}).get("id") or "").strip()
    if not user_id:
        raise ApiError(404, f"找不到 @{handle}", False)
    cache[key] = user_id
    _write_cache(cache)
    return user_id


def _keywords(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _substance(text: str) -> str:
    without_urls = re.sub(r"https?://\S+", " ", text or "")
    return " ".join(without_urls.split())


def _read_cache() -> dict[str, str]:
    if not ID_CACHE.exists():
        return {}
    try:
        payload = json.loads(ID_CACHE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    return {str(key): str(value) for key, value in payload.items() if value}


def _write_cache(cache: dict[str, str]) -> None:
    ID_CACHE.parent.mkdir(parents=True, exist_ok=True)
    ID_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
