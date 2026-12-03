from __future__ import annotations

import re

# twitter-text v3: these code points weigh 1, everything else weighs 2.
# A URL always weighs 23, which is how X counts a wrapped link.
_LIGHT_RANGES = (
    (0, 4351),
    (8192, 8205),
    (8208, 8223),
    (8242, 8247),
)
_URL_RE = re.compile(r"https?://[^\s<>()]+", re.IGNORECASE)
_URL_WEIGHT = 23
LIMIT = 280


def char_weight(char: str) -> int:
    code = ord(char)
    for start, end in _LIGHT_RANGES:
        if start <= code <= end:
            return 1
    return 2


def weighted_len(text: str) -> int:
    total = 0
    index = 0
    for match in _URL_RE.finditer(text):
        end = match.end()
        while end > match.start() and text[end - 1] in ".,;:!?":
            end -= 1
        total += sum(char_weight(char) for char in text[index : match.start()])
        total += _URL_WEIGHT
        total += sum(char_weight(char) for char in text[end : match.end()])
        index = match.end()
    total += sum(char_weight(char) for char in text[index:])
    return total


def compose(source: str, title: str, url: str) -> str:
    return _fit(f"【{source}】", title, url)


def plain_post(source: str, body: str) -> str:
    """One text post. The source is named in the sentence, with no link or headline."""
    text = " ".join(_URL_RE.sub(" ", body or "").split())
    source = " ".join((source or "").split()).strip("@")
    if source and source.casefold() not in text.casefold():
        text = f"据{source}报道，{text}".strip("，")
    if len(text) < 8:
        raise ValueError("内容缺少正文")
    if weighted_len(text) <= LIMIT:
        return text
    best = ""
    low = 8
    high = len(text)
    while low <= high:
        mid = (low + high) // 2
        trimmed = text[:mid].rstrip(" .,;:，。")
        if len(trimmed) < 8:
            low = mid + 1
            continue
        candidate = trimmed + "…"
        if weighted_len(candidate) <= LIMIT:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    if not best:
        raise ValueError("这条内容无法压进一条推文")
    return best


def compose_repost(handle: str, text: str, url: str = "") -> str:
    return plain_post(f"@{handle.lstrip('@')}", text)


def compose_cited(source: str, summary: str, title: str, url: str) -> str:
    summary = " ".join((summary or "").split())
    title = " ".join((title or "").split())
    url = (url or "").strip()
    if not summary or not url:
        raise ValueError("内容缺少正文或链接")
    prefix = f"【{source}】"
    tail = f"\n\n{url}"
    cite = title if title and title != summary else ""

    def pack(body: str, cited: str, cut_body: bool = False, cut_cite: bool = False) -> str:
        text = prefix + body + ("…" if cut_body else "")
        if cited:
            text += "\n\n引自：" + cited + ("…" if cut_cite else "")
        return text + tail

    if weighted_len(pack(summary, cite)) <= LIMIT:
        return pack(summary, cite)

    if cite:
        best = ""
        low = 8
        high = len(cite)
        while low <= high:
            mid = (low + high) // 2
            trimmed = cite[:mid].rstrip(" .,;:-")
            if len(trimmed) < 8:
                low = mid + 1
                continue
            candidate = pack(summary, trimmed, cut_cite=True)
            if weighted_len(candidate) <= LIMIT:
                best = candidate
                low = mid + 1
            else:
                high = mid - 1
        if best:
            return best
    return _fit(prefix, summary, url)


def _fit(prefix: str, body: str, url: str) -> str:
    body = " ".join((body or "").split())
    url = (url or "").strip()
    if not body or not url:
        raise ValueError("内容缺少正文或链接")
    tail = f"\n\n{url}"
    full = prefix + body + tail
    if weighted_len(full) <= LIMIT:
        return full

    best = ""
    low = 8
    high = len(body)
    while low <= high:
        mid = (low + high) // 2
        trimmed = body[:mid].rstrip(" .,;:-")
        if len(trimmed) < 8:
            low = mid + 1
            continue
        candidate = prefix + trimmed + "…" + tail
        if weighted_len(candidate) <= LIMIT:
            best = candidate
            low = mid + 1
        else:
            high = mid - 1
    if not best:
        raise ValueError("这条内容无法压进一条推文")
    return best
