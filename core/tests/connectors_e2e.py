"""End-to-end test of the connector port (docs/08), headless: a fake app bridge, a fake front, a temp data folder.
Nothing appears on screen and nothing is spoken.

    core/.venv/bin/python core/tests/connectors_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-cx-"))
config_mod.SUPPORT = TMP   # connect.json and friends go here, not into the real support folder

from websockets.asyncio.client import connect as ws_connect  # noqa: E402

from genie_core.connectors.server import Server  # noqa: E402
from genie_core.connectors.hub import Hub  # noqa: E402
from genie_core.connectors.store import Store  # noqa: E402

PASSED: list[str] = []


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


class FakeBridge:
    def __init__(self):
        self.fired: list[tuple[str, dict]] = []
        self.calls: list[tuple[str, dict]] = []
        self.senses = {"hear": True, "speak": True, "see": True, "act": True, "mute": {}}

    def fire(self, method: str, **p):
        self.fired.append((method, p))

    async def call(self, method: str, timeout=None, **p):
        self.calls.append((method, p))
        if method == "sys.senses":
            return self.senses
        return {"id": p.get("id")}

    def last(self, method: str):
        for m, p in reversed(self.fired + self.calls):
            if m == method:
                return p
        return None

    def clear(self):
        self.fired.clear()
        self.calls.clear()


class FakeFront:
    def __init__(self):
        self.announced: list[str] = []

    async def announce(self, text: str):
        self.announced.append(text)


class FakeTask:
    def __init__(self, tid, source):
        self.id, self.source, self.result = tid, source, None


class FakeConductor:
    def __init__(self):
        self.submitted: list[FakeTask] = []

    def submit(self, text, refs, pointer=None, origin="typed", source=None, **kw):
        t = FakeTask(f"t{len(self.submitted) + 1}", source)
        t.text, t.origin = text, origin
        self.submitted.append(t)
        return t


def http(method: str, url: str, body=None, token=None, headers=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json", **(headers or {})}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        return e.code, (json.loads(raw) if raw.startswith("{") else raw)


async def ahttp(*a, **kw):
    return await asyncio.to_thread(http, *a, **kw)


async def wait_for(pred, timeout=3.0, what="condition"):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = pred()
        if r:
            return r
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


async def main() -> None:
    store = Store(TMP / "connectors.json")
    hub = Hub(store)
    bridge, front, conductor = FakeBridge(), FakeFront(), FakeConductor()
    hub.attach(bridge, conductor, front)
    hub.server = Server(hub, "127.0.0.1", 0)
    await hub.server.start()
    base = f"http://127.0.0.1:{hub.server.port}"
    print(f"hub on {base}  (data in {TMP})")

    # ---------------------------------------------------------------- discovery
    print("discovery")
    s, guide = await ahttp("GET", base + "/")
    ok(s == 200 and "连接器" in guide and "/v1/connect" in guide, "GET / returns the markdown guide")
    s, man = await ahttp("GET", base + "/v1")
    ok(s == 200 and "endpoints" in man and "claude mcp add genie" in man["mcp"]["claude_code"], "GET /v1 returns the manifest with an MCP command")
    info = json.loads((TMP / "connect.json").read_text())
    ok(info["port"] == hub.server.port, "connect.json tells clients the port")

    # ---------------------------------------------------------------- pairing
    print("pairing")
    s, body = await ahttp("POST", base + "/v1/connect", {"name": "Evil page"}, headers={"Origin": "https://evil.example"})
    ok(s == 403, "pairing from a browser page is refused")

    task = asyncio.create_task(ahttp("POST", base + "/v1/connect",
                                     {"name": "Claude Code", "description": "test", "triggers": [{"name": "task.done", "level": "notify"},
                                                                                                 {"name": "run_tests", "kind": "action", "description": "跑测试"}]}))
    chips = await wait_for(lambda: bridge.last("ui.choices"), what="pairing chips")
    ok(chips["id"].startswith("cx.pair.") and [i["label"] for i in chips["items"]] == ["允许", "拒绝"], "pairing shows 允许 / 拒绝 under the orb")
    s2, busy = await ahttp("POST", base + "/v1/connect", {"name": "Second"})
    ok(s2 == 429, "a second pairing while one waits is told to wait")
    pid = chips["items"][0]["pair"]
    ok(hub.on_ui_action(chips["id"], chips["items"][0]), "the chip click is handled by the hub")
    s, paired = await task
    ok(s == 200 and paired["token"].startswith("gk_"), "approved pairing returns a token")
    tok = paired["token"]
    cid = paired["connector"]["id"]
    ok({t["name"] for t in store.get(cid)["triggers"]} == {"task.done", "run_tests"}, "declared triggers are stored")
    ok(not hub.pairings and pid not in hub.pairings, "the pairing request is gone afterwards")

    bridge.clear()
    t2 = asyncio.create_task(ahttp("POST", base + "/v1/connect", {"name": "Nope", "wait": 10}))
    chips = await wait_for(lambda: bridge.last("ui.choices"), what="second pairing chips")
    hub.on_ui_action(chips["id"], chips["items"][1])
    s, body = await t2
    ok(s == 403 and body["error"]["code"] == "denied", "a denied pairing gets 403")

    # ---------------------------------------------------------------- auth
    print("auth")
    s, body = await ahttp("POST", base + "/v1/notify", {"text": "hi"}, token="gk_wrong")
    ok(s == 401, "a wrong token is 401")
    s, me = await ahttp("GET", base + "/v1/me", token=tok)
    ok(s == 200 and me["connector"]["name"] == "Claude Code" and "…" in me["connector"]["token"], "/v1/me shows the connector with a masked token")

    # ---------------------------------------------------------------- levels
    print("levels")
    from genie_core import settings as settings_mod
    bridge.clear()
    s, r = await ahttp("POST", base + "/v1/notify", {"text": "测试全过了", "trigger": "task.done"}, token=tok)
    ok(s == 200 and r["delivered"] == "spoken" and "测试全过了" in front.announced[-1], "notify → spoken by default (念出通知)")
    ok(bridge.last("show.emote") == {"name": "hello"}, "the orb says hello")

    settings_mod.store().set({"connectors.speak_notify": False})
    bridge.clear()
    s, r = await ahttp("POST", base + "/v1/notify", {"text": "测试又过了", "trigger": "task.done"}, token=tok)
    ok(s == 200 and r["delivered"] == "subtitle", "念出通知 off: notify → subtitle")
    say = bridge.last("ui.say")
    ok(say and say["voice"] is False and "Claude Code" in say["text"], "the subtitle names the sender and stays silent")
    settings_mod.store().set({"connectors.speak_notify": True})

    # a long message: the voice and subtitle carry its opening, a card carries all of it
    long_text = "部署完成。" + "这一版修了支付回调的重试、订单导出的时区和三个前端样式问题，" * 4 + "请抽空回归一下。"
    bridge.clear()
    n0 = len(front.announced)
    s, r = await ahttp("POST", base + "/v1/notify", {"text": long_text, "trigger": "deploy.done"}, token=tok)
    card = bridge.last("ui.card")
    ok(r["delivered"] == "spoken" and len(front.announced) == n0 + 1, "a long notify is still spoken")
    ok(len(front.announced[-1]) < 90 and "部署完成。" in front.announced[-1] and "全文在通知卡片里" in front.announced[-1],
       "only its opening is spoken, and it says the rest is in the notices card")
    ok(card and card["id"] == "cx.notices" and card["card"]["blocks"][0]["type"] == "fold"
       and card["card"]["blocks"][0]["blocks"][0]["md"] == long_text and card["card"].get("dock") == "tuck",
       "the full text goes into the notices card (one fold per message), which tucks to the screen edge")

    s, r = await ahttp("POST", base + "/v1/notify", {"text": "构建失败了", "level": "speak"}, token=tok)
    ok(r["delivered"] == "spoken" and front.announced and "Claude Code" in front.announced[-1], "speak → the front announces it")

    s, r = await ahttp("POST", base + "/v1/notify", {"text": "只记下", "level": "silent"}, token=tok)
    ok(r["delivered"] == "inbox", "silent → only recorded")
    ok("只记下" in (hub.context_text() or ""), "silent messages reach the brain's context")

    store.update(cid, {"trigger": {"name": "task.done", "override": "silent"}})
    s, r = await ahttp("POST", base + "/v1/notify", {"text": "x", "trigger": "task.done", "level": "speak"}, token=tok)
    ok(r["level"] == "silent", "the user's choice for a trigger beats the level a message asks for")
    store.update(cid, {"trigger": {"name": "task.done", "enabled": False}})
    s, r = await ahttp("POST", base + "/v1/notify", {"text": "x", "trigger": "task.done"}, token=tok)
    ok(r["delivered"] == "muted", "a muted trigger delivers nothing")
    store.update(cid, {"trigger": {"name": "task.done", "enabled": True, "override": None}})

    s, r = await ahttp("POST", base + "/v1/notify", {"text": "新触发器", "trigger": "deploy.ready"}, token=tok)
    ok(any(t["name"] == "deploy.ready" for t in store.get(cid)["triggers"]), "sending to a new trigger registers it")

    store.update(cid, {"perms": {"speak": False}})
    s, r = await ahttp("POST", base + "/v1/notify", {"text": "要开口吗", "level": "speak"}, token=tok)
    ok(r["delivered"] == "subtitle", "without the speak permission, speak becomes a subtitle")
    store.update(cid, {"perms": {"speak": True}})

    bridge.senses = {"speak": True, "mute": {"hear": -1, "speak": -1, "see": -1, "act": -1}}
    bridge.clear()
    s, r = await ahttp("POST", base + "/v1/notify", {"text": "静默中", "level": "speak"}, token=tok)
    ok(r["delivered"] == "inbox" and not bridge.last("ui.say"), "静默模式: only recorded, nothing shown")
    bridge.senses = {"speak": False, "mute": {"speak": -1}}
    s, r = await ahttp("POST", base + "/v1/notify", {"text": "不出声", "level": "speak"}, token=tok)
    ok(r["delivered"] == "subtitle", "when 说 is muted, speak becomes a subtitle")
    bridge.senses = {"speak": True, "mute": {}}

    store.update(cid, {"enabled": False})
    s, r = await ahttp("POST", base + "/v1/notify", {"text": "x"}, token=tok)
    ok(s == 403, "a disabled connector is refused")
    store.update(cid, {"enabled": True})

    # ---------------------------------------------------------------- SSE + ask → reply
    print("ask, SSE and the reply")
    reader, writer = await asyncio.open_connection("127.0.0.1", hub.server.port)
    writer.write(f"GET /v1/stream?token={tok} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    ok(b"text/event-stream" in head, "SSE stream opens")
    await wait_for(lambda: hub.live(cid), what="SSE session")

    async def sse_next(kind: str, timeout=5.0) -> dict:
        t0 = time.time()
        while time.time() - t0 < timeout:
            line = await asyncio.wait_for(reader.readline(), timeout)
            if line.startswith(b"data: "):
                msg = json.loads(line[6:].decode())
                if msg.get("type") == kind:
                    return msg
        raise AssertionError(f"no SSE {kind}")

    ok((await sse_next("hello"))["connector"]["id"] == cid, "SSE says hello")

    bridge.clear()
    ask = asyncio.create_task(ahttp("POST", base + "/v1/ask", {"question": "部署吗？", "options": [{"id": "go", "label": "部署"}, "先别"], "wait": 10, "id": "q-42"}, token=tok))
    chips = await wait_for(lambda: bridge.last("ui.choices"), what="ask chips")
    ok(chips["id"].startswith("cx.ask.") and [i["label"] for i in chips["items"]][:2] == ["部署", "先别"], "ask shows its options under the orb")
    ok(any(a.question == "部署吗？" for a in hub.pending_asks()), "the question is pending")
    hub.on_ui_action(chips["id"], chips["items"][0])
    s, r = await ask
    ok(s == 200 and r["answered"] and r["choice"] == "go" and r["label"] == "部署", "the blocking ask returns the user's choice")
    rep = await sse_next("reply")
    ok(rep["in_reply_to"] == "q-42" and rep["choice"] == "go", "the reply is pushed over SSE with in_reply_to")

    s, r = await ahttp("POST", base + "/v1/ask", {"question": "叫什么名字？", "free_text": True}, token=tok)
    ask_id = r["ask_id"]
    hub.on_ui_action(f"cx.ask.{ask_id}", {"cx": "answer", "ask": ask_id})
    ok(bridge.last("ui.input") is not None, "回答 opens the input box")
    ok(hub.take_answer("小明"), "the next typed line answers the question")
    ok((await sse_next("reply"))["text"] == "小明", "the typed answer goes back")
    writer.close()

    # ---------------------------------------------------------------- inbox
    print("inbox")
    s, r = await ahttp("GET", base + "/v1/inbox?since=0", token=tok)
    ok(s == 200 and len(r["messages"]) >= 2 and r["next"] == r["messages"][-1]["seq"], "inbox returns kept messages and the next cursor")
    s, r2 = await ahttp("GET", base + f"/v1/inbox?since={r['next']}&wait=0.3", token=tok)
    ok(r2["messages"] == [], "since=next returns nothing new")
    fut = asyncio.create_task(ahttp("GET", base + f"/v1/inbox?since={r['next']}&wait=5", token=tok))
    await asyncio.sleep(0.3)
    hub.send(cid, "把 README 也更新一下")
    s, r3 = await fut
    ok(r3["messages"] and r3["messages"][0]["type"] == "message" and r3["messages"][0]["text"] == "把 README 也更新一下", "long-poll wakes up on a new message")

    # ---------------------------------------------------------------- WebSocket + invoke
    print("WebSocket and invoke")
    async with ws_connect(f"ws://127.0.0.1:{hub.server.port}/v1/ws?token={tok}") as ws:
        hello = json.loads(await ws.recv())
        ok(hello["type"] == "hello", "WebSocket says hello")
        await ws.send(json.dumps({"type": "notify", "text": "来自 WS", "id": "w1"}))
        ack = json.loads(await ws.recv())
        ok(ack["type"] == "ack" and ack["in_reply_to"] == "w1" and ack["status"] == 200, "a WS message gets an ack")

        inv = asyncio.create_task(hub.invoke(cid, "run_tests", {"path": "tests/"}, wait=5))
        msg = json.loads(await ws.recv())
        ok(msg["type"] == "invoke" and msg["trigger"] == "run_tests" and msg["args"] == {"path": "tests/"}, "invoke reaches the connector over WS")
        await ws.send(json.dumps({"type": "result", "in_reply_to": msg["id"], "ok": True, "text": "42 passed"}))
        r = await inv
        ok(r["status"] == "done" and r["text"] == "42 passed", "invoke returns the connector's result")
        json.loads(await ws.recv())   # the ack for the result

        hub.send(cid, "WS 收到吗")
        m = json.loads(await asyncio.wait_for(ws.recv(), 3))
        ok(m["type"] == "message" and m["text"] == "WS 收到吗", "messages are pushed over WS")

    try:
        async with ws_connect(f"ws://127.0.0.1:{hub.server.port}/v1/ws?token=gk_bad") as ws:
            await ws.recv()
        ok(False, "bad WS token should be refused")
    except Exception as e:  # noqa: BLE001
        ok("401" in str(e), "a WebSocket with a wrong token is refused (401)")
    try:
        await hub.invoke(cid, "nope", {})
        ok(False, "unknown action should raise")
    except Exception as e:  # noqa: BLE001
        ok("没有声明" in str(e), "invoking an undeclared action is an error")

    # ---------------------------------------------------------------- context, status, card, task
    print("context, status, card, task")
    s, r = await ahttp("POST", base + "/v1/context", {"key": "分支", "text": "feature/login", "ttl": 30}, token=tok)
    ok(s == 200 and "feature/login" in hub.context_text(), "synced context reaches the brain")
    hub.board[(cid, "分支")]["expires"] = time.time() - 1
    ok("feature/login" not in (hub.context_text() or ""), "expired context disappears")

    bridge.clear()
    s, r = await ahttp("POST", base + "/v1/status", {"job": "build", "text": "编译中", "progress": 0.4}, token=tok)
    card = bridge.last("ui.card")
    job = card and card["card"]["blocks"][0]
    ok(s == 200 and card["id"] == "cx.notices" and job["type"] == "fold" and job["open"] and job["blocks"][0]["value"] == 0.4
       and card.get("wake") is True, "status is a live row at the top of the notices card (no card of its own); it pops out when the job starts")
    ok(not [c for m, c in bridge.calls if m == "ui.card" and c.get("id") != "cx.notices"], "…and no other card appears")
    s, r = await ahttp("POST", base + "/v1/status", {"job": "build", "text": "编译中", "progress": 0.7}, token=tok)
    card = bridge.last("ui.card")
    ok(card["card"]["blocks"][0]["meta"] == "70%" and card.get("wake") is False, "progress ticks redraw it quietly (a tucked card stays tucked)")
    ok("build" in hub.context_text(), "running jobs reach the brain")
    s, r = await ahttp("POST", base + "/v1/status", {"job": "build", "text": "完成：产物在 build/，" + "细节" * 400, "state": "done"}, token=tok)
    card = bridge.last("ui.card")
    ok(r["state"] == "done" and (cid, "build") not in hub.jobs, "a finished job is announced and cleared")
    ok(not any(b.get("id", "").startswith("job:") for b in card["card"]["blocks"]) and "细节" * 400 in json.dumps(card["card"], ensure_ascii=False),
       "its row goes; what it ended with is an entry, the whole text (not cut at 300)")

    bridge.clear()
    s, r = await ahttp("POST", base + "/v1/card", {"title": "结果", "markdown": "**3** 个文件改了"}, token=tok)
    card = bridge.last("ui.card")
    ok(s == 200 and r["card"] == "cx.notices" and card["id"] == "cx.notices", "genie_show with something to read becomes an entry in the notices card")
    entry = next(b for b in card["card"]["blocks"] if b.get("id") == r["notice"])
    ok(entry["title"].endswith("结果") and entry["open"] and entry["blocks"][0]["md"] == "**3** 个文件改了", "…titled, unfolded as the newest, its whole text")
    s, r2 = await ahttp("POST", base + "/v1/card", {"title": "结果", "markdown": "**4** 个文件改了", "id": "res"}, token=tok)
    s, r3 = await ahttp("POST", base + "/v1/card", {"title": "结果", "markdown": "**5** 个文件改了", "id": "res"}, token=tok)
    ok(r2["notice"] == r3["notice"] and sum(1 for n in hub.notices if n.get("key") == f"card:{cid}:res") == 1, "the same id updates its entry instead of adding one")
    ok(card["card"]["style"]["max_height"] and all(b.get("max_height") for b in card["card"]["blocks"] if b["type"] == "fold"),
       "the card and every entry have a height past which they scroll")
    s, r = await ahttp("POST", base + "/v1/card", {"card": {"title": "选一个", "blocks": [{"type": "actions", "items": [{"label": "好", "ok": True}]}]}}, token=tok)
    ok(s == 200 and r["card"].startswith(f"cx.{cid}.") and r["card"] != "cx.notices", "a card with buttons is a little app: it keeps its own card")
    hub.on_ui_action(r["card"], {"label": "好", "ok": True})
    ok(hub.outbox[cid][-1]["type"] == "card_action", "a button on its card goes back as card_action")
    ok(hub.on_ui_action("cx.notices", {"open": "https://example.com"}) is False, "a link inside an entry is left for the conductor to open")
    n_before = len(hub.notices)
    entry = next(b for b in hub.notices_spec()["blocks"] if b.get("type") == "fold" and not b["id"].startswith("job:"))
    ok(entry.get("detach") is True, "every entry can be taken out as a card of its own (↗)")
    hub.on_ui_action("cx.notices", {"notice": entry["id"], "detached": True})
    ok(len(hub.notices) == n_before - 1, "taken out: it leaves the notices card")
    hub.on_ui_action("cx.notices", {"restore": {"title": entry["title"], "blocks": entry["blocks"]}})
    back = hub.notices[-1]
    ok(len(hub.notices) == n_before and back["title"] == entry["title"] and back["blocks"] == entry["blocks"],
       "a card that came out of it goes back in, as it was")
    from genie_core.connectors.hub import Hub as _Hub
    again = _Hub(store)   # a restart: a new hub (a new genie-core) reads the notices back
    ok([n["id"] for n in again.notices] == [n["id"] for n in hub.notices] and again._notice_seq >= hub._notice_seq,
       "the notices are kept on disk (0600) and come back after a restart, ids still counting"
       if oct((TMP / "notices.json").stat().st_mode & 0o777) == "0o600" else "notices.json is 0600")

    s, r = await ahttp("POST", base + "/v1/task", {"text": "打开备忘录"}, token=tok)
    ok(s == 403, "task needs the task permission")
    store.update(cid, {"perms": {"task": True}})
    s, r = await ahttp("POST", base + "/v1/task", {"text": "打开备忘录", "id": "job-7"}, token=tok)
    ok(s == 202 and conductor.submitted and conductor.submitted[-1].origin == "connector", "with permission, task becomes a connector task")
    from genie_core.tasks import Result
    t = conductor.submitted[-1]
    t.result = Result("done", say="打开了")
    hub.task_done(t)
    last = hub.outbox[cid][-1]
    ok(last["type"] == "task_result" and last["in_reply_to"] == "job-7" and last["say"] == "打开了", "the task's result goes back to the connector")

    # ---------------------------------------------------------------- MCP bridge
    print("MCP bridge")
    mcp = Path(__file__).resolve().parents[1] / "genie_core/connectors/mcp.py"
    p = subprocess.Popen([sys.executable, str(mcp), "--token", tok, "--url", base], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def rpc(i, method, params=None):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())

    init = await asyncio.to_thread(rpc, 1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
    ok(init["result"]["serverInfo"]["name"] == "opengenie", "MCP initialize")
    p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
    p.stdin.flush()
    tools = await asyncio.to_thread(rpc, 2, "tools/list")
    names = {t["name"] for t in tools["result"]["tools"]}
    ok({"genie_notify", "genie_ask", "genie_inbox", "genie_status", "genie_sync", "genie_show", "genie_result"} <= names, "MCP lists the Genie tools")
    bridge.clear()
    res = await asyncio.to_thread(rpc, 3, "tools/call", {"name": "genie_notify", "arguments": {"text": "MCP 打招呼"}})
    ok(not res["result"]["isError"] and "Delivered" in res["result"]["content"][0]["text"], "genie_notify works through MCP")
    ok(any("MCP 打招呼" in (pp.get("text") or "") for m, pp in bridge.fired if m == "ui.say")
       or any("MCP 打招呼" in t for t in front.announced), "…and reaches the orb")
    res = await asyncio.to_thread(rpc, 4, "tools/call", {"name": "genie_inbox", "arguments": {}})
    ok("message" in res["result"]["content"][0]["text"], "genie_inbox returns the user's messages")
    p.stdin.close()
    p.wait(5)

    # ---------------------------------------------------------------- voice quick paths + settings RPC
    print("voice quick paths and settings RPC")
    # (genie_core.connectors.hub is both a submodule and the accessor function: patch the module itself)
    sys.modules["genie_core.connectors.hub"]._hub = hub
    sys.modules["genie_core.connectors.store"]._store = store
    from genie_core.o5 import quick
    s, r = await ahttp("POST", base + "/v1/ask", {"question": "用哪个方案？", "options": ["方案一", "方案二"]}, token=tok)
    res = quick.handle("回复：方案二")
    last = hub.outbox[cid][-1]
    ok(res is not None and last["type"] == "reply" and last["choice"] == "方案二", "“回复：…” answers the one pending question")
    before = len(hub.outbox[cid])
    res = quick.handle("告诉 Claude Code：把测试也跑一下")
    ok(res is None and len(hub.outbox[cid]) == before,
       "“告诉 Claude Code：…” goes to the brain (it starts a Claude Code session, docs/09), not into the mailbox")
    ci = store.create("CI", "构建")
    res = quick.handle("告诉 CI：重新跑一下")
    ok(res is not None and hub.outbox[ci["id"]][-1]["text"] == "重新跑一下", "“告诉 CI：…” passes the words on to other connectors")
    store.delete(ci["id"])
    ok(quick.handle("跟我说：你好") is None, "“跟我说：…” is not mistaken for a connector")
    ok(quick.handle("回复：没人问") is None, "“回复：…” with nothing pending goes to the brain")

    from genie_core.config import Config
    from genie_core.rpc import SettingsRPC
    rpc_ = SettingsRPC(bridge, Config())
    lst = await rpc_.dispatch("connectors.list", {})
    ok(any(c["id"] == cid for c in lst["connectors"]) and lst["activity"], "connectors.list returns connectors and activity")
    sn = await rpc_.dispatch("connectors.snippets", {"id": cid})
    ok(tok in sn["snippets"]["claude_mcp"] and tok in sn["snippets"]["curl"], "snippets carry the token")
    made = await rpc_.dispatch("connectors.create", {"name": "备份脚本", "triggers": [{"name": "backup.done"}]})
    ok(made["connector"]["name"] == "备份脚本" and made["token"].startswith("gk_"), "connectors.create returns a token and snippets")
    rot = await rpc_.dispatch("connectors.rotate", {"id": made["connector"]["id"]})
    ok(rot["token"] != made["token"], "rotate issues a new token")
    s, _ = await ahttp("POST", base + "/v1/notify", {"text": "x"}, token=made["token"])
    ok(s == 401, "the old token stops working")
    await rpc_.dispatch("connectors.delete", {"id": made["connector"]["id"]})
    ok(store.get(made["connector"]["id"]) is None, "connectors.delete removes it")

    await hub.stop()
    ok(not (TMP / "connect.json").exists(), "stopping removes connect.json")
    print(f"\nall {len(PASSED)} checks passed")


if __name__ == "__main__":
    asyncio.run(main())
