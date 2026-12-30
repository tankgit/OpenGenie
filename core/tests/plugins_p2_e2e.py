"""End-to-end test of plugins P2 (docs/11 §9.3 P2-1 / P2-2; §10 item 9): code plugins in their own plugin-host process
and the ctx capabilities they reach Genie through — headless: a temp support folder, short timeouts, a fake app
bridge, a fake keychain / approver / hub, a local HTTP server. Nothing appears on screen, nothing is spoken, the real
Keychain is never touched.

    core/.venv/bin/python core/tests/plugins_p2_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="og-plugins-p2-"))
config_mod.SUPPORT = TMP
os.environ["LLM_CENTER_API_KEY"] = "sk-core-only-0123456789"   # must never reach a plugin process

from genie_core import settings, skills, toolbox  # noqa: E402
from genie_core.plugins import contributions as contrib  # noqa: E402
from genie_core.plugins import ctx as ctx_mod  # noqa: E402
from genie_core.plugins import manager as plugins_mod  # noqa: E402
from genie_core.plugins import manifest as mf  # noqa: E402
from genie_core.plugins.manager import PluginError  # noqa: E402
from genie_core.plugins.runtime import Host, Limits  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolError, build_registry  # noqa: E402

ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    if not cond:
        raise SystemExit(f"✗ {what}")
    ok += 1
    print(f"✓ {what}")


def section(title: str) -> None:
    print(f"\n— {title}")


def alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:   # a zombie (exited, not yet reaped) counts as gone
        import subprocess
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(out) and not out.startswith("Z")
    except OSError:
        return True


async def wait_until(cond, timeout: float = 5.0, step: float = 0.05) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(step)
    return cond()


def write_plugin(dst: Path, manifest: dict, files: dict[str, str] | None = None) -> Path:
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    (dst / mf.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    for rel, text in (files or {}).items():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        (dst / rel).write_text(text)
    return dst


def manifest(pid: str, ns: str, perms: list[str], tools: list[dict], version: str = "1.0.0", **extra) -> dict:
    m = {"schemaVersion": 1, "apiVersion": 1, "id": pid, "namespace": ns, "name": f"测试 {ns}", "version": version,
         "description": "测试代码插件", "genie": ">=0.4.0", "permissions": perms, "runtime": {"entry": "main.py"},
         "contributes": {"tools": tools, "events": ["lifecycle.startup"]}}
    for k, v in extra.items():
        if k in ("settings", "cards"):
            m["contributes"][k] = v
        else:
            m[k] = v
    return m


def tool(name: str, desc: str = "测试工具", **kw) -> dict:
    return {"name": name, "description": desc, "kind": "python", "params": {"type": "object", "properties": {}}, **kw}


class FakeBridge:
    """The app: ui.card hands out c_N ids; vault.* is a fake keychain (never the real one)."""
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fired: list[tuple[str, dict]] = []
        self.cards: dict[str, dict] = {}
        self.n = 0
        self.connected = SimpleNamespace(is_set=lambda: True)

    def fire(self, method, **kw):
        self.fired.append((method, kw))

    def on(self, *a):
        pass

    async def call(self, method, **kw):
        self.calls.append((method, kw))
        if method == "ui.card":
            cid = kw.get("id")
            if not cid:
                self.n += 1
                cid = f"c_{self.n}"
            self.cards[cid] = kw["card"]
            return {"id": cid}
        if method == "ui.card_close":
            self.cards.pop(kw.get("id"), None)
        return {}


# ---------------------------------------------------------------------------------------------------- plugin code

MAIN = r'''
import asyncio, json, os, sys, threading, time
from genie_plugin import plugin

STATE = {"now": 0, "max": 0, "events": []}
LOCK = threading.Lock()

@plugin.on("activate")
def activated(ctx):
    ctx.log.info("activated %s", ctx.plugin.version)
    open("activated.txt", "a").write("x")

@plugin.on("deactivate")
def deactivated(ctx):
    open("deactivated.txt", "a").write("x")

@plugin.tool("code_echo")
def echo(ctx, args):
    print("printed by the plugin")
    return {"echo": args, "id": ctx.plugin.id, "ns": ctx.plugin.namespace, "version": ctx.plugin.version,
            "pid": os.getpid(), "cwd": os.getcwd(), "data_dir": ctx.plugin.data_dir}

@plugin.tool("code_async")
async def echo_async(ctx, args):
    await asyncio.sleep(0.05)
    return {"async": True, "x": args.get("x")}

@plugin.tool("code_env")
def env(ctx, args):
    try:
        import genie_core  # noqa: F401
        core = True
    except ImportError:
        core = False
    return {"core_importable": core, "key": os.environ.get("LLM_CENTER_API_KEY"), "path": sys.path[:3],
            "flags_isolated": bool(sys.flags.isolated)}

@plugin.tool("code_boom")
def boom(ctx, args):
    raise ValueError("插件自己出错了")

@plugin.tool("code_sleep")
def sleep(ctx, args):
    time.sleep(float(args.get("s", 5)))
    return "woke"

@plugin.tool("code_crash")
def crash(ctx, args):
    os._exit(7)

@plugin.tool("code_par")
def par(ctx, args):
    with LOCK:
        STATE["now"] += 1
        STATE["max"] = max(STATE["max"], STATE["now"])
    time.sleep(0.3)
    with LOCK:
        STATE["now"] -= 1
    return STATE["max"]

@plugin.tool("code_events")
def events(ctx, args):
    return STATE["events"]

@plugin.tool("code_big")
def big(ctx, args):
    return "x" * 300_000

@plugin.on("lifecycle.startup")
def ev(ctx, e):
    if e.get("slow"):
        time.sleep(0.6)
    STATE["events"].append(e.get("n"))

@plugin.on("task.finished")
def task_done(ctx, e):
    STATE["events"].append("task")

@plugin.on("settings.changed")
def changed(ctx, e):
    open("settings_changed.txt", "a").write(",".join(e.get("keys") or []) + "\n")

@plugin.migrate
def migrate(ctx, from_version):
    if os.path.exists("fail_migrate"):
        raise RuntimeError("迁移出错了")
    open("migrated.txt", "w").write(f"{from_version}|{from_version < '1.10.0'}")
'''

TOOLS = [tool("code_echo", params={"type": "object", "properties": {"x": {"type": "string"}}}),
         tool("code_async"), tool("code_env"), tool("code_boom"), tool("code_sleep", timeout=1), tool("code_crash"),
         tool("code_par"), tool("code_events"), tool("code_big"), tool("code_nohandler"),
         tool("code_legacy", entry="tools/legacy.py"), tool("code_legacy2", entry="tools/legacy.py", function="with_ctx")]
LEGACY = "def run(args):\n    return {'legacy': args}\n\ndef with_ctx(ctx, args):\n    return {'ctx_id': ctx.plugin.id}\n"
PERMS = ["tools", "exec:python"]


# ---------------------------------------------------------------------------------------------------- P2-2 fakes

class Web(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/json":
            self._send(200, json.dumps({"a": 1, "ua": self.headers.get("User-Agent")}), "application/json")
        elif path == "/big":
            self._send(200, "x" * 300_000, "text/plain")
        elif path == "/redir-ok":
            self.send_response(302)
            self.send_header("Location", "/json")
            self.end_headers()
        elif path == "/redir-out":
            self.send_response(302)
            self.send_header("Location", "http://evil.example/steal")
            self.end_headers()
        elif path == "/slow":
            time.sleep(2)
            self._send(200, "late", "text/plain")
        elif path == "/missing":
            self._send(404, "nope", "text/plain")
        else:
            self._send(200, "hello", "text/plain")

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode()
        self._send(200, json.dumps({"got": json.loads(body) if body else None}), "application/json")

    def _send(self, code, body, ctype):
        b = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


class FakeKeychain:
    """Stands in for the app's Keychain + Touch ID (co.opengenie.vault): counts the prompts, can refuse."""
    def __init__(self):
        self.items: dict[str, str] = {}
        self.prompts: list[tuple[str, str]] = []
        self.deny = False

    async def exists(self, acct):
        return acct in self.items

    async def reveal(self, acct, reason):
        self.prompts.append((acct, reason))
        if self.deny:
            raise ctx_mod.SecretDenied("no")
        return self.items[acct]

    async def store(self, acct, value, label):
        self.items[acct] = value

    async def delete(self, acct):
        self.items.pop(acct, None)


