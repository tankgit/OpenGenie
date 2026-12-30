"""Connectors (docs/08): who may talk to Genie from outside, what they declared, and what happened lately.

`connectors.json` (0600, next to settings.json):
  {"connectors": [{id, name, description, color, token, enabled, perms{}, triggers[], callback_url,
                   origin: manual|paired|plugin, created, last_seen, stats{in, out},
                   plugin?, template?, plugin_version? — made from a plugin's connector template (docs/11 §4.4)}]}
A trigger is {name, kind: in|action, description, level, override, enabled, params}: `level` is what the connector
declared, `override` what the user chose in settings (wins), so re-registering never undoes the user's choice.
"""
from __future__ import annotations

import collections
import copy
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .. import config as config_mod

log = logging.getLogger("genie.connectors")

LEVELS = ("silent", "notify", "speak", "ask")
LEVEL_NAMES = {"silent": "静默", "notify": "提示", "speak": "开口", "ask": "要回答"}
PERMS = ("speak", "wake", "ask", "card", "task", "secret")
# secret: may ask for a 密钥库 entry — every request still has to be approved with Touch ID / the Mac's password
DEFAULT_PERMS = {"speak": True, "wake": True, "ask": True, "card": True, "task": False, "secret": True}
COLORS = ("#5EE6C8", "#7C8CFF", "#C48BFF", "#FFB48A", "#9AA6FF", "#FF8FB1")
MAX_CONNECTORS = 50
MAX_TRIGGERS = 40
LOG_KEEP = 300


class ConnectorError(ValueError):
    """A user-facing problem (Chinese message)."""


