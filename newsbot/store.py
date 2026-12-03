from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path


class State:
    def __init__(self, path: Path):
        self.path = path
        self.pending: dict | None = None
        self.posting: dict | None = None
        self.records: list[dict] = []

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            broken = self.path.with_suffix(".broken.json")
            self.path.replace(broken)
            return
        self.pending = data.get("pending")
        self.posting = data.get("posting")
        records = data.get("records")
        self.records = records if isinstance(records, list) else []

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "pending": self.pending,
            "posting": self.posting,
            "records": self.records[-2000:],
        }
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(self.path)

    def blocked_ids(self) -> set[str]:
        ids = {item["id"] for item in self.records if item.get("id")}
        if self.pending and self.pending.get("id"):
            ids.add(self.pending["id"])
        if self.posting and self.posting.get("id"):
            ids.add(self.posting["id"])
        return ids

    def blocked_titles(self) -> set[str]:
        keys = set()
        for item in self.records:
            key = item.get("title_key") or ""
            if key:
                keys.add(key)
        for item in (self.pending, self.posting):
            key = (item or {}).get("title_key") or ""
            if key:
                keys.add(key)
        return keys

    def last_posted_at(self) -> datetime | None:
        for item in reversed(self.records):
            if item.get("status") == "posted" and item.get("at"):
                return datetime.fromisoformat(item["at"])
        return None


class FileLock:
    def __init__(self, path: Path, timeout: float = 30):
        self.path = path
        self.timeout = timeout
        self._fd: int | None = None

    def __enter__(self) -> "FileLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + self.timeout
        while True:
            try:
                self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
                os.write(self._fd, str(os.getpid()).encode("ascii"))
                return self
            except FileExistsError:
                if self._stale():
                    try:
                        self.path.unlink()
                    except FileNotFoundError:
                        pass
                    continue
                if time.time() >= deadline:
                    raise TimeoutError("已有一个 newsbot 在运行")
                time.sleep(0.2)

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def _stale(self) -> bool:
        try:
            return time.time() - self.path.stat().st_mtime > 600
        except FileNotFoundError:
            return True
