"""Live cards (docs/02 §7.11–7.13), headless: card status back to the AI, quiet updates, the card guide, and card
services (approval, running, health, crashes, idle stop, updates, cleanup). The app is a fake bridge; services are real
little Python servers in a temp folder.

    core/.venv/bin/python core/tests/card_live_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-live-"))
config_mod.SUPPORT = TMP

from genie_core import services as svc_mod, settings  # noqa: E402
import genie_core.connectors  # noqa: E402,F401
from genie_core.connectors.server import Server  # noqa: E402

hub_mod = sys.modules["genie_core.connectors.hub"]      # the package re-exports hub() / store() under these names
store_mod = sys.modules["genie_core.connectors.store"]

PASSED: list[str] = []


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


async def until(pred, timeout: float = 10.0, what: str = "") -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out: {what}")


SERVER_PY = r'''
import http.server, json, os, sys
n = 0
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): print("req", self.path, flush=True)
    def _send(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path == "/health": return self._send(200, {"ok": True})
        if self.path == "/count": return self._send(200, {"n": n, "version": VERSION})
        if self.path == "/die": print("dying on purpose", flush=True); os._exit(3)
        self._send(404, {})
    def do_POST(self):
        global n
        if self.path == "/hit": n += 1; return self._send(200, {"n": n})
        self._send(404, {})
VERSION = 1
print("serving on", os.environ["HOST"], os.environ["PORT"], flush=True)
http.server.ThreadingHTTPServer((os.environ["HOST"], int(os.environ["PORT"])), H).serve_forever()
'''


def get(url: str, method: str = "GET") -> tuple[int, dict]:
    req = urllib.request.Request(url, method=method, data=b"" if method == "POST" else None)
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except (urllib.error.URLError, OSError):
        return 0, {}


class FakeBridge:
    """The app: records cards and chips; answers ui.card_health from `health`; lets the test press chips."""
    def __init__(self):
        self.calls: list[tuple] = []
        self.fired: list[tuple] = []
        self.health: dict[str, dict] = {}
        self.connected = asyncio.Event()
        self.connected.set()

    def fire(self, method, **p):
        self.fired.append((method, p))

    async def call(self, method, timeout=None, **p):
        self.calls.append((method, p))
        if method == "ui.card_health":
            return {"id": p["id"], "shown": True, "state": "shown", "size": {"w": 380, "h": 220},
                    "health": self.health.get(p["id"], {}), **({"snapshot": "iVBORw0KGgo="} if p.get("snapshot") else {})}
        if method == "sys.senses":
            return {"speak": True, "mute": {}}
        return {}

    def last(self, method):
        return next((p for m, p in reversed(self.calls + self.fired) if m == method), None)


async def http(method: str, url: str, body: dict | None = None, token: str = "") -> tuple[int, dict]:
    def go():
        req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw.decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")
    return await asyncio.to_thread(go)


async def main() -> None:
    settings.use_dir(TMP)
    store = store_mod.Store(TMP / "connectors.json")
    store_mod._store = store
    hub = hub_mod.Hub(store)
    hub_mod._hub = hub
    br = FakeBridge()
    hub.attach(br, None, None)
    hub.server = Server(hub, "127.0.0.1", 0)
    await hub.server.start()
    base = f"http://127.0.0.1:{hub.server.port}"
    c = store.create("Claude Code", "test", "#FFB48A")
    tok = c["token"]
    svc = svc_mod.manager()
    svc.approver = hub.approve_service

    print("a card of its own is checked after it is shown")
    br.health["cx.%s.dash" % c["id"]] = {"errors": [{"where": "canvas", "msg": "ReferenceError: chart is not defined (line 12)"},
                                                     {"where": "fetch", "msg": "GET http://127.0.0.1:9 → Could not connect to the server.", "n": 4}],
                                          "fetch": {"ok": 0, "fail": 4}, "sources": {"s": {"ok": False, "error": "HTTP 500"}}}
    spec = {"kind": "panel", "title": "看板", "sources": {"s": {"url": "http://127.0.0.1:9/x", "every": 5}},
            "blocks": [{"type": "metric", "label": "数", "value": "{{s.n}}"}]}
    s, r = await http("POST", base + "/v1/card", {"card": spec, "id": "dash", "check_after": 0.5}, tok)
    ok(s == 200 and r["card"] == f"cx.{c['id']}.dash" and not r["updated"], "a card with sources is a card of its own, under the id it was given")
    first = br.last("ui.card")
    ok(first["wake"] is True and first["card"]["sources"]["s"]["every"] == 5, "…shown (and popped out) the first time, sources and all")
    st = r["status"]
    ok(len(st["problems"]) == 2 and "ReferenceError" in st["problems"][0] and "×4" in st["problems"][1],
       "the answer lists what went wrong inside it (script error, failed requests ×4)")
    ok("数据源 s ✗ HTTP 500" in st["summary"], "…and which source is failing")
    s, r = await http("POST", base + "/v1/card", {"card": spec, "id": "dash", "check": False}, tok)
    ok(r["updated"] and br.last("ui.card")["wake"] is False, "the same id again updates it in place, without popping it out")
    s, r = await http("POST", base + "/v1/card", {"card": spec, "id": "dash", "check": False, "alert": True}, tok)
    ok(br.last("ui.card")["wake"] is True, "…alert: true pops it out again")
    s, r = await http("POST", base + "/v1/card_status", {"id": "dash", "snapshot": True}, tok)
    ok(s == 200 and r["snapshot"] and r["problems"], "genie_card_status: its state, problems and a picture")
    other = store.create("Cursor", "x", "#5EE6C8")
    s, r = await http("POST", base + "/v1/card_status", {"id": f"cx.{c['id']}.dash"}, other["token"])
    ok(br.last("ui.card_health")["id"].startswith(f"cx.{other['id']}."), "a connector can only look at its own cards")

    print("plain reading goes into 通知, and updates there are quiet too")
    s, r = await http("POST", base + "/v1/card", {"title": "构建", "markdown": "第 1 次", "id": "build"}, tok)
    ok(r["card"] == "cx.notices" and br.last("ui.card")["wake"] is True, "a new entry pops the notices card out")
    s, r = await http("POST", base + "/v1/card", {"title": "构建", "markdown": "第 2 次", "id": "build"}, tok)
    ok(r["updated"] and br.last("ui.card")["wake"] is False and sum(1 for n in hub.notices if n.get("key") == f"card:{c['id']}:build") == 1,
       "updating that entry doesn't pop it, and it stays one entry")

    print("the card guide")
    s, g = await http("GET", base + "/v1/cards")
    ok(s == 200 and "sources" in g and "svc://" in g and "Genie.store" in g and "genie_card_status" in g, "GET /v1/cards: the full guide")

    print("a card service: approval")
    files = {"server.py": SERVER_PY}
    pending = asyncio.create_task(http("POST", base + "/v1/service", {"action": "create", "name": "counter", "title": "访问计数",
                                                                      "files": files, "cmd": f"{sys.executable} server.py", "health": "/health"}, tok))
    await until(lambda: any(m == "ui.choices" and "运行服务「访问计数」" in (p.get("prompt") or "") for m, p in br.calls), what="the approval question")
    chip = next(p for m, p in reversed(br.calls) if m == "ui.choices")
    review = next(p for m, p in reversed(br.calls) if m == "ui.card" and p["id"] == "cx.svc-review.counter")
    codes = [b for b in review["card"]["blocks"] if b["type"] == "code"]
    ok(codes and "ThreadingHTTPServer" in codes[0]["text"], "the user sees the command and the code before anything runs")
    ok(svc.status("counter")["state"] == "waiting_approval" and not svc.ports(), "nothing runs, and no card can reach it, until approved")
    yes = next(i for i in review["card"]["blocks"][-1]["items"] if i["label"] == "允许")
    ok(hub.on_ui_action("cx.svc-review.counter", yes), "允许 on the review card answers it")
    s, r = await pending
    ok(s == 200 and r["state"] == "running" and r["port"], f"approved → it runs, on port {r.get('port')}")
    ok(("ui.card_close", {"id": "cx.svc-review.counter"}) in br.fired and ("ui.choices_clear", {"id": chip["id"]}) in br.fired,
       "the review card and the chips go away")
    port = r["port"]
    ok(get(f"http://127.0.0.1:{port}/count")[1].get("n") == 0, "it answers on 127.0.0.1:PORT")
    ok(svc.ports() == {"counter": f"http://127.0.0.1:{port}"}, "svc://counter now points there")
    ok(oct((TMP / "services/services.json").stat().st_mode & 0o777) == "0o600" and oct((TMP / "services").stat().st_mode & 0o777) == "0o700",
       "the registry is private (0600, folder 0700)")
    ok("serving on 127.0.0.1" in svc.logs("counter"), "its output goes to its log")

    print("crashes, restarts, logs")
    get(f"http://127.0.0.1:{port}/hit", "POST")
    get(f"http://127.0.0.1:{port}/die")
    await until(lambda: svc.procs["counter"].restarts >= 1 and get(f"http://127.0.0.1:{port}/health")[0] == 200, 15, "restarted")
    ok(get(f"http://127.0.0.1:{port}/count")[1].get("n") == 0 and "dying on purpose" in svc.logs("counter"),
       "a crash restarts it (fresh process), and the log shows why it died")
    s, r = await http("POST", base + "/v1/service", {"action": "logs", "name": "counter", "lines": 5}, tok)
    ok(s == 200 and "req" in r["logs"], "genie_service logs: the tail of its log, for debugging")

    print("which services the cards on screen use")
    settings.store().set({"services.idle_stop": 1})
    await svc.set_used(["counter"])
    ok(svc.status("counter")["used"], "the app says a card uses it")
    await svc.set_used([])
    ok("counter" in svc._idle, "no card uses it any more: it is scheduled to stop after services.idle_stop")
    svc._idle.pop("counter").cancel()
    await svc._idle_stop("counter")
    ok(svc.status("counter")["state"] == "stopped" and get(f"http://127.0.0.1:{port}/health")[0] == 0, "…and then it stops")
    await svc.set_used(["counter"])
    await until(lambda: get(f"http://127.0.0.1:{port}/health")[0] == 200, 15, "started again")
    ok(svc.status("counter")["state"] == "running", "a card using it again starts it again (no new question: same code)")

    print("changing the code asks again — the approved version keeps running meanwhile")
    def review_card():
        return next(p for m, p in reversed(br.calls) if m == "ui.card" and p["id"] == "cx.svc-review.counter")
    mark = len(br.calls)
    v2 = SERVER_PY.replace("VERSION = 1", "VERSION = 2")
    pending = asyncio.create_task(http("POST", base + "/v1/service", {"action": "update", "name": "counter", "files": {"server.py": v2}}, tok))
    await until(lambda: any(m == "ui.card" and p["id"] == "cx.svc-review.counter" for m, p in br.calls[mark:]), what="asked again")
    st = svc.status("counter")
    ok(st["state"] == "running" and st.get("update") == "waiting_approval" and get(f"http://127.0.0.1:{port}/count")[1].get("version") == 1,
       "while the user looks at the change, the old version keeps running (cards keep working)")
    ok("counter" in svc.ports(), "…and cards can still reach it")
    rv = review_card()
    diffs = [b for b in rv["card"]["blocks"] if b["type"] == "diff"]
    ok(rv["card"]["title"].startswith("更新服务") and diffs and "-VERSION = 1" in diffs[0]["text"] and "+VERSION = 2" in diffs[0]["text"],
       "the user sees what changed (a diff), not the whole file again")
    ok((TMP / "services/counter/server.py").read_text().count("VERSION = 1") == 1, "the new code waits next to the old one, not over it")
    hub.on_ui_action("cx.svc-review.counter", next(i for i in rv["card"]["blocks"][-1]["items"] if i["label"] == "不允许"))
    s, r = await pending
    ok(r["state"] == "running" and "没有允许新版本" in r["note"] and get(f"http://127.0.0.1:{port}/count")[1].get("version") == 1,
       "不允许: the new code is dropped, the old version still runs")
    ok(not svc.has_next("counter") and not (TMP / "services/counter/.next").exists(), "…and nothing of it is left waiting")

    print("an answer that takes longer than the AI waits")
    svc_mod.APPROVAL_WAIT = 1.0
    mark = len(br.calls)
    s, r = await http("POST", base + "/v1/service", {"action": "update", "name": "counter", "files": {"server.py": v2}}, tok)
    ok(s == 200 and r.get("update") == "waiting_approval" and "还没回答" in r["note"] and r["state"] == "running",
       "the call answers after APPROVAL_WAIT: still asking, the old version runs")
    rv = review_card()
    mark2 = len(br.calls)
    v3 = SERVER_PY.replace("VERSION = 1", "VERSION = 3")
    s, r = await http("POST", base + "/v1/service", {"action": "update", "name": "counter", "files": {"server.py": v3}}, tok)
    old_chip = next(p for m, p in br.calls[mark:mark2] if m == "ui.choices")
    ok(("ui.choices_clear", {"id": old_chip["id"]}) in br.fired, "newer code replaces the open question (its chips go away)")
    rv = review_card()
    ok("+VERSION = 3" in next(b for b in rv["card"]["blocks"] if b["type"] == "diff")["text"], "…and the user is asked about the newest code")
    ok(not hub.on_ui_action("cx.svc-review.counter", {"cx": "reply", "ask": old_chip["id"].split("cx.ask.")[-1], "choice": "yes"})
       or get(f"http://127.0.0.1:{port}/count")[1].get("version") == 1, "a yes on the replaced question changes nothing")
    hub.on_ui_action("cx.svc-review.counter", next(i for i in rv["card"]["blocks"][-1]["items"] if i["label"] == "允许"))
    await until(lambda: get(f"http://127.0.0.1:{port}/count")[1].get("version") == 3 and svc.status("counter")["state"] == "running", 15,
                "the approved version runs")
    ok(not svc.has_next("counter") and svc.status("counter")["state"] == "running" and "counter" in svc.ports(),
       "允许 later (the AI stopped waiting): the new version replaces the old one by itself")
    svc_mod.APPROVAL_WAIT = 90.0

    print("brain side, and coming back")
    pid = svc.procs["counter"].proc.pid
    again = svc_mod.Services(TMP / "services")   # genie-core died and came back: its registry, and the leftover process
    ok(again.entries["counter"]["approved"] and again.entries["counter"]["port"] == port and not again.needs_approval("counter"),
       "a new genie-core reads the registry (port, approval) back")
    await asyncio.sleep(0.5)
    ok(subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode != 0, "…and stops the copy the old one left running")
    svc.procs["counter"].stopping = True

    print("a card that uses a stopped service brings it up before its first look")
    await svc.stop("counter")
    ok(get(f"http://127.0.0.1:{port}/health")[0] == 0, "(stopped)")
    dash = {"kind": "panel", "title": "访问", "services": ["counter"], "sources": {"c": {"url": "svc://counter/count", "every": 30}},
            "blocks": [{"type": "metric", "label": "n", "value": "{{c.n}}"}]}
    s, r = await http("POST", base + "/v1/card", {"card": dash, "id": "visits", "check_after": 0.5}, tok)
    ok(s == 200 and get(f"http://127.0.0.1:{port}/health")[0] == 200, "genie_show starts the services the card lists before showing it")
    s, r = await http("POST", base + "/v1/card", {"card": {**dash, "services": ["nope"]}, "id": "visits2", "check_after": 0.5}, tok)
    ok(any("服务「nope」不存在" in x for x in r["status"]["problems"]), "a service that doesn't exist is reported to the AI")
    s, r = await http("POST", base + "/v1/card", {"card": {"title": "看板", "dock": "stay", "blocks": [{"type": "metric", "label": "x", "value": 1}]}, "id": "st", "check": False}, tok)
    ok(r["card"] == f"cx.{c['id']}.st", "dock: stay makes a static card a card of its own (not a 通知 entry)")
    s, r = await http("POST", base + "/v1/card", {"card": {"title": "只读", "blocks": [{"type": "metric", "label": "x", "value": 1}]}, "id": "ro"}, tok)
    ok(r["card"] == "cx.notices" and "standalone" in r["note"], "a static card goes into 通知, and the answer says how to get a card of its own")

    print("cleaning up")
    s, r = await http("POST", base + "/v1/service", {"action": "delete", "name": "counter"}, tok)
    ok(r["state"] == "deleted" and not (TMP / "services/counter").exists() and "counter" not in svc.entries, "delete: stopped, its folder and entry gone")
    s, r = await http("POST", base + "/v1/service", {"action": "create", "name": "../evil", "cmd": "x"}, tok)
    ok(s == 400, "a bad name is refused")
    s, r = await http("POST", base + "/v1/service", {"action": "create", "name": "evil", "cmd": "x", "files": {"../../x": "y"}}, tok)
    ok(s == 400 and "路径" in r["error"]["message"], "a file outside its folder is refused")

    print("the MCP side")
    mcp = Path(__file__).resolve().parents[1] / "genie_core/connectors/mcp.py"
    p = subprocess.Popen([sys.executable, str(mcp), "--token", tok, "--url", base], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def rpc(i, method, params=None):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())
    await asyncio.to_thread(rpc, 1, "initialize", {"protocolVersion": "2025-06-18"})
    tools = {t["name"]: t for t in (await asyncio.to_thread(rpc, 2, "tools/list"))["result"]["tools"]}
    ok({"genie_card_status", "genie_card_help", "genie_service"} <= set(tools) and "id" in tools["genie_show"]["inputSchema"]["properties"],
       "MCP: genie_show takes an id; genie_card_status / genie_card_help / genie_service are there")
    ok("sources" in tools["genie_show"]["description"] and "svc://" in tools["genie_show"]["description"], "…and genie_show explains live cards")
    res = (await asyncio.to_thread(rpc, 3, "tools/call", {"name": "genie_show", "arguments": {"card": spec, "id": "dash"}}))["result"]
    text = res["content"][0]["text"]
    ok("Updated card id=dash" in text and "ReferenceError" in text and "fix and send the same id again" in text,
       "genie_show answers with the problems found inside the card")
    res = (await asyncio.to_thread(rpc, 4, "tools/call", {"name": "genie_card_status", "arguments": {"id": "dash", "snapshot": True}}))["result"]
    ok(res["content"][1]["type"] == "image" and res["content"][1]["mimeType"] == "image/png", "genie_card_status hands over the picture as an image")
    res = (await asyncio.to_thread(rpc, 5, "tools/call", {"name": "genie_card_help", "arguments": {}}))["result"]
    ok("## 4. 实时数据" in res["content"][0]["text"], "genie_card_help returns the guide")
    p.stdin.close()
    p.wait(5)
    import importlib.util
    import socket
    spec_ = importlib.util.spec_from_file_location("genie_mcp_t", mcp)
    mod = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(mod)
    mute = socket.socket()
    mute.bind(("127.0.0.1", 0))
    mute.listen()   # accepts, never answers
    r = await asyncio.to_thread(mod.Client(f"http://127.0.0.1:{mute.getsockname()[1]}", "t").call, "POST", "/v1/service", {}, 1)
    ok(r["error"]["code"] == "timeout" and "没有答复" in r["error"]["message"] and "连不上" not in r["error"]["message"],
       "MCP: Genie being slow to answer is told as such, not as \"can't reach Genie\"")
    mute.close()
    r = await asyncio.to_thread(mod.Client("http://127.0.0.1:9", "t").call, "GET", "/v1/me", None, 2)
    ok(r["error"]["code"] == "offline" and "连不上" in r["error"]["message"], "…and Genie not running is told as that")

    await svc.stop_all()
    await hub.server.stop()
    print(f"\ncard live e2e: {len(PASSED)} checks passed")


if __name__ == "__main__":
    asyncio.run(main())
