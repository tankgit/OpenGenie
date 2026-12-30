"""接着聊 (docs/07): what was said, and what happened to Genie's senses, kept across voice sessions and restarts.

The duplex front's session ends whenever 听 is turned off (and on errors, setting changes, restarts); a new session
starts with no memory of the last one. So everything said — by the user (speech, typing) and by Genie (spoken or, while
the session was down, shown as a subtitle) — and every sense switched on or off (by whom, until when) goes into this
journal. A new session gets a short recap in its prompt (`recap`), and both models can look further back
(`查对话：…` for the front, `conversation_history` for the brain).

On disk: ~/Library/Application Support/OpenGenie/journal.json (0600), the last 600 entries.
  {at, kind: user|genie|sense|front, text, sense?, on?, by?, until?, how?}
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
from typing import Any

from . import config as config_mod

log = logging.getLogger("genie.journal")

KEEP = 600
SENSE = {"hear": "听", "speak": "说", "see": "看", "act": "动手"}
BY = {"user": "用户", "quiet": "安静模式", "timer": "到点自动", "startup": "启动时"}
RECAP_HOURS = 6


def _grams(text: str) -> set[str]:
    t = text.lower()
    out = set(re.findall(r"[a-z0-9][a-z0-9_.-]+", t))
    han = re.sub(r"[^一-鿿]", " ", t)
    for run in han.split():
        out.update(run[i:i + 2] for i in range(len(run) - 1))
        if len(run) == 1:
            out.add(run)
    return out


def hhmm(ts: float) -> str:
    lt, now = time.localtime(ts), time.localtime()
    return time.strftime("%H:%M" if lt.tm_yday == now.tm_yday and lt.tm_year == now.tm_year else "%m-%d %H:%M", lt)


class Journal:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._items: list[dict] | None = None

    def _load(self) -> list[dict]:
        if self._items is None:
            try:
                d = json.loads(self.path.read_text("utf-8"))
                self._items = [x for x in d.get("entries", []) if isinstance(x, dict)] if isinstance(d, dict) else []
            except FileNotFoundError:
                self._items = []
            except (OSError, ValueError) as e:
                log.warning("journal unreadable (%s); starting empty", e)
                self._items = []
        return self._items

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"entries": self._items or []}, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def add(self, kind: str, text: str = "", **extra: Any) -> dict:
        e = {"at": time.time(), "kind": kind, "text": re.sub(r"\s+", " ", str(text or "")).strip()[:600],
             **{k: v for k, v in extra.items() if v is not None}}
        with self._lock:
            items = self._load()
            # the same line twice in a row (a typed message also heard as speech, a subtitle retried) is kept once
            if items and kind in ("user", "genie") and items[-1].get("kind") == kind and items[-1].get("text") == e["text"] \
                    and e["at"] - items[-1]["at"] < 20:
                return items[-1]
            items.append(e)
            del items[:-KEEP]
            try:
                self._save()
            except OSError as err:
                log.warning("journal: could not save (%s)", err)
        return e

    def entries(self, since: float | None = None, kinds: tuple[str, ...] | None = None) -> list[dict]:
        with self._lock:
            items = list(self._load())
        return [x for x in items if (since is None or x["at"] >= since) and (kinds is None or x.get("kind") in kinds)]

    def clear(self) -> None:
        with self._lock:
            self._items = []
            self._save()

    # ------------------------------------------------------------------ reading it back
    @staticmethod
    def line(e: dict, you: str = "你") -> str:
        """One entry as a short line, from Genie's point of view ("你" = Genie)."""
        k, t = e.get("kind"), hhmm(e["at"])
        if k == "user":
            return f"{t} 用户：{e['text']}"
        if k == "genie":
            how = "（只出了字幕）" if e.get("how") == "subtitle" else ""
            return f"{t} {you}：{e['text']}{how}"
        if k == "sense":
            name = SENSE.get(e.get("sense") or "", e.get("sense") or "")
            who = BY.get(e.get("by") or "", e.get("by") or "")
            until = ""
            if not e.get("on") and e.get("until"):
                until = "（一直关着，直到用户打开）" if float(e["until"]) < 0 else f"（到 {hhmm(float(e['until']))}）"
            return f"{t} 「{name}」{'打开' if e.get('on') else '关掉'}了{'（' + who + '）' if who else ''}{until}"
        if k == "front":
            return f"{t} {e['text']}"
        return f"{t} {e.get('text') or ''}"

    def search(self, query: str, limit: int = 12, kinds: tuple[str, ...] = ("user", "genie")) -> list[dict]:
        items = self.entries(kinds=kinds)
        q = _grams(query)
        if not q or not items:
            return []
        grams = [_grams(x.get("text") or "") for x in items]
        df = Counter(g for gs in grams for g in gs)
        n = len(items)
        scored = [(sum(math.log(1 + n / df[g]) for g in q & gs), i, x) for i, (x, gs) in enumerate(zip(items, grams))]
        hits = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], -s[1]))[:limit]
        return [x for _, _, x in sorted(hits, key=lambda s: s[1])]   # back in time order

    def recap(self, now_senses: dict | None = None, hours: float = RECAP_HOURS, max_chars: int = 900) -> str:
        """For a new voice session's prompt: the last exchanges and the sense changes of the last few hours, newest
        last, plus how its senses are right now. Empty when there's nothing worth saying."""
        since = time.time() - hours * 3600
        talk = self.entries(since, ("user", "genie"))[-10:]
        changes = self.entries(since, ("sense", "front"))[-6:]
        if not talk and not changes:
            return ""
        merged = sorted(talk + changes, key=lambda x: x["at"])
        lines = [self.line(x) for x in merged]
        lines = [ln if len(ln) <= 110 else ln[:108] + "…" for ln in lines]
        while lines and sum(len(x) + 3 for x in lines) > max_chars:
            lines.pop(0)
        out = ["接着聊（你和用户之前说过的话、你的感官什么时候被开关过；只作参考，不要主动复述，用户问起再说）："]
        out += [f"- {x}" for x in lines]
        if now_senses:
            st = []
            for k in ("hear", "speak", "see", "act"):
                on = now_senses.get(k)
                if on is None:
                    continue
                dl = (now_senses.get("mute") or {}).get(k)
                tail = "" if on or not dl else ("（一直关着）" if float(dl) < 0 else f"（到 {hhmm(float(dl))}）")
                st.append(f"{SENSE[k]} {'开' if on else '关'}{tail}")
            if st:
                out.append("现在：" + " · ".join(st))
        out.append("更早的对话用 delegate_task 查，task 写\"查对话：要找的内容\"。")
        return "\n".join(out)


