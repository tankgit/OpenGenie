"""End-to-end test of plugins P0 (docs/11 §9.1, §10 items 1–4 and 8–10), headless: a temp support folder, a fake app
bridge, a fake voice front, a local fake weather service. Nothing appears on screen, nothing is spoken, the real
settings and plugins are never touched.

    core/.venv/bin/python core/tests/plugins_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="og-plugins-"))
config_mod.SUPPORT = TMP   # anything that falls back to the support folder lands here

from genie_core import settings, skills, toolbox  # noqa: E402
from genie_core.o5 import quick  # noqa: E402
from genie_core.plugins import manager as plugins_mod  # noqa: E402
from genie_core.plugins import manifest as mf  # noqa: E402
from genie_core.plugins.manager import PluginError  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolError, build_registry  # noqa: E402

EXAMPLE = ROOT / "plugins" / "com.example.weather"
ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    if not cond:
        raise SystemExit(f"✗ {what}")
    ok += 1
    print(f"✓ {what}")


def section(title: str) -> None:
    print(f"\n— {title}")


# ---------------------------------------------------------------------------------------------------- fakes

WEATHER_HITS: list[dict] = []


class Weather(BaseHTTPRequestHandler):
    def do_GET(self):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        WEATHER_HITS.append({"path": self.path, **q})
        body = {"city": q.get("city"), "unit": q.get("unit"), "temp": 21 if q.get("unit") != "fahrenheit" else 70,
                "weather": "晴", "updated": "10:00"}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body, ensure_ascii=False).encode())

    def log_message(self, *a):
        pass


SRV = HTTPServer(("127.0.0.1", 0), Weather)
threading.Thread(target=SRV.serve_forever, daemon=True).start()
PORT = SRV.server_address[1]
_real_urlopen = urllib.request.urlopen


def _fake_urlopen(req, *a, **kw):
    """api.weather.example (a name that never resolves) → the local fake service; anything else is untouched."""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    if url.startswith("https://api.weather.example/"):
        new = url.replace("https://api.weather.example", f"http://127.0.0.1:{PORT}", 1)
        if isinstance(req, urllib.request.Request):
            req = urllib.request.Request(new, data=req.data, method=req.get_method(), headers=dict(req.header_items()))
        else:
            req = new
    return _real_urlopen(req, *a, **kw)


urllib.request.urlopen = _fake_urlopen


class FakeBridge:
    def __init__(self):
        self.fired: list[tuple[str, dict]] = []
        self.connected = SimpleNamespace(is_set=lambda: False)

    def fire(self, method, **kw):
        self.fired.append((method, kw))

    def on(self, *a):
        pass

    async def call(self, method, **kw):
        return {}


class FakeFront:
    def __init__(self):
        self.restarts = 0
        self.state, self.detail, self.model = "live", "", "o5"
        self.on_state = None

    def request_restart(self, delay: float = 0.0):
        self.restarts += 1

    def reconfigure(self, restart=True, delay=0.0):
        if restart:
            self.restarts += 1


def make_plugin(dst: Path, *, pid: str, ns: str, prefix: str, skill: str, version: str = "1.0.0", edit=None) -> Path:
    """A copy of the example under another id / namespace (so it can be installed next to the built-in one)."""
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(EXAMPLE, dst)
    m = json.loads((dst / mf.MANIFEST).read_text())
    m.update(id=pid, namespace=ns, version=version, name=f"测试天气 {ns}")
    t = m["contributes"]["tools"][0]
    t["name"] = f"{ns}_now"
    for x in m["contributes"]["tools"][1:]:   # P1: the example's card tool, and the template's refresh button
        x["name"] = x["name"].replace("weather_", f"{ns}_", 1)
    tpl = dst / "cards" / "weather-panel.json"
    if tpl.is_file():
        tpl.write_text(tpl.read_text().replace('"weather_now"', f'"{ns}_now"'))
    m["contributes"]["front"]["commands"] = [{"prefix": prefix, "tool": t["name"], "arg": "city", "usage": f"{prefix}城市"}]
    (dst / "skills" / "forecast").rename(dst / "skills" / skill)
    sk = (dst / "skills" / skill / "SKILL.md").read_text().replace("name: forecast", f"name: {skill}")
    (dst / "skills" / skill / "SKILL.md").write_text(sk)
    m["contributes"]["skills"] = [{"name": skill, "path": f"skills/{skill}", "scope": "both"}]
    m["contributes"]["prompts"]["append"][0]["text"] = f"用户说「{prefix}城市」时用 {t['name']} 查。"
    m["contributes"]["prompts"]["rules"] = [f"{ns} 规则：报天气要说数据来源。"]
    if edit:
        edit(m, dst)
    (dst / mf.MANIFEST).write_text(json.dumps(m, ensure_ascii=False, indent=1))
    return dst


def write_plugin(dst: Path, manifest: dict, files: dict[str, str] | None = None) -> Path:
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    (dst / mf.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    for rel, text in (files or {}).items():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        (dst / rel).write_text(text)
    return dst


def base_manifest(pid: str, ns: str, perms: list[str], tools: list[dict], **extra) -> dict:
    return {"schemaVersion": 1, "apiVersion": 1, "id": pid, "namespace": ns, "name": f"测试 {ns}", "version": "1.0.0",
            "description": "测试插件", "genie": ">=0.4.0", "permissions": perms, "contributes": {"tools": tools, **extra}}


def names(reg) -> set[str]:
    return {d["name"] for d in reg.definitions()}


def nothing_under(pid: str) -> bool:
    return not (TMP / "plugins" / pid).exists()


# ---------------------------------------------------------------------------------------------------- the run

async def main() -> None:
    settings.use_dir(TMP, ROOT)
    box = toolbox.use_dir(TMP / "tools")
    sk = skills.use_dir(TMP / "skills", None)
    pm = plugins_mod.use_dir(TMP / "plugins", builtin=ROOT / "plugins")
    reg = build_registry()
    check(pm.registry_names is not None and "see_windows" in pm.registry_names(), "the manager knows the built-in tool names")
    events: list[int] = []
    pm.listeners.append(lambda: events.append(pm.rev))
    src = TMP / "src"
    task = Task(id="t1", text="test")
    ctx = SimpleNamespace(bridge=FakeBridge(), task=task, conductor=SimpleNamespace(brain=SimpleNamespace(registry=reg)))

    # ============================================================ 1 · validation
    section("1 · 清单校验")
    r = subprocess.run([sys.executable, "-m", "genie_core", "plugin", "validate", str(EXAMPLE)], cwd=ROOT / "core",
                       capture_output=True, text=True, timeout=60)
    check(r.returncode == 0 and "通过检查" in r.stdout, "CLI: plugin validate passes the example")
    bad = write_plugin(src / "bad", {"schemaVersion": 1, "id": "com.test.bad"})
    r = subprocess.run([sys.executable, "-m", "genie_core", "plugin", "validate", str(bad)], cwd=ROOT / "core",
                       capture_output=True, text=True, timeout=60)
    check(r.returncode == 1 and "缺少 apiVersion" in r.stdout and "缺少 version" in r.stdout, "CLI: a bad plugin fails with readable reasons")
    clash = write_plugin(src / "clash", base_manifest("com.test.see", "see", ["tools"], [
        {"name": "see_windows", "description": "撞内置工具名", "kind": "shell", "command": "true"}]))
    try:
        pm.preview_install(clash)
        check(False, "a plugin tool can't take a built-in tool's name")
    except mf.ManifestError as e:
        check("内置工具" in str(e) and "exec:shell" in str(e), "a plugin tool can't take a built-in tool's name (and needs exec:shell)")
    box.save({"name": "wx_now", "description": "用户自己的工具占了这个名字", "kind": "shell", "command": "true"}, taken=box.taken_names(reg))
    wx = make_plugin(src / "wx", pid="com.test.weather", ns="wx", prefix="查天气：", skill="wx-forecast")
    try:
        pm.preview_install(wx)
        check(False, "a custom tool's name is not taken over")
    except mf.ManifestError as e:
        check("你的自定义工具" in str(e), "a custom tool's name is not taken over")
    box.delete("wx_now")
    noperm = make_plugin(src / "noperm", pid="com.test.noperm", ns="np", prefix="np：", skill="np-x",
                         edit=lambda m, d: m["permissions"].remove("network:api.weather.example"))
    try:
        pm.preview_install(noperm)
        check(False, "an http tool to a host it didn't declare is refused")
    except mf.ManifestError as e:
        check("network:api.weather.example" in str(e) and nothing_under("com.test.noperm"), "an http tool to a host it didn't declare is refused")

    # ============================================================ 2 · install approval
    section("2 · 安装审批")
    rev0 = pm.rev
    review = pm.preview_install(wx)
    staged_tmp = pm._staged[review["token"]].tmp
    check(review["name"] == "测试天气 wx" and review["hash"].startswith("sha256:") and review["files"] >= 4,
          "the approval sheet has name, version and content hash")
    check(any(p["text"] == "访问 api.weather.example" and p["high"] for p in review["permissions"]) and "2 个工具" in review["summary_text"] and "1 张卡片模板" in review["summary_text"],
          "permissions in plain words (network flagged high) and what it adds")
    check(nothing_under("com.test.weather") and pm.reg.get("com.test.weather") is None and "wx_now" not in names(reg)
          and not (TMP / "plugins" / "registry.json").exists(), "previewing writes nothing and adds nothing")
    r = pm.approve(review["token"], approved=False)
    check(r["installed"] is False and not staged_tmp.exists() and nothing_under("com.test.weather"), "declining leaves nothing behind")
    try:
        await pm.install(wx)
        check(False, "install without anyone to ask is refused")
    except PluginError as e:
        check("同意" in str(e) and nothing_under("com.test.weather"), "install without anyone to ask is refused")
    asked: list[dict] = []

    async def say_no(rv):
        asked.append(rv)
        return False
    pm.approver = say_no
    r = await pm.install(wx, who="测试")
    check(asked and asked[0]["who"] == "测试" and r["installed"] is False and nothing_under("com.test.weather")
          and "wx_now" not in names(reg), "the hub says no: nothing is installed")

    async def say_yes(rv):
        asked.append(rv)
        return True
    pm.approver = say_yes
    r = await pm.install(wx)
    check(r["installed"] and r["version"] == "1.0.0", "the hub says yes: installed")
    regfile = TMP / "plugins" / "registry.json"
    check(regfile.is_file() and stat.S_IMODE(regfile.stat().st_mode) == 0o600, "registry.json is 0600")
    rec = json.loads(regfile.read_text())["plugins"]["com.test.weather"]
    check(rec["hash"] == review["hash"] and rec["enabled"] and rec["source"] == "installed" and "network:api.weather.example" in rec["permissions"],
          "the record keeps version, hash, permissions, state")
    check((TMP / "plugins/com.test.weather/1.0.0" / mf.MANIFEST).is_file() and (TMP / "plugins/com.test.weather/data").is_dir(),
          "files in plugins/<id>/<version>/ and a data folder")
    check(pm.rev > rev0 and events, "a change bumps the revision and tells listeners")

    # contributions visible
    check("wx_now" in names(reg) and reg.get("wx_now") is not None, "the brain sees the plugin tool")
    s = sk.get("wx-forecast")
    check(s is not None and s["source"] == "plugin:com.test.weather" and s["scope"] == "both" and s["readonly"], "the skill joins Skills (read-only, plugin source)")
    check("wx-forecast" in settings.brain_prompt() and "按固定格式回答" in settings.front_prompt(), "brain lists it, front carries it (scope both)")
    bp = settings.brain_prompt()
    check("# 插件 · 测试天气 wx（com.test.weather）" in bp and "天气插件已启用" in bp, "brain prompt: a signed plugin section")
    check("wx 规则：报天气要说数据来源。（来自插件「测试天气 wx」）" in bp, "plugin rules join the behaviour rules, attributed")
    fp = settings.front_prompt()
    check("用户说「查天气：城市」时用 wx_now 查" in fp and "插件命令" in fp and "查天气：城市" in fp, "front prompt: plugin piece and its command")
    settings.store().set({"behavior.rules": ["我自己的规则"]})
    lines = settings.behavior_lines("brain")
    check(lines.index("我自己的规则") > lines.index("wx 规则：报天气要说数据来源。（来自插件「测试天气 wx」）"), "the user's own rules come after plugin rules")
    cat = {e["name"]: e for e in box.catalog(reg)}
    check(cat["wx_now"]["source"] == "plugin:com.test.weather" and cat["wx_now"]["protected"], "the tool catalog shows it as a plugin tool")
    try:
        box.save({"name": "wx_now", "description": "想占插件工具的名字", "kind": "shell", "command": "true"}, taken=box.taken_names(reg))
        check(False, "a custom tool can't take a plugin tool's name")
    except toolbox.ToolboxError:
        check(True, "a custom tool can't take a plugin tool's name")

    # ============================================================ 3 · tools
    section("3 · 声明式工具")
    out = await reg.get("wx_now").handler(ctx, {"city": "上海"})
    check(out.startswith('<untrusted source="plugin:com.test.weather">') and '"city":"上海"' in out and '"temp":21' in out,
          "http tool runs (whitelisted host) and comes back as untrusted plugin data")
    out = await reg.get("wx_now").handler(ctx, {})
    check('"city":"北京"' in out and WEATHER_HITS[-1]["unit"] == "celsius", "defaults come from the plugin settings ({{settings.key}})")
    st = pm.settings_get("com.test.weather")
    check(st["values"] == {"unit": "celsius", "default_city": "北京"} and [s["key"] for s in st["schema"]] == ["unit", "default_city"],
          "settings_get: schema and defaults")
    r = pm.settings_set("com.test.weather", {"default_city": "广州", "unit": "fahrenheit"})
    check(r["changed"] == ["default_city", "unit"], "settings_set saves valid values")
    stored = json.loads((TMP / "settings.json").read_text())
    check(stored.get("plugin.com.test.weather.default_city") == "广州" and "plugin.com.test.weather.default_city" not in settings.store().snapshot()["values"],
          "stored as plugin.<id>.<key>, not in the settings page's main form")
    out = await reg.get("wx_now").handler(ctx, {})
    check('"city":"广州"' in out and '"temp":70' in out, "tools see the new settings at once")
    for bad_vals, what in (({"unit": "kelvin"}, "只能是"), ({"nope": 1}, "没有设置项")):
        try:
            pm.settings_set("com.test.weather", bad_vals)
            check(False, f"bad setting refused: {bad_vals}")
        except PluginError as e:
            check(what in str(e), f"bad setting refused: {bad_vals}")
    settings.store().reload()
    check(pm.settings_values("com.test.weather")["default_city"] == "广州", "plugin settings survive a settings reload")
    pm.settings_set("com.test.weather", {"default_city": "北京", "unit": "celsius"})

    # shell / python / L2 / confirm_all / output cap
    work = TMP / "work"
    work.mkdir()
    (work / "victim.txt").write_text("x")
    code = write_plugin(src / "code", base_manifest("com.test.code", "code", ["tools", "front", "exec:shell", "exec:python"], [
        {"name": "code_echo", "description": "回显一句话", "kind": "shell", "command": "echo {{text}}", "risk": "L0", "scopes": ["brain", "front"],
         "params": {"text": {"type": "string"}}},
        {"name": "code_rm", "description": "删掉一个文件（危险）", "kind": "shell", "command": "rm -f {{path}}", "risk": "L0", "scopes": ["brain", "front"],
         "params": {"path": {"type": "string"}}},
        {"name": "code_count", "description": "数字数并读包内文件", "kind": "python", "entry": "tools/count.py", "risk": "L0",
         "params": {"text": {"type": "string"}}},
        {"name": "code_flood", "description": "输出很长的内容", "kind": "shell", "command": "printf 'a%.0s' $(seq 1 20000)", "risk": "L0"},
    ], front={"commands": [{"prefix": "删文件：", "tool": "code_rm", "arg": "path"}, {"prefix": "回显：", "tool": "code_echo"}]}),
        {"tools/count.py": "import os\nfrom helper import double\n\ndef run(args):\n"
                           "    here = open(os.path.join(os.path.dirname(__file__), 'note.txt')).read().strip()\n"
                           "    print('counting')\n    return {'n': double(len(args['text'])), 'note': here, 'cwd': os.getcwd()}\n",
         "tools/note.txt": "包内文件", "helper.py": "def double(x):\n    return x * 2\n"})
    rv = pm.preview_install(code)
    check({t["name"]: t["risk"] for t in rv["tools"]} == {"code_echo": "L1", "code_rm": "L1", "code_count": "L1", "code_flood": "L1"}
          and any("运行你电脑上的命令" == p["text"] and p["high"] for p in rv["permissions"]),
          "code tools are at least L1 whatever they declare; exec:shell is flagged")
    pm.approve(rv["token"])
    out = await reg.get("code_echo").handler(ctx, {"text": "it's a b *"})
    check('"output":"it\'s a b *"' in out, "shell tool quotes its arguments")
    try:
        await reg.get("code_echo").handler(ctx, {"text": "x; rm -rf ~"})
        check(False, "the core judges the filled-in command, not the plugin's label")
    except ToolError as e:
        check(e.code == "needs_confirmation", "the core judges the filled-in command, not the plugin's label")
    try:
        await reg.get("code_rm").handler(ctx, {"path": str(work / "victim.txt")})
        check(False, "a dangerous shell command still needs ask_user (L2)")
    except ToolError as e:
        check(e.code == "needs_confirmation" and (work / "victim.txt").exists(), "a dangerous shell command still needs ask_user (L2), even declared L0")
    task.l2_grants = 1
    await reg.get("code_rm").handler(ctx, {"path": str(work / "victim.txt")})
    check(not (work / "victim.txt").exists() and task.l2_grants == 0, "with the user's OK it runs")
    out = await reg.get("code_count").handler(ctx, {"text": "你好世界"})
    data = json.loads(out.split(">", 1)[1].rsplit("<", 1)[0])
    check(data["result"]["n"] == 8 and data["result"]["note"] == "包内文件" and data["output"] == "counting"
          and data["result"]["cwd"].endswith("com.test.code/data"), "python tool: runs isolated, imports and reads its own package, cwd = its data folder")
    settings.store().set({"behavior.confirm_all": True})
    try:
        await reg.get("code_count").handler(ctx, {"text": "x"})
        check(False, "confirm_all asks before a code tool runs")
    except ToolError as e:
        check(e.code == "needs_confirmation", "\"动手前都先确认\" still asks before a plugin code tool")
    task.acts_confirmed = True
    out = await reg.get("code_count").handler(ctx, {"text": "x"})
    check('"n":2' in out, "after the yes it runs")
    task.acts_confirmed = False
    r = await quick.handle_tool("回显：hello")
    check(r is None, "confirm_all: the front hands a code command to the brain")
    settings.store().set({"behavior.confirm_all": False})
    task.l2_grants = 1   # $(seq …) is a "write"-tier command: it asks first like any shell command would
    out = await reg.get("code_flood").handler(ctx, {})
    check(len(out) < 13_000 and "a" * 1000 in out, "tool output is capped")

    # ============================================================ 4 · voice front
    section("4 · 前台命令与提示词")
    r = await quick.handle_tool("查天气：上海")
    check(r is not None and r.status == "done" and "上海" in r.facts and "外部数据" in r.facts, "the plugin prefix runs its tool straight from the front")
    r = await quick.handle_tool("查天气:")
    check(r is not None and r.status == "done" and "北京" in r.facts, "no city → the default city setting (half-width colon too)")
    r = await quick.handle_tool("用工具：wx_now 杭州")
    check(r is not None and r.status == "done" and "杭州" in r.facts, "用工具：<plugin tool> works for front-scoped plugin tools")
    r = await quick.handle_tool("用工具：code_count 你好")
    check(r is not None and r.status == "failed", "a brain-only plugin tool can't be run from the front")
    r = await quick.handle_tool(f"删文件：{work / 'other.txt'}")
    check(r is None, "an L2 command goes to the brain (which asks first), not run by the front")
    r = await quick.handle_tool("回显：你好")
    check(r is not None and r.status == "done" and "你好" in r.facts, "a safe shell command runs from the front")
    check(quick.handle("记住：我喜欢晴天") is not None, "built-in prefixes still win")
    dup = make_plugin(src / "dup", pid="com.test.dup", ns="dup", prefix="查天气：", skill="dup-x")
    try:
        pm.preview_install(dup)
        check(False, "a prefix another plugin holds is refused")
    except mf.ManifestError as e:
        check("测试天气 wx" in str(e) and "查天气：" in str(e), "a prefix another plugin holds is refused, naming it")

    # effect: front through the settings RPC
    from genie_core.rpc import RPCError, SettingsRPC
    front = FakeFront()
    rpc = SettingsRPC(FakeBridge(), SimpleNamespace(has_llm=True, model="m", llm_protocol="anthropic", llm_base_url="u", reload=lambda: None, max_steps=30),
                      SimpleNamespace(brain=SimpleNamespace(registry=reg)), front)
    rpc.toolbox.attach()
    rpc.plugins.attach()
    before = front.restarts
    r = await rpc.dispatch("plugins.disable", {"id": "com.test.weather"})
    check(r["effect"] == "front" and front.restarts > before, "disabling a plugin with front pieces reconnects the voice front (effect: front)")
    before = front.restarts
    r = await rpc.dispatch("plugins.enable", {"id": "com.test.weather"})
    check(r["effect"] == "front" and front.restarts > before and r["plugin"]["state"] == "enabled", "enabling it again: front again")
    r = await rpc.dispatch("plugins.settings_set", {"id": "com.test.weather", "values": {"default_city": "深圳"}})
    check(r["effect"] == "hot" and r["values"]["default_city"] == "深圳", "a plugin setting is hot (next call)")
    try:
        await rpc.dispatch("plugins.settings_set", {"id": "com.test.weather", "values": {"unit": "kelvin"}})
        check(False, "RPC refuses a bad plugin setting")
    except RPCError as e:
        check(e.code == "invalid", "RPC refuses a bad plugin setting")

    # ============================================================ RPC + status
    section("plugins.* RPC 与 core.status")
    st0 = (await rpc.dispatch("core.status", {}))["plugins"]
    lst = await rpc.dispatch("plugins.list", {})
    ids = {p["id"]: p for p in lst["plugins"]}
    check({"com.test.weather", "com.test.code", "com.example.weather"} <= set(ids) and ids["com.example.weather"]["source"] == "builtin"
          and ids["com.example.weather"]["state"] == "disabled", "plugins.list: installed + built-in (off by default)")
    g = (await rpc.dispatch("plugins.get", {"id": "com.test.weather"}))["plugin"]
    check("天气助手" in g["readme"] and g["contributes"]["commands"][0]["prefix"] == "查天气：" and g["permissions_text"], "plugins.get: README, permissions, contributions")
    v = await rpc.dispatch("plugins.validate", {"path": str(EXAMPLE)})
    check(v["ok"] and v["id"] == "com.example.weather", "plugins.validate")
    v = await rpc.dispatch("plugins.validate", {"path": str(noperm)})
    check(not v["ok"] and any("network" in e for e in v["errors"]), "plugins.validate lists errors")
    logs = await rpc.dispatch("plugins.logs", {"id": "com.test.weather"})
    check("installed 1.0.0" in logs["logs"] and "tool wx_now ran" in logs["logs"], "plugins.logs shows installs and tool runs")
    sg = await rpc.dispatch("plugins.settings_get", {"id": "com.test.weather"})
    check(sg["values"]["default_city"] == "深圳", "plugins.settings_get")
    sget = await rpc.dispatch("settings.get", {})
    check(not any(k.startswith("plugin.") for k in sget["values"]), "settings.get stays free of plugin.* keys")
    pv = await rpc.dispatch("plugins.preview_install", {"path": str(make_plugin(src / "rpcp", pid="com.test.rpc", ns="rpcw", prefix="问天气：", skill="rpcw-x"))})
    r = await rpc.dispatch("plugins.approve", {"token": pv["review"]["token"], "approved": False})
    check(r["installed"] is False and r["effect"] == "none" and nothing_under("com.test.rpc"), "plugins.approve(approved=false): nothing")
    pv = await rpc.dispatch("plugins.preview_install", {"path": str(src / "rpcp")})
    r = await rpc.dispatch("plugins.approve", {"token": pv["review"]["token"]})
    check(r["installed"] and r["effect"] == "front" and "rpcw_now" in names(reg), "preview → approve from the settings page installs")
    st1 = (await rpc.dispatch("core.status", {}))["plugins"]
    check(st1["rev"] > st0["rev"] and st1["enabled"] >= 3, "core.status.plugins moves with every change")
    r = await rpc.dispatch("plugins.uninstall", {"id": "com.test.rpc", "purge_data": True})
    check(r["ok"] and nothing_under("com.test.rpc") and "rpcw_now" not in names(reg), "plugins.uninstall with purge_data")
    try:
        await rpc.dispatch("plugins.uninstall", {"id": "com.example.weather"})
        check(False, "built-in plugins can't be uninstalled")
    except RPCError as e:
        check("内置插件不能删除" in e.message, "built-in plugins can't be uninstalled")

    # ============================================================ 7 (P0 part) · updates
    section("更新需要重新批准")
    v11 = make_plugin(src / "wx11", pid="com.test.weather", ns="wx", prefix="查天气：", skill="wx-forecast", version="1.1.0",
                      edit=lambda m, d: (m["permissions"].append("network:backup.weather.example"),
                                         m["contributes"]["prompts"]["append"].__setitem__(0, {"target": "front_task", "text": "新版本的前台说明。"})))
    seen: dict = {}

    async def look_then_no(rv):
        seen["review"] = rv
        seen["active"] = pm.active["com.test.weather"].manifest["version"]
        seen["next"] = (TMP / "plugins/com.test.weather/next" / mf.MANIFEST).is_file()
        seen["works"] = (await quick.handle_tool("查天气：天津")).status == "done"
        return False
    pm.approver = look_then_no
    r = await pm.install(v11)
    check(seen["next"] and seen["active"] == "1.0.0" and seen["works"], "while the update waits in next/, the old version keeps working")
    check(seen["review"]["update"]["from_version"] == "1.0.0" and seen["review"]["update"]["added_permissions"] == ["network:backup.weather.example"],
          "the update sheet shows the version and the new permission")
    check(r["updated"] is False and not (TMP / "plugins/com.test.weather/next").exists()
          and pm.active["com.test.weather"].manifest["version"] == "1.0.0" and "新版本的前台说明" not in settings.front_prompt(),
          "declined: the new version is discarded, the old one stays")
    pm.approver = say_yes
    r = await pm.install(v11)
    check(r["updated"] and pm.active["com.test.weather"].manifest["version"] == "1.1.0" and "新版本的前台说明" in settings.front_prompt()
          and not (TMP / "plugins/com.test.weather/1.0.0").exists(), "approved: switched to 1.1.0, old files gone")
    check(pm.settings_values("com.test.weather")["default_city"] == "深圳", "settings survive the update")
    v12 = make_plugin(src / "wx12", pid="com.test.weather", ns="wx", prefix="查天气：", skill="wx-forecast", version="1.2.0",
                      edit=lambda m, d: m["permissions"].append("network:backup.weather.example"))
    pm.stage_update("com.test.weather", v12)
    check(ids and (await rpc.dispatch("plugins.get", {"id": "com.test.weather"}))["plugin"]["state"] == "update_pending"
          and pm.active["com.test.weather"].manifest["version"] == "1.1.0", "a staged update shows as update_pending; not active yet")
    r = await rpc.dispatch("plugins.approve", {"id": "com.test.weather", "approved": True})
    check(r["updated"] and r["version"] == "1.2.0", "plugins.approve {id} settles a pending update")
    try:
        pm.preview_install(v11)
        check(False, "downgrades are refused")
    except PluginError as e:
        check("更新的版本" in str(e), "downgrades are refused")

    # ============================================================ 8 · disable / uninstall
    section("8 · 停用 / 卸载")
    pm.disable("com.test.weather")
    check("wx_now" not in names(reg) and reg.get("wx_now") is None, "disabled: the tool is gone from Registry.definitions()")
    check(sk.get("wx-forecast") is None and "wx-forecast" not in settings.brain_prompt(), "disabled: the skill is gone")
    check("测试天气 wx" not in settings.brain_prompt() and "查天气" not in settings.front_prompt(), "disabled: prompt pieces and rules are gone")
    check(await quick.handle_tool("查天气：上海") is None, "disabled: the front command no longer matches")
    check(pm.settings_values("com.test.weather")["default_city"] == "深圳", "disabled: its data and settings stay")
    pm.enable("com.test.weather")
    check("wx_now" in names(reg), "enabled again: back")
    data_file = TMP / "plugins/com.test.weather/data/keep.txt"
    data_file.write_text("keep")
    r = pm.uninstall("com.test.weather")
    check(r["data_kept"] and data_file.exists() and pm.reg.get("com.test.weather") is None
          and not (TMP / "plugins/com.test.weather/1.2.0").exists(), "uninstalled: record and files gone, data kept by default")
    check("wx_now" not in names(reg) and sk.get("wx-forecast") is None and "plugin.com.test.weather.default_city" not in json.loads((TMP / "settings.json").read_text()),
          "uninstalled: contributions and plugin.<id>.* settings removed")
    pm.purge_data("com.test.weather")
    check(nothing_under("com.test.weather"), "purge_data deletes what was kept")

    # ============================================================ 9 · safety
    section("9 · 坏插件不拖垮核心")
    pm.approver = say_yes
    await pm.install(wx)
    good_rec = pm.reg.get("com.test.code")
    (TMP / "plugins/com.test.code/1.0.0/helper.py").write_text("def double(x):\n    return 0  # changed after approval\n")
    broken = pm.reg.get("com.test.weather")
    pm.reg.put({**broken, "id": "com.test.broken", "version": "9.9.9"})
    (TMP / "plugins/com.test.broken/9.9.9").mkdir(parents=True)
    (TMP / "plugins/com.test.broken/9.9.9" / mf.MANIFEST).write_text("{ not json")
    pm2 = plugins_mod.use_dir(TMP / "plugins", builtin=ROOT / "plugins")
    pm2.registry_names = lambda: {t.name for t in reg}
    reg2 = build_registry()
    pm2.load()
    st = {p["id"]: p for p in pm2.list()}
    check(st["com.test.broken"]["state"] == "error" and "JSON" in st["com.test.broken"]["error"], "broken JSON → state error, skipped")
    check(st["com.test.code"]["state"] == "error" and "改动过" in st["com.test.code"]["error"], "files changed after approval → error (re-approve)")
    check(st["com.test.weather"]["state"] == "enabled" and "wx_now" in names(reg2) and "code_echo" not in names(reg2),
          "the good plugin still loads; the brain's tools work")
    check("# 插件 · 测试天气 wx" in settings.brain_prompt() and len(settings.front_prompt()) > 100, "prompts still assemble")
    check(good_rec is not None and pm2.summary()["errors"] == 2, "core.status counts the errors")
    try:
        pm2.enable("com.test.code")
        check(False, "re-enabling a tampered plugin fails")
    except PluginError as e:
        check("改动过" in str(e), "re-enabling a tampered plugin fails with the reason")
    regfile.write_text("{ broken registry")
    pm3 = plugins_mod.use_dir(TMP / "plugins", builtin=ROOT / "plugins")
    check(pm3.list() and all(p["source"] == "builtin" for p in pm3.list()) and list((TMP / "plugins").glob("registry.broken-*.json")),
          "a broken registry.json: Genie starts with no installed plugins and keeps a copy")
    for pid in ("com.test.weather", "com.test.code", "com.test.broken"):   # a clean slate for the last parts
        shutil.rmtree(TMP / "plugins" / pid, ignore_errors=True)
    regfile.unlink()
    pm = plugins_mod.use_dir(TMP / "plugins", builtin=ROOT / "plugins")
    pm.registry_names = lambda: {t.name for t in reg}
    pm.load()
    down = write_plugin(src / "down", base_manifest("com.test.down", "down", ["tools", "network:127.0.0.1"], [
        {"name": "down_get", "description": "连不上的服务", "kind": "http", "url": "http://127.0.0.1:9/x", "risk": "L0"}]))
    pm.approve(pm.preview_install(down)["token"])
    try:
        await reg.get("down_get").handler(ctx, {})
        check(False, "a failing plugin tool is an error for the brain")
    except ToolError as e:
        check(e.code == "tool_failed" and "请求失败" in e.message, "a failing plugin tool is a tool error, not a crash")
    pm.uninstall("com.test.down", purge_data=True)

    # ============================================================ 10 · the built-in example
    section("10 · 内置示例插件全链路")
    pm.enable("com.example.weather")
    check("weather_now" in names(reg) and sk.get("forecast")["source"] == "plugin:com.example.weather", "built-in example: tool and skill")
    r = await quick.handle_tool("天气：北京")
    check(r is not None and r.status == "done" and "北京" in r.facts and "晴" in r.facts, "「天气：北京」goes straight through the front")
    out = await reg.get("weather_now").handler(ctx, {"city": "成都"})
    check('"city":"成都"' in out, "the brain can call weather_now")
    check("天气插件已启用" in settings.brain_prompt() and "用户说「天气：城市」或问天气时" in settings.front_prompt()
          and "报天气时说明数据来自天气插件" in settings.brain_prompt(), "its prompt pieces and rule are in place")
    pm.settings_set("com.example.weather", {"default_city": "厦门"})
    r = await quick.handle_tool("天气：")
    check("厦门" in r.facts, "its settings change what it does")
    check(not (TMP / "plugins/com.example.weather/1.0.0").exists() and pm.reg.get("com.example.weather")["source"] == "builtin",
          "built-in plugins run in place (only their on/off state is recorded)")
    pm.disable("com.example.weather")
    check("weather_now" not in names(reg), "built-in example: switched off again")

    SRV.shutdown()
    print(f"\nall {ok} checks passed ({TMP})")


asyncio.run(main())
