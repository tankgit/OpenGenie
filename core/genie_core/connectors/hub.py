"""The connector hub (docs/08): turns what outside parties send into something Genie does, and carries the user's
answers back to them.

Inbound (connector → Genie), one JSON envelope whatever the transport:
  notify · ask · status · context · task · card · result · triggers · secret · ping
Outbound (Genie → connector), kept per connector (200 messages / 24 h) and pushed to live SSE / WebSocket sessions,
long-poll waiters and an optional callback URL:
  reply · message · invoke · task_result · card_action · secret

`secret` hands over a 密钥库 entry: the user approves each one with Touch ID (or the Mac's password), the value goes
from the Keychain to the connector without passing through any model, and Genie tells the user who got which one.
A secret pushed to the outbox (vault_give, for a task) is wiped from memory shortly after it's picked up.

A message is marked delivered when its connector picks it up (inbox, stream, socket), so Genie can tell the user
whether it really arrived. Claude Code is not reached this way: it can't be woken, so Genie starts sessions of its
own for it (claude.py, docs/09).
"""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import re
import secrets
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from .. import config as config_mod
from .. import settings
from ..bridge import Bridge, BridgeError
from .store import DEFAULT_PERMS, LEVELS, ConnectorError, Store, store

if TYPE_CHECKING:
    from ..conductor import Conductor
    from ..tasks import Task

log = logging.getLogger("genie.connectors")


OUTBOX_KEEP = 200
OUTBOX_TTL = 24 * 3600
RECENT_WINDOW = 600
MAX_TEXT = 2000
SECRET_KEEP = 600        # a secret not picked up within 10 minutes is wiped from the outbox
SECRET_AFTER_READ = 20   # …and 20 s after it was picked up
SECRET_COOLDOWN = 30     # after the user says no, the same connector can't ask again this soon


def _clean(s: Any, n: int) -> str:
    return re.sub(r"[ \t]+", " ", str(s or "")).strip()[:n]


def _num(v: Any, lo: float, hi: float, default: float) -> float:
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return default


def _slug(s: str) -> str:
    return re.sub(r"[^\w\-]+", "-", s).strip("-")[:32] or "x"


BRIEF = 56   # about two subtitle lines


def _brief(text: str, n: int = BRIEF) -> str:
    """The opening of a long message for the subtitle and the voice: up to the first sentence end within `n`
    characters (if that is not too short), otherwise `n` characters and an ellipsis. Newlines become spaces."""
    t = re.sub(r"\s+", " ", text).strip()
    if len(t) <= n:
        return t
    m = None
    for m in re.finditer(r"[。！？!?；;]", t[:n + 1]):
        pass
    if m is not None and m.end() >= n // 2:
        return t[:m.end()]
    return t[:n].rstrip("，,、：: ") + "…"


MAX_CARD_TEXT = 60_000   # a card's markdown (long reports scroll inside the card)
NOTICES_CARD = "cx.notices"   # one card collects everything from outside (connectors, Claude Code); each entry folds
NOTICES_KEEP = 12
NOTICE_OPEN = 90              # the newest entry arrives unfolded for this long (seconds)
NOTICE_MAX_H = 280            # an entry taller than this scrolls inside its fold (pt)
NOTICES_MAX_H = "62%"         # …and the whole card scrolls past this much of the screen
# blocks a user can operate: a connector card holding one of these is a little app, not a message — it keeps its own card
INTERACTIVE = {"actions", "input", "checklist", "canvas", "choices", "choice", "confirm"}


def _interactive(blocks: Any) -> bool:
    for b in blocks if isinstance(blocks, list) else []:
        if isinstance(b, dict) and (b.get("type") in INTERACTIVE or _interactive(b.get("blocks"))):
            return True
    return False


INTERNAL_ASKERS = {"claude": "Claude Code", "genie": "Genie"}   # questions Genie asks for itself, not for a connector


def err(code: str, message: str) -> dict:
    return {"ok": False, "error": {"code": code, "message": message}}

def _permit_what(tool: str, inp: dict) -> str:
    """What Claude Code wants to do, in a few words a person can judge."""
    if tool == "Bash":
        cmd = str(inp.get("command") or "").strip().split("\n")[0]
        return f"运行命令 `{cmd[:120]}`"
    if tool in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
        f = str(inp.get("file_path") or inp.get("notebook_path") or "")
        return f"{'写入' if tool == 'Write' else '修改'} {Path(f).name or '文件'}"
    if tool in ("WebFetch", "WebSearch"):
        return f"上网查 {str(inp.get('url') or inp.get('query') or '')[:80]}"
    if tool.startswith("mcp__"):
        return f"用工具 {tool.split('__', 2)[-1]}"
    return f"用 {tool}"


def _permit_detail(tool: str, inp: dict) -> str:
    if tool == "Bash":
        return f"```\n{str(inp.get('command') or '')[:1500]}\n```" + (f"\n{inp['description']}" if inp.get("description") else "")
    if tool in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
        return str(inp.get("file_path") or inp.get("notebook_path") or "")
    return json.dumps(inp, ensure_ascii=False)[:800]


def _permit_key(tool: str, inp: dict) -> str:
    """What 本任务都允许 covers: a shell command by its program (git, npm, pytest…), edits as a whole, other tools by name."""
    if tool == "Bash":
        words = str(inp.get("command") or "").strip().split()
        return f"Bash:{words[0] if words else ''}"
    if tool in ("Edit", "MultiEdit", "Write", "NotebookEdit"):
        return "edit"
    return tool



@dataclass
class Ask:
    id: str
    cid: str
    question: str
    options: list[dict]
    free_text: bool
    msg_id: str | None
    created: float
    expires: float
    future: asyncio.Future = field(repr=False)


class Session:
    """A live push channel to one connector (SSE stream or WebSocket)."""
    kind = "?"

    def __init__(self, cid: str):
        self.cid = cid

    async def send(self, msg: dict) -> bool:   # pragma: no cover - implemented by transports
        raise NotImplementedError