_journal: Journal | None = None
_jlock = threading.Lock()


def journal() -> Journal:
    global _journal
    with _jlock:
        if _journal is None:
            _journal = Journal(config_mod.SUPPORT / "journal.json")
        return _journal


def use_path(path: Path) -> Journal:
    """Tests: point the journal at another file."""
    global _journal
    with _jlock:
        _journal = Journal(path)
        return _journal


def attach(bridge, front=None) -> None:
    """Sense changes from the app go into the journal; a live voice session hears about them at once."""
    async def changed(d: dict) -> None:
        s = str(d.get("sense") or "")
        if s not in SENSE:
            return
        e = journal().add("sense", sense=s, on=bool(d.get("on")), by=str(d.get("by") or "user"), until=d.get("until"))
        from .plugins import events as plugin_events   # docs/11 §4.3: sense.changed (the switch only, never audio / frames)
        until = d.get("until")
        plugin_events.emit("sense.changed", {"sense": s, "on": bool(d.get("on")), "by": str(d.get("by") or "user")[:40],
                                             "until": until if isinstance(until, (int, float)) and not isinstance(until, bool) else None})
        if d.get("by") == "startup" or front is None or s == "hear":
            return   # 听 is the session itself: it goes away / comes back with it
        tell = getattr(front, "situation", None)
        if tell is not None:
            try:
                await tell(Journal.line(e).split(" ", 1)[1])
            except Exception as err:  # noqa: BLE001
                log.info("journal: could not tell the front: %s", err)
    bridge.on("sense.changed", changed)