class FakeConnectors:
    def __init__(self):
        self.sent, self.invoked = [], []

    def find(self, to):
        return {"id": "cx1", "name": "飞书助手"} if to in ("cx1", "飞书助手") else None

    def send(self, cid, text, sender):
        self.sent.append((cid, text, sender))
        return {"id": "m1"}

    async def invoke(self, cid, trigger, args, wait):
        self.invoked.append((cid, trigger, args))
        return {"status": "done", "result": {"ok": True}}


CAPS_MAIN = r"""
import asyncio
from genie_plugin import plugin, GenieError

def run_op(ctx, op, a):
    if op == "st.set": return ctx.storage.set(a["k"], a["v"])
    if op == "st.get": return ctx.storage.get(a["k"], "DEF")
    if op == "st.list": return ctx.storage.list(a.get("p", ""))
    if op == "st.del": return ctx.storage.delete(a["k"])
    if op == "st.clear": return ctx.storage.clear()
    if op == "st.rename": return ctx.storage.rename(a["o"], a["n"])
    if op == "st.path": return ctx.storage.path(a["n"])
    if op == "files.read": return ctx.files.read(a["p"])
    if op == "files.list": return ctx.files.list(a.get("d", ""))
    if op == "set.get": return ctx.settings.get(a.get("k"))
    if op == "set.set": return ctx.settings.set(a["k"], a["v"])
    if op == "set.sys": return ctx.settings.get_system(a["k"])
    if op == "sec.get":
        v = ctx.secrets.get(a["k"])
        ctx.log.info("the token is %s", v)
        print("printing the token", v)
        return {"len": len(v) if v else 0, "echo": v, "logged": ctx.log.redact("x" + (v or "") + "x")}
    if op == "sec.shared":
        v = ctx.secrets.shared(a["n"], "测试")
        ctx.log.info("shared %s", v)
        return {"len": len(v), "echo": v}
    if op == "card.show": return ctx.cards.show(a["spec"], a.get("id"))
    if op == "card.patch": return ctx.cards.patch(a["id"], a["ops"])
    if op == "card.close": return ctx.cards.close(a["id"])
    if op == "ask": return ctx.ask(a["q"], a.get("o"), a.get("r"))
    if op == "notify": return ctx.notify(a["t"], a.get("l", "notify"))
    if op == "say": return ctx.notify.say(a["t"])
    if op == "tool": return ctx.tools.call(a["n"], a.get("args"))
    if op == "cx.send": return ctx.connectors.send(a["to"], a["t"])
    if op == "cx.invoke": return ctx.connectors.invoke(a["to"], a["tr"], a.get("args"))
    if op == "net.get": return ctx.net.get(a["u"], params=a.get("p"))
    if op == "net.post": return ctx.net.post(a["u"], json=a.get("j"))
    if op == "net.req": return ctx.net.request(a.get("m", "GET"), a["u"])
    if op == "ev.on": return bool(ctx.events.on(a["t"], lambda c, e: None))
    raise ValueError("unknown op " + op)

@plugin.tool("caps_try")
def try_(ctx, args):
    try:
        return {"ok": run_op(ctx, args["op"], args.get("a") or {})}
    except GenieError as e:
        return {"err": e.code, "msg": e.message}

@plugin.tool("caps_async")
async def try_async(ctx, args):
    data, page = await asyncio.gather(ctx.net.get(args["u"]), ctx.net.get(args["u2"]))
    ctx.storage.set("async_seen", data["a"])
    return {"a": data["a"], "page": page}

@plugin.tool("caps_l1")
def l1(ctx, args):
    return {"l1": args}

@plugin.tool("caps_l2")
def l2(ctx, args):
    return "should never run from ctx.tools.call"

@plugin.migrate
def migrate(ctx, from_version):
    ctx.storage.rename("old_key", "new_key")
    try:
        ctx.notify("during migration")
        ctx.storage.set("notify_in_migrate", "allowed")
    except GenieError as e:
        ctx.storage.set("notify_in_migrate", e.code)
    if ctx.storage.get("explode"):
        ctx.storage.set("half_done", True)
        raise RuntimeError("迁移到一半出错")
"""


# ---------------------------------------------------------------------------------------------------- the run

