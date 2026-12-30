"""密钥 over the connector port (docs/07 · 密钥库, docs/08), headless: a real hub, server and info library in a temp
folder; a fake app stands in for the Keychain and the Touch ID prompt (`answer` is the user's yes / no). Checks that a
connector gets a secret only after the user approves, every time; that the user is told which one went to whom; that
values never land in files, the activity log or the brain; and that the MCP bridge (genie_secret) works end to end.

    core/.venv/bin/python core/tests/connector_secret_e2e.py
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

TMP = Path(tempfile.mkdtemp(prefix="genie-cxsecret-"))
config_mod.SUPPORT = TMP

from genie_core import library, settings  # noqa: E402
from genie_core.bridge import BridgeError  # noqa: E402
import genie_core.connectors.hub  # noqa: E402
from genie_core.connectors.hub import Hub  # noqa: E402
from genie_core.connectors.server import Server  # noqa: E402
from genie_core.connectors.store import Store  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolContext, ToolError, build_registry  # noqa: E402

hub_mod = sys.modules["genie_core.connectors.hub"]   # (genie_core.connectors.hub is also the hub() function)

PASSED: list[str] = []
SECRET = "sk-proj-CONNECTOR-TEST-0123456789abcdef"
PIN = "862413"
MCP = Path(__file__).resolve().parents[1] / "genie_core" / "connectors" / "mcp.py"


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


class FakeApp:
    """vault.* and the bits of the app the hub talks to. `answer` = what the user does at the Touch ID prompt."""

    def __init__(self):
        self.keychain: dict[str, str] = {}
        self.asked: list[str] = []
        self.answer = True
        self.fired: list[tuple[str, dict]] = []
        self.cards: list[dict] = []
        self.connected = asyncio.Event()
        self.connected.set()

    def fire(self, method, **p):
        self.fired.append((method, p))

    async def call(self, method, timeout=None, **p):
        if method == "vault.store":
            self.keychain[p["id"]] = p["value"]
            return {"ok": True}
        if method == "vault.reveal":
            self.asked.append(p["reason"])
            await asyncio.sleep(0.05)
            if p["id"] not in self.keychain:
                raise BridgeError("not_found", "密钥库里没有这一条")
            if not self.answer:
                raise BridgeError("denied", "用户没有通过验证")
            return {"value": self.keychain[p["id"]]}
        if method == "ui.card":
            self.cards.append(p)
            return {"id": p.get("id")}
        if method == "sys.senses":
            return {"speak": True, "mute": {}}
        return {}


class FakeFront:
    def __init__(self):
        self.said: list[str] = []

    async def say(self, text):
        self.said.append(text)

    async def announce(self, text):
        self.said.append("ANNOUNCE " + text)


def http(method, url, body=None, token=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


async def ahttp(*a, **kw):
    return await asyncio.to_thread(http, *a, **kw)


def mcp(base: str, token: str, calls: list[tuple[str, dict]]) -> list[dict]:
    """Run the MCP bridge as Claude Code would (stdio), call tools, return the results."""
    lines = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
             {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}]
    lines += [{"jsonrpc": "2.0", "id": i + 2, "method": "tools/call", "params": {"name": n, "arguments": a}} for i, (n, a) in enumerate(calls)]
    p = subprocess.run([sys.executable, str(MCP), "--token", token, "--url", base], input="\n".join(json.dumps(x) for x in lines) + "\n",
                       capture_output=True, text=True, timeout=60)
    return [json.loads(x) for x in p.stdout.splitlines() if x.strip()]


async def main() -> None:
    settings.use_dir(TMP)
    lib = library.use_dir(TMP / "library")
    app, front = FakeApp(), FakeFront()
    store = Store(TMP / "connectors.json")
    hub = Hub(store)
    hub.attach(app, None, front)
    hub.server = Server(hub, "127.0.0.1", 0)
    await hub.server.start()
    hub_mod._hub = hub   # the brain's vault_give reaches this hub
    base = f"http://127.0.0.1:{hub.server.port}"
    hub_mod.SECRET_AFTER_READ = 0.3
    hub_mod.SECRET_COOLDOWN = 1.0

    item = lib.add_secret("OpenAI API Key", "评测脚本用", ["key"], "工作账号", "sk-…（39 位）", source="user")
    app.keychain[f"s_{item['id']}"] = SECRET
    pin = lib.add_secret("银行卡密码", "交行", [], "", "6 位", source="user")
    app.keychain[f"s_{pin['id']}"] = PIN

    cc = store.create("Claude Code", "写代码的 AI 助手")
    tok = store.get(cc["id"])["token"]
    old = store.get(cc["id"])
    old["perms"].pop("secret", None)   # a connector made before this permission existed
    store._save()

    print("asking for a secret")
    s, r = await ahttp("POST", base + "/v1/secret", {"list": True}, token=tok)
    ok(s == 200 and {x["name"] for x in r["secrets"]} == {"OpenAI API Key", "银行卡密码"}, "list: true gives the names (works for an older connector: the permission defaults on)")
    ok(SECRET not in json.dumps(r) and PIN not in json.dumps(r) and not app.asked, "…and no values, no prompt")
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "OpenAI API Key", "why": "跑一下评测脚本"}, token=tok)
    ok(s == 200 and r["value"] == SECRET and r["name"] == "OpenAI API Key" and r["account"] == "工作账号", "after the user approves, the connector gets the value")
    ok(app.asked and app.asked[-1] == "「Claude Code」要「OpenAI API Key」：跑一下评测脚本", "the Touch ID dialog says who wants which one and what for")
    await asyncio.sleep(0.1)
    ok(any("OpenAI API Key" in x and "Claude Code" in x for x in front.said), "Genie says out loud which secret went to whom")
    ok(not any(SECRET in x for x in front.said), "…without the value")
    card = app.cards[-1]["card"]
    entry = card["blocks"][0]   # the receipt is the newest entry in the notices card (unfolded)
    ok(app.cards[-1]["id"] == "cx.notices" and entry["open"] and entry["blocks"][0]["value"] == "OpenAI API Key"
       and any(r_["v"] == "Claude Code" for r_ in entry["blocks"][1]["items"]),
       "the notices card shows a receipt: the secret's title and who got it (no card of its own)")
    ok(SECRET not in json.dumps(app.cards), "…never the value")
    ok(lib.get(item["id"]).get("used"), "the secret's last use is recorded")

    n = len(app.asked)
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "OpenAI API Key", "why": "再跑一次"}, token=tok)
    ok(s == 200 and len(app.asked) == n + 1, "every request asks again")
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "银行", "why": "填表"}, token=tok)
    ok(s == 200 and r["value"] == PIN and r["name"] == "银行卡密码", "a partial name finds the secret")
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "GitHub token"}, token=tok)
    ok(s == 404 and "OpenAI API Key" in r["error"]["message"], "an unknown name: not found, with the names there are")

    print("the user says no")
    app.answer = False
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "银行卡密码", "why": "x"}, token=tok)
    ok(s == 403 and r["error"]["code"] == "denied" and "value" not in r, "a no: 403 denied, no value")
    n = len(app.asked)
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "银行卡密码", "why": "x"}, token=tok)
    ok(s == 429 and len(app.asked) == n, "asking again right after a no: refused without another prompt")
    app.answer = True
    await asyncio.sleep(1.1)
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "银行卡密码", "why": "x"}, token=tok)
    ok(s == 200, f"after the cooldown it may ask again ({s} {r})")

    print("permissions")
    store.update(cc["id"], {"perms": {"secret": False}})
    n = len(app.asked)
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "OpenAI API Key"}, token=tok)
    ok(s == 403 and r["error"]["code"] == "forbidden" and len(app.asked) == n, "secret permission off: refused, no prompt")
    store.update(cc["id"], {"perms": {"secret": True}})
    settings.store().set({"vault.enabled": False})
    s, r = await ahttp("POST", base + "/v1/secret", {"name": "OpenAI API Key"}, token=tok)
    ok(s == 403 and r["error"]["code"] == "vault_off", "密钥库 switched off: refused")
    settings.store().set({"vault.enabled": True})
    pub = Store.public(store.get(cc["id"]))
    ok(pub["perms"].get("secret") is True, "the settings page sees the 密钥 permission")

    print("the brain hands one over (vault_give)")
    reg = build_registry()
    t = Task(id="t9", text="把 OpenAI 的 key 给我", origin="connector", source={"cid": cc["id"], "name": "Claude Code", "msg_id": "m-42"})
    ctx = ToolContext(bridge=app, task=t, conductor=None)
    out = await reg.get("vault_give").handler(ctx, {"name": "OpenAI API Key", "why": "跑评测"})
    ok(SECRET not in str(out) and "交给了" in out, "vault_give tells the brain it's done, without the value")
    s, r = await ahttp("GET", base + "/v1/inbox?since=0", token=tok)
    sec = [m for m in r["messages"] if m["type"] == "secret"]
    ok(sec and sec[-1]["value"] == SECRET and sec[-1]["in_reply_to"] == "m-42", "the connector finds the secret in its inbox, tied to its task")
    await asyncio.sleep(0.5)
    ok(all(not m.get("value") for m in hub.outbox[cc["id"]] if m.get("type") == "secret"), "picked up: wiped from memory shortly after")
    other = ToolContext(bridge=app, task=Task(id="t10", text="", origin="typed"), conductor=None)
    try:
        await reg.get("vault_give").handler(other, {"name": "OpenAI API Key", "why": "x"})
        ok(False, "vault_give outside a connector task")
    except ToolError as e:
        ok(e.code == "not_connector", "vault_give refuses when the task didn't come from a connector")

    print("nothing leaks")
    blobs = [p.read_text(errors="ignore") for p in TMP.rglob("*") if p.is_file()]
    ok(not any(SECRET in b or PIN in b for b in blobs), "no value in any file (connectors.json, library, settings)")
    acts = json.dumps(list(store.activity), ensure_ascii=False)
    ok(SECRET not in acts and PIN not in acts and "OpenAI API Key" in acts and "没给「银行卡密码」" in acts,
       "the activity log names what was given or refused, never the value")
    listing = json.dumps(hub.listing(), ensure_ascii=False)
    ok(SECRET not in listing and PIN not in listing, "the settings page's listing carries no value")

    print("MCP (genie_secret)")
    res = await asyncio.to_thread(mcp, base, tok, [("genie_secret", {"list": True}), ("genie_secret", {"name": "OpenAI API Key", "why": "跑评测"})])
    tools = next(x for x in res if x["id"] == 1)["result"]["tools"]
    ok(any(t_["name"] == "genie_secret" for t_ in tools), "the MCP bridge offers genie_secret")
    lst = next(x for x in res if x["id"] == 2)["result"]["content"][0]["text"]
    got = next(x for x in res if x["id"] == 3)["result"]
    ok("OpenAI API Key" in lst and SECRET not in lst, "genie_secret list: names only")
    ok(not got["isError"] and SECRET in got["content"][0]["text"], "genie_secret returns the value once approved")
    app.answer = False
    res = await asyncio.to_thread(mcp, base, tok, [("genie_secret", {"name": "银行卡密码", "why": "x"})])
    got = next(x for x in res if x["id"] == 2)["result"]
    ok(got["isError"] and PIN not in got["content"][0]["text"], "a no comes back as an error, no value")

    await hub.server.stop()
    print(f"\nconnector secret e2e: {len(PASSED)} checks passed")


if __name__ == "__main__":
    asyncio.run(main())
