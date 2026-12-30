"""飞书机器人 (docs/10), headless: a fake Feishu (HTTP API + the long connection + app registration) and a fake app
bridge (keychain, screenshots, idle time) around the real Feishu bot, Conductor and Brain loop (with a scripted LLM).

    core/.venv/bin/python core/tests/feishu_e2e.py            # everything against the fake
    core/.venv/bin/python core/tests/feishu_e2e.py --real     # also: the real accounts.feishu.cn begins a registration
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import re
import json
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-feishu-"))
config_mod.SUPPORT = TMP

from websockets.asyncio.server import serve  # noqa: E402

from genie_core import claude, feishu, settings  # noqa: E402
from genie_core.bridge import BridgeError  # noqa: E402
from genie_core.brain import Brain  # noqa: E402
from genie_core.conductor import Conductor  # noqa: E402
from genie_core.feishu.proto import CONTROL, DATA, Frame  # noqa: E402
from genie_core.rpc import SettingsRPC  # noqa: E402
from genie_core.tools import build_registry  # noqa: E402

PASSED: list[str] = []
APP_ID, SECRET, OWNER, STRANGER, BOT = "cli_a1b2c3d4e5f60718", "s3cr3t-app-secret-XYZ", "ou_owner", "ou_zhang", "ou_bot"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


async def until(pred, timeout: float = 5.0, what: str = "") -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out: {what}")


# ------------------------------------------------------------------------------------------------ fake Feishu
class FakeFeishu:
    def __init__(self):
        self.sent: list[dict] = []          # messages / replies the bot sent
        self.reactions: list[tuple] = []
        self.uploads: list[tuple] = []
        self.updates: list[tuple] = []      # (message_id, new card content)
        self.acks: list[str] = []
        self.responses: dict[str, dict] = {}   # what a card button press got back in its ack (the toast)
        self.pings = 0
        self.ws_clients = []
        self.polls = 0
        self.reject_post_once = False
        self.app_mode = "denied"            # application info: denied (no self_manage) · none (no message event) · ok
        self.http_port = self.ws_port = 0
        self._mid = itertools.count(1)

    # ---- HTTP
    async def start(self):
        self.http = await asyncio.start_server(self._http, "127.0.0.1", 0)
        self.http_port = self.http.sockets[0].getsockname()[1]
        self.ws = await serve(self._ws, "127.0.0.1", 0)
        self.ws_port = self.ws.sockets[0].getsockname()[1]

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.http_port}"

    async def _http(self, reader, writer):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode().split("\r\n")
            method, target, _ = lines[0].split(" ", 2)
            hdr = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
            body = await reader.readexactly(int(hdr.get("content-length") or 0))
            status, ctype, out = self.route(method, target, hdr, body)
            writer.write(f"HTTP/1.1 {status} OK\r\nContent-Type: {ctype}\r\nContent-Length: {len(out)}\r\nConnection: close\r\n\r\n".encode() + out)
            await writer.drain()
        except Exception as e:  # noqa: BLE001
            print("fake http error", e)
        finally:
            writer.close()

    def route(self, method, target, hdr, body):
        u = urlparse(target)
        path, q = u.path, {k: v[0] for k, v in parse_qs(u.query).items()}
        j = lambda d: (200, "application/json", json.dumps(d).encode())   # noqa: E731
        auth = hdr.get("authorization") == "Bearer t-good"
        if path == "/open-apis/auth/v3/tenant_access_token/internal":
            d = json.loads(body)
            if d.get("app_id") == APP_ID and d.get("app_secret") == SECRET:
                return j({"code": 0, "tenant_access_token": "t-good", "expire": 7200})
            return j({"code": 10014, "msg": "app secret invalid"})
        if path == "/callback/ws/endpoint":
            d = json.loads(body)
            if d.get("AppSecret") != SECRET:
                return j({"code": 514, "msg": "auth failed"})
            return j({"code": 0, "data": {"URL": f"ws://127.0.0.1:{self.ws_port}/ws?device_id=d1&service_id=7",
                                          "ClientConfig": {"PingInterval": 30, "ReconnectCount": -1, "ReconnectInterval": 1, "ReconnectNonce": 0}}})
        if path == "/oauth/v1/app/registration":
            f = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            if f["action"] == "init":
                return j({"nonce": "n", "supported_auth_methods": ["client_secret"]})
            if f["action"] == "begin":
                ok(f.get("archetype") == "PersonalAgent" and f.get("request_user_info") == "open_id", "registration asks for a PersonalAgent bot and the creator's open_id")
                return j({"device_code": "dev-1", "user_code": "ABCD-1234", "verification_uri": "https://open.feishu.cn/page/launcher",
                          "verification_uri_complete": "https://open.feishu.cn/page/launcher?user_code=ABCD-1234", "expires_in": 600, "interval": 0.05})
            if f["action"] == "poll":
                self.polls += 1
                if self.polls < 3:
                    return 400, "application/json", json.dumps({"error": "authorization_pending"}).encode()
                return j({"client_id": APP_ID, "client_secret": SECRET, "user_info": {"open_id": OWNER, "tenant_brand": "feishu"}})
        if not auth:
            return j({"code": 99991663, "msg": "invalid token"})
        if path == "/open-apis/bot/v3/info":
            return j({"code": 0, "bot": {"app_name": "Genie 助手", "open_id": BOT, "avatar_url": "https://x/a.png", "activate_status": 2}})
        if path.startswith("/open-apis/application/v6/applications/"):
            if self.app_mode == "denied":
                return j({"code": 99991672, "msg": "Access denied. One of the following scopes is required: [application:application:self_manage]"})
            if "/app_versions/" in path:
                return j({"code": 0, "data": {"app_version": {"version_id": "oav_1", "status": 4, "ability": {"bot": {}},
                                                              **({"events": [{"event_type": "im.message.receive_v1"}]} if self.app_mode == "ok" else {})}}})
            scopes = [{"scope": s_} for s_ in ("im:message.p2p_msg:readonly", "im:message.group_at_msg:readonly", "im:message:send_as_bot",
                                               "im:resource", "im:message.reactions:write_only", "im:chat:read", "application:application:self_manage")]
            return j({"code": 0, "data": {"app": {"app_id": APP_ID, "online_version_id": "oav_1", "scopes": scopes,
                                                  "callback_info": {"callback_type": "websocket", "subscribed_callbacks": ["card.action.trigger"]}}}})
        if path.startswith("/open-apis/contact/v3/users/"):
            oid = path.rsplit("/", 1)[-1]
            return j({"code": 0, "data": {"user": {"name": {OWNER: "小林", STRANGER: "张三"}.get(oid, "某人")}}})
        if path == "/open-apis/im/v1/chats":
            return j({"code": 0, "data": {"items": [{"chat_id": "oc_group", "name": "产品群"}]}})
        if path == "/open-apis/im/v1/images":
            self.uploads.append(("image", len(body)))
            return j({"code": 0, "data": {"image_key": "img_up_1"}})
        if path == "/open-apis/im/v1/files":
            self.uploads.append(("file", len(body)))
            return j({"code": 0, "data": {"file_key": "file_up_1"}})
        if "/resources/" in path:
            return 200, "image/png", PNG
        if path == "/open-apis/im/v1/messages" and method == "POST" or path.endswith("/reply"):
            d = json.loads(body)
            if d.get("msg_type") == "post" and self.reject_post_once:
                self.reject_post_once = False
                return j({"code": 230001, "msg": "invalid post content"})
            entry = {"kind": "reply" if path.endswith("/reply") else "send", "to": q.get("receive_id") or d.get("receive_id"),
                     "id_type": q.get("receive_id_type"), "reply_to": path.split("/")[-2] if path.endswith("/reply") else None,
                     "msg_type": d["msg_type"], "content": json.loads(d["content"])}
            self.sent.append(entry)
            return j({"code": 0, "data": {"message_id": f"om_out_{next(self._mid)}"}})
        if method == "PATCH" and path.startswith("/open-apis/im/v1/messages/"):
            d = json.loads(body)
            self.updates.append((path.rsplit("/", 1)[-1], json.loads(d["content"])))
            return j({"code": 0, "data": {}})
        if path.endswith("/reactions") and method == "POST":
            d = json.loads(body)
            self.reactions.append(("add", path.split("/")[-2], d["reaction_type"]["emoji_type"]))
            return j({"code": 0, "data": {"reaction_id": "re_1"}})
        if "/reactions/" in path and method == "DELETE":
            self.reactions.append(("del", path.split("/")[-3], path.rsplit("/", 1)[-1]))
            return j({"code": 0})
        return 404, "application/json", json.dumps({"code": 404, "msg": f"no route {method} {path}"}).encode()

    # ---- the long connection
    async def _ws(self, ws):
        self.ws_clients.append(ws)
        try:
            async for raw in ws:
                f = Frame.decode(raw)
                if f.method == CONTROL and f.header("type") == "ping":
                    self.pings += 1
                    await ws.send(Frame(service=f.service, method=CONTROL, headers=[("type", "pong")],
                                        payload=json.dumps({"PingInterval": 30}).encode()).encode())
                elif f.method == DATA:
                    d = json.loads(f.payload)
                    if d.get("code") == 200:
                        self.acks.append(f.header("message_id"))
                        if d.get("data"):
                            self.responses[f.header("message_id")] = json.loads(base64.b64decode(d["data"]))
        except Exception:  # noqa: BLE001
            pass
        finally:
            if ws in self.ws_clients:
                self.ws_clients.remove(ws)

    async def push(self, event: dict, parts: int = 1) -> str:
        mid = f"ev_{next(self._mid)}"
        data = json.dumps(event, ensure_ascii=False).encode()
        n = max(1, len(data) // parts + 1)
        chunks = [data[i:i + n] for i in range(0, len(data), n)]
        ws = self.ws_clients[-1]
        for i, c in enumerate(chunks):
            await ws.send(Frame(seq_id=i, service=7, method=DATA, headers=[("type", "event"), ("message_id", mid), ("sum", str(len(chunks))),
                                                                            ("seq", str(i)), ("trace_id", "tr")], payload=c).encode())
        return mid


_msg = itertools.count(1)


def card_click(value: dict, operator: str = OWNER) -> dict:
    return {"schema": "2.0", "header": {"event_id": f"e{next(_msg)}", "event_type": "card.action.trigger", "app_id": APP_ID},
            "event": {"operator": {"open_id": operator}, "action": {"tag": "button", "value": value}}}


def card_of(m: dict) -> dict | None:
    return m["content"] if m.get("msg_type") == "interactive" else None


def buttons(card: dict) -> list[dict]:
    return [b for el in card.get("elements", []) if el.get("tag") == "action" for b in el.get("actions", [])]


def message(text: str = "", sender: str = OWNER, chat: str = "oc_p2p_owner", ctype: str = "p2p", mtype: str = "text",
            content: dict | None = None, mentions: list | None = None, mid: str | None = None) -> dict:
    return {"schema": "2.0", "header": {"event_id": f"e{next(_msg)}", "event_type": "im.message.receive_v1", "app_id": APP_ID},
            "event": {"sender": {"sender_id": {"open_id": sender}, "sender_type": "user"},
                      "message": {"message_id": mid or f"om_in_{next(_msg)}", "chat_id": chat, "chat_type": ctype, "message_type": mtype,
                                  "content": json.dumps(content if content is not None else {"text": text}, ensure_ascii=False),
                                  "mentions": mentions or []}}}


# ------------------------------------------------------------------------------------------------ fake app + brain
class FakeBridge:
    def __init__(self):
        self.fired: list[tuple] = []
        self.keychain: dict[str, str] = {}
        self.idle = 0.0
        self.connected = asyncio.Event()
        self.connected.set()
        self.handlers = {}

    def on(self, ev, fn):
        self.handlers[ev] = fn

    def fire(self, method, **p):
        self.fired.append((method, p))

    async def call(self, method, timeout=None, **p):
        if method == "secret.set":
            ok(p["name"].startswith("feishu."), "the app is only asked to keep feishu.* secrets")
            self.keychain[p["name"]] = p["value"]
            return {"ok": True}
        if method == "secret.get":
            return {"value": self.keychain.get(p["name"])}
        if method == "secret.delete":
            self.keychain.pop(p["name"], None)
            return {"ok": True}
        if method == "sys.status":
            return {"idle": self.idle, "locked": False, "displays": []}
        if method == "see.screenshot":
            return {"jpeg_b64": base64.b64encode(b"\xff\xd8\xff" + b"0" * 64).decode(), "rect": [0, 0, 100, 100]}
        if method == "see.frontmost":
            return {"app": "Safari", "window": {"win": 5, "title": "飞书文档", "frame": [0, 0, 800, 600]}}
        if method == "ui.card":
            return {"id": f"c_{len(self.fired)}"}
        if method in ("ui.choices", "ui.card_patch", "hands.cancel", "ui.cards", "see.windows"):
            self.fired.append((method, p))
            return {}
        return {}


class FakeFront:
    def __init__(self):
        self.said: list[str] = []

    async def say(self, text):
        self.said.append(text)

    async def ask(self, task, q):
        self.said.append("ASK " + q)

    async def notify(self, text):
        self.said.append(text)

    async def progress(self, task, text):
        self.said.append("PROGRESS " + text)

    async def done(self, task, result):
        self.said.append("DONE " + result.say)

    async def announce(self, text):
        self.said.append("ANNOUNCE " + text)


_ids = itertools.count(1)


@dataclass
class Block:
    type: str
    text: str | None = None
    id: str | None = None
    name: str | None = None
    input: dict | None = None

    def model_dump(self, exclude_none: bool = True) -> dict:
        d = {"type": self.type, "text": self.text, "id": self.id, "name": self.name, "input": self.input}
        return {k: v for k, v in d.items() if v is not None}


@dataclass
class Msg:
    content: list = field(default_factory=list)


def use(name: str, **inp) -> Block:
    return Block(type="tool_use", id=f"toolu_{next(_ids)}", name=name, input=inp)


class FakeLLM:
    """`plan(context_text, step, last_results)` → list of blocks for this turn. Records what each turn saw."""

    def __init__(self):
        self.plan = None
        self.turns: list[dict] = []

    async def turn(self, system, messages, tools, on_tool_use=None):
        first = messages[0]["content"]
        ctx_text = first[0]["text"] if isinstance(first, list) else str(first)
        last = messages[-1]["content"] if len(messages) > 1 else []
        self.turns.append({"system": system, "context": ctx_text, "tools": [t["name"] for t in tools], "last": last,
                           "images": sum(1 for b in first if isinstance(b, dict) and b.get("type") == "image")})
        blocks = await self.plan(ctx_text, (len(messages) + 1) // 2, last)
        for b in blocks:
            if b.type == "tool_use" and on_tool_use:
                on_tool_use(b)
        return Msg(content=blocks)


def finish(reply: str = "", say: str = "好了", status: str = "done") -> Block:
    return use("finish", status=status, say=say, reply=reply)


class Cfg:
    has_llm = True
    max_steps = 10
    model = "fake"


def sent_texts(fs: FakeFeishu) -> list[str]:
    out = []
    for m in fs.sent:
        c = m["content"]
        if m["msg_type"] == "text":
            out.append(c["text"])
        elif m["msg_type"] == "post":
            out.append(c["zh_cn"]["content"][0][0]["text"])
        elif m["msg_type"] == "interactive":
            out.append(" | ".join(el.get("content", "") for el in c.get("elements", []) if el.get("tag") == "markdown"))
        else:
            out.append(f"[{m['msg_type']}]")
    return out


# ------------------------------------------------------------------------------------------------ the run
async def main() -> None:
    settings.use_dir(TMP)
    fs = FakeFeishu()
    await fs.start()
    bridge, front, llm = FakeBridge(), FakeFront(), FakeLLM()
    brain = Brain(llm, build_registry(), lambda: "SYSTEM-PROMPT", max_steps=10)
    conductor = Conductor(Cfg(), bridge, brain, front)
    conductor.attach()
    bot = feishu.use(feishu.Feishu(TMP / "feishu.json"))
    bot.api_base = fs.base
    bot.accounts = {"feishu": fs.base, "lark": fs.base}
    bot.ws_first_wait = 0.2
    bot.attach(bridge, conductor, front)
    rpc = SettingsRPC(bridge, Cfg(), conductor, None)
    claude.attach(bridge, front)

    print("before it's set up")
    st = await rpc.dispatch("feishu.status", {})
    ok(st["state"] == "unconfigured" and not st["configured"], "status says unconfigured")
    ok(not [t for t in build_registry().definitions() if t["name"].startswith("feishu_")], "no feishu_* tools for the brain until a bot is bound")

    print("一键创建 (registration)")
    r = await rpc.dispatch("feishu.begin", {})
    ok(r["ok"] and "user_code=ABCD-1234" in r["url"] and "from=onboard" in r["url"], "begin gives the confirmation link (for the QR code)")
    await until(lambda: bot.online, 5, "bot online after registration")
    ok(bot.app_id == APP_ID and bot.owner == OWNER, "the new bot's App ID and its creator (the owner) are stored")
    ok(bridge.keychain.get("feishu.app_secret") == SECRET, "the App Secret went to the keychain")
    disk = (TMP / "feishu.json").read_text()
    ok(SECRET not in disk and APP_ID in disk, "feishu.json has the App ID but never the secret")
    ok(oct((TMP / "feishu.json").stat().st_mode & 0o777) == "0o600", "feishu.json is 0600")
    await until(lambda: any(m["to"] == OWNER and "你好，我是" in sent_texts(fs)[i] for i, m in enumerate(fs.sent)), 5, "welcome")
    ok(True, "the owner gets a hello on Feishu")
    await until(lambda: fs.pings >= 1, 3, "ping")
    ok(fs.pings >= 1, "the long connection pings")
    st = await rpc.dispatch("feishu.status", {})
    ok(st["state"] == "online" and st["bot"]["name"] == "Genie 助手" and st["owner"]["bound"], "status: online, bot name, owner bound")
    ok(st["owner"]["name"] == "小林", "the owner's name is looked up")
    ok(st["links"]["chat"].startswith("https://applink.feishu.cn/client/bot/open?appId=" + APP_ID), "a link that opens the chat with the bot")
    ok({"feishu_send", "feishu_chats", "feishu_history"} <= {t["name"] for t in build_registry().definitions()}, "feishu_* tools appear once bound")

    print("the owner writes from Feishu")
    async def answer_plain(ctx, step, last):
        return [finish(reply="你开着 **Safari**：飞书文档。", say="开着 Safari")]
    llm.plan = answer_plain
    n0 = len(fs.sent)
    mid = "om_q1"
    ev = await fs.push(message("我电脑上现在开着什么", mid=mid))
    await until(lambda: len(fs.sent) > n0, 5, "answer sent")
    t = llm.turns[-1]
    ok("这条消息来自飞书" in t["context"] and "我电脑上现在开着什么" in t["context"], "the brain knows the message came from Feishu")
    ok("Safari" in t["context"], "…and still sees what's on the Mac (owner, full mode)")
    ok("# 用户指着的对象" not in t["context"], "no 'what the user points at' for a phone message")
    m = fs.sent[-1]
    ok(m["to"] == "oc_p2p_owner" and m["msg_type"] == "post" and "**Safari**" in m["content"]["zh_cn"]["content"][0][0]["text"],
       "the answer goes back to the chat as a Markdown post")
    ok(ev in fs.acks, "the event was acknowledged on the long connection")
    await until(lambda: ("del", mid, "re_1") in fs.reactions, 3, "typing off")
    ok(("add", mid, "Typing") in fs.reactions, "a 'typing' reaction while working, removed after")
    ok(not [s for s in front.said if s.startswith("DONE")], "the answer is not spoken on the Mac")
    ok(any(p.get("text", "").startswith("飞书上的消息") for m_, p in bridge.fired if m_ == "ui.status"), "the Mac shows it's working on a Feishu message")

    print("duplicates, split frames")
    turns = len(llm.turns)
    await fs.push(message("我电脑上现在开着什么", mid=mid))
    await asyncio.sleep(0.4)
    ok(len(llm.turns) == turns, "a redelivered message is handled once")
    big = "请总结这段话：" + "很长的内容" * 400
    async def answer_short(ctx, step, last):
        return [finish(reply="总结好了", say="好了")]
    llm.plan = answer_short
    await fs.push(message(big), parts=3)
    await until(lambda: len(llm.turns) > turns, 5, "split event handled")
    ok(big in llm.turns[-1]["context"], "an event split into 3 frames is put back together")

    print("screenshot to Feishu")
    async def send_shot(ctx, step, last):
        if step == 1:
            return [use("feishu_send", image="screen", text="这是你的屏幕")]
        return [finish(reply="发给你了", say="发了")]
    llm.plan = send_shot
    n0 = len(fs.sent)
    await fs.push(message("把屏幕截图发我"))
    await until(lambda: len(fs.sent) >= n0 + 3, 5, "image + text + reply")
    kinds = [m["msg_type"] for m in fs.sent[n0:]]
    ok(fs.uploads and fs.uploads[-1][0] == "image" and "image" in kinds, "feishu_send uploads the screenshot and sends it as an image")
    ok(sent_texts(fs)[n0 + 1] == "这是你的屏幕" and sent_texts(fs)[-1] == "发给你了", "…then the text, then the answer")

    print("asking from Feishu")
    async def ask_then(ctx, step, last):
        if step == 1:
            return [use("ask_user", question="要把下载文件夹里的 3 个 dmg 删掉吗？", risk="L2", summary="删掉 3 个 dmg", preview="a.dmg\nb.dmg\nc.dmg")]
        res = json.dumps(last, ensure_ascii=False)
        return [finish(reply="删好了" if re.search(r'confirmed\\*"?:\s*true', res) else "好，不删了", say="好")]
    llm.plan = ask_then
    n0 = len(fs.sent)
    await fs.push(message("把下载里的 dmg 清一清"))
    await until(lambda: len(fs.sent) > n0, 5, "question sent")
    q = sent_texts(fs)[-1]
    card = card_of(fs.sent[-1])
    ok(card is not None and "要把下载文件夹里的 3 个 dmg 删掉吗" in q and "a.dmg" in q, "the question (with what will happen) is a Feishu card")
    labels = [b["text"]["content"] for b in buttons(card)]
    ok(labels[:1] == ["确认"] and "取消" in labels, "…with 确认 / 取消 buttons")
    ok(not [s for s in front.said if s.startswith("ASK")], "…not out loud on the Mac")
    yes = next(b for b in buttons(card) if b["text"]["content"] == "确认")
    await fs.push(card_click(yes["value"]))
    await until(lambda: sent_texts(fs)[-1] == "删好了", 5, "answered by the button")
    ok(True, "pressing 确认 on the card lets the task go on")
    ok(fs.updates and not buttons(fs.updates[-1][1]) and "已选：确认" in json.dumps(fs.updates[-1][1], ensure_ascii=False),
       "…and the card greys out with the choice written on it")

    llm.plan = ask_then
    n0 = len(fs.sent)
    await fs.push(message("再清一次"))
    await until(lambda: len(fs.sent) > n0, 5, "question sent again")
    await fs.push(message("取消"))
    await until(lambda: sent_texts(fs)[-1] == "好，不删了", 5, "answered by typing")
    ok(True, "typing 取消 still answers the card's question")

    print("stopping a task from Feishu")
    async def slow(ctx, step, last):
        await asyncio.sleep(10)
        return [finish(reply="不该到这里")]
    llm.plan = slow
    n0 = len(fs.sent)
    await fs.push(message("整理一下桌面"))
    await until(lambda: any(t.origin == "feishu" for t in conductor.active()), 3, "task running")
    await fs.push(message("停"))
    await until(lambda: not any(t.origin == "feishu" for t in conductor.active()), 5, "cancelled")
    await asyncio.sleep(0.3)
    ok(sent_texts(fs)[n0:] == ["好，停下了。"], "停 cancels it, said once")

    print("while a task runs, more words join it")
    gate = asyncio.Event()
    async def amend(ctx, step, last):
        if step == 1:
            await gate.wait()
            return [use("report", text="在找")]
        res = json.dumps(last, ensure_ascii=False)
        return [finish(reply="按你补充的改了" if "用户补充：只要 PDF" in res else "没看到补充")]
    llm.plan = amend
    await fs.push(message("帮我找上周的报告"))
    await until(lambda: any(t.origin == "feishu" for t in conductor.active()), 3, "running")
    await asyncio.sleep(0.1)
    await fs.push(message("只要 PDF"))
    await until(lambda: any(r[0] == "add" and r[2] == "OK" for r in fs.reactions), 3, "OK reaction")
    gate.set()
    await until(lambda: sent_texts(fs)[-1] in ("按你补充的改了", "没看到补充"), 5, "done")
    ok(sent_texts(fs)[-1] == "按你补充的改了", "a message sent mid-task is added to it (and acknowledged with 👌)")

    print("pictures the owner sends")
    async def look(ctx, step, last):
        return [finish(reply="看到了一张图")]
    llm.plan = look
    await fs.push(message(mtype="image", content={"image_key": "img_demo"}))
    await until(lambda: sent_texts(fs)[-1] == "看到了一张图", 5, "image handled")
    files = list((TMP / "feishu" / "files").glob("*.png"))
    ok(files and files[0].read_bytes() == PNG, "the picture is downloaded to feishu/files/")
    ok(llm.turns[-1]["images"] == 1 and str(files[0]) in llm.turns[-1]["context"], "…and shown to the brain (path in the context)")

    print("what Feishu may make Genie do")
    settings.store().set({"feishu.remote": "look"})
    async def try_click(ctx, step, last):
        if step == 1:
            return [use("act_click", target={"point": [10, 10]})]
        return [finish(reply=json.dumps(last, ensure_ascii=False)[:400])]
    llm.plan = try_click
    await fs.push(message("帮我点一下那个按钮"))
    await until(lambda: "not_allowed" in sent_texts(fs)[-1], 5, "click refused")
    tools = llm.turns[-1]["tools"]
    ok("act_click" not in tools and "shell" not in tools and "see_screenshot" in tools and "feishu_send" in tools,
       "only-look mode: no act_* / shell offered, seeing still is")
    ok(True, "a click asked for anyway is refused (not_allowed)")
    settings.store().set({"feishu.remote": "chat"})
    async def nothing(ctx, step, last):
        return [finish(reply="好")]
    llm.plan = nothing
    await fs.push(message("你好"))
    await until(lambda: sent_texts(fs)[-1] == "好", 5, "chat")
    ok("see_screenshot" not in llm.turns[-1]["tools"] and "info_search" in llm.turns[-1]["tools"], "chat-only mode: no seeing the screen, the info library still")
    settings.store().set({"feishu.remote": "full"})

    print("people other than the owner")
    n0, turns = len(fs.sent), len(llm.turns)
    await fs.push(message("在吗？想约个时间", sender=STRANGER, chat="oc_p2p_zhang"))
    await until(lambda: len(fs.sent) > n0, 5, "stranger answered")
    ok(sent_texts(fs)[-1] == "收到，我会转告小林。" and len(llm.turns) == turns, "default: a polite 'I'll pass it on', no task")
    ok(any(m_ == "ui.say" and "张三" in p.get("text", "") for m_, p in bridge.fired), "…and the Mac shows who wrote")
    ok(any(m["to"] == OWNER and "张三" in str(m["content"]) for m in fs.sent[n0:]),
       "…and, since the owner was just talking to the bot, it reaches them here too")
    to_him = lambda: [m for m in fs.sent[n0:] if m["kind"] == "reply" or m["to"] == "oc_p2p_zhang"]   # noqa: E731
    await fs.push(message("还在吗", sender=STRANGER, chat="oc_p2p_zhang"))
    await asyncio.sleep(0.4)
    ok(len(to_him()) == 1, "…'I'll pass it on' said once, not to every message")
    settings.store().set({"feishu.others": "answer"})
    async def polite(ctx, step, last):
        return [finish(reply="你好，我是助手")]
    llm.plan = polite
    await fs.push(message("你是谁", sender=STRANGER, chat="oc_p2p_zhang"))
    await until(lambda: sent_texts(fs)[-1] == "你好，我是助手", 5, "stranger task")
    t = llm.turns[-1]
    ok(set(t["tools"]) <= {"finish", "report"}, "answering a stranger: no tools but finish")
    ok(t["system"] != "SYSTEM-PROMPT" and "不是你的主人" in t["system"], "…a stripped system prompt (no memories)")
    ok("Safari" not in t["context"] and "<untrusted" in t["context"], "…nothing about the Mac in the context, their words untrusted")
    settings.store().set({"feishu.others": "relay"})

    print("groups")
    n0, turns = len(fs.sent), len(llm.turns)
    await fs.push(message("大家好", chat="oc_group", ctype="group"))
    await asyncio.sleep(0.4)
    ok(len(llm.turns) == turns and len(fs.sent) == n0, "a group message without @ the bot is ignored")
    async def grp(ctx, step, last):
        return [finish(reply="收到，周五前给")]
    llm.plan = grp
    gm = "om_grp_1"
    await fs.push(message("@_user_1 周报什么时候给", chat="oc_group", ctype="group", mid=gm,
                          mentions=[{"key": "@_user_1", "id": {"open_id": BOT}, "name": "Genie 助手"}]))
    await until(lambda: len(fs.sent) > n0, 5, "group reply")
    ok(fs.sent[-1]["kind"] == "reply" and fs.sent[-1]["reply_to"] == gm, "in a group the answer quotes the message")
    ok("我」" not in llm.turns[-1]["context"] and "@_user_1" not in llm.turns[-1]["context"] and "周报什么时候给" in llm.turns[-1]["context"],
       "the @bot mention is taken out of the text")

    print("formatting and fallbacks")
    long = "\n".join(f"第 {i} 段：" + "内容" * 200 for i in range(40))
    async def long_answer(ctx, step, last):
        return [finish(reply=long)]
    llm.plan = long_answer
    n0 = len(fs.sent)
    await fs.push(message("写个长的"))
    await until(lambda: len(fs.sent) > n0 + 1, 5, "split")
    await asyncio.sleep(0.3)
    ok(len(fs.sent) - n0 >= 2 and all(len(t) <= 9000 for t in sent_texts(fs)[n0:]), "a long answer is split into several messages")
    fs.reject_post_once = True
    async def md(ctx, step, last):
        return [finish(reply="**加粗**\n- 一\n- 二")]
    llm.plan = md
    n0 = len(fs.sent)
    await fs.push(message("列一下"))
    await until(lambda: len(fs.sent) > n0, 5, "fallback")
    ok(fs.sent[-1]["msg_type"] == "text" and "加粗" in sent_texts(fs)[-1], "a rejected post is resent as plain text")

    print("passing things on while the user is away")
    settings.store().set({"feishu.relay": "away", "feishu.away_minutes": 5})
    bridge.idle = 30
    n0 = len(fs.sent)
    ok(bot.recent_chat() and bot.recent_chat()["chat_id"] == "oc_p2p_owner", "the owner has been talking to the bot just now")
    ok(await bot.relay("Claude Code 做完了「看日志」"), "…so even at the Mac, things to tell them go to Feishu too")
    from genie_core import connectors
    hub = connectors.hub()
    hub.attach(bridge, conductor, front)
    cx = hub.store.create("Cursor", perms={"ask": True, "speak": False})
    _, body = await hub.receive(cx, {"type": "ask", "question": "要合并到 main 吗？", "options": ["合并", "先别"]})
    await until(lambda: card_of(fs.sent[-1]) and "要合并到 main 吗" in sent_texts(fs)[-1], 5, "connector question card")
    m = fs.sent[-1]
    ok(m["to"] == "oc_p2p_owner" and [b["text"]["content"] for b in buttons(card_of(m))] == ["合并", "先别"],
       "a connector's question comes to that chat as a card, its options as buttons")
    btn = buttons(card_of(m))[0]
    click = await fs.push(card_click(btn["value"]))
    await until(lambda: click in fs.responses, 5, "the press is answered with a toast")
    ok(fs.responses[click].get("toast", {}).get("content") == "好：合并", "the press gets a toast right away (in the ack): 好：合并")
    await until(lambda: body["ask_id"] not in hub.asks, 5, "answered by the button")
    reply = [x for x in hub.outbox[cx["id"]] if x.get("type") == "reply"][-1]
    ok(reply["choice"] == "合并" and reply["by"] == "feishu", "pressing 合并 answers it; the connector gets the reply")
    await until(lambda: fs.updates and "已选：合并" in json.dumps(fs.updates[-1][1], ensure_ascii=False), 5, "card greyed")
    ok(True, "…and the card turns into 已选：合并")
    bot._owner_chat = None
    ok(not await bot.relay("Claude Code 做完了「跑测试」"), "at the Mac (idle 30 s) and not on Feishu: nothing goes to Feishu")
    bridge.idle = 600
    ok(await bot.relay("Claude Code 做完了「跑测试」") and sent_texts(fs)[-1] == "Claude Code 做完了「跑测试」", "away (idle 10 min): it goes to Feishu")
    settings.store().set({"feishu.relay": "off"})
    ok(not await bot.relay("x"), "relay off: never")
    settings.store().set({"feishu.relay": "away"})

    print("Claude Code started from Feishu reports back there")
    run = claude.Run(id="cc9", cwd="/tmp/proj", title="跑测试", status="done", turns=[{"result": "全部通过：42 个测试。"}])
    run.reply_to = {"chat_id": "oc_p2p_owner", "chat_type": "p2p", "message_id": "om_x"}
    await claude.runs().on_finished(run, False)
    ok("Claude Code 做完了「跑测试」" in sent_texts(fs)[-1] and "42 个测试" in sent_texts(fs)[-1], "the result goes to the Feishu chat it came from")
    ok(not any(s.startswith("ANNOUNCE Claude Code 做完了「跑测试」") for s in front.said), "…not announced on the Mac")

    print("reconnecting")
    for ws in list(fs.ws_clients):
        await ws.close()
    await until(lambda: bot.conn.state != "online", 3, "noticed")
    await until(lambda: bot.online, 6, "back online")
    ok(True, "after the connection drops it comes back by itself")

    print("brain tools")
    reg = build_registry()
    from genie_core.tasks import Task
    from genie_core.tools import ToolContext, ToolError
    ctx = ToolContext(bridge=bridge, task=Task(id="tx", text=""), conductor=conductor)
    out = await reg.get("feishu_chats").handler(ctx, {})
    ok(any(c["name"] == "产品群" for c in out["chats"]) and out["chats"][0]["to"] == "me", "feishu_chats lists the owner's chat and the groups")
    try:
        await reg.get("feishu_send").handler(ctx, {"to": "产品群", "text": "大家好"})
        ok(False, "sending to a group needs a yes")
    except ToolError as e:
        ok(e.code == "needs_confirmation", "sending to a group needs ask_user(L2) first")
    ctx.task.l2_grants = 1
    await reg.get("feishu_send").handler(ctx, {"to": "产品群", "text": "大家好"})
    ok(fs.sent[-1]["to"] == "oc_group" and sent_texts(fs)[-1] == "大家好", "…and goes out after a yes")
    hist = await reg.get("feishu_history").handler(ctx, {"limit": 5})
    ok("大家好" in hist and "<untrusted" in hist, "feishu_history reads recent messages")

    print("a hand-made bot: manual setup and binding the owner")
    await rpc.dispatch("feishu.unbind", {})
    ok(not bridge.keychain and not bot.app_id and not bot.online, "unbind: secret out of the keychain, bot forgotten, disconnected")
    r = await rpc.dispatch("feishu.manual", {"app_id": APP_ID, "app_secret": "wrong"})
    ok(not r["ok"] and "不对" in r["error"] and not bot.app_id, "a wrong secret is refused before anything is saved")
    r = await rpc.dispatch("feishu.manual", {"app_id": APP_ID, "app_secret": SECRET})
    ok(r["ok"] and bot.app_id == APP_ID and not bot.owner, "manual setup: connected, no owner yet")
    await until(lambda: bot.online, 5, "online")
    n0 = len(fs.sent)
    await fs.push(message("你好", sender=OWNER, chat="oc_p2p_owner"))
    await until(lambda: len(fs.sent) > n0, 5, "pairing reply")
    ok("还没绑定主人" in sent_texts(fs)[-1], "the first person to write is told the Mac will confirm")
    ok(any(m_ == "ui.choices" and p.get("id") == "fs.pair" for m_, p in bridge.fired), "the Mac asks: bind this person?")
    st = await rpc.dispatch("feishu.status", {})
    ok(st["pending"] and st["pending"][0]["open_id"] == OWNER, "…and the settings page lists the request")
    await conductor.on_ui_action({"card": "fs.pair", "action": {"bind": True, "open_id": OWNER}})
    ok(bot.owner == OWNER, "pressing 是我，绑定 on the Mac binds them")
    await until(lambda: "绑定好了" in sent_texts(fs)[-1], 3, "bound message")
    ok(True, "…and they're told on Feishu")
    r = await rpc.dispatch("feishu.test", {})
    ok(r["ok"] and "测试消息" in sent_texts(fs)[-1], "设置 › 发一条试试 reaches the owner")

    print("wrong secret in the keychain")
    await bot.stop()
    bridge.keychain["feishu.app_secret"] = "stale"
    bot._secret = None
    await bot.start()
    await until(lambda: bot.state == "error", 5, "error state")
    ok("不对" in bot.status()["detail"], "a secret that stopped working shows as an error, not endless retries")
    await bot.stop()

    print("a bot that can't hear (no message event subscribed)")
    bot_mod = sys.modules["genie_core.feishu.bot"]   # (genie_core.feishu.bot is also the bot() function)
    bot_mod.EVENT_POLL = 0.2
    bridge.keychain["feishu.app_secret"] = SECRET
    bot._secret = None
    fs.app_mode = "none"
    for x in bot.data.get("log", []):
        x["dir"] = "out"   # as if nothing had ever come in
    await bot.start()
    await until(lambda: bot.online, 5, "online again")
    r = await rpc.dispatch("feishu.check", {})
    ok(not r["ok"] and "收不到" in r["detail"] and r["fix"].endswith("/event"), "check: it sends but can't hear, with a link to the event settings")
    st = await rpc.dispatch("feishu.status", {})
    ok(st["state"] == "deaf" and st["no_events"] and st["event"] == "im.message.receive_v1", "status: deaf, names the event to add")
    ok(feishu.bot().summary()["state"] == "deaf", "the settings page's tab sees it too (core status summary)")
    n0 = len(fs.sent)
    fs.app_mode = "ok"   # the user adds the event and publishes a version
    await until(lambda: not bot.no_events, 3, "noticed the fix")
    await until(lambda: len(fs.sent) > n0, 3, "told in Feishu")
    ok(bot.state == "online" and "现在我能收到" in sent_texts(fs)[-1], "once it's published, Genie notices by itself and says so in Feishu")
    ok(any("飞书那边配好了" in x for x in front.said), "…and on the Mac")
    async def hi(ctx, step, last):
        return [finish(reply="在")]
    llm.plan = hi
    n0 = len(fs.sent)
    await fs.push(message("在吗"))
    await until(lambda: len(fs.sent) > n0, 5, "answered")
    fs.app_mode = "none"
    await bot.check()
    ok(not bot.no_events, "a bot that has heard messages is never called deaf, whatever the version API says")
    await bot.stop()

    if "--real" in sys.argv:
        print("the real Feishu")
        from genie_core.feishu.register import Registration
        reg_ = Registration()
        v = await reg_.begin()
        ok(v["state"] == "waiting" and v["url"].startswith("https://open.feishu.cn/") and v["user_code"], "accounts.feishu.cn starts a registration")
        reg_.cancel()
    print(f"\nfeishu e2e: {len(PASSED)} checks passed")


if __name__ == "__main__":
    asyncio.run(main())