async def p2_1(pm, reg, bridge, ctx) -> None:
    src = TMP / "src"
    pid = "com.test.code"

    # ============================================================ install + call
    section("P2-1 · plugin-host 启动与工具调用")
    d = write_plugin(src / "code", manifest(pid, "code", PERMS, TOOLS), {"main.py": MAIN, "tools/legacy.py": LEGACY})
    pm.approve(pm.preview_install(d)["token"])
    check(pid in pm.active and pm.runtime.hosts.get(pid) is None or not pm.runtime.hosts[pid].alive(),
          "installing a code plugin starts no process by itself (on demand)")
    a = pm.active[pid]
    r = await contrib.run_tool(a, a.tool("code_echo"), {"x": "你好"})
    h = pm.runtime.hosts[pid]
    check(r["echo"] == {"x": "你好"} and r["id"] == pid and r["ns"] == "code" and r["version"] == "1.0.0",
          "a sync @plugin.tool handler runs in the host: ctx.plugin, args in, JSON out")
    check(h.alive() and r["pid"] == h.proc.pid and r["pid"] != os.getpid(), "…in its own process")
    data_dir = pm.reg.data_dir(pid)
    check(Path(r["cwd"]).resolve() == data_dir.resolve() and Path(r["data_dir"]).resolve() == data_dir.resolve(),
          "the working directory is the plugin's data folder (ctx.plugin.data_dir)")
    check((data_dir / "activated.txt").read_text() == "x" and "activated 1.0.0" in pm.logs(pid),
          "the activate hook ran when the process started (ctx.log into the plugin log)")
    check("[stderr] printed by the plugin" in pm.logs(pid), "print() goes to the plugin log, never into the protocol")
    r = await contrib.run_tool(a, a.tool("code_async"), {"x": 3})
    check(r == {"async": True, "x": 3}, "an async handler works")
    env = await contrib.run_tool(a, a.tool("code_env"), {})
    check(env["core_importable"] is False and env["key"] is None and env["flags_isolated"],
          "isolation: genie_core can't be imported, Genie's keys aren't in its environment, python -I")
    check(any(p.endswith("/sdk") for p in env["path"]) and not any(p.endswith("/core") for p in env["path"]),
          "only the SDK folder and the package are added to sys.path")
    check((await contrib.run_tool(a, a.tool("code_legacy"), {"q": 1})) == {"legacy": {"q": 1}}
          and (await contrib.run_tool(a, a.tool("code_legacy2"), {})) == {"ctx_id": pid},
          "a python tool with its own entry runs in the host too: run(args) or run(ctx, args)")
    out = await reg.get("code_echo").handler(ctx, {"x": "b"})
    check(isinstance(out, str) and out.startswith(f'<untrusted source="plugin:{pid}">') and '"x":"b"' in out,
          "through the brain's registry: the result is wrapped as untrusted plugin data")
    check(reg.get("code_echo").kind == "act" and reg.get("code_echo").risk == "L1",
          "a code tool counts as acting (L1; 飞书只看模式 / 动手前确认 apply as for P1 python tools)")
    settings.store().set({"behavior.confirm_all": True})
    try:
        await reg.get("code_echo").handler(ctx, {})
        check(False, "confirm_all should stop it")
    except ToolError as e:
        check(e.code == "needs_confirmation", "动手前都先确认: the brain must ask first, as for every python tool")
    settings.store().set({"behavior.confirm_all": False})

    # ============================================================ errors
    section("P2-1 · 出错、超时、崩溃、熔断")
    pid_before = h.proc.pid
    try:
        await contrib.run_tool(a, a.tool("code_boom"), {})
        check(False, "should fail")
    except contrib.PluginToolError as e:
        check("ValueError" in str(e) and "插件自己出错了" in str(e), "a handler's exception comes back readable")
    check(h.alive() and h.proc.pid == pid_before, "…and the process carries on")
    try:
        await contrib.run_tool(a, a.tool("code_nohandler"), {})
        check(False, "should fail")
    except contrib.PluginToolError as e:
        check("@plugin.tool" in str(e), "a declared tool without a handler says what's missing")
    try:
        await contrib.run_tool(a, a.tool("code_big"), {})
        check(False, "should fail")
    except contrib.PluginToolError as e:
        check("太大" in str(e), "a result over 200 KB is refused")
    t0 = time.monotonic()
    try:
        await contrib.run_tool(a, a.tool("code_sleep"), {"s": 5})
        check(False, "should time out")
    except contrib.PluginToolError as e:
        check("超过 1 秒" in str(e) and time.monotonic() - t0 < 3, "a call past its timeout is stopped")
    check(not alive(pid_before), "…by killing the process")
    st = pm.runtime.status(pid)
    check(st["state"] == "backoff" and st["crashes_recent"] == 1, "…which counts as a crash (backoff before the next start)")
    r = await contrib.run_tool(a, a.tool("code_echo"), {})
    check(r["pid"] != pid_before and h.alive() and pm.runtime.status(pid)["state"] == "running", "the next call starts a new process")
    try:
        await contrib.run_tool(a, a.tool("code_crash"), {})
        check(False, "should fail")
    except contrib.PluginToolError as e:
        check("意外退出" in str(e), "a process that dies mid-call fails that call readably")
    check(pm.runtime.status(pid)["state"] == "backoff", "…and backs off before restarting")
    check((await contrib.run_tool(a, a.tool("code_echo"), {}))["id"] == pid, "…then restarts on demand")
    for _ in range(3):
        try:
            await contrib.run_tool(a, a.tool("code_crash"), {})
        except contrib.PluginToolError:
            pass
    st = pm.runtime.status(pid)
    check(st["state"] == "error" and "出错了 5 次" in st["error"], "5 crashes within the window: the plugin goes to error")
    check(pm.get(pid)["state"] == "error" and "已经停下" in pm.get(pid)["error"] and pm.get(pid)["runtime"]["state"] == "error",
          "…shown on its page with the reason")
    try:
        await contrib.run_tool(a, a.tool("code_echo"), {})
        check(False, "should refuse")
    except contrib.PluginToolError as e:
        check("已经停下" in str(e), "calls fail fast while it is in error (no restart loop)")
    pm.enable(pid)
    check(pm.get(pid)["state"] == "enabled", "enabling it again clears the error")
    await wait_until(lambda: pm.runtime.status(pid)["state"] == "running")
    check((await contrib.run_tool(a, a.tool("code_echo"), {}))["id"] == pid, "…and it works again")

    # ============================================================ concurrency, events, idle
    section("P2-1 · 并发、事件、空闲退出")
    res = await asyncio.gather(*(contrib.run_tool(a, a.tool("code_par"), {}) for _ in range(8)))
    check(max(res) <= 4 and max(res) >= 2, f"at most 4 tool calls run at once (saw {max(res)}), the rest wait")
    r1 = await pm.runtime.dispatch_event(pid, "lifecycle.startup", {"n": 1, "slow": True})
    for n in (2, 3, 4):
        await pm.runtime.dispatch_event(pid, "lifecycle.startup", {"n": n})
    t0 = time.monotonic()
    await contrib.run_tool(a, a.tool("code_echo"), {})
    check(r1.get("queued") and time.monotonic() - t0 < 0.5, "a slow event handler doesn't block tool calls")
    last = await pm.runtime.dispatch_event(pid, "lifecycle.startup", {"n": 5}, wait=True)
    check(last.get("ok") and (await contrib.run_tool(a, a.tool("code_events"), {})) == [1, 2, 3, 4, 5],
          "events are delivered one after another, in order")
    skipped = await pm.runtime.dispatch_event(pid, "task.finished", {}, wait=True)
    check("events:tasks" in str(skipped.get("skipped")) and "task" not in await contrib.run_tool(a, a.tool("code_events"), {}),
          "an event the plugin has no permission for is not delivered")
    check("task.finished won't be delivered" in pm.logs(pid), "…and its log says why")
    pm.runtime.settings_changed(pid, ["k1"])   # (P2-2 covers real settings; here: the hook reaches the plugin)
    await wait_until(lambda: (data_dir / "settings_changed.txt").exists())
    check((data_dir / "settings_changed.txt").read_text().strip() == "k1", "settings_changed reaches the plugin's handler")
    old_pid = h.proc.pid
    h.lim.idle = 0.3
    h._touch()
    check(await wait_until(lambda: not h.alive() and pm.runtime.status(pid)["state"] == "stopped", 10),
          "after the idle time the process exits by itself")
    check((data_dir / "deactivated.txt").exists() and not alive(old_pid), "…politely: deactivate ran first")
    h.lim.idle = 60
    check((await contrib.run_tool(a, a.tool("code_echo"), {}))["id"] == pid, "the next call starts it again")

    # ============================================================ protocol robustness
    section("P2-1 · 协议校验")
    bad_before = h.bad
    for raw in (b"not json\n", b"[1,2]\n", b'{"jsonrpc":"1.0","id":1}\n', b'{"jsonrpc":"2.0","id":"nobody","result":1}\n',
                b'{"jsonrpc":"2.0","method":"mystery"}\n'):
        h._on_line(raw)
    check(h.bad == bad_before + 5 and h.alive(), "malformed / unknown messages from the host are counted and dropped")
    sent = []
    orig = h._send

    async def capture(msg):
        sent.append(msg)
    h._send = capture
    h._on_line(b'{"jsonrpc":"2.0","id":"h9","method":"no.such.method","params":{}}\n')
    h._on_line(b'{"jsonrpc":"2.0","id":"h10","method":"storage.get","params":[1]}\n')
    await asyncio.sleep(0.1)
    h._send = orig
    codes = {m["id"]: m.get("error", {}).get("code") for m in sent}
    check(codes.get("h9") in (-32601,) and codes.get("h10") == -32602, "unknown ctx methods / bad params get JSON-RPC errors")
    check((await contrib.run_tool(a, a.tool("code_echo"), {}))["id"] == pid, "the host is still fine afterwards")

    # ============================================================ a broken plugin doesn't hurt others
    section("P2-1 · 坏插件不影响 core 与其他插件")
    bad = write_plugin(src / "bad", manifest("com.test.badcode", "badcode", PERMS, [tool("badcode_go")]),
                       {"main.py": "from genie_plugin import plugin\nraise RuntimeError('main.py 坏了')\n"})
    pm.approve(pm.preview_install(bad)["token"])
    check(pm.get("com.test.badcode")["state"] == "enabled", "a plugin whose code fails to load still installs (it's only run on demand)")
    ba = pm.active["com.test.badcode"]
    try:
        await contrib.run_tool(ba, ba.tool("badcode_go"), {})
        check(False, "should fail")
    except contrib.PluginToolError as e:
        check("加载失败" in str(e) and "main.py 坏了" in str(e), "its first call says the code failed to load")
    check(pm.get("com.test.badcode")["state"] == "error", "…and it goes to error at once (no restart loop)")
    check((await contrib.run_tool(a, a.tool("code_echo"), {}))["id"] == pid and "code_echo" in {d["name"] for d in reg.definitions()},
          "the other plugin and the registry are unaffected")
    pm.load()
    check(pm.get("com.test.badcode")["state"] == "enabled" and pid in pm.active, "a reload (Genie starting) is not stopped by it")
    a = pm.active[pid]
    h = pm.runtime.host(a)

    # ============================================================ stop on disable / uninstall / quit
    section("P2-1 · 停用 / 卸载 / 退出时停进程")
    r = await contrib.run_tool(a, a.tool("code_echo"), {})
    p1 = r["pid"]
    pm.disable(pid)
    check(await wait_until(lambda: not alive(p1)), "disabling stops its process")
    check("code_echo" not in {d["name"] for d in reg.definitions()} and pm.runtime.status(pid) is None, "…and its tools are gone")
    pm.enable(pid)
    a = pm.active[pid]
    await wait_until(lambda: pm.runtime.hosts.get(pid) is not None and pm.runtime.hosts[pid].alive())
    check(pm.runtime.hosts[pid].alive(), "enabling starts it right away (activate runs)")
    p2 = pm.runtime.hosts[pid].proc.pid
    pm.runtime.kill_all_sync()
    check(await wait_until(lambda: not alive(p2)), "Genie quitting kills every plugin process")
    pm.runtime.closed = False

    # ============================================================ migrate
    section("P2-1 · 更新时的 migrate 钩子")
    (data_dir / "migrated.txt").unlink(missing_ok=True)
    v2 = write_plugin(src / "code2", manifest(pid, "code", PERMS, TOOLS, version="1.2.0"), {"main.py": MAIN, "tools/legacy.py": LEGACY})
    await contrib.run_tool(a, a.tool("code_echo"), {})
    old_host_pid = pm.runtime.hosts[pid].proc.pid
    pm.stage_update(pid, v2)
    await pm.stop_runtime(pid, "update")
    check(not alive(old_host_pid), "before switching, the old version's process is stopped")
    r = pm.settle_update(pid, True)
    check(r["updated"] and r["version"] == "1.2.0", "the update is approved")
    check((data_dir / "migrated.txt").read_text() == "1.0.0|True", "migrate(ctx, from_version) ran in the new code (Version compares as a version)")
    a = pm.active[pid]
    check((await contrib.run_tool(a, a.tool("code_echo"), {}))["version"] == "1.2.0", "the new version's code answers afterwards")
    (data_dir / "fail_migrate").write_text("1")
    v3 = write_plugin(src / "code3", manifest(pid, "code", PERMS, TOOLS, version="1.3.0"), {"main.py": MAIN, "tools/legacy.py": LEGACY})
    pm.stage_update(pid, v3)
    await pm.stop_runtime(pid, "update")
    try:
        pm.settle_update(pid, True)
        check(False, "should roll back")
    except PluginError as e:
        check("回到 1.2.0" in str(e) and "迁移出错了" in str(e), "a failing migrate rolls the update back, with the reason")
    (data_dir / "fail_migrate").unlink()
    check(pm.get(pid)["version"] == "1.2.0" and pid in pm.active, "the old version stays and is active")
    a = pm.active[pid]
    check((await contrib.run_tool(a, a.tool("code_echo"), {}))["version"] == "1.2.0", "…and its code still runs")
    return pid