def _clean(s: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def _trigger(t: Any) -> dict | None:
    if isinstance(t, str):
        t = {"name": t}
    if not isinstance(t, dict):
        return None
    name = _clean(t.get("name"), 48)
    if not name or not re.fullmatch(r"[\w.\-:/一-鿿]+", name):
        return None
    kind = "action" if t.get("kind") == "action" else "in"
    level = t.get("level") if t.get("level") in LEVELS else ("notify" if kind == "in" else "silent")
    params = t.get("params") if isinstance(t.get("params"), dict) else None
    return {"name": name, "kind": kind, "description": _clean(t.get("description"), 200), "level": level,
            "override": None, "enabled": True, "params": params}


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._items: list[dict] | None = None
        self.listeners: list[Callable[[], None]] = []
        self.activity: collections.deque[dict] = collections.deque(maxlen=LOG_KEEP)

    # ---- io
    def _load(self) -> list[dict]:
        if self._items is None:
            try:
                d = json.loads(self.path.read_text(encoding="utf-8"))
                items = d.get("connectors", []) if isinstance(d, dict) else []
                self._items = [c for c in items if isinstance(c, dict) and c.get("id") and c.get("token")]
            except FileNotFoundError:
                self._items = []
            except (OSError, json.JSONDecodeError) as e:
                log.warning("connectors.json unreadable (%s); starting empty", e)
                self._items = []
        return self._items

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"connectors": self._items or []}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)
        self.changed()

    def changed(self) -> None:
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.exception("connector listener failed")

    # ---- queries
    def all(self) -> list[dict]:
        with self._lock:
            return list(self._load())

    def get(self, cid: str) -> dict | None:
        with self._lock:
            return next((c for c in self._load() if c["id"] == cid), None)

    def by_token(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._lock:
            for c in self._load():
                if hmac.compare_digest(c["token"], token):
                    return c
        return None

    def find(self, who: str) -> dict | None:
        """By id or by name (exact, then case-insensitive, then contained) — how the brain names a connector."""
        who = (who or "").strip()
        if not who:
            return None
        with self._lock:
            cs = self._load()
            for test in (lambda c: c["id"] == who, lambda c: c["name"] == who,
                         lambda c: c["name"].lower() == who.lower(),
                         lambda c: who.lower() in c["name"].lower() or c["name"].lower() in who.lower()):
                hits = [c for c in cs if test(c)]
                if len(hits) == 1:
                    return hits[0]
        return None

    # ---- edits
    def create(self, name: str, description: str = "", color: str | None = None, perms: dict | None = None,
               triggers: list | None = None, origin: str = "manual", callback_url: str = "",
               provenance: dict | None = None) -> dict:
        name = _clean(name, 40)
        if not name:
            raise ConnectorError("连接器需要一个名字")
        with self._lock:
            cs = self._load()
            if len(cs) >= MAX_CONNECTORS:
                raise ConnectorError(f"最多 {MAX_CONNECTORS} 个连接器")
            base, n = name, 2
            while any(c["name"] == name for c in cs):
                name = f"{base} {n}"
                n += 1
            now = time.time()
            c = {
                "id": "cx_" + secrets.token_hex(4),
                "name": name,
                "description": _clean(description, 200),
                "color": color if isinstance(color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", color or "") else COLORS[len(cs) % len(COLORS)],
                "token": "gk_" + secrets.token_urlsafe(24),
                "enabled": True,
                "perms": {**DEFAULT_PERMS, **{k: bool(v) for k, v in (perms or {}).items() if k in PERMS}},
                "triggers": [],
                "callback_url": self._url(callback_url),
                "origin": origin if origin in ("manual", "paired", "plugin") else "manual",
                "created": now,
                "last_seen": 0.0,
                "stats": {"in": 0, "out": 0},
            }
            if c["origin"] == "plugin":   # which template it came from — afterwards it is an ordinary, independent connector
                pv = provenance or {}
                c.update({k: _clean(pv.get(k), 80) for k in ("plugin", "template", "plugin_version") if pv.get(k)})
            cs.append(c)
            if triggers:
                self._merge_triggers(c, triggers, replace=True)
            self._save()
            log.info("connector %s (%s) created [%s]", c["id"], c["name"], c["origin"])
            return c

    def update(self, cid: str, patch: dict) -> dict:
        with self._lock:
            c = self.get(cid)
            if c is None:
                raise ConnectorError("没有这个连接器")
            if "name" in patch:
                name = _clean(patch["name"], 40)
                if not name:
                    raise ConnectorError("名字不能为空")
                if any(o["name"] == name and o["id"] != cid for o in self._load()):
                    raise ConnectorError("已经有同名的连接器了")
                c["name"] = name
            if "description" in patch:
                c["description"] = _clean(patch["description"], 200)
            if "color" in patch and re.fullmatch(r"#[0-9a-fA-F]{6}", str(patch["color"])):
                c["color"] = patch["color"]
            if "enabled" in patch:
                c["enabled"] = bool(patch["enabled"])
            if isinstance(patch.get("perms"), dict):
                for k, v in patch["perms"].items():
                    if k in PERMS:
                        c["perms"][k] = bool(v)
            if "callback_url" in patch:
                c["callback_url"] = self._url(patch["callback_url"])
            if isinstance(patch.get("trigger"), dict):   # {name, override?, enabled?}: the user's choice for one trigger
                t = patch["trigger"]
                tr = next((x for x in c["triggers"] if x["name"] == t.get("name")), None)
                if tr is None:
                    raise ConnectorError("没有这个触发器")
                if "override" in t:
                    tr["override"] = t["override"] if t["override"] in LEVELS else None
                if "enabled" in t:
                    tr["enabled"] = bool(t["enabled"])
            self._save()
            return c

    def delete(self, cid: str) -> None:
        with self._lock:
            cs = self._load()
            before = len(cs)
            cs[:] = [c for c in cs if c["id"] != cid]
            if len(cs) == before:
                raise ConnectorError("没有这个连接器")
            self._save()

    def rotate(self, cid: str) -> dict:
        with self._lock:
            c = self.get(cid)
            if c is None:
                raise ConnectorError("没有这个连接器")
            c["token"] = "gk_" + secrets.token_urlsafe(24)
            self._save()
            return c

    def set_triggers(self, cid: str, triggers: list, replace: bool = False) -> dict:
        with self._lock:
            c = self.get(cid)
            if c is None:
                raise ConnectorError("没有这个连接器")
            self._merge_triggers(c, triggers, replace)
            self._save()
            return c

    def _merge_triggers(self, c: dict, triggers: list, replace: bool) -> None:
        fresh = [t for t in (_trigger(x) for x in (triggers or [])) if t]
        old = {t["name"]: t for t in c["triggers"]}
        merged: dict[str, dict] = {} if replace else dict(old)
        for t in fresh:
            o = old.get(t["name"])
            if o:   # keep what the user decided
                t["override"], t["enabled"] = o.get("override"), o.get("enabled", True)
            merged[t["name"]] = t
        c["triggers"] = list(merged.values())[:MAX_TRIGGERS]

    def touch(self, cid: str, direction: str | None = None) -> None:
        """Seen just now; count a message in or out. Saved lazily (at most every 30 s) — it's only bookkeeping."""
        with self._lock:
            c = self.get(cid)
            if c is None:
                return
            now = time.time()
            stale = now - c.get("last_seen", 0) > 30
            c["last_seen"] = now
            if direction in ("in", "out"):
                c.setdefault("stats", {"in": 0, "out": 0})[direction] = c["stats"].get(direction, 0) + 1
            if stale:
                self._save()

    @staticmethod
    def _url(u: Any) -> str:
        u = str(u or "").strip()
        if not u:
            return ""
        if not re.match(r"^https?://", u):
            raise ConnectorError("回调地址要以 http:// 或 https:// 开头")
        return u[:500]

    # ---- activity
    def note(self, cid: str | None, direction: str, kind: str, text: str = "", **extra: Any) -> dict:
        c = self.get(cid) if cid else None
        e = {"at": time.time(), "connector": cid, "name": (c or {}).get("name") or extra.pop("name", ""),
             "dir": direction, "kind": kind, "text": _clean(text, 160), **extra}
        self.activity.append(e)
        self.changed()
        return e

    # ---- views
    @staticmethod
    def effective_level(t: dict) -> str:
        return t.get("override") or t.get("level") or "notify"

    @staticmethod
    def public(c: dict, with_token: bool = False) -> dict:
        d = copy.deepcopy(c)
        d["perms"] = {**DEFAULT_PERMS, **(d.get("perms") or {})}   # permissions added after it was created: their defaults
        tok = d.pop("token", "")
        d["token"] = tok if with_token else (tok[:5] + "…" + tok[-4:] if tok else "")
        for t in d.get("triggers", []):
            t["effective"] = Store.effective_level(t)
        return d


_store: Store | None = None


def store() -> Store:
    global _store
    if _store is None:
        _store = Store(config_mod.SUPPORT / "connectors.json")
    return _store