class Hub:
    def __init__(self, st: Store | None = None):
        self.store = st or store()
        self.bridge: Bridge | None = None
        self.conductor: "Conductor | None" = None
        self.front = None
        self.server = None
        self.outbox: dict[str, collections.deque] = collections.defaultdict(lambda: collections.deque(maxlen=OUTBOX_KEEP))
        self._seq = 0
        self.waiters: dict[str, asyncio.Event] = {}
        self.sessions: dict[str, set[Session]] = collections.defaultdict(set)
        self.asks: dict[str, Ask] = {}
        self.invokes: dict[str, asyncio.Future] = {}
        self.board: dict[tuple[str, str], dict] = {}
        self.recent: collections.deque[dict] = collections.deque(maxlen=40)
        self.notices: list[dict] = []          # the notices card: connector messages the user was told about
        self._notice_seq = 0
        self.jobs: dict[tuple[str, str], dict] = {}
        self._jobs_shown: set[tuple[str, str]] = set()
        self._cards_shown: set[str] = set()   # connector cards already on screen: updates to them don't pop them out
        self.pairings: dict[str, dict] = {}
        self._pair_times: collections.deque[float] = collections.deque(maxlen=10)
        self.answering: tuple[str, float] | None = None
        self.listeners: list[Callable[[], None]] = []
        self._push_pending = False
        self._secret_no: dict[str, float] = {}   # connector id → when the user last refused it a secret
        self.store.listeners.append(self.changed)
        self._load_notices()

    # ------------------------------------------------------------------ lifecycle
    def attach(self, bridge: Bridge, conductor: "Conductor", front=None) -> None:
        self.bridge, self.conductor, self.front = bridge, conductor, front
        # after a restart: the notices card comes back once the app is there (docs/02 §7.10)
        connected = getattr(bridge, "connected", None)
        if self.notices and isinstance(connected, asyncio.Event):
            try:
                asyncio.get_running_loop().create_task(self._notices_back(connected))
            except RuntimeError:
                pass

    async def _notices_back(self, connected: asyncio.Event) -> None:
        await connected.wait()
        await asyncio.sleep(1.0)   # the app restores its own cards first; this one joins them where it was
        await self._refresh_notices(wake=False)

    # ------------------------------------------------------------------ the notices, on disk (0600)
    @staticmethod
    def _notices_file() -> Path:
        return config_mod.SUPPORT / "notices.json"

    def _load_notices(self) -> None:
        try:
            data = json.loads(self._notices_file().read_text())
        except (OSError, ValueError):
            return
        items = [n for n in (data.get("notices") or []) if isinstance(n, dict) and n.get("id")]
        self.notices = items[-NOTICES_KEEP:]
        self._notice_seq = max([int(str(n["id"]).lstrip("n") or 0) for n in self.notices if str(n["id"]).lstrip("n").isdigit()]
                               + [int(data.get("seq") or 0)])

    def _save_notices(self) -> None:
        f = self._notices_file()
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"seq": self._notice_seq, "notices": self.notices}, ensure_ascii=False))
            os.chmod(tmp, 0o600)
            tmp.replace(f)
        except (OSError, TypeError, ValueError) as e:
            log.info("notices: could not save (%s)", e)

    @property
    def enabled(self) -> bool:
        return bool(settings.get("connectors.enabled"))

    @property
    def url(self) -> str:
        if self.server is not None and self.server.port:
            return f"http://127.0.0.1:{self.server.port}"
        return f"http://127.0.0.1:{settings.get('connectors.port')}"

    @staticmethod
    def mcp_command(token: str = "<token>") -> str:
        """How an MCP client starts the bridge: the launcher in Genie's support folder (stdlib-only mcp.py with the
        first Python that exists) — the same command 一键接入 writes (integrations.mcp_argv)."""
        from .integrations import mcp_argv
        exe, *args = mcp_argv(token)
        return f'"{exe}" ' + " ".join(args)

    async def start(self) -> None:
        from .server import Server
        if not self.enabled:
            log.info("connectors: off")
            return
        host = "0.0.0.0" if settings.get("connectors.lan") else "127.0.0.1"
        self.server = Server(self, host, int(settings.get("connectors.port")))
        try:
            await self.server.start()
        except OSError as e:
            log.warning("connectors: could not listen (%s)", e)
            self.server = None
        self.changed()

    async def stop(self) -> None:
        if self.server is not None:
            await self.server.stop()
            self.server = None
        for ss in self.sessions.values():
            ss.clear()
        self.changed()

    async def restart(self) -> None:
        await self.stop()
        await self.start()

    def changed(self) -> None:
        """Something the settings page shows changed: tell listeners, at most every 0.3 s."""
        if self._push_pending:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._push_pending = True

        def go():
            self._push_pending = False
            for cb in list(self.listeners):
                try:
                    cb()
                except Exception:  # noqa: BLE001
                    log.exception("hub listener failed")
        loop.call_later(0.3, go)

    # ------------------------------------------------------------------ live sessions
    def add_session(self, s: Session) -> None:
        self.sessions[s.cid].add(s)
        self.store.touch(s.cid)
        self.changed()

    def drop_session(self, s: Session) -> None:
        self.sessions[s.cid].discard(s)
        self.changed()

    def live(self, cid: str) -> bool:
        return bool(self.sessions.get(cid))

    def online(self, c: dict) -> bool:
        return self.live(c["id"]) or time.time() - c.get("last_seen", 0) < 120

    # ------------------------------------------------------------------ inbound
    async def receive(self, c: dict, msg: dict) -> tuple[int, dict]:
        """One message from an authenticated connector. Returns (http status, body)."""
        if not isinstance(msg, dict):
            return 400, err("invalid", "消息应为 JSON 对象")
        if not c.get("enabled", True):
            return 403, err("disabled", "这个连接器在设置里被停用了")
        kind = msg.get("type") or ("ask" if msg.get("options") else "notify")
        handler = {
            "ping": self._ping, "notify": self._notify, "ask": self._ask, "status": self._status,
            "context": self._context, "sync": self._context, "task": self._task, "card": self._card,
            "result": self._result, "triggers": self._triggers, "register": self._triggers,
            "secret": self._secret, "card_status": self._card_status, "service": self._service,
        }.get(kind)
        if handler is None:
            return 400, err("invalid", f"不认识的消息类型：{kind}")
        self.store.touch(c["id"], "in")
        try:
            status, body = await handler(c, msg)
        except ConnectorError as e:
            return 400, err("invalid", str(e))
        if status < 400:
            self._plugin_event(c, kind, msg)
        return status, body

    @staticmethod
    def _plugin_event(c: dict, kind: str, msg: dict) -> None:
        """docs/11 §4.3: connector.message to plugins with events:connectors — accepted messages of the kinds people
        see (not ping / triggers / secret requests …); no tokens, text clipped."""
        from ..plugins import events as plugin_events
        if kind not in plugin_events.CONNECTOR_KINDS:
            return
        text = msg.get("text") or msg.get("question") or msg.get("task") or msg.get("title") or ""
        plugin_events.emit("connector.message", {"connector_id": c.get("id"), "connector": c.get("name"), "kind": kind,
                                                 "trigger": _clean(msg.get("trigger"), 48) or "",
                                                 "text": text if isinstance(text, str) else ""})

    async def _ping(self, c: dict, m: dict) -> tuple[int, dict]:
        return 200, {"ok": True, "type": "pong", "connector": c["name"], "at": time.time()}

    def _level(self, c: dict, m: dict, default: str) -> tuple[str | None, str]:
        """(level, trigger name). Level None = the user muted this trigger. Order: the user's choice for the
        trigger > what the message asks > what the trigger declared > default; then capped by permissions."""
        name = _clean(m.get("trigger"), 48)
        tr = next((t for t in c["triggers"] if t["name"] == name), None) if name else None
        if name and tr is None:   # sending to a new trigger registers it (with the level it asked for)
            try:
                self.store.set_triggers(c["id"], [{"name": name, "level": m.get("level") if m.get("level") in LEVELS else default}])
                tr = next((t for t in self.store.get(c["id"])["triggers"] if t["name"] == name), None)
            except ConnectorError:
                tr = None
        if tr is not None and not tr.get("enabled", True):
            return None, name
        level = (tr or {}).get("override") or (m.get("level") if m.get("level") in LEVELS else None) \
            or (tr or {}).get("level") or default
        if level == "ask" and not c["perms"].get("ask"):
            level = "speak"
        if level == "speak" and not c["perms"].get("speak"):
            level = "notify"
        return level, name

    async def _senses(self) -> dict:
        """The quiet tool's state, from the app: whether Genie may make a sound, and whether it is in 静默模式."""
        if self.bridge is None:
            return {"silent": False, "speak": True}
        try:
            s = await self.bridge.call("sys.senses", timeout=2)
        except BridgeError:
            return {"silent": False, "speak": True}
        mute = s.get("mute") or {}
        silent = all(mute.get(k) == -1 for k in ("hear", "speak", "see", "act"))
        return {"silent": silent, "speak": bool(s.get("speak", True))}

    async def _present(self, c: dict, level: str, title: str, text: str, trigger: str = "", relay: bool = True) -> str:
        """Put a connector's message in front of the user the way its level says. Returns how it went out:
        inbox (only recorded) · subtitle · spoken.

        `notify` is spoken too while 设置 › 连接 › 念出通知 is on (the default); `silent` only records. A message too
        long for one subtitle is spoken / shown as its opening and a card holds the full text."""
        name = c["name"]
        self.recent.append({"cid": c["id"], "name": name, "trigger": trigger, "title": title, "text": text[:MAX_TEXT],
                            "level": level, "at": time.time()})
        senses = await self._senses()
        if level != "silent" and relay:   # docs/10: while the user is away from the Mac, it reaches them on Feishu too
            from .. import feishu
            asyncio.ensure_future(feishu.bot().relay(f"「{name}」{('：' + title) if title else ''}\n{text[:4000]}", kind="connector"))
        if level == "silent" or senses["silent"] or self.bridge is None:
            return "inbox"
        if c["perms"].get("wake", True):
            self.bridge.fire("show.emote", name="hello")
        heading = title if title and title not in text else ""
        # Some connector clients send a placeholder title such as “No reply”
        # while the useful status is already in the message body. Showing that
        # placeholder makes the subtitle read like an internal protocol trace.
        placeholder_heading = heading.strip().casefold() in {"no reply", "no response", "无回复", "没有回复"}
        display_heading = "" if placeholder_heading else heading
        long = len(text) + len(display_heading) > int(settings.get("connectors.card_over"))
        if level != "ask":                 # questions have their own card and chips
            self.notice(name, title or heading, text or title, cid=c["id"], trigger=trigger, level=level)
            await self._refresh_notices()
        brief = _brief(text) if long else text
        if placeholder_heading and brief:
            # The body is the card's useful information, so put it directly in the
            # subtitle and omit the protocol placeholder.
            line = brief
        else:
            line = f"{name}：{display_heading + ' — ' if display_heading else ''}{brief}"
        wants_voice = level in ("speak", "ask") or (level == "notify" and bool(settings.get("connectors.speak_notify")))
        voice = wants_voice and senses["speak"] and c["perms"].get("speak", True)
        if not voice:
            self.bridge.fire("ui.say", text=line, voice=False)
            return "subtitle"
        announce = getattr(self.front, "announce", None)
        spoken = (brief if placeholder_heading else f"来自「{name}」：{display_heading + '。' if display_heading else ''}{brief}") + ("（全文在通知卡片里）" if long else "")
        if announce is not None:
            await announce(spoken)
        else:
            self.bridge.fire("ui.say", text=line)
        return "spoken"

    # ------------------------------------------------------------------ the notices card
    def notice(self, who: str, title: str, text: str = "", *, cid: str | None = None, trigger: str = "",
               level: str = "notify", blocks: list | None = None, key: str | None = None) -> str:
        """Put an entry in the notices card — the one place for everything that came from outside: connector
        notices and cards, Claude Code's finished tasks, receipts. `blocks` (GenieUI) instead of `text` for richer
        entries; the same `key` replaces an entry instead of adding one. Returns the entry's id."""
        old = next((n for n in self.notices if key and n.get("key") == key), None)
        if old is not None:
            self.notices.remove(old)
            nid = old["id"]
        else:
            self._notice_seq += 1
            nid = f"n{self._notice_seq}"
        self.notices.append({"id": nid, "cid": cid, "name": who, "title": _clean(title, 80), "text": text[:MAX_CARD_TEXT],
                             "blocks": blocks, "key": key, "trigger": trigger, "level": level, "at": time.time()})
        del self.notices[:-NOTICES_KEEP]
        self._save_notices()
        return nid

    def _notice_add(self, c: dict, title: str, text: str, trigger: str, level: str) -> None:   # older callers
        self.notice(c["name"], title, text, cid=c["id"], trigger=trigger, level=level)

    def notices_spec(self) -> dict:
        """The card: running jobs on top (live, unfolded), then the entries, newest first. Every entry shows its whole
        text; one taller than NOTICE_MAX_H scrolls inside its fold, and the card itself scrolls past NOTICES_MAX_H."""
        now = time.time()
        blocks: list[dict] = []
        for key, j in list(self.jobs.items()):
            c = self.store.get(j["cid"]) or {}
            if not (c.get("perms") or {}).get("card", True):
                continue
            pct = f"{round(j['progress'] * 100)}%" if j["progress"] is not None else "进行中"
            body: list[dict] = []
            if j["progress"] is not None:
                body.append({"type": "progress", "value": j["progress"]})
            if j["text"]:
                body.append({"type": "text", "md": j["text"]})
            blocks.append({"type": "fold", "id": f"job:{key[0]}:{key[1]}", "title": _clean(f"{j['name']} · {j['job']}", 60),
                           "meta": pct, "open": True, "max_height": NOTICE_MAX_H, "blocks": body or [{"type": "pending"}]})
        wide = False
        newest = self.notices[-1]["id"] if self.notices else None
        for n in reversed(self.notices):     # newest first
            head = n["title"] or n["name"]
            if n["title"] and n["name"] and n["title"] != n["name"]:
                head = f"{n['name']} · {n['title']}"
            body = n.get("blocks") or [{"type": "text", "md": n["text"]}]
            wide = wide or len(n["text"]) > 1500 or "\n|" in n["text"] or any(
                isinstance(b, dict) and b.get("type") in ("table", "chart", "code", "diff") for b in body)
            blocks.append({"type": "fold", "id": n["id"], "title": _clean(head, 120),
                           "meta": time.strftime("%H:%M", time.localtime(n["at"])), "max_height": NOTICE_MAX_H,
                           "open": n["id"] == newest and now - n["at"] < NOTICE_OPEN, "blocks": body,
                           "detach": True})   # ↗ / 右键 › 单独显示: the app shows it as a card of its own (docs/02 §7.9)
        if self.notices:
            blocks.append({"type": "actions", "inline": True, "items": [{"label": "全部清掉", "clearAll": True}]})
        count = f"{len(self.notices)} 条" + (f" · {len(self.jobs)} 个在做" if self.jobs else "")
        return {"kind": "canvas" if wide else "panel", "title": "通知", "meta": count, "sigil": "mail",
                "dock": "tuck", "tuck_after": 12, "chips": False, "blocks": blocks, "style": {"max_height": NOTICES_MAX_H}}

    async def _refresh_notices(self, wake: bool = True) -> None:
        """Show the card as it is now. `wake`: a tucked card pops out to show it (a new entry); a quiet update (a
        job's progress) just redraws it where it is."""
        if self.bridge is None:
            return
        try:
            if not self.notices and not self.jobs:
                await self.bridge.call("ui.card_close", id=NOTICES_CARD)
            else:
                await self.bridge.call("ui.card", id=NOTICES_CARD, card=self.notices_spec(), wake=wake)
        except BridgeError as e:
            log.info("notices card: %s", e)

    def refresh_notices(self, wake: bool = True) -> None:
        if self.bridge is not None:
            asyncio.ensure_future(self._refresh_notices(wake))

    def notice_action(self, action: dict) -> None:
        """The notices card's buttons, and the app moving entries: `notice` (an entry's ✕, or it was taken out to be a
        card of its own: `detached`) · `clearAll` · `restore` (a card that came out of here goes back in)."""
        if isinstance(action.get("restore"), dict):
            r = action["restore"]
            blocks = r.get("blocks") if isinstance(r.get("blocks"), list) else None
            text = "\n\n".join(str(b.get("md") or b.get("text") or "") for b in (blocks or []) if isinstance(b, dict)).strip()
            self.notice(_clean(r.get("name"), 40), _clean(r.get("title"), 120), text, blocks=blocks)
            if self.bridge is not None:
                asyncio.ensure_future(self._refresh_notices(wake=True))
            return
        if action.get("clearAll"):
            self.notices.clear()
        elif action.get("notice"):
            nid = str(action["notice"])
            if nid.startswith("job:"):   # a running job's row: hide it until its next update
                _, cid, job = nid.split(":", 2)
                self.jobs.pop((cid, job), None)
            else:
                self.notices = [n for n in self.notices if n["id"] != nid]
        self._save_notices()
        if self.bridge is not None:
            asyncio.ensure_future(self._refresh_notices(wake=False))

    def on_card_closed(self, card_id: str) -> bool:
        """The card's ×: that counts as clearing every notice in it."""
        if card_id == NOTICES_CARD:
            self.notices.clear()
            self.jobs.clear()
            self._save_notices()
            return True
        return False

    async def _notify(self, c: dict, m: dict) -> tuple[int, dict]:
        title, text = _clean(m.get("title"), 80), _clean(m.get("text") or m.get("message"), MAX_CARD_TEXT)
        if not text and not title:
            return 400, err("invalid", "notify 需要 text")
        level, trigger = self._level(c, m, "notify")
        if level is None:
            self.store.note(c["id"], "in", "notify", text or title, trigger=trigger, delivered="muted")
            return 200, {"ok": True, "delivered": "muted"}
        how = await self._present(c, level, title, text or title, trigger)
        self.store.note(c["id"], "in", "notify", text or title, trigger=trigger, level=level, delivered=how)
        return 200, {"ok": True, "id": m.get("id"), "level": level, "delivered": how}

    async def _ask(self, c: dict, m: dict) -> tuple[int, dict]:
        if not c["perms"].get("ask"):
            return 403, err("forbidden", "这个连接器没有提问权限（设置 › 连接）")
        question = _clean(m.get("question") or m.get("text"), 600)
        if not question:
            return 400, err("invalid", "ask 需要 question")
        opts: list[dict] = []
        for i, o in enumerate((m.get("options") or m.get("actions") or [])[:4]):
            if isinstance(o, str):
                o = {"id": o, "label": o}
            if isinstance(o, dict) and _clean(o.get("label") or o.get("id"), 24):
                label = _clean(o.get("label") or o.get("id"), 24)
                opts.append({"id": _clean(o.get("id") or label, 48) or str(i + 1), "label": label})
        free = bool(m.get("free_text", not opts))
        ttl = _num(m.get("ttl"), 30, 86400, 600)
        now = time.time()
        a = Ask(id="ask_" + secrets.token_hex(4), cid=c["id"], question=question, options=opts, free_text=free,
                msg_id=_clean(m.get("id"), 64) or None, created=now, expires=now + ttl,
                future=asyncio.get_running_loop().create_future())
        self.asks[a.id] = a
        asyncio.get_running_loop().call_later(ttl, self._expire, a.id)
        level, trigger = self._level(c, m, "ask")
        how = await self._present(c, "ask" if level in ("ask", "speak") else (level or "notify"), "", question, trigger,
                                  relay=False) if level is not None else "inbox"
        if level not in (None, "silent"):   # on Feishu: a card with the options as buttons (away, or talking there)
            asyncio.ensure_future(self._ask_feishu(None, f"「{c['name']}」问：{question}", opts, a.id,
                                                   "也可以直接回复文字。" if free else ""))
        if how != "inbox" and self.bridge is not None:
            items = [{"label": o["label"], "cx": "reply", "ask": a.id, "choice": o["id"]} for o in opts]
            if free:
                items.append({"label": "回答…" if opts else "回答", "cx": "answer", "ask": a.id})
            try:
                await self.bridge.call("ui.choices", id=f"cx.ask.{a.id}", items=items, prompt=f"{c['name']}：{question}")
            except BridgeError as e:
                log.info("ask chips: %s", e)
        self.store.note(c["id"], "in", "ask", question, trigger=trigger, ask=a.id, delivered=how)
        self.changed()
        wait = _num(m.get("wait"), 0, 900, 0)
        if wait:
            try:
                r = await asyncio.wait_for(asyncio.shield(a.future), wait)
                return 200, {"ok": True, "ask_id": a.id, "answered": True, **r}
            except asyncio.TimeoutError:
                return 200, {"ok": True, "ask_id": a.id, "answered": False}
        return 200, {"ok": True, "ask_id": a.id, "answered": False, "delivered": how}

    async def _ask_feishu(self, to: dict | None, question: str, opts: list[dict], ask_id: str, detail: str = "") -> bool:
        """A question as buttons on Feishu: to `to` (the chat a task came from), or — while the user is away or talking
        to Genie there — to the owner. Whether it went out."""
        from .. import feishu
        try:
            if to:
                return bool(await feishu.bot().ask_card(to, question, opts, ask_id=ask_id, detail=detail))
            return bool(await feishu.bot().relay_ask(question, opts, ask_id=ask_id, detail=detail))
        except Exception as e:  # noqa: BLE001 — Feishu is a bonus; the Mac still has the question
            log.info("ask on feishu: %s", e)
            return False

    def _expire(self, ask_id: str) -> None:
        a = self.asks.pop(ask_id, None)
        if a is None:
            return
        if not a.future.done():
            a.future.set_result({"expired": True, "text": "", "by": "timeout"})
        if a.cid not in INTERNAL_ASKERS:   # Genie's own questions (Claude Code permits, services) have no connector outbox
            self.push(a.cid, {"type": "reply", "in_reply_to": a.msg_id or a.id, "ask_id": a.id, "expired": True})
        if self.bridge is not None:
            self.bridge.fire("ui.choices_clear", id=f"cx.ask.{a.id}")
        self.changed()

    def reply(self, ask_id: str, choice: str | None = None, text: str | None = None, by: str = "user") -> dict | None:
        """The user answered a connector's question: resolve its waiter and send the reply back."""
        a = self.asks.pop(ask_id, None)
        if a is None:
            return None
        label = next((o["label"] for o in a.options if o["id"] == choice), None) if choice else None
        body = {"choice": choice, "label": label, "text": _clean(text, MAX_TEXT) or label or "", "by": by}
        if not a.future.done():
            a.future.set_result(body)
        if a.cid not in INTERNAL_ASKERS:
            self.push(a.cid, {"type": "reply", "in_reply_to": a.msg_id or a.id, "ask_id": a.id, **body})
        if self.bridge is not None:
            self.bridge.fire("ui.choices_clear", id=f"cx.ask.{a.id}")
        self.store.note(a.cid if a.cid not in INTERNAL_ASKERS else None, "out", "reply", body["text"], ask=a.id,
                        **({"name": self.ask_name(a)} if a.cid in INTERNAL_ASKERS else {}))
        from .. import feishu
        asyncio.ensure_future(feishu.bot().ask_answered(a.id, body.get("label") or body["text"]))   # grey out its card
        if self.answering and self.answering[0] == ask_id:
            self.answering = None
        self.changed()
        if a.cid != "genie":   # docs/11 §4.3: connector.reply (not Genie's own questions — plugins' ctx.ask among them)
            from ..plugins import events as plugin_events
            plugin_events.emit("connector.reply", {"ask_id": a.id, "connector": self.ask_name(a),
                                                   **({"connector_id": a.cid} if a.cid not in INTERNAL_ASKERS else {}),
                                                   **body})
        return {"ask_id": a.id, "connector": self.ask_name(a), **body}

    def ask_name(self, a: Ask) -> str:
        return INTERNAL_ASKERS.get(a.cid) or (self.store.get(a.cid) or {}).get("name", a.cid)

    def pending_asks(self) -> list[Ask]:
        return sorted(self.asks.values(), key=lambda a: a.created)

    def take_answer(self, text: str) -> bool:
        """A typed message right after the user pressed 回答 on a connector's question is the answer."""
        if not self.answering:
            return False
        ask_id, at = self.answering
        self.answering = None
        if time.time() - at > 180 or ask_id not in self.asks:
            return False
        r = self.reply(ask_id, text=text)
        if r and self.bridge is not None:
            self.bridge.fire("show.emote", name="nod")
            self.bridge.fire("ui.say", text=f"好，已经回复{r.get('connector') or ''}。", voice=False)
        return bool(r)

    async def _status(self, c: dict, m: dict) -> tuple[int, dict]:
        job = _clean(m.get("job") or m.get("trigger") or "进度", 40)
        text = _clean(m.get("text"), 4000)
        progress = m.get("progress")
        p = _num(progress, 0, 1, 0) if progress is not None else None
        state = m.get("state") if m.get("state") in ("running", "done", "failed") else ("done" if p is not None and p >= 1 else "running")
        self.jobs[(c["id"], job)] = {"cid": c["id"], "name": c["name"], "job": job, "text": text, "progress": p,
                                     "state": state, "at": time.time()}
        if c["perms"].get("card") and self.bridge is not None:   # a live row at the top of the notices card
            first = (c["id"], job) not in self._jobs_shown
            self._jobs_shown.add((c["id"], job))
            if state == "running":
                await self._refresh_notices(wake=first)   # it pops out when a job starts, not on every tick
        if state != "running":   # its row leaves the card; what it ended with becomes an entry (as its level says)
            self.jobs.pop((c["id"], job), None)
            self._jobs_shown.discard((c["id"], job))
            level, trigger = self._level(c, m, "notify")
            before = self._notice_seq
            if level is not None:
                done_text = text or ("完成了" if state == "done" else "失败了")
                await self._present(c, level, job, done_text, trigger)
            if self._notice_seq == before:
                await self._refresh_notices(wake=False)   # no new entry: just take the row away
        self.store.note(c["id"], "in", "status", f"{job}：{text}", state=state)
        return 200, {"ok": True, "job": job, "state": state}

    async def _context(self, c: dict, m: dict) -> tuple[int, dict]:
        key = _clean(m.get("key") or m.get("trigger") or "info", 40)
        text = _clean(m.get("text") or m.get("value"), 500)
        if not text:
            self.board.pop((c["id"], key), None)
            return 200, {"ok": True, "removed": key}
        ttl = _num(m.get("ttl"), 10, 7 * 86400, 3600)
        self.board[(c["id"], key)] = {"cid": c["id"], "name": c["name"], "key": key, "text": text,
                                      "at": time.time(), "expires": time.time() + ttl}
        self.store.note(c["id"], "in", "context", f"{key}：{text}")
        return 200, {"ok": True, "key": key, "expires_in": ttl}

    async def _task(self, c: dict, m: dict) -> tuple[int, dict]:
        if not c["perms"].get("task"):
            return 403, err("forbidden", "这个连接器没有派任务的权限（设置 › 连接 › 派任务）")
        text = _clean(m.get("text") or m.get("task"), 1000)
        if not text:
            return 400, err("invalid", "task 需要 text")
        if self.conductor is None:
            return 503, err("unavailable", "Genie 还没准备好")
        await self._present(c, "notify", "请我帮忙", text)
        task = self.conductor.submit(text, [], origin="connector",
                                     source={"cid": c["id"], "name": c["name"], "msg_id": _clean(m.get("id"), 64) or None})
        self.store.note(c["id"], "in", "task", text, task=task.id)
        return 202, {"ok": True, "task_id": task.id}

    # ------------------------------------------------------------------ 密钥库: handing a secret over
    def may(self, c: dict, perm: str) -> bool:
        return bool((c.get("perms") or {}).get(perm, DEFAULT_PERMS.get(perm, False)))

    async def _secret(self, c: dict, m: dict) -> tuple[int, dict]:
        """{name, why} → {value} once the user approves with Touch ID; {list: true} → names only."""
        from ..tools import vault
        from ..tools.registry import ToolError
        if not vault._on():
            return 403, err("vault_off", "用户关掉了密钥库（设置 › 信息库）")
        if not self.may(c, "secret"):
            return 403, err("forbidden", "这个连接器没有要密钥的权限（设置 › 连接 › 详情 › 密钥）")
        if m.get("list"):
            return 200, {"ok": True, "secrets": vault.names()}
        name = _clean(m.get("name") or m.get("text"), 80)
        if not name:
            return 400, err("invalid", "secret 需要 name（密钥的名字；先发 {\"list\": true} 可以看有哪些）")
        wait = SECRET_COOLDOWN - (time.time() - self._secret_no.get(c["id"], 0))
        if wait > 0:
            return 429, err("cooldown", f"用户刚拒绝过，{int(wait) + 1} 秒内不要再要")
        try:
            item = vault.find(name)
        except ToolError as e:
            return 404, err("not_found", e.message)
        try:
            value = await self.give_secret(c, item, _clean(m.get("why") or m.get("reason"), 80))
        except ToolError as e:
            return (403 if e.code == "denied" else 503), err(e.code, e.message)
        return 200, {"ok": True, "name": item["title"], "account": item.get("account") or "", "value": value,
                     "note": "用户刚用指纹同意交给你的。只用于这一步：不要打印、不要写进文件、日志或提交记录。"}

    async def give_secret(self, c: dict, item: dict, why: str) -> str:
        """Ask the user, and on a yes return the value; the user is told who got which secret (spoken + a card)."""
        from ..tools import vault
        from ..tools.registry import ToolError
        if self.bridge is None:
            raise ToolError("unavailable", "Genie 还没准备好")
        try:
            value = await vault.hand_over(self.bridge, item, c["name"], why)
        except ToolError as e:
            if e.code == "denied":
                self._secret_no[c["id"]] = time.time()
            self.store.note(c["id"], "out", "secret", f"没给「{item['title']}」：" + ("你没同意" if e.code == "denied" else e.message))
            raise
        self.store.note(c["id"], "out", "secret", f"「{item['title']}」" + (f" · {why}" if why else ""))
        asyncio.create_task(self._handed(c, item, why))
        return value

    async def give_secret_to_task(self, src: dict, item: dict, why: str) -> None:
        """vault_give: a connector asked through a task; the value goes to its inbox (never to the brain) and is wiped
        from memory soon after it's picked up."""
        from ..tools.registry import ToolError
        c = self.store.get(src.get("cid") or "")
        if c is None:
            raise ToolError("not_found", "这个连接器已经不在了")
        if not self.may(c, "secret"):
            raise ToolError("forbidden", f"「{c['name']}」没有要密钥的权限（设置 › 连接 › 详情 › 密钥）")
        value = await self.give_secret(c, item, why)
        msg = self.push(c["id"], {"type": "secret", "name": item["title"], "account": item.get("account") or "",
                                  "value": value, "in_reply_to": src.get("msg_id"), "secret": True,
                                  "note": "用户刚用指纹同意交给你的。只用于这一步：不要打印、不要写进文件、日志或提交记录。"})
        asyncio.get_running_loop().call_later(SECRET_KEEP, self._wipe, msg)

    @staticmethod
    def _wipe(msg: dict) -> None:
        if msg.get("secret") and msg.get("value"):
            msg["value"] = ""
            msg["wiped"] = True

    async def _handed(self, c: dict, item: dict, why: str) -> None:
        """Tell the user, right away, that a secret left: Genie says it, and a card shows which one (never the value)."""
        who, title = c["name"], item["title"]
        line = f"刚才把密钥「{title}」交给了 {who}" + (f"，说是要{why}" if why and len(why) <= 30 else "") + "。"
        rows = [{"k": "给了", "v": who}]
        if item.get("account"):
            rows.append({"k": "账号", "v": item["account"]})
        if why:
            rows.append({"k": "用途", "v": why})
        rows.append({"k": "时间", "v": time.strftime("%H:%M:%S")})
        self.notice(who, f"拿走了密钥「{title}」", line, cid=c["id"], blocks=[
            {"type": "metric", "label": "密钥", "value": title},
            {"type": "kv", "items": rows},
            {"type": "callout", "tone": "ok", "text": "你刚用指纹同意的。值从钥匙串直接交给对方，没经过 Genie 的模型，也不会显示在这里。"}])
        self.bridge.fire("show.emote", name="nod")
        await self._refresh_notices()
        senses = await self._senses()
        try:
            if senses["speak"] and not senses["silent"] and self.front is not None:
                await self.front.say(line)
            else:
                self.bridge.fire("ui.say", text=line, voice=False)
        except Exception as e:  # noqa: BLE001
            log.info("secret announcement: %s", e)

    def task_done(self, task: "Task") -> None:
        src = getattr(task, "source", None) or {}
        cid = src.get("cid")
        if not cid or task.result is None:
            return
        r = task.result
        self.push(cid, {"type": "task_result", "in_reply_to": src.get("msg_id") or task.id, "task_id": task.id,
                        "status": r.status, "say": r.say, "facts": r.facts})

    async def _card(self, c: dict, m: dict) -> tuple[int, dict]:
        """genie_show / POST /v1/card. Something to read becomes an entry in the notices card; a card you operate or
        that updates itself (buttons, inputs, a canvas, live `sources`, `services`) — or `standalone: true` — is a
        card of its own. The same `id` updates it in place; only the first showing pops it out of the screen edge
        (`alert: true` pops it again, `quiet: true` never). A card of its own is checked ~2 s after it is shown: the
        answer says whether it drew and what went wrong inside it (docs/02 §7.11)."""
        if not c["perms"].get("card"):
            return 403, err("forbidden", "这个连接器没有显示卡片的权限")
        if self.bridge is None:
            return 503, err("unavailable", "Genie 还没准备好")
        spec = m.get("card") if isinstance(m.get("card"), dict) else None
        if spec is not None:
            spec = dict(spec)
            if isinstance(spec.get("blocks"), dict):   # one block instead of a list
                spec["blocks"] = [spec["blocks"]]
            if not spec.get("blocks") and (spec.get("markdown") or spec.get("md") or spec.get("text") or m.get("markdown")):
                spec["blocks"] = [{"type": "text", "md": str(spec.get("markdown") or spec.get("md") or spec.get("text") or m.get("markdown"))}]
        live = spec is not None and bool(spec.get("sources") or spec.get("services"))
        # a card of its own: something to operate, something live, or asked to stay on screen (a dashboard)
        standalone = bool(m.get("standalone")) or (spec is not None and (
            spec.get("kind") in ("widget", "fullscreen") or spec.get("dock") == "stay" or live or _interactive(spec.get("blocks"))))
        ref = _clean(m.get("id"), 32)
        quiet, alert = bool(m.get("quiet")), bool(m.get("alert"))
        if not standalone:   # something to read: an entry in the notices card, not one more card on the screen
            text = str(m.get("markdown") or m.get("text") or "")[:MAX_CARD_TEXT]
            blocks = spec.get("blocks") if spec and isinstance(spec.get("blocks"), list) else None
            if not text and not blocks:
                return 400, err("invalid", "card 需要 card（GenieUI spec）或 markdown")
            title = _clean((spec or {}).get("title") or m.get("title"), 80)
            key = f"card:{c['id']}:{ref}" if ref else None
            again = bool(key) and any(n.get("key") == key for n in self.notices)
            nid = self.notice(c["name"], title, text, cid=c["id"], blocks=blocks or None, key=key)
            await self._refresh_notices(wake=(alert or not again) and not quiet)
            if c["perms"].get("wake", True) and not again and not quiet:
                self.bridge.fire("show.emote", name="hello")
            self.store.note(c["id"], "in", "card", title or text[:60], card=NOTICES_CARD)
            return 200, {"ok": True, "card": NOTICES_CARD, "notice": nid, "updated": again,
                         "note": "只有要读的内容，所以放进了「通知」卡（一条，可以展开 / 单独拿出来）。"
                                 "要它作为单独一张卡片留在桌面上（比如看板），加 standalone: true 或 card.dock: \"stay\"。"}
        if spec is None:
            title, text = _clean(m.get("title"), 40) or c["name"], str(m.get("markdown") or m.get("text") or "")[:MAX_CARD_TEXT]
            if not text:
                return 400, err("invalid", "card 需要 card（GenieUI spec）或 markdown")
            # a long message gets a wider card; either way it never outgrows the screen (it scrolls inside)
            spec = {"kind": "canvas" if len(text) > 1200 else "panel", "title": title, "blocks": [{"type": "text", "md": text}]}
        # size and scrolling, from the message itself (width / height / max_height / scroll) or the card's own style
        size = {k: m[k] for k in ("width", "height", "max_height", "min_width", "max_width", "scroll") if m.get(k) not in (None, "")}
        if size:
            spec["style"] = {**(spec.get("style") if isinstance(spec.get("style"), dict) else {}), **size}
        spec.setdefault("source", [{"label": c["name"]}])   # the provenance line under the card
        notes = await self._card_services(spec)   # its services up before its first fetch (not a failed first look)
        card_id = f"cx.{c['id']}.{_slug(ref or secrets.token_hex(3))}"
        again = card_id in self._cards_shown
        try:
            await self.bridge.call("ui.card", id=card_id, card=spec, wake=(alert or not again) and not quiet)
        except BridgeError as e:
            return 503, err("unavailable", str(e))
        self._cards_shown.add(card_id)
        if c["perms"].get("wake", True) and not again and not quiet:
            self.bridge.fire("show.emote", name="hello")
        self.store.note(c["id"], "in", "card", spec.get("title") or "", card=card_id)
        out = {"ok": True, "card": card_id, "id": ref or card_id.rsplit(".", 1)[-1], "updated": again}
        if m.get("check", True):
            await asyncio.sleep(_num(m.get("check_after"), 0.5, 10, 2.2))   # let it draw, run its code, make its first requests
            out["status"] = await self.card_health(card_id)
            if notes:
                out["status"]["problems"] = notes + list(out["status"].get("problems") or [])
        elif notes:
            out["notes"] = notes
        return 200, out

    async def _card_services(self, spec: dict) -> list[str]:
        """The card services a card uses (card.services, and svc://name in its sources): start the approved ones that
        are not running (a few seconds at most), and say what is wrong with the others."""
        from .. import services as svc
        names: list[str] = []
        for n in spec.get("services") if isinstance(spec.get("services"), list) else []:
            names.append(str(n).strip().lower())
        for src in (spec.get("sources") or {}).values() if isinstance(spec.get("sources"), dict) else []:
            u = str((src or {}).get("url") or "") if isinstance(src, dict) else ""
            mt = re.match(r"(?i)svc://([a-z0-9][a-z0-9-]{0,39})", u)
            if mt:
                names.append(mt.group(1).lower())
        notes: list[str] = []
        mgr = svc.manager()
        for n in list(dict.fromkeys(names))[:8]:
            if n not in mgr.entries:
                notes.append(f"服务「{n}」不存在：先用 genie_service create 建好它（名字要和 svc://{n}/ 一致）")
                continue
            if mgr.needs_approval(n):
                notes.append(f"服务「{n}」还在等用户允许运行，允许之前卡片连不上它")
                continue
            p = mgr.procs.get(n)
            if p is not None and p.state in ("starting", "running"):
                continue
            try:
                st = await asyncio.wait_for(mgr.start(n), 8)
                if st.get("state") == "crashed":
                    notes.append(f"服务「{n}」起不来：{st.get('detail') or ''}（genie_service logs 看日志）")
            except asyncio.TimeoutError:
                notes.append(f"服务「{n}」8 秒内没准备好（genie_service status / logs 看看）")
            except svc.ServiceError as e:
                notes.append(f"服务「{n}」：{e}")
        return notes

    async def card_health(self, card_id: str, snapshot: bool = False) -> dict:
        """What the app knows about a card: shown / tucked / in a collection, its size, the errors inside it, its
        local requests and live sources; with `snapshot`, a PNG (base64) of the card."""
        if self.bridge is None:
            return {"id": card_id, "shown": False, "note": "Genie 的界面不在线"}
        try:
            d = await self.bridge.call("ui.card_health", id=card_id, snapshot=bool(snapshot), timeout=10)
        except BridgeError as e:
            return {"id": card_id, "shown": False, "note": str(e)}
        h = d.get("health") or {}
        errs = [f"{e.get('where')}: {e.get('msg')}" + (f" (×{e['n']})" if e.get("n") else "") for e in (h.get("errors") or [])]
        srcs = h.get("sources") or {}
        f = h.get("fetch") or {}
        d["summary"] = ("没在屏幕上" if not d.get("shown") else
                        ("正常" if not errs else f"{len(errs)} 个问题") +
                        (f"；本机请求 成功 {f.get('ok', 0)} / 失败 {f.get('fail', 0)}" if (f.get("ok") or f.get("fail")) else "") +
                        ("；数据源 " + "、".join(f"{k} {'✓' if v.get('ok') else '✗ ' + str(v.get('error') or '')}" for k, v in srcs.items()) if srcs else ""))
        d["problems"] = errs
        return d

    async def _service(self, c: dict, m: dict) -> tuple[int, dict]:
        """genie_service / POST /v1/service: a backend for a card, run and kept alive by Genie (docs/02 §7.13)."""
        from .. import services as svc
        if not c["perms"].get("card"):
            return 403, err("forbidden", "这个连接器没有显示卡片的权限（服务是给卡片用的）")
        try:
            out = await svc.handle(str(m.get("action") or "status"), m, who=c["name"], owner=c["id"])
        except svc.ServiceError as e:
            return 400, err("invalid", str(e))
        self.store.note(c["id"], "in", "service", f"{m.get('action')} {m.get('name') or ''}".strip())
        return 200, {"ok": True, **out}

    async def approve_service(self, e: dict, who: str) -> bool:
        """Before a card service's code runs for the first time (or after it changed): a card with the command and
        the code — for a change, only what changed (a diff), while the approved version keeps running — and
        允许 / 不允许: on the card, under the orb, and on Feishu when the user is away."""
        from .. import services as svc
        rv = svc.manager().review(e["name"])
        upd = bool(rv.get("update"))
        changed = "、".join(f["path"] for f in rv["files"][:4]) + (" 等" if len(rv["files"]) > 4 else "")
        if upd:
            question = (f"「{who}」想更新服务「{rv['title']}」" + (f"（改了 {changed}）" if changed else "") +
                        (f"，命令改成：{rv['cmd']}" if rv.get("old_cmd") else "") + "；旧版本先照常运行")
        else:
            question = f"「{who}」想在这台 Mac 上运行服务「{rv['title']}」：{rv['cmd']}"
        opts = [{"id": "yes", "label": "允许"}, {"id": "no", "label": "不允许", "danger": True}]
        card_id = f"cx.svc-review.{e['name']}"
        fence = lambda f: ("```diff" if f.get("diff") is not None else "```")
        files_md = "\n\n".join(f"**{f['path']}**（{'改动' if f.get('diff') is not None else str(f['lines']) + ' 行'}{'，只显示开头' if f['cut'] else ''}）"
                                f"\n{fence(f)}\n{f['text'][:1500]}\n```" for f in rv["files"][:4])
        asked: dict[str, str] = {}

        async def show(ask_id: str) -> None:
            asked["id"] = ask_id
            if self.bridge is None:
                return
            intro = (f"**{who}** 想更新服务「{rv['title']}」。下面是改了什么；允许之前，**之前的版本照常运行**，用它的卡片不受影响。"
                     if upd else
                     f"**{who}** 想让 Genie 在这台 Mac 上一直运行这个服务（给卡片用）。允许后它在后台运行，崩了会自动重启，"
                     "没有卡片用它一会儿就停；随时可以在 设置 › 卡片 › 服务 里停掉或删掉。")
            kv = [{"k": "命令", "v": f"`{rv['cmd']}`" + (f"（原来是 `{rv['old_cmd']}`）" if rv.get("old_cmd") else "")},
                  {"k": "端口", "v": str(rv["port"])}, {"k": "文件夹", "v": rv["folder"]}]
            if rv["env"]:
                kv.append({"k": "环境变量", "v": ", ".join(rv["env"])})
            blocks: list[dict] = [{"type": "text", "md": intro}, {"type": "kv", "items": kv}]
            if upd and not rv["files"]:
                blocks.append({"type": "callout", "tone": "warn", "text": "文件没变，改的是命令或环境变量。"})
            for f in rv["files"][:6]:
                if f.get("diff") is not None:
                    blocks.append({"type": "heading", "text": f"{f['path']} 的改动" + ("（只显示开头）" if f["cut"] else "")})
                    blocks.append({"type": "diff", "text": f["text"]})
                else:
                    blocks.append({"type": "heading", "text": f["path"] + ("（新文件）" if f.get("new") else "") + ("（只显示开头）" if f["cut"] else "")})
                    blocks.append({"type": "code", "text": f["text"]})
            blocks.append({"type": "actions", "inline": True, "items": [
                {"label": "允许", "cx": "reply", "ask": ask_id, "choice": "yes"},
                {"label": "不允许", "cx": "reply", "ask": ask_id, "choice": "no", "danger": True}]})
            spec = {"kind": "canvas", "title": f"{'更新' if upd else '运行'}服务「{rv['title']}」？", "sigil": "code", "tone": "warn",
                    "dock": "stay", "transient": True, "chips": False, "blocks": blocks, "style": {"max_height": "70%"}}
            try:
                await self.bridge.call("ui.card", id=card_id, card=spec)
            except BridgeError as err_:
                log.info("service review card: %s", err_)

        try:
            ans = await self._claude_ask(None, question, opts, f"`{rv['cmd']}`\n\n{files_md}", free_text=False, waiting="",
                                         cid="genie", who=who, on_ask=show)
        except asyncio.CancelledError:
            if asked.get("id"):
                self._expire(asked["id"])   # newer code replaced this question: its chips (and Feishu card) go too
            raise
        finally:
            if self.bridge is not None:
                self.bridge.fire("ui.card_close", id=card_id)
        return bool(ans) and ans.get("choice") == "yes"

    async def approve_plugin(self, review: dict) -> bool:
        """docs/11 §6.2: before a plugin is installed (or updated) — a card with what it is, what it may do (high-risk
        permissions flagged) and what it adds, plus 允许 / 不允许 on the card, under the orb, and on Feishu when away.
        No answer is no."""
        who = review.get("who") or "你"
        upd = review.get("update")
        title = f"「{review['name']}」{review['version']}"
        question = (f"更新插件{title}（现在是 {upd.get('from_version')}）？旧版本先照常工作" if upd else
                    f"安装插件{title}？它会加入 {review.get('summary_text') or '一些功能'}")
        if review.get("high_risk"):
            question += "；注意：它要" + "、".join(review["high_risk"][:3])
        opts = [{"id": "yes", "label": "允许"}, {"id": "no", "label": "不允许", "danger": True}]
        card_id = f"cx.plugin-review.{review['id']}"
        perms_md = "\n".join(f"- {'⚠️ ' if p['high'] else ''}{p['text']}" for p in review.get("permissions") or []) or "- 不需要权限"
        asked: dict[str, str] = {}

        async def show(ask_id: str) -> None:
            asked["id"] = ask_id
            if self.bridge is None:
                return
            au = (review.get("author") or {}).get("name")
            kv = [{"k": "插件", "v": f"{review['name']} · {review['id']}"}, {"k": "版本", "v": review["version"] + (f"（原来是 {upd.get('from_version')}）" if upd else "")},
                  {"k": "会加入", "v": review.get("summary_text") or "—"}, {"k": "内容哈希", "v": f"`{review['hash'][:23]}…`"}]
            if au:
                kv.insert(1, {"k": "作者", "v": au})
            blocks: list[dict] = [{"type": "text", "md": (f"**{who}** 想安装一个插件。" if not upd else f"**{who}** 想更新插件；批准之前，**旧版本照常工作**。")
                                   + (f"\n\n{review['description']}" if review.get("description") else "")},
                                  {"type": "kv", "items": kv}, {"type": "heading", "text": "它可以"},
                                  {"type": "text", "md": perms_md}]
            if upd and upd.get("added_permissions"):
                blocks.append({"type": "callout", "tone": "warn", "text": "这次更新新要了权限：" + "、".join(upd["added_permissions"])})
            if upd and review.get("diff_text"):   # docs/11 §6.4: permissions, prompt, service … changes
                blocks.append({"type": "heading", "text": "这次改了什么"})
                blocks.append({"type": "code", "text": review["diff_text"][:2400]})
            if review.get("overrides_text"):   # docs/11 §4.1 prompts.override: which prompt, priority, diff
                blocks.append({"type": "heading", "text": "替换提示词"})
                blocks.append({"type": "code", "text": review["overrides_text"][:1600]})
            if review.get("defaults"):   # docs/11 §4.2 plugin defaults: each item, before → after
                blocks.append({"type": "heading", "text": "修改内置设置的默认值"})
                blocks.append({"type": "text", "md": "\n".join(
                    f"- {d['label']}：{d['current_text']} → **{d['value_text']}**" + ("（你自己设过，不受影响）" if d.get("user_set") else "")
                    for d in review["defaults"][:20])
                    + "\n\n点「允许」会同意上面每一项；这些只是默认值，你自己的设置永远优先，之后也可以在 设置 › 插件 里逐项撤销。"})
            for v in (review.get("voices") or [])[:5]:
                blocks.append({"type": "text", "md": f"音色 **{v['name']}**（许可：{v['license']}；来源：{v['source'][:120]}）"})
            for x in ((review.get("appearance") or {}).get("idleActs") or [])[:8]:
                blocks.append({"type": "text", "md": f"待机小动作 **{x['name']}**（基于内置「{x['base_name']}」）"})
            for sv in (review.get("services") or [])[:3]:
                blocks.append({"type": "text", "md": f"服务 **{sv['full']}**：`{sv['cmd'][:120]}`（{len(sv['files'])} 个文件；第一次运行前还会再问你）"})
            for t in (review.get("tools") or [])[:6]:
                how = t.get("url") or t.get("command") or t.get("entry") or ""
                blocks.append({"type": "text", "md": f"工具 **{t['name']}**（{t['risk']}）{('：`' + how[:120] + '`') if how else ''}"})
            blocks.append({"type": "actions", "inline": True, "items": [
                {"label": "允许", "cx": "reply", "ask": ask_id, "choice": "yes"},
                {"label": "不允许", "cx": "reply", "ask": ask_id, "choice": "no", "danger": True}]})
            spec = {"kind": "canvas", "title": f"{'更新' if upd else '安装'}插件{title}？", "sigil": "code", "tone": "warn",
                    "dock": "stay", "transient": True, "chips": False, "blocks": blocks, "style": {"max_height": "70%"}}
            try:
                await self.bridge.call("ui.card", id=card_id, card=spec)
            except BridgeError as err_:
                log.info("plugin review card: %s", err_)

        try:
            ans = await self._claude_ask(None, question, opts, perms_md, free_text=False, waiting="",
                                         cid="genie", who=who, on_ask=show)
        except asyncio.CancelledError:
            if asked.get("id"):
                self._expire(asked["id"])
            raise
        finally:
            if self.bridge is not None:
                self.bridge.fire("ui.card_close", id=card_id)
        return bool(ans) and ans.get("choice") == "yes"

    async def _card_status(self, c: dict, m: dict) -> tuple[int, dict]:
        """A connector checks one of its own cards (genie_card_status): the id it gave, or the card id."""
        ref = _clean(m.get("id") or m.get("card"), 64)
        if not ref:
            return 400, err("invalid", "需要 id")
        card_id = ref if ref.startswith(f"cx.{c['id']}.") else f"cx.{c['id']}.{_slug(ref)}"
        return 200, {"ok": True, **(await self.card_health(card_id, snapshot=bool(m.get("snapshot"))))}

    async def _result(self, c: dict, m: dict) -> tuple[int, dict]:
        iid = m.get("in_reply_to")
        fut = self.invokes.pop(iid, None) if iid else None
        if fut is None:
            return 404, err("not_found", "没有在等这个结果（可能已超时）")
        if not fut.done():
            fut.set_result({"ok": bool(m.get("ok", True)), "text": _clean(m.get("text"), MAX_TEXT), "data": m.get("data")})
        self.store.note(c["id"], "in", "result", m.get("text") or "", invoke=iid)
        return 200, {"ok": True}

    async def _triggers(self, c: dict, m: dict) -> tuple[int, dict]:
        ts = m.get("triggers")
        if not isinstance(ts, list):
            return 400, err("invalid", "triggers 应为列表")
        c2 = self.store.set_triggers(c["id"], ts, replace=bool(m.get("replace")))
        return 200, {"ok": True, "triggers": Store.public(c2)["triggers"]}

    # ------------------------------------------------------------------ outbound
    def push(self, cid: str, msg: dict) -> dict:
        self._seq = max(self._seq + 1, int(time.time() * 1000))
        msg = {"id": msg.get("id") or f"g{self._seq}", "seq": self._seq, "at": time.time(), **msg}
        msg.setdefault("delivered", None)   # set when a session or client picks it up
        box = self.outbox[cid]
        while box and time.time() - box[0]["at"] > OUTBOX_TTL:
            box.popleft()
        box.append(msg)
        self.store.touch(cid, "out")
        ev = self.waiters.pop(cid, None)
        if ev is not None:
            ev.set()
        for s in list(self.sessions.get(cid, ())):
            asyncio.create_task(self._deliver(s, msg))
        c = self.store.get(cid)
        if c and c.get("callback_url"):
            asyncio.create_task(self._callback(c, msg))
        self.changed()
        return msg

    async def _deliver(self, s: Session, msg: dict) -> None:
        try:
            ok = await s.send(msg)
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            self.drop_session(s)
        elif msg.get("secret"):
            asyncio.get_running_loop().call_later(SECRET_AFTER_READ, self._wipe, msg)

    async def _callback(self, c: dict, msg: dict) -> None:
        def go():
            req = urllib.request.Request(c["callback_url"], data=json.dumps(msg, ensure_ascii=False).encode(),
                                         headers={"Content-Type": "application/json", "X-Genie-Connector": c["id"],
                                                  "User-Agent": "OpenGenie-Connector/1"}, method="POST")
            with urllib.request.urlopen(req, timeout=8) as r:   # noqa: S310 — the user configured this URL
                return r.status
        try:
            await asyncio.to_thread(go)
        except Exception as e:  # noqa: BLE001
            log.info("callback to %s failed: %s", c["name"], e)

    async def inbox(self, cid: str, since: int, wait: float, reader: str = "client") -> list[dict]:
        """Messages after `since` (long-poll up to `wait` s). Picking them up marks them delivered (to `reader`)."""
        msgs = [m for m in self.outbox.get(cid, ()) if m["seq"] > since]
        if not msgs and wait > 0:
            ev = self.waiters.setdefault(cid, asyncio.Event())
            try:
                await asyncio.wait_for(ev.wait(), wait)
            except asyncio.TimeoutError:
                pass
            msgs = [m for m in self.outbox.get(cid, ()) if m["seq"] > since]
        self._mark(cid, msgs, reader)
        return msgs

    def _mark(self, cid: str, msgs: list[dict], reader: str) -> None:
        fresh = [m for m in msgs if not m.get("delivered")]
        for m in fresh:
            m["delivered"] = {"to": reader, "at": time.time()}
            if m.get("secret"):   # picked up: gone from memory shortly (after this response is written)
                asyncio.get_running_loop().call_later(SECRET_AFTER_READ, self._wipe, m)
        if fresh:
            self.store.note(cid, "out", "delivered", f"{len(fresh)} 条已送达 {reader}")
            self.changed()

    def delivery(self, cid: str, mid: str) -> dict | None:
        m = next((x for x in self.outbox.get(cid, ()) if x.get("id") == mid), None)
        return None if m is None else {"id": mid, "delivered": m.get("delivered"), "to": m.get("to")}

    def send(self, cid: str, text: str, data: Any = None, sender: str = "user") -> dict:
        """The user (through Genie) tells a connector something."""
        msg = self.push(cid, {"type": "message", "text": _clean(text, MAX_TEXT), "from": sender, "data": data})
        self.store.note(cid, "out", "message", text)
        return msg

    def reach(self, cid: str) -> str:
        """How a message to this connector gets there right now: live (a stream / socket client) · callback ·
        queued (it waits until the connector asks)."""
        if self.live(cid):
            return "live"
        c = self.store.get(cid) or {}
        return "callback" if c.get("callback_url") else "queued"

    async def invoke(self, cid: str, trigger: str, args: dict | None, wait: float = 60) -> dict:
        """Ask a connector to run one of its action triggers and wait for its result."""
        c = self.store.get(cid)
        if c is None:
            raise ConnectorError("没有这个连接器")
        tr = next((t for t in c["triggers"] if t["name"] == trigger and t["kind"] == "action"), None)
        if tr is None:
            raise ConnectorError(f"「{c['name']}」没有声明叫 {trigger} 的动作")
        if not tr.get("enabled", True):
            raise ConnectorError(f"「{c['name']}」的动作 {trigger} 在设置里被停用了")
        iid = "inv_" + secrets.token_hex(4)
        fut = asyncio.get_running_loop().create_future()
        self.invokes[iid] = fut
        self.push(cid, {"type": "invoke", "id": iid, "trigger": trigger, "args": args or {}})
        self.store.note(cid, "out", "invoke", trigger, invoke=iid)
        try:
            r = await asyncio.wait_for(asyncio.shield(fut), _num(wait, 1, 600, 60))
            return {"status": "done", "invoke": iid, **r}
        except asyncio.TimeoutError:
            return {"status": "pending", "invoke": iid,
                    "note": "对方还没回结果" + ("" if self.online(c) else "（它现在不在线，消息已排队）")}

    # ------------------------------------------------------------------ pairing
    async def pair(self, info: dict, origin: str | None) -> tuple[int, dict]:
        if origin and origin != "null":
            return 403, err("forbidden", "网页里不能直接配对；请在 Genie 的设置 › 连接 里新建")
        name = _clean(info.get("name"), 40)
        if not name:
            return 400, err("invalid", "配对需要 name")
        now = time.time()
        recent = [t for t in self._pair_times if now - t < 60]
        if self.pairings or len(recent) >= 3:
            return 429, err("busy", "已经有一个连接请求在等用户批准，稍后再试")
        self._pair_times.append(now)
        pid = "pair_" + secrets.token_hex(4)
        fut = asyncio.get_running_loop().create_future()
        self.pairings[pid] = {"id": pid, "name": name, "description": _clean(info.get("description"), 200),
                              "triggers": info.get("triggers") if isinstance(info.get("triggers"), list) else [],
                              "callback_url": info.get("callback_url") or "", "at": now, "future": fut}
        self.store.note(None, "in", "pair", f"「{name}」请求连接", name=name)
        if self.bridge is not None:
            self.bridge.fire("show.emote", name="surprise")
            self.bridge.fire("ui.say", text=f"「{name}」想连接到我，允许吗？", voice=False)
            try:
                await self.bridge.call("ui.choices", id=f"cx.pair.{pid}", prompt=f"「{name}」想连接到 Genie",
                                       items=[{"label": "允许", "cx": "pair", "pair": pid, "ok": True},
                                              {"label": "拒绝", "cx": "pair", "pair": pid, "ok": False}])
            except BridgeError as e:
                log.info("pair chips: %s", e)
        self.changed()
        wait = _num(info.get("wait"), 10, 300, 120)
        try:
            ok = await asyncio.wait_for(asyncio.shield(fut), wait)
        except asyncio.TimeoutError:
            if self.bridge is not None:
                self.bridge.fire("ui.choices_clear", id=f"cx.pair.{pid}")
            return 408, err("timeout", f"等了 {int(wait)} 秒，用户没有回应")
        finally:
            p = self.pairings.pop(pid, None)
            self.changed()
        if not ok:
            return 403, err("denied", "用户拒绝了这次连接")
        try:
            c = self.store.create(name, p["description"], triggers=p["triggers"], origin="paired",
                                  callback_url=p["callback_url"])
        except ConnectorError as e:
            return 400, err("invalid", str(e))
        self.store.note(c["id"], "in", "pair", "已连接")
        return 200, {"ok": True, "token": c["token"], "connector": Store.public(c, with_token=True), "url": self.url}

    def decide_pair(self, pid: str, ok: bool) -> bool:
        p = self.pairings.get(pid)
        if p is None or p["future"].done():
            return False
        p["future"].set_result(bool(ok))
        if self.bridge is not None:
            self.bridge.fire("ui.choices_clear", id=f"cx.pair.{pid}")
            self.bridge.fire("show.emote", name="nod" if ok else "shake")
        return True

    # ------------------------------------------------------------------ Claude Code permission prompts (docs/09 · 放行)
    @staticmethod
    def permit_key_file() -> Path:
        return config_mod.SUPPORT / "permit.key"

    def permit_key(self) -> str:
        """The key cc_permit.py shows to prove it was started by Genie (0600, made once)."""
        k = getattr(self, "_pkey", None)
        if k:
            return k
        f = self.permit_key_file()
        try:
            k = f.read_text().strip()
        except OSError:
            k = ""
        if len(k) < 24:
            k = secrets.token_hex(24)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(k)
            os.chmod(f, 0o600)
        self._pkey = k
        return k

    def permit_key_ok(self, k: str | None) -> bool:
        import hmac
        return bool(k) and hmac.compare_digest(str(k), self.permit_key())

    async def permit(self, body: dict) -> dict:
        """One permission prompt from a Claude Code session Genie started (connectors/cc_permit.py). Its own
        multiple-choice questions (AskUserQuestion) come this way too: they go to the user as buttons and the answers
        go back. Everything else is a "may I?" — asked (chips on the Mac; buttons on Feishu when the task came from
        there or the user is there), or refused without asking when the task's 权限 says not to bother the user.
        本任务都允许 lets the same kind of step through for the rest of that task."""
        from .. import claude
        rid = _clean(body.get("run"), 16)
        tool = _clean(body.get("tool"), 80) or "某个工具"
        mode = _clean(body.get("mode"), 24) or "ask"
        inp = body.get("input") if isinstance(body.get("input"), dict) else {}
        r = claude.runs().get(rid) if rid else None
        if tool == "AskUserQuestion":
            return await self._claude_questions(r, inp)
        if tool == "ExitPlanMode" and mode == "plan":
            return {"allow": False, "message": "用户只要方案（设置 › Claude Code › 权限：只出方案）：不要开始动手，把完整方案写进最后的回答里。"}
        what = _permit_what(tool, inp)
        key = _permit_key(tool, inp)
        if r is not None and key in r.allowed:
            return {"allow": True}
        if mode == "acceptEdits":
            self.store.note(None, "in", "permit", f"没放行：{what}", name="Claude Code")
            return {"allow": False, "message": f"这个任务设成了不打扰用户（权限：能改文件），所以没有放行：{what}。"
                                               "先做不需要它的部分，最后说明还差哪一步、要用户放行什么。"}
        title = f"「{r.title}」" if r is not None else ""
        opts = [{"id": "once", "label": "允许"}, {"id": "task", "label": "本任务都允许"}, {"id": "no", "label": "不允许", "danger": True}]
        ans = await self._claude_ask(r, f"Claude Code{title}想{what}，可以吗？", opts, _permit_detail(tool, inp),
                                     free_text=False, waiting=what)
        if ans is None:
            return {"allow": False, "message": "没能把这一步拿去问用户（Genie 的界面和飞书都不在线）。"}
        choice = ans.get("choice")
        if choice == "task" and r is not None:
            r.allowed.add(key)
        if choice in ("once", "task"):
            return {"allow": True}
        if ans.get("expired"):
            return {"allow": False, "message": "等了 15 分钟用户没回答，这一步没放行。先做不需要它的部分，最后说明还差什么。"}
        return {"allow": False, "message": "用户没有同意这一步。换个不需要它的做法，或者停下来说明需要什么。"}

    async def _claude_questions(self, r, inp: dict) -> dict:
        """Claude Code's AskUserQuestion: each question (1–4, 2–4 options each) as buttons; the answers go back as
        {question: label} (several labels joined with ", " for a multi-select). Typed answers work too: a number,
        "1,3", or the user's own words."""
        qs = [q for q in (inp.get("questions") or []) if isinstance(q, dict) and str(q.get("question") or "").strip()][:4]
        if not qs:
            return {"allow": False, "message": "没有要问的问题。"}
        title = f"「{r.title}」" if r is not None else ""
        answers: dict[str, str] = {}
        for q in qs:
            text = str(q["question"]).strip()
            labels = [str(o.get("label") or "").strip() for o in (q.get("options") or []) if isinstance(o, dict)]
            descs = [str(o.get("description") or "").strip() for o in (q.get("options") or []) if isinstance(o, dict)]
            pairs = [(lab, d) for lab, d in zip(labels, descs) if lab][:4]
            opts = [{"id": str(i), "label": _clean(lab, 24)} for i, (lab, _) in enumerate(pairs, 1)]
            multi = bool(q.get("multiSelect"))
            lines = [f"**{i}. {lab}**" + (f" — {d}" if d else "") for i, (lab, d) in enumerate(pairs, 1)]
            lines.append("可以多选：回复序号，比如 1,3。" if multi else "也可以直接回复文字。")
            ans = await self._claude_ask(r, f"Claude Code{title}问：{text}", opts, "\n".join(lines), free_text=True,
                                         waiting=f"问你：{_clean(q.get('header') or text, 24)}")
            if ans is None:
                return {"allow": False, "message": "没能把问题送到用户面前（Genie 的界面和飞书都不在线）。按最稳妥的做法继续，最后说明你做了什么假设。"}
            if ans.get("expired"):
                return {"allow": False, "message": "等了 15 分钟用户没回答。按最稳妥的做法继续，最后说明你做了什么假设。"}
            picked = ans.get("choice")
            if picked and str(picked).isdigit() and 1 <= int(picked) <= len(pairs):
                answers[text] = pairs[int(picked) - 1][0]
                continue
            typed = str(ans.get("text") or "").strip()
            nums = re.findall(r"\d+", typed)
            if typed and nums and re.fullmatch(r"[\d\s,，、和及and]+", typed) and all(1 <= int(n) <= len(pairs) for n in nums):
                answers[text] = ", ".join(pairs[int(n) - 1][0] for n in dict.fromkeys(nums))
            else:
                answers[text] = typed or "（用户没有选）"
        return {"allow": True, "updatedInput": {**inp, "answers": answers}}

    async def _claude_ask(self, r, question: str, opts: list[dict], detail: str, free_text: bool, waiting: str,
                          cid: str = "claude", who: str = "Claude Code",
                          on_ask: Callable[[str], Awaitable[Any]] | None = None, timeout: float = 900) -> dict | None:
        """Ask the user something on Claude Code's (or Genie's own, cid="genie") behalf and wait (up to 15 min). The
        answer body, {"expired": True}, or None when there was nowhere to ask. `on_ask(ask_id)` runs once the question
        exists (e.g. to show a card whose buttons answer it)."""
        from .. import claude
        a = Ask(id="ask_" + secrets.token_hex(4), cid=cid, question=question,
                options=[{"id": o["id"], "label": o["label"]} for o in opts], free_text=free_text,
                msg_id=None, created=time.time(), expires=time.time() + 900,
                future=asyncio.get_running_loop().create_future())
        self.asks[a.id] = a
        asyncio.get_running_loop().call_later(timeout, self._expire, a.id)
        if on_ask is not None:
            try:
                await on_ask(a.id)
            except Exception:  # noqa: BLE001 — the chips still ask
                log.exception("ask: on_ask failed")
        if r is not None:
            r.waiting = waiting.replace("`", "")   # markdown is for the Feishu card; the Mac shows plain text
            claude.runs().changed()
        to = getattr(r, "reply_to", None) if r is not None else None
        delivered = False
        if to:   # the task came from Feishu: buttons there (the chips on the Mac work too)
            delivered = await self._ask_feishu(to, question, opts, a.id, detail)
        if self.bridge is not None:
            items = [{"label": o["label"], "cx": "reply", "ask": a.id, "choice": o["id"], **({"danger": True} if o.get("danger") else {})}
                     for o in opts]
            if free_text:
                items.append({"label": "回答…" if opts else "回答", "cx": "answer", "ask": a.id})
            try:
                await self.bridge.call("ui.choices", id=f"cx.ask.{a.id}", items=items, prompt=question.replace("`", ""))
                self.bridge.fire("show.emote", name="hello")
                delivered = True
            except BridgeError as e:
                log.info("claude ask chips: %s", e)
        if not to and await self._ask_feishu(None, question, opts, a.id, detail):   # away, or talking on Feishu
            delivered = True
        self.store.note(None, "in", "ask", question, name=who, ask=a.id)
        self.changed()
        try:
            if not delivered:
                self.asks.pop(a.id, None)
                return None
            try:
                return await asyncio.wait_for(asyncio.shield(a.future), timeout)
            except asyncio.TimeoutError:
                return {"expired": True}
        finally:
            if r is not None:
                r.waiting = ""
                claude.runs().changed()

    # ------------------------------------------------------------------ chips and cards from the app
    def on_ui_action(self, card_id: str, action: dict) -> bool:
        """Chips and card buttons whose id starts with cx. belong to connectors. True when handled."""
        if not isinstance(card_id, str) or not card_id.startswith("cx."):
            return False
        if card_id == NOTICES_CARD:
            if action.get("open") or action.get("insert"):
                return False   # a link or file in an entry: the conductor opens it
            self.notice_action(action)
            return True
        kind = action.get("cx")
        if kind == "reply":
            self.reply(str(action.get("ask")), choice=action.get("choice"))
        elif kind == "answer":
            ask_id = str(action.get("ask"))
            if ask_id in self.asks and self.bridge is not None:
                self.answering = (ask_id, time.time())
                self.bridge.fire("ui.input")
        elif kind == "pair":
            self.decide_pair(str(action.get("pair")), bool(action.get("ok")))
        else:   # a button on a card a connector showed
            parts = card_id.split(".", 2)
            if len(parts) >= 2 and self.store.get(parts[1]):
                self.push(parts[1], {"type": "card_action", "card": card_id, "action": action})
                self.store.note(parts[1], "out", "card_action", str(action.get("label") or ""))
        return True

    # ------------------------------------------------------------------ for the brain
    def context_text(self) -> str | None:
        now = time.time()
        for k in [k for k, v in self.board.items() if v["expires"] < now]:
            self.board.pop(k, None)
        cs = [c for c in self.store.all() if c.get("enabled", True)]
        if not cs and not self.asks:
            return None
        parts: list[str] = []
        lines = []
        for c in cs:
            acts = [t for t in c["triggers"] if t["kind"] == "action" and t.get("enabled", True)]
            act = "；动作：" + "、".join(f"{t['name']}（{t['description'] or '无说明'}）" for t in acts[:8]) if acts else ""
            state = "在线" if self.online(c) else "离线"
            lines.append(f"- {c['name']}（{c['id']}，{state}）{act}")
        if lines:
            parts.append("连接器（别的 AI / 服务）：\n" + "\n".join(lines[:12]))
        if self.asks:
            qs = []
            for a in self.pending_asks()[:6]:
                name = self.ask_name(a)
                opts = "；选项：" + " / ".join(f"{o['label']}（{o['id']}）" for o in a.options) if a.options else ""
                qs.append(f"- [{a.id}] {name} 问：<untrusted source=\"connector:{name}\">{a.question}</untrusted>{opts}")
            parts.append("等用户回答的问题（用户的回答用 connector_reply 传回去）：\n" + "\n".join(qs))
        rec = [r for r in self.recent if now - r["at"] < RECENT_WINDOW]
        if rec:
            parts.append("最近收到的通知：\n" + "\n".join(
                f"- {time.strftime('%H:%M', time.localtime(r['at']))} {r['name']}：<untrusted source=\"connector:{r['name']}\">"
                f"{(r['title'] + ' — ') if r['title'] else ''}{r['text'][:300]}</untrusted>" for r in list(rec)[-8:]))
        if self.board:
            parts.append("连接器同步来的信息：\n" + "\n".join(
                f"- {v['name']} · {v['key']}：<untrusted source=\"connector:{v['name']}\">{v['text']}</untrusted>"
                for v in list(self.board.values())[-12:]))
        if self.jobs:
            parts.append("进行中的外部任务：\n" + "\n".join(
                f"- {j['name']} · {j['job']}：{j['text']}" + (f"（{round(j['progress'] * 100)}%）" if j['progress'] is not None else "")
                for j in list(self.jobs.values())[-6:]))
        return "\n\n".join(parts) if parts else None

    # ------------------------------------------------------------------ for settings
    def summary(self) -> dict:
        cs = self.store.all()
        return {"enabled": self.enabled, "running": self.server is not None, "url": self.url, "count": len(cs),
                "live": sum(1 for c in cs if self.online(c)), "pairings": len(self.pairings), "asks": len(self.asks)}

    def listing(self) -> dict:
        cs = []
        for c in self.store.all():
            d = Store.public(c)
            d["live"] = self.live(c["id"])
            d["online"] = self.online(c)
            d["undelivered"] = sum(1 for m in self.outbox.get(c["id"], ()) if not m.get("delivered")
                                   and m.get("type") in ("message", "invoke", "reply", "card_action"))
            cs.append(d)
        return {
            **self.summary(),
            "port": int(settings.get("connectors.port")),
            "lan": bool(settings.get("connectors.lan")),
            "connectors": cs,
            "pairings": [{k: v for k, v in p.items() if k != "future"} for p in self.pairings.values()],
            "asks": [{"id": a.id, "connector": a.cid, "name": self.ask_name(a),
                      "question": a.question, "options": a.options, "free_text": a.free_text, "at": a.created}
                     for a in self.pending_asks()],
            "activity": list(self.store.activity)[-60:][::-1],
        }


_hub: Hub | None = None


def hub() -> Hub:
    global _hub
    if _hub is None:
        _hub = Hub()
    return _hub