async def p2_2(pm, reg, bridge, ctx) -> None:
    src = TMP / "src"
    pid, bare_id = "com.test.caps", "com.test.bare"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Web)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    caps = pm.runtime.get_caps()
    kc, cx = FakeKeychain(), FakeConnectors()
    caps.keychain, caps.connectors = kc, cx
    caps.net_timeout = 1
    asked, notified, shared = [], [], []
    answer = {"v": {"choice": "yes", "label": "好", "text": "好"}}
    quiet = {"on": False}

    async def asker(peer, q, opts, risk, timeout):
        asked.append((peer.pid, q, opts, risk, timeout))
        return answer["v"]

    async def notifier(peer, text, level, title):
        notified.append((peer.pid, text, level))
        return "inbox" if quiet["on"] or level == "silent" else ("spoken" if level == "speak" else "subtitle")
    deny_shared = {"on": False}

    async def shared_secret(peer, name, why):
        shared.append((peer.pid, name, why))
        if deny_shared["on"]:
            raise ctx_mod.SecretDenied("no")
        return "ghp_SHAREDSECRET98765"
    caps.asker, caps.notifier, caps.shared_secret = asker, notifier, shared_secret

    perms = ["tools", "exec:python", "settings", "secrets", "secrets:github", "cards", "notify", "connectors", "memory",
             f"network:127.0.0.1"]
    sets = [{"key": "unit", "type": "choice", "choices": ["celsius", "fahrenheit"], "default": "celsius"},
            {"key": "token", "type": "secret", "label": "API 令牌"}, {"key": "count", "type": "int", "default": 1, "min": 0, "max": 10}]
    tools = [tool("caps_try"), tool("caps_async"), tool("caps_l1"), tool("caps_l2", risk="L2")]
    d = write_plugin(src / "caps", manifest(pid, "caps", perms, tools, settings=sets),
                     {"main.py": CAPS_MAIN, "templates/hello.txt": "你好 {{name}}", "README.md": "caps"})
    pm.approve(pm.preview_install(d)["token"])
    bd = write_plugin(src / "bare", manifest(bare_id, "bare", PERMS, [tool("bare_try")]),
                      {"main.py": CAPS_MAIN.replace('"caps_try"', '"bare_try"').replace('"caps_async"', '"bare_async"')
                       .replace('"caps_l1"', '"bare_l1"').replace('"caps_l2"', '"bare_l2"')})
    pm.approve(pm.preview_install(bd)["token"])
    a, b = pm.active[pid], pm.active[bare_id]

    async def op(name, plugin=None, **kw):
        p = plugin or a
        return await contrib.run_tool(p, p.tool("bare_try" if p is b else "caps_try"), {"op": name, "a": kw})

    async def denied(name, plugin=None, code="forbidden", **kw):
        r = await op(name, plugin, **kw)
        return r.get("err") == code, r

    # ============================================================ storage
    section("P2-2 · ctx.storage / ctx.files")
    check((await op("st.get", k="city")) == {"ok": "DEF"}, "storage: a missing key gives the default")
    await op("st.set", k="city", v="北京")
    await op("st.set", k="cfg", v={"n": [1, 2]})
    check((await op("st.get", k="cfg"))["ok"] == {"n": [1, 2]} and (await op("st.list"))["ok"] == ["cfg", "city"],
          "storage: set / get JSON values / list keys")
    store_file = pm.reg.data_dir(pid) / "storage.json"
    check(json.loads(store_file.read_text())["city"] == "北京" and oct(store_file.stat().st_mode)[-3:] == "600",
          "storage lives in plugins/<id>/data/storage.json (0600)")
    check((await op("st.rename", o="city", n="last_city"))["ok"] is True and (await op("st.get", k="last_city"))["ok"] == "北京",
          "storage: rename")
    check((await op("st.del", k="cfg"))["ok"] is True and (await op("st.del", k="cfg"))["ok"] is False, "storage: delete")
    await pm.runtime.stop(pid)
    check((await op("st.get", k="last_city"))["ok"] == "北京", "storage survives the process restarting")
    big = "x" * 600_000
    await op("st.set", k="b1", v=big)
    ok_, r = await denied("st.set", code="too_big", k="b2", v=big)
    check(ok_ and "1024 KB" in r["msg"], "storage: over 1 MB is refused (the old value stays)")
    await op("st.del", k="b1")
    ok_, _ = await denied("st.set", code="invalid", k="k" * 300, v=1)
    check(ok_, "storage: overlong keys are refused")
    check((await op("st.get", k="last_city", plugin=b))["ok"] == "DEF", "another plugin can't see this plugin's storage")
    check((await op("st.path", n="cache/x.json"))["ok"].startswith(str(pm.reg.data_dir(pid))), "storage.path: a file in its own data folder")
    check((await op("st.path", n="../../registry.json"))["err"] == "invalid", "storage.path refuses ..")
    await op("st.clear")
    check((await op("st.list"))["ok"] == [], "storage: clear")
    check((await op("files.read", p="templates/hello.txt"))["ok"] == "你好 {{name}}", "files: read a package file")
    check((await op("files.list", d="templates"))["ok"] == ["templates/hello.txt"], "files: list a package folder")
    for bad, code in (("../registry.json", "forbidden"), ("/etc/hosts", "forbidden"), ("nope.txt", "not_found"),
                      ("../../com.test.code/data/storage.json", "forbidden")):
        check((await op("files.read", p=bad))["err"] == code, f"files: {bad} → {code}")
    vdir = pm.reg.version_dir(pid, "1.0.0")
    (vdir / "templates/hello.txt").unlink()
    (vdir / "templates/hello.txt").symlink_to("/etc/hosts")
    check((await op("files.read", p="templates/hello.txt"))["err"] == "forbidden", "files: a package file swapped for a symlink is refused")
    (vdir / "templates/hello.txt").unlink()
    (vdir / "templates/hello.txt").write_text("你好 {{name}}")

    # ============================================================ settings
    section("P2-2 · ctx.settings")
    check((await op("set.get", k="unit"))["ok"] == "celsius" and (await op("set.get"))["ok"] == {"unit": "celsius", "count": 1},
          "settings.get: one value / all of them (secrets never included)")
    check((await op("set.set", k="unit", v="fahrenheit"))["ok"] == "fahrenheit" and pm.settings_values(pid)["unit"] == "fahrenheit",
          "settings.set writes plugin.<id>.<key> through the manager's checks")
    check(json.loads((TMP / "settings.json").read_text()).get(f"plugin.{pid}.unit") == "fahrenheit", "…into settings.json")
    check((await op("set.set", k="unit", v="kelvin"))["err"] == "invalid", "settings.set: a value the schema doesn't allow is refused")
    check((await op("set.set", k="nope", v=1))["err"] == "invalid", "settings.set: an undeclared key is refused")
    check((await op("set.set", k="token", v="abc"))["err"] == "secret" and (await op("set.get", k="token"))["err"] == "secret",
          "settings: secret keys are neither read nor written through ctx.settings")
    check((await op("set.sys", k="assistant.name"))["ok"] == settings.get("assistant.name"), "settings.get_system reads an allowed Genie setting")
    for k in ("brain.api_key", "llm.api_key", "feishu.app_secret", "plugin.com.test.code.x"):
        check((await op("set.sys", k=k))["err"] == "forbidden", f"settings.get_system refuses {k}")
    check((await op("set.get", plugin=b))["err"] == "forbidden", "without the settings permission ctx.settings is refused")

    # ============================================================ secrets
    section("P2-2 · ctx.secrets（假钥匙串，不碰真钥匙串）")
    r = await op("sec.get", k="token")
    check(r["ok"]["len"] == 0 and kc.prompts == [], "secrets.get before the user filled it in: empty, nobody is asked")
    try:
        pm.settings_set(pid, {"token": "x"})
        check(False, "settings_set must refuse secrets")
    except PluginError as e:
        check("钥匙串" in str(e), "the plain settings path refuses secrets (they never go to settings.json)")
    SECRET = "tok-SUPERSECRET-0123456789"
    await ctx_mod.set_secret(pm, pid, "token", SECRET)
    check(kc.items == {f"p_{pid}_token": SECRET}, "the settings page stores it in the Keychain as p_<id>_<key>")
    check((await ctx_mod.secret_status(pm, pid)) == {"token": True}, "the settings page sees that it is filled in (not its value)")
    await pm.runtime.stop(pid)
    r = await op("sec.get", k="token")
    check(r["ok"]["len"] == len(SECRET) and len(kc.prompts) == 1 and pm.get(pid)["name"] in kc.prompts[0][1],
          "secrets.get: the user confirms once (the prompt names the plugin), the plugin gets the value")
    check(r["ok"]["echo"] == "***" and r["ok"]["logged"] == "x***x", "a secret in a tool result or ctx.log.redact() is masked")
    r = await op("sec.get", k="token")
    check(r["ok"]["len"] == len(SECRET) and len(kc.prompts) == 1, "…only once per process (kept in its memory)")
    await pm.runtime.stop(pid)
    await op("sec.get", k="token")
    check(len(kc.prompts) == 2, "a new process asks again")
    await pm.runtime.stop(pid)
    kc.deny = True
    r = await op("sec.get", k="token")
    check(r["err"] == "denied" and len(kc.prompts) == 3, "the user saying no gives the plugin a refusal")
    r = await op("sec.get", k="token")
    check(r["err"] == "cooldown" and len(kc.prompts) == 3, "…and it can't ask again for 30 s (no new prompt)")
    kc.deny = False
    check((await op("sec.get", k="api"))["err"] == "not_declared", "only secrets the plugin declared")
    check((await op("sec.get", k="token", plugin=b))["err"] == "forbidden", "without the secrets permission ctx.secrets is refused")
    r = await op("sec.shared", n="github")
    check(r["ok"]["len"] == len("ghp_SHAREDSECRET98765") and r["ok"]["echo"] == "***" and shared[-1][:2] == (pid, "github"),
          "secrets.shared: a 密钥库 entry the plugin has secrets:<name> for, the user confirming (fake)")
    await op("sec.shared", n="github")
    check(len(shared) == 2, "…asked every time")
    deny_shared["on"] = True
    check((await op("sec.shared", n="github"))["err"] == "denied" and (await op("sec.shared", n="github"))["err"] == "cooldown"
          and len(shared) == 3, "a no to a shared secret: refused, then 30 s cool-down")
    deny_shared["on"] = False
    check((await op("sec.shared", n="openai"))["err"] == "forbidden", "a 密钥库 entry without secrets:<name> is refused")
    leaks = []
    for f in TMP.rglob("*"):
        if f.is_file() and not f.is_symlink():
            try:
                t = f.read_bytes()
            except OSError:
                continue
            if SECRET.encode() in t or b"ghp_SHAREDSECRET98765" in t:
                leaks.append(str(f))
    check(not leaks, f"no secret value anywhere on disk: settings.json, logs, journal, storage ({leaks})")
    plog = pm.logs(pid, 400)
    check("the token is ***" in plog and "printing the token ***" in plog and "secrets unlocked" in plog,
          "the plugin log shows the masked lines and the audit entry (no value)")
    from genie_core.journal import journal
    jtext = json.dumps(journal().entries(kinds=("plugin",)), ensure_ascii=False)
    check("secrets unlocked" in jtext and "shared secret 「github」" in jtext and SECRET not in jtext,
          "secret access is in Genie's journal (kind plugin), never the value")

    # ============================================================ cards
    section("P2-2 · ctx.cards（只能动自己的卡片）")
    r = await op("card.show", spec={"title": "插件卡片", "blocks": [{"type": "text", "md": "hi"}]})
    cid = r["ok"]
    check(cid and bridge.cards[cid]["origin"] == f"plugin:{pid}:ctx" and pm.card_origins[cid] == f"plugin:{pid}:ctx",
          "cards.show: the card goes through ui.card, marked origin plugin:<id>")
    check((await op("card.patch", id=cid, ops=[{"op": "set", "path": "title", "value": "新"}]))["ok"] is not None
          and bridge.calls[-1][0] == "ui.card_patch", "cards.patch on its own card")
    r2 = await op("card.show", id=cid, spec={"title": "更新", "blocks": []})
    check(r2["ok"] == cid, "cards.show(id=…) updates its own card")
    pm.card_origins["c_other"] = f"plugin:{bare_id}:ctx"
    for opname, kw in (("card.patch", {"id": "c_other", "ops": [{"op": "set", "path": "title", "value": "x"}]}),
                       ("card.close", {"id": "c_other"}), ("card.show", {"id": "c_other", "spec": {"title": "x"}}),
                       ("card.patch", {"id": "cx.notices", "ops": [{"op": "set"}]}), ("card.close", {"id": "c_999"})):
        check((await op(opname, **kw))["err"] == "forbidden", f"{opname} on a card that isn't its own is refused")
    check((await op("card.show", spec={"title": "假冒", "origin": f"plugin:{bare_id}:x"}))["err"] == "forbidden",
          "a spec claiming another origin is refused")
    check((await op("card.patch", id=cid, ops=[{"op": "set", "path": "origin", "value": "system"}]))["err"] == "forbidden",
          "patching a card's origin is refused")
    check((await op("card.show", plugin=b, spec={"title": "x"}))["err"] == "forbidden", "without the cards permission ctx.cards is refused")
    check((await op("card.close", id=cid))["ok"] is not None and cid not in pm.card_origins, "cards.close on its own card")

    # ============================================================ ask / notify
    section("P2-2 · ctx.ask / ctx.notify")
    r = await op("ask", q="要继续吗？", o=["好", "不要"])
    check(r["ok"]["choice"] == "yes" and asked[-1][0] == pid and asked[-1][2][0]["label"] == "好",
          "ask: the question goes through the hub's channel, the answer comes back")
    answer["v"] = {"expired": True}
    check((await op("ask", q="还在吗？"))["ok"] is None, "ask: no answer (timed out) → None")
    answer["v"] = None
    check((await op("ask", q="删掉吗？", r="L2"))["ok"] is None and [o["label"] for o in asked[-1][2]] == ["允许", "不允许"],
          "ask with risk L2 offers 允许 / 不允许")
    check((await op("ask", q="x", o=["1", "2", "3", "4", "5"]))["err"] == "invalid", "ask: at most 4 options")
    r = await op("notify", t="下载完成")
    check(r["ok"]["delivered"] == "subtitle" and notified[-1] == (pid, "下载完成", "notify"), "notify goes through the hub's notices")
    check((await op("say", t="好了"))["ok"]["delivered"] == "spoken", "notify.say speaks")
    quiet["on"] = True
    check((await op("notify", t="静默中"))["ok"]["delivered"] == "inbox", "in quiet mode a notification is only recorded")
    quiet["on"] = False
    check((await op("notify", t="x", l="shout"))["err"] == "invalid", "notify: unknown levels are refused")
    n_before = len(notified)
    res = [await op("notify", t=f"n{i}") for i in range(10)]
    check(any(x.get("err") == "rate_limited" for x in res) and len(notified) - n_before < 10,
          "notify is rate-limited (10 a minute per plugin)")
    check((await op("notify", plugin=b, t="x"))["err"] == "forbidden", "without the notify permission ctx.notify is refused")

    # ============================================================ tools
    section("P2-2 · ctx.tools.call")
    check((await op("tool", n="caps_l1", args={"q": 1}))["ok"] == {"l1": {"q": 1}}, "tools.call: its own L1 tool runs (nested in the host)")
    r = await op("tool", n="caps_l2")
    check(r["err"] == "needs_confirmation" and "ctx.ask" in r["msg"], "tools.call: its own L2 tool is refused (ask first, the brain does it)")
    check((await op("tool", n="code_echo"))["err"] == "forbidden", "tools.call: another plugin's tool is refused")
    for name in ("shell", "act_click", "see_screenshot", "vault_reveal", "tool_create", "ask_user", "connector_send"):
        check((await op("tool", n=name))["err"] == "forbidden", f"tools.call: built-in {name} is refused")
    r = await op("tool", n="info_search", args={"query": "x"})
    check(r["err"] == "forbidden" and "library" in r["msg"], "tools.call: library tools need the library permission")
    r = await op("tool", n="skill_list")
    check("ok" in r, "tools.call: an allowed read-only built-in runs")
    settings.store().set({"behavior.confirm_all": True})
    check((await op("tool", n="caps_l1"))["err"] == "needs_confirmation", "tools.call: 动手前都先确认 stops code tools here too")
    settings.store().set({"behavior.confirm_all": False})
    from genie_core.plugins.runtime import CtxError, Peer
    nt = Peer(pm.runtime, SimpleNamespace(id="x", manifest={"permissions": ["exec:python"]}))
    try:
        await caps.handle(nt, "tools.call", {"name": "skill_list"})
        check(False, "should refuse")
    except CtxError as e:
        check(e.code == "forbidden" and "tools" in e.message, "without the tools permission ctx.tools is refused")

    # ============================================================ connectors
    section("P2-2 · ctx.connectors")
    r = await op("cx.send", to="飞书助手", t="你好")
    check(r["ok"]["ok"] and cx.sent[-1] == ("cx1", "你好", f"plugin:{pid}"), "connectors.send through the hub, sender plugin:<id>")
    r = await op("cx.invoke", to="cx1", tr="run", args={"x": 1})
    check(r["ok"]["status"] == "done" and cx.invoked[-1] == ("cx1", "run", {"x": 1}), "connectors.invoke")
    check((await op("cx.send", to="nobody", t="x"))["err"] == "not_found", "an unknown connector is refused")
    check((await op("cx.send", plugin=b, to="cx1", t="x"))["err"] == "forbidden", "without the connectors permission ctx.connectors is refused")

    # ============================================================ net
    section("P2-2 · ctx.net（主机白名单）")
    r = await op("net.get", u=f"{base}/json", p={"key": "QUERYSECRET"})
    check(r["ok"]["a"] == 1 and r["ok"]["ua"] == f"OpenGenie-plugin/{pid}", "net.get: a listed host, JSON parsed, the plugin's User-Agent")
    r = await contrib.run_tool(a, a.tool("caps_async"), {"u": f"{base}/json", "u2": f"{base}/page"})
    check(r == {"a": 1, "page": "hello"}, "await ctx.net.get(…) in an async handler (two at once with gather)")
    check((await op("net.post", u=f"{base}/echo", j={"z": 2}))["ok"] == {"got": {"z": 2}}, "net.post with a JSON body")
    check((await op("net.get", u=f"{base}/redir-ok"))["ok"]["a"] == 1, "a redirect within the allowed host is followed")
    r = await op("net.get", u=f"{base}/redir-out")
    check(r["err"] == "forbidden" and "evil.example" in r["msg"], "a redirect to another host is refused")
    for url in (f"http://localhost:{port}/json", "https://example.com/", "http://user:pw@127.0.0.1/", "file:///etc/hosts"):
        check((await op("net.get", u=url))["err"] in ("forbidden", "invalid"), f"not on the list: {url}")
    r = await op("net.get", u=f"{base}/big")
    check(r["err"] == "too_big" and "200 KB" in r["msg"], "a response over 200 KB is refused")
    t0 = time.monotonic()
    r = await op("net.get", u=f"{base}/slow")
    check(r["err"] in ("network", "timeout") and time.monotonic() - t0 < 2.5, "requests time out (10 s in production, 1 s here)")
    r = await op("net.get", u=f"{base}/missing")
    check(r["err"] == "http_status" and "404" in r["msg"], "net.get raises on HTTP errors; net.request returns them")
    check((await op("net.req", u=f"{base}/missing"))["ok"]["status"] == 404, "…net.request gives the status")
    check((await op("net.get", plugin=b, u=f"{base}/json"))["err"] == "forbidden", "a plugin without network permissions gets nothing")
    plog = pm.logs(pid, 400)
    check(f"net GET http://127.0.0.1:{port}/json → 200" in plog and "QUERYSECRET" not in plog and "refused/failed: forbidden" in plog,
          "every request is audited in the plugin log (host and path, never the query)")
    from genie_core.plugins.ctx import host_allowed
    check(host_allowed("api.x.com", {"network:*"}) and not host_allowed("127.0.0.1:80", {"network:*"})
          and not host_allowed("localhost", {"network:*"}) and host_allowed("127.0.0.1:9", {"network:127.0.0.1"})
          and not host_allowed("127.0.0.1:9", {"network:127.0.0.1:8"}), "network:* is any public host; this Mac's addresses must be listed")

    # network:* never reaches this Mac — IPv6 loopback, v4-mapped, link-local, localhost spellings (review item 44)
    import socket as _socket
    from genie_core.plugins.ctx import CtxError as _CE, _fetch, split_host
    v6 = None
    if _socket.has_ipv6:
        class V6(ThreadingHTTPServer):
            address_family = _socket.AF_INET6
        try:
            v6 = V6(("::1", 0), Web)
            threading.Thread(target=v6.serve_forever, daemon=True).start()
        except OSError:
            v6 = None
    p6 = v6.server_address[1] if v6 else 9
    with _socket.socket() as s_:   # a closed local port: bound, never listened on
        s_.bind(("127.0.0.1", 0))
        closed = s_.getsockname()[1]

    def fetch(url, perms):
        try:
            return _fetch(url, "GET", {}, None, 2, set(perms), 200_000)["status"]
        except _CE as e:
            return e.code

    star = {"network:*"}
    for url in (f"http://[::1]:{p6}/json", "http://[::1]/", f"https://[::1]:{p6}/", "http://[0:0:0:0:0:0:0:1]/",
                f"http://[::ffff:127.0.0.1]:{closed}/", f"http://[::ffff:7f00:1]:{closed}/", "http://[::ffff:169.254.169.254]/",
                "http://[fe80::1]/", "http://[::]/", f"http://localhost:{closed}/", f"http://LOCALHOST:{closed}/",
                "http://localhost./", f"https://localhost.:{closed}/", f"http://foo.localhost:{closed}/", "http://foo.localhost/",
                "http://127.1/", "http://0x7f000001/", "http://2130706433/", "http://0/", "http://169.254.169.254/"):
        check(fetch(url, star) == "forbidden", f"network:* refuses {url}")
    check(not host_allowed("[::1]:8080", star) and not host_allowed("[::ffff:127.0.0.1]:80", star)
          and not host_allowed("[fe80::1%25en0]:80", star) and not host_allowed("[::1", star),
          "host_allowed: v6 loopback / v4-mapped / link-local / malformed are not public")
    check(host_allowed("api.x.com", star) and host_allowed("api.x.com:8443", star) and host_allowed("[2606:4700::1111]:443", star)
          and host_allowed("8.8.8.8", star), "network:* still allows public hosts (names, ports, v4, v6) — no request made")
    check(split_host("[::1]:8080") == ("::1", "8080") and split_host("LOCALHOST.:80") == ("localhost", "80")
          and split_host("::1") is None and split_host("[::1]x") is None and split_host("a:99999") is None,
          "split_host: bracketed v6 with port, lowercased, trailing dot dropped, malformed refused")
    if v6:
        check(fetch(f"http://[::1]:{p6}/json", {"network:[::1]"}) == 200, "network:[::1] reaches [::1] on any port")
        check(fetch(f"http://[::1]:{p6}/json", {f"network:[::1]:{p6}"}) == 200, "network:[::1]:PORT reaches that port")
        v6.shutdown()
    else:
        print("  (no IPv6 loopback here — the live [::1] fetches are skipped)")
    check(host_allowed(f"[::1]:{p6}", {"network:[::1]"}) and host_allowed("[::1]", {"network:[::1]"}),
          "network:[::1] matches [::1] with or without a port")
    check(fetch(f"http://[::1]:{closed}/", {f"network:[::1]:{p6}"}) == "forbidden"
          and not host_allowed(f"[::1]:{closed}", {f"network:[::1]:{p6}"}) and not host_allowed("[::1]", {f"network:[::1]:{p6}"}),
          "network:[::1]:PORT allows only that port")
    check(fetch(f"http://[::1]:{p6}/", {"network:127.0.0.1"}) == "forbidden" and fetch(f"http://127.0.0.1:{port}/json", {"network:[::1]"}) == "forbidden",
          "listing 127.0.0.1 doesn't open ::1 and vice versa")
    from genie_core.plugins.manifest import _check_permission
    check(_check_permission("network:[::1]") is None and _check_permission(f"network:[::1]:{p6}") is None
          and _check_permission("network:[zz]") and _check_permission("network:[::1]:99999"),
          "the manifest accepts network:[v6] and network:[v6]:port, rejects malformed ones")

    # ============================================================ events / unknown
    section("P2-2 · events.on 与权限")
    check((await op("ev.on", t="task.finished"))["err"] == "forbidden", "events.on: a topic without its events: permission is refused")
    check((await op("ev.on", t="lifecycle.startup"))["ok"] is True, "events.on: an allowed topic")
    jtext = json.dumps(journal().entries(kinds=("plugin",)), ensure_ascii=False)
    check("net GET" in jtext and "ctx.tools.call skill_list" in jtext and "asked the user" in jtext,
          "plugin actions are in Genie's journal (docs/11 §7.6)")

    # ============================================================ migrate with ctx, rollback of storage
    section("P2-2 · migrate 里的 ctx 与回滚")
    await op("st.set", k="old_key", v="v1")
    v2 = write_plugin(src / "caps2", manifest(pid, "caps", perms, tools, version="1.1.0", settings=sets),
                      {"main.py": CAPS_MAIN, "templates/hello.txt": "你好 {{name}}", "README.md": "caps"})
    pm.stage_update(pid, v2)
    await pm.stop_runtime(pid)
    pm.settle_update(pid, True)
    st = json.loads(store_file.read_text())
    check(st.get("new_key") == "v1" and "old_key" not in st, "migrate: ctx.storage works during a migration")
    check(st.get("notify_in_migrate") == "unavailable", "…but members that reach the user / network don't")
    a = pm.active[pid]
    await op("st.set", k="explode", v=True)
    before = store_file.read_text()
    v3 = write_plugin(src / "caps3", manifest(pid, "caps", perms, tools, version="1.2.0", settings=sets),
                      {"main.py": CAPS_MAIN, "templates/hello.txt": "你好 {{name}}", "README.md": "caps"})
    pm.stage_update(pid, v3)
    await pm.stop_runtime(pid)
    try:
        pm.settle_update(pid, True)
        check(False, "should roll back")
    except PluginError as e:
        check("迁移到一半出错" in str(e), "a migration failing half-way rolls the update back")
    check(store_file.read_text() == before and "half_done" not in json.loads(store_file.read_text()),
          "…including what it already changed in storage.json")
    a = pm.active[pid]
    check(pm.get(pid)["version"] == "1.1.0", "…and version 1.1.0 stays")

    # ============================================================ uninstall
    section("P2-2 · 卸载清理")
    r = await op("sec.get", k="token")
    hp = pm.runtime.hosts[pid].proc.pid
    pm.uninstall(pid)
    check(await wait_until(lambda: not alive(hp)), "uninstalling stops its process")
    check(await wait_until(lambda: f"p_{pid}_token" not in kc.items), "…and removes its Keychain entries")
    check(not any(k.startswith(f"plugin.{pid}.") for k in json.loads((TMP / "settings.json").read_text())), "…and its settings")
    srv.shutdown()


async def main() -> None:
    settings.use_dir(TMP, ROOT)
    toolbox.use_dir(TMP / "tools")
    skills.use_dir(TMP / "skills", None)
    pm = plugins_mod.use_dir(TMP / "plugins")
    reg = build_registry()
    pm.registry_get = reg.get
    bridge = FakeBridge()
    pm.bridge = bridge
    pm.runtime.limits = Limits(idle=60, backoff=(0.05, 0.1, 0.2), crash_window=120, crash_limit=5, ready=10,
                               lifecycle=5, event=5, stop_grace=2)
    task = Task(id="t1", text="test")
    ctx = SimpleNamespace(bridge=bridge, task=task, conductor=SimpleNamespace(brain=SimpleNamespace(registry=reg)))
    try:
        await p2_1(pm, reg, bridge, ctx)
        await p2_2(pm, reg, bridge, ctx)
    finally:
        await pm.runtime.stop_all()
    print(f"\nall {ok} checks passed ({TMP})")


if __name__ == "__main__":
    asyncio.run(main())
