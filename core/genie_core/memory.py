"""Genie's long-term memory about the user (docs/07): a small JSON list the user can read and edit in settings.

Items: {id: "m<N>", text, source: user|genie, created, updated} (times are Unix seconds), newest first.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Callable

from . import config as config_mod

log = logging.getLogger("genie.memory")

MAX_CHARS = 500
MAX_ITEMS = 500


class MemoryError_(ValueError):
    """User-facing problem with a memory operation (Chinese message)."""


class Memory:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._items: list[dict] | None = None
        self.listeners: list[Callable[[], None]] = []

    # ---- io
    def _load(self) -> list[dict]:
        if self._items is None:
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                items = d.get("items", []) if isinstance(d, dict) else d
                self._items = [i for i in items if isinstance(i, dict) and i.get("id") and isinstance(i.get("text"), str)]
            except FileNotFoundError:
                self._items = []
            except (OSError, json.JSONDecodeError) as e:
                log.warning("memory.json unreadable (%s); starting empty", e)
                self._items = []
        return self._items

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"items": self._items or []}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.exception("memory listener failed")

    @staticmethod
    def _clean(text) -> str:
        if not isinstance(text, str) or not text.strip():
            raise MemoryError_("记忆内容不能为空")
        text = " ".join(text.split())
        if len(text) > MAX_CHARS:
            raise MemoryError_(f"一条记忆不超过 {MAX_CHARS} 字")
        return text

    def _next_id(self) -> str:
        n = 0
        for i in self._load():
            try:
                n = max(n, int(str(i["id"]).lstrip("m")))
            except ValueError:
                pass
        return f"m{n + 1}"

    # ---- api
    def list(self) -> list[dict]:
        with self._lock:
            return [dict(i) for i in self._load()]

    @property
    def count(self) -> int:
        with self._lock:
            return len(self._load())

    def search(self, query: str, limit: int = 5) -> list[dict]:
        """Memories that share words with `query`, best first. Chinese has no spaces, so it matches on character
        pairs (and whole words for Latin text), weighted so that rare pairs count more than common ones."""
        with self._lock:
            items = [dict(i) for i in self._load()]
        q = _grams(query) - _STOP
        if not q or not items:
            return []
        grams = [_grams(i["text"]) for i in items]
        df = Counter(g for gs in grams for g in gs)
        n = len(items)
        scored = []
        for i, gs in zip(items, grams):
            s = sum(math.log(1 + n / df[g]) for g in q & gs)
            if s > 0:
                scored.append((s, i))
        scored.sort(key=lambda x: -x[0])
        return [i for _, i in scored[:limit]]

    def closest(self, text: str) -> tuple[dict | None, float]:
        """The memory most like `text` and how alike they are (0…1: the share of the shorter one's word pairs they have in
        common). Used to find the one the user means by "改成…" or "忘掉…"."""
        q = _grams(text) - _STOP - _GENERIC
        if not q:
            return None, 0.0
        best, sim = None, 0.0
        with self._lock:
            for i in self._load():
                g = _grams(i["text"]) - _STOP - _GENERIC
                if not g:
                    continue
                s = len(q & g) / min(len(q), len(g))
                if s > sim or (s == sim and best is not None and len(q & g) > len(q & (_grams(best["text"]) - _STOP - _GENERIC))):
                    best, sim = dict(i), s
        return best, sim

    def mentions(self, topic: str) -> list[tuple[dict, float]]:
        """Memories that contain the topic, with how much of it they cover (0…1), best first ("忘掉周报那条")."""
        q = _grams(topic) - _STOP
        q = (q - _GENERIC) or q
        if not q:
            return []
        out = []
        with self._lock:
            for i in self._load():
                c = len(q & _grams(i["text"])) / len(q)
                if c > 0:
                    out.append((dict(i), c))
        out.sort(key=lambda x: -x[1])
        return out

    def get(self, mid: str) -> dict | None:
        with self._lock:
            return next((dict(i) for i in self._load() if i["id"] == mid), None)

    def add(self, text: str, source: str = "user") -> dict:
        text = self._clean(text)
        with self._lock:
            items = self._load()
            for i in items:
                if i["text"] == text:          # already known: just refresh it
                    i["updated"] = time.time()
                    items.remove(i)
                    items.insert(0, i)
                    self._save()
                    return dict(i)
            if len(items) >= MAX_ITEMS:
                raise MemoryError_(f"记忆已满（{MAX_ITEMS} 条），先删掉一些")
            now = time.time()
            item = {"id": self._next_id(), "text": text, "source": "genie" if source == "genie" else "user",
                    "created": now, "updated": now}
            items.insert(0, item)
            self._save()
            return dict(item)

    def update(self, mid: str, text: str) -> dict:
        text = self._clean(text)
        with self._lock:
            for i in self._load():
                if i["id"] == mid:
                    i["text"] = text
                    i["updated"] = time.time()
                    self._save()
                    return dict(i)
        raise KeyError(mid)

    def delete(self, mid: str) -> bool:
        with self._lock:
            items = self._load()
            for i in items:
                if i["id"] == mid:
                    items.remove(i)
                    self._save()
                    return True
        return False

    def clear(self) -> None:
        with self._lock:
            self._load()
            self._items = []
            self._save()


_STOP = {"我的", "你的", "什么", "怎么", "一下", "来着", "是不", "不是", "我们", "这个", "那个", "一个", "哪个", "知道", "记得",
         "之前", "以前", "说过", "告诉", "我说", "记住", "帮我", "我要", "的是", "是什", "么时", "时候", "哪里", "哪儿", "有没",
         "没有", "我是", "我在", "在哪", "用什", "the", "my", "what", "is", "a", "do", "i"}


# Pairs that say little about *which* fact it is ("我喜欢…", "我习惯…"): ignored when matching a correction to a memory.
_GENERIC = {"我喜", "喜欢", "我习", "习惯", "我爱", "我想", "我会", "我有", "我要", "我常", "平时", "一般", "每天", "经常", "通常", "其实", "不对"}


def _grams(text: str) -> set[str]:
    t = text.lower()
    out = set(re.findall(r"[a-z0-9]+", t))
    for run in re.findall(r"[\u4e00-\u9fff]+", t):
        out.update(run[k:k + 2] for k in range(len(run) - 1)) if len(run) > 1 else out.add(run)
    return out


_store: Memory | None = None
_lock = threading.Lock()


def store() -> Memory:
    global _store
    with _lock:
        if _store is None:
            _store = Memory(config_mod.SUPPORT / "memory.json")
        return _store


def use_path(path: Path) -> Memory:
    global _store
    with _lock:
        _store = Memory(path)
    return _store
