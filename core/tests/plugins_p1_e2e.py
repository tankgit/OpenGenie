"""End-to-end test of plugins P1 (docs/11 §9.2; §10 items 5–7): card templates and card tools, card sets (presets),
plugin services, themes, the built-in presets and updates through next/ — headless: a temp support folder, a fake app
bridge that records what would be shown, a fake weather service. Nothing appears on screen, nothing is spoken.

    core/.venv/bin/python core/tests/plugins_p1_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import shutil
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

TMP = Path(tempfile.mkdtemp(prefix="og-plugins-p1-"))
config_mod.SUPPORT = TMP

from genie_core import settings, skills, toolbox  # noqa: E402
from genie_core.o5 import quick  # noqa: E402
from genie_core.plugins import cards as cards_mod  # noqa: E402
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


def refused(fn, *needles: str) -> str:
    try:
        fn()
    except (mf.ManifestError, PluginError, cards_mod.SlotError) as e:
        missing = [n for n in needles if n not in str(e)]
        if missing:
            raise SystemExit(f"✗ expected {missing} in: {e}")
        return str(e)
    raise SystemExit(f"✗ should have been refused: {needles}")


# ---------------------------------------------------------------------------------------------------- fakes

class Weather(BaseHTTPRequestHandler):
    def do_GET(self):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        body = {"city": q.get("city"), "temp": 21, "weather": "晴"}
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body, ensure_ascii=False).encode())

    def log_message(self, *a):
        pass


SRV = HTTPServer(("127.0.0.1", 0), Weather)
threading.Thread(target=SRV.serve_forever, daemon=True).start()
_real_urlopen = urllib.request.urlopen


def _fake_urlopen(req, *a, **kw):
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    if url.startswith("https://api.weather.example/"):
        new = url.replace("https://api.weather.example", f"http://127.0.0.1:{SRV.server_address[1]}", 1)
        req = urllib.request.Request(new, method="GET", headers=dict(req.header_items())) if isinstance(req, urllib.request.Request) else new
    return _real_urlopen(req, *a, **kw)


urllib.request.urlopen = _fake_urlopen


class FakeBridge:
    """The app: ui.card hands out c_N ids and remembers the spec; the saved-cards calls keep a little store."""
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fired: list[tuple[str, dict]] = []
        self.cards: dict[str, dict] = {}
        self.saved: list[dict] = [{"id": "mine", "title": "我自己保存的", "spec": {"title": "我的"}}]   # SavedCards
        self.n = 0
        self.up = True
        self.connected = SimpleNamespace(is_set=lambda: self.up)

    def fire(self, method, **kw):
        self.fired.append((method, kw))
        if method == "cards.preset_remove":
            self._remove(kw["origin_prefix"])

    def _remove(self, prefix):
        self.saved = [e for e in self.saved if not str(e.get("origin") or "").startswith(prefix)]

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
        if method == "cards.preset_place":   # Cards.placePreset / SavedCards.importPreset
            ids, added = [], 0
            for c in kw["cards"]:
                have = next((e for e in self.saved if e.get("origin") == kw["origin"] and e.get("presetKey") == c["key"]), None)
                if have is None:
                    have = {"id": f"s{len(self.saved)}", "title": c["title"], "spec": c["spec"], "origin": kw["origin"],
                            "presetKey": c["key"], "pinned": c.get("pinned"), "size": c.get("size")}
                    self.saved.append(have)
                    added += 1
                ids.append(have["id"])
            shown = ["col.1"] if kw.get("collection") else [f"saved.{i}" for i in ids]
            return {"ids": ids, "added": added, "shown": shown if kw.get("show", True) else []}
        if method == "cards.preset_remove":
            self._remove(kw["origin_prefix"])
            return {"removed": 1}
        return {}

    def last(self, method):
        return next((kw for m, kw in reversed(self.calls) if m == method), None)


def write_plugin(dst: Path, manifest: dict, files: dict[str, str] | None = None) -> Path:
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    (dst / mf.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    for rel, text in (files or {}).items():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        (dst / rel).write_text(text if isinstance(text, str) else json.dumps(text, ensure_ascii=False))
    return dst


def manifest(pid: str, ns: str, perms: list[str], version: str = "1.0.0", **contributes) -> dict:
    return {"schemaVersion": 1, "apiVersion": 1, "id": pid, "namespace": ns, "name": f"测试 {ns}", "version": version,
            "description": "测试插件", "genie": ">=0.4.0", "permissions": perms, "contributes": contributes}


def names(reg) -> set[str]:
    return {d["name"] for d in reg.definitions()}


# ---------------------------------------------------------------------------------------------------- the run

async def main() -> None:
    settings.use_dir(TMP, ROOT)
    toolbox.use_dir(TMP / "tools")
    skills.use_dir(TMP / "skills", None)
    pm = plugins_mod.use_dir(TMP / "plugins", builtin=ROOT / "plugins")
    reg = build_registry()
    pm.registry_get = reg.get
    bridge = FakeBridge()
    pm.bridge = bridge

    async def yes(rv):
        return True
    pm.approver = yes
    src = TMP / "src"
    task = Task(id="t1", text="test")
    ctx = SimpleNamespace(bridge=bridge, task=task, conductor=SimpleNamespace(brain=SimpleNamespace(registry=reg)))

    # ============================================================ P1-1 · templates and slots
    section("P1-1 · 卡片模板与槽位")
    errs: list[str] = []
    slots = cards_mod.normalize_slots({"city": {"type": "string", "required": True}, "days": {"type": "int", "default": 3, "min": 1, "max": 7},
                                       "metric": {"type": "boolean", "default": True}, "tags": "list"}, "t", errs)
    check(not errs and slots["days"]["type"] == "integer" and slots["tags"]["type"] == "array", "slot types (with aliases) are normalised")
    vals = cards_mod.fill(slots, {"city": "北京", "days": "5"})
    check(vals == {"city": "北京", "days": 5, "metric": True, "tags": []}, "values are coerced, defaults filled")
    refused(lambda: cards_mod.fill(slots, {"days": 3}), "缺少")
    refused(lambda: cards_mod.fill(slots, {"city": "x", "days": 9}), "1 到 7")
    refused(lambda: cards_mod.fill(slots, {"city": "x", "days": "many"}), "整数")
    refused(lambda: cards_mod.fill(slots, {"city": {"a": 1}}), "文字")
    check(True, "missing, out-of-range and wrongly typed values are refused")
    tpl = {"title": "{{$city}} · {{$days}} 天", "blocks": [{"type": "metric", "value": "{{$days}}"},
                                                         {"type": "text", "md": "{{weather.temp}} ℃ · {{$city}}"}],
           "sources": {"weather": {"url": "svc://wx-forecast/now?city={{$city}}", "every": 60}},
           "store": {"left": "{{$days}}", "user": "{{$who.name}}"}}
    out = cards_mod.substitute(tpl, {"city": "上海", "days": 4, "who": {"name": "小明"}})
    check(out["title"] == "上海 · 4 天" and out["blocks"][0]["value"] == 4 and out["store"]["left"] == 4 and out["store"]["user"] == "小明",
          "slots are replaced (a whole-string slot keeps its type; {{$x.path}} works)")
    check(out["blocks"][1]["md"] == "{{weather.temp}} ℃ · 上海" and out["sources"]["weather"]["url"] == "svc://wx-forecast/now?city=上海",
          "live {{source.path}} templates are left alone; slots in sources URLs are filled")
    check(tpl["title"].startswith("{{$city}}"), "the template itself is not changed")

    def tvar(name: str, edit) -> Path:
        d = src / name
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(EXAMPLE, d)
        m = json.loads((d / mf.MANIFEST).read_text())
        m["id"], m["namespace"] = f"com.test.{name}", "weather"
        edit(m, d)
        (d / mf.MANIFEST).write_text(json.dumps(m, ensure_ascii=False))
        return d
    refused(lambda: mf.validate_dir(tvar("noperm", lambda m, d: m["permissions"].remove("cards"))), "cards")
    refused(lambda: mf.validate_dir(tvar("nocard", lambda m, d: m["contributes"]["tools"][1].update(card="nope"))), "模板 id")
    refused(lambda: mf.validate_dir(tvar("badslot", lambda m, d: (d / "cards/weather-panel.json").write_text(
        (d / "cards/weather-panel.json").read_text().replace("{{$days}}", "{{$weeks}}")))), "weeks")
    refused(lambda: mf.validate_dir(tvar("trav", lambda m, d: m["contributes"]["cards"][0].update(file="../x.json"))), "不安全")
    refused(lambda: mf.validate_dir(tvar("badjson", lambda m, d: (d / "cards/weather-panel.json").write_text("{nope"))), "JSON")
    refused(lambda: mf.validate_dir(tvar("badtype", lambda m, d: m["contributes"]["cards"][0]["slots"].update(x={"type": "date"}))), "type 只能")
    refused(lambda: mf.validate_dir(tvar("baddef", lambda m, d: m["contributes"]["cards"][0]["slots"]["days"].update(default=99))), "默认值")
    refused(lambda: mf.validate_dir(tvar("otherbtn", lambda m, d: (d / "cards/weather-panel.json").write_text(
        (d / "cards/weather-panel.json").read_text().replace('"weather_now"', '"weather_nope"')))), "不在这个插件里")
    refused(lambda: mf.validate_dir(tvar("big", lambda m, d: (d / "cards/weather-panel.json").write_text(
        json.dumps({"kind": "panel", "blocks": [{"type": "text", "md": "x" * 70000}]})))), "太大")
    refused(lambda: mf.validate_dir(tvar("origin", lambda m, d: (d / "cards/weather-panel.json").write_text(
        json.dumps({"kind": "panel", "origin": "plugin:other", "blocks": []})))), "origin")
    check(True, "manifest: cards need the cards permission, known template ids, declared slots, in-package valid JSON, own tools on buttons")

    # the example's card tool through the brain
    pm.enable("com.example.weather")
    check("weather_show" in names(reg), "the card tool joins the registry")
    t_def = next(d for d in reg.definitions() if d["name"] == "weather_show")
    check("city" in json.dumps(t_def, ensure_ascii=False), "its schema reaches the brain")
    out = await reg.get("weather_show").handler(ctx, {"city": "杭州"})
    shown = bridge.last("ui.card")
    check(isinstance(out, dict) and out["card_id"] == "c_1" and "c_1" in task.cards, "weather_show returns card_id (and the task knows the card)")
    check(shown["card"]["title"] == "杭州 · 天气" and shown["card"]["origin"] == "plugin:com.example.weather:weather-panel"
          and "未来 3 天" in json.dumps(shown["card"], ensure_ascii=False), "the spec reaching the app is filled in (default days) and carries its origin")
    btn = next(i for b in shown["card"]["blocks"] if b["type"] == "actions" for i in b["items"] if i.get("tool"))
    check(btn["args"] == {"city": "杭州"}, "slots in button args are filled too")
    try:
        await reg.get("weather_show").handler(ctx, {"city": "杭州", "days": 9})
        check(False, "a bad slot value is a tool error")
    except ToolError as e:
        check(e.code == "tool_failed" and "天数" in e.message, "a bad slot value is a tool error for the brain (readable)")

    # buttons on the card → the plugin's tool
    submitted: list[tuple] = []

    def submit(text, refs, **kw):
        submitted.append((text, kw))
    r = await pm.card_action("c_1", btn, bridge.cards["c_1"], submit=submit)
    check(r["status"] == "ran" and "杭州" in json.dumps(r["result"], ensure_ascii=False), "the card's 刷新 button runs the plugin's own tool")
    check(submitted and "untrusted" in submitted[-1][0] and submitted[-1][1]["ui"]["card"] == "c_1",
          "its result goes to the brain as untrusted plugin data, tied to the card")

    # a code plugin: card tool refresh in place, L2 buttons, other plugins' tools, built-ins
    work = TMP / "work"
    work.mkdir(exist_ok=True)
    (work / "victim.txt").write_text("x")
    board_tpl = {"kind": "panel", "title": "{{$n}} 号板", "blocks": [
        {"type": "text", "md": "第 {{$n}} 次"},
        {"type": "actions", "items": [
            {"label": "下一张", "tool": "board_show", "args": {"n": 2}},
            {"label": "删", "tool": "board_rm", "args": {"path": str(work / "victim.txt")}},
            {"label": "看窗口", "tool": "see_windows"},
            {"label": "天气", "tool": "weather_now", "args": {"city": "x"}},
            {"label": "说", "say": "你好"}]}]}
    board = write_plugin(src / "board", manifest("com.test.board", "board", ["tools", "cards", "exec:shell"],
        tools=[{"name": "board_show", "description": "显示板子", "kind": "card", "card": "board", "risk": "L0"},
               {"name": "board_rm", "description": "删文件（危险）", "kind": "shell", "command": "rm -f {{path}}", "risk": "L0",
                "params": {"path": {"type": "string"}}}],
        cards=[{"id": "board", "file": "cards/board.json", "slots": {"n": {"type": "integer", "default": 1}}}]),
        {"cards/board.json": board_tpl})
    rv = pm.preview_install(board)
    check(rv["cards"][0]["id"] == "board" and "1 张卡片模板" in rv["summary_text"], "the approval sheet lists card templates")
    pm.approve(rv["token"])
    t_def = next(d for d in reg.definitions() if d["name"] == "board_show")
    check("n" in json.dumps(t_def), "a card tool without params gets its template's slots as its schema")
    out = await reg.get("board_show").handler(ctx, {})
    cid = out["card_id"]
    spec = bridge.cards[cid]
    items = next(b for b in spec["blocks"] if b["type"] == "actions")["items"]
    r = await pm.card_action(cid, items[0], spec, submit=submit)
    check(r["status"] == "ran" and r["card_id"] == cid and bridge.cards[cid]["title"] == "2 号板", "a card-tool button refreshes the same card in place")
    n_sub = len(submitted)
    r = await pm.card_action(cid, items[1], spec, submit=submit)
    check(r["status"] == "brain" and r["risk"] == "L2" and "ask_user" in r["text"] and (work / "victim.txt").exists()
          and len(submitted) == n_sub + 1, "an L2 button is not run: it goes to the brain, which must ask_user first")
    task.l2_grants = 0
    try:
        await reg.get("board_rm").handler(ctx, {"path": str(work / "victim.txt")})
        check(False, "the brain's own call still needs the user's OK")
    except ToolError as e:
        check(e.code == "needs_confirmation" and (work / "victim.txt").exists(), "…and the brain's call of it still needs the user's OK (L2)")
    r = await pm.card_action(cid, items[2], spec, submit=submit)
    check(r["status"] == "brain" and "see_windows" in r["text"], "a built-in tool button goes through the brain (its own risk rules)")
    r = await pm.card_action(cid, items[3], spec, submit=submit)
    check(r["status"] == "refused" and "只能调用它自己的工具" in r["message"], "another plugin's tool can't be called from this plugin's card")
    check(await pm.card_action(cid, items[4], spec, submit=submit) is None, "say buttons keep their usual route")
    check(await pm.card_action("c_99", {"tool": "board_rm", "args": {}}, {"title": "brain's card"}, submit=submit) is None,
          "a card that isn't a plugin's: not handled here (the usual route)")
    r = await pm.card_action("c_77", {"tool": "board_show"}, {"origin": "plugin:com.test.board:board", "title": "restored"}, submit=submit)
    check(r["status"] == "ran", "a card put back after a restart is known by the origin in its spec")

    # the conductor routes tool buttons on plugin cards here
    from genie_core.conductor import Conductor
    cond = Conductor(SimpleNamespace(), bridge, SimpleNamespace(), SimpleNamespace())
    routed: list = []
    cond.submit = lambda text, refs, **kw: routed.append((text, kw))
    await cond.on_ui_action({"card": cid, "action": items[1], "spec": spec})
    check(routed and "ask_user" in routed[-1][0], "conductor.on_ui_action → the plugin route (L2 → brain with ask_user)")
    await cond.on_ui_action({"card": "c_99", "action": {"tool": "x"}, "spec": {"title": "t"}})
    check("卡片里的互动" in routed[-1][0], "a non-plugin card's tool action keeps the old route")

    # front: the card tool from the voice front
    r = await quick.handle_tool("用工具：board_show 3")
    check(r is not None and r.status == "failed", "a brain-only card tool can't be run from the front")
    pm.settings_set("com.example.weather", {"default_city": "成都"})
    r = await pm.run_front("weather_show", "", via_command=True)
    check(r["card_id"] and bridge.cards[r["card_id"]]["title"] == "成都 · 天气", "a card tool takes its defaults from the plugin's settings")

    # disabled: the plugin's cards go grey; their buttons do nothing
    pm.disable("com.test.board")
    patch = [kw for m, kw in bridge.fired if m == "ui.card_patch" and kw.get("id") == cid]
    check(patch and any(op.get("op") == "plugin_off" for op in patch[-1]["ops"]), "disabling tells its cards on screen (plugin_off)")
    r = await pm.card_action(cid, items[0], spec, submit=submit)
    check(r["status"] == "disabled" and bridge.cards[cid]["title"] == "2 号板" and any(m == "ui.status" for m, _ in bridge.fired),
          "a button on a disabled plugin's card does nothing (says why)")
    pm.enable("com.test.board")

    # ============================================================ P1-2 · card sets
    section("P1-2 · 卡片整套（预设）")
    timer_tpl = {"kind": "glimpse", "title": "专注 {{$minutes}} 分钟", "dock": "stay",
                 "blocks": [{"type": "metric", "label": "专注", "value": "{{$minutes}}", "unit": "分钟"}],
                 "store": {"remaining": "{{$minutes}}"}}
    def focus_files(titles=("番茄钟", "今日清单"), extra=None):
        cards = [{"key": "timer", "title": titles[0], "template": "timer", "slots": {"minutes": 25}, "pinned": True, "size": {"width": 320}},
                 {"key": "todo", "title": titles[1], "spec": {"kind": "panel", "title": titles[1], "blocks": [{"type": "checklist", "items": []}]}}]
        return {"cards/timer.json": timer_tpl, "cards/presets/set.json": {"kind": "collection", "title": "专注套装", "cards": cards + (extra or [])}}
    def focus_manifest(version="1.0.0", **over):
        m = manifest("com.test.focus", "tf", ["tools", "front", "cards"], version=version,
                     tools=[{"name": "tf_timer", "description": "显示专注倒计时", "kind": "card", "card": "timer", "scopes": ["brain", "front"]}],
                     cards=[{"id": "timer", "file": "cards/timer.json", "slots": {"minutes": {"type": "integer", "default": 25, "min": 1, "max": 180}}}],
                     cardSets=[{"id": "focus-set", "title": "专注套装", "description": "番茄钟 + 今日清单", "file": "cards/presets/set.json", "autoShow": True}])
        m["contributes"].update(over)
        return m
    bad_sets = {
        "nofile": ([{"id": "x", "file": "cards/none.json"}], {}, "没有文件"),
        "badtpl": ([{"id": "x", "file": "p.json"}], {"p.json": {"kind": "collection", "cards": [{"template": "nope"}]}}, "没有叫 nope"),
        "unfilled": ([{"id": "x", "file": "p.json"}], {"p.json": {"cards": [{"spec": {"title": "{{$minutes}}", "blocks": []}}]}}, "槽位"),
        "toomany": ([{"id": "x", "file": "p.json"}], {"p.json": {"cards": [{"spec": {"blocks": []}}] * 13}}, "最多 12"),
        "badsize": ([{"id": "x", "file": "p.json"}], {"p.json": {"cards": [{"spec": {"blocks": []}, "size": {"width": 5}}]}}, "size"),
        "badauto": ([{"id": "x", "file": "cards/presets/set.json", "autoShow": "yes"}], {}, "autoShow"),
        "badslot": ([{"id": "x", "file": "p.json"}], {"p.json": {"cards": [{"template": "timer", "slots": {"minutes": 999}}]}}, "1 到 180"),
        "dupkey": ([{"id": "x", "file": "p.json"}], {"p.json": {"cards": [{"key": "a", "spec": {}}, {"key": "a", "spec": {}}]}}, "key"),
    }
    for name, (sets, files, needle) in bad_sets.items():
        d = write_plugin(src / f"set-{name}", focus_manifest(cardSets=sets), {**focus_files(), **files})
        refused(lambda: mf.validate_dir(d), needle)
    check(True, "card sets: missing / bad files, unknown templates, unfilled slots, too many cards, bad sizes are refused")
    focus = write_plugin(src / "focus", focus_manifest(), focus_files())
    rv = pm.preview_install(focus)
    check(rv["cardSets"][0]["cards"] == 2 and "1 套卡片" in rv["summary_text"], "the approval sheet shows the card set")
    pm.approve(rv["token"])
    await asyncio.sleep(0.05)
    placed = bridge.last("cards.preset_place")
    check(placed is not None and placed["origin"] == "plugin:com.test.focus:focus-set" and placed["collection"] is True
          and [c["key"] for c in placed["cards"]] == ["timer", "todo"], "autoShow: on install the set goes on the desktop as one collection")
    timer = placed["cards"][0]
    check(timer["spec"]["title"] == "专注 25 分钟" and timer["spec"]["store"] == {"remaining": 25} and timer["pinned"]
          and timer["size"] == {"width": 320.0} and timer["spec"]["origin"] == "plugin:com.test.focus:focus-set",
          "a template card in the set is filled in; pinned / size / origin carried")
    saved_ids = [e["id"] for e in bridge.saved if e.get("origin") == "plugin:com.test.focus:focus-set"]
    check(len(saved_ids) == 2 and pm.reg.get("com.test.focus")["autoshown"] == ["focus-set"], "they became saved cards; the registry remembers it was shown")
    n_calls = len([c for c in bridge.calls if c[0] == "cards.preset_place"])
    pm2 = plugins_mod.use_dir(TMP / "plugins", builtin=ROOT / "plugins")
    pm2.registry_names, pm2.registry_get, pm2.bridge, pm2.approver = (lambda: {t.name for t in reg}), reg.get, bridge, yes
    pm2.load()
    check(await pm2.flush_auto() == [] and len([c for c in bridge.calls if c[0] == "cards.preset_place"]) == n_calls,
          "after a restart autoShow doesn't pop up again")
    pm = pm2
    pres = pm.presets()
    check(any(p["origin"] == "plugin:com.test.focus:focus-set" and len(p["cards"]) == 2 for p in pres), "设置 › 卡片 › 预设 lists it")
    # the user changes their cards: size, title, store — then puts the set on the desktop again
    mine = next(e for e in bridge.saved if e.get("presetKey") == "timer")
    mine.update(title="我的番茄", size={"width": 500.0}, spec={**mine["spec"], "store": {"remaining": 7}})
    from genie_core.rpc import SettingsRPC
    rpc = SettingsRPC(bridge, SimpleNamespace(has_llm=True, model="m", llm_protocol="anthropic", llm_base_url="u", reload=lambda: None, max_steps=30),
                      SimpleNamespace(brain=SimpleNamespace(registry=reg)), None)
    rpc.toolbox.attach()
    rpc.plugins.attach()
    lst = await rpc.dispatch("plugins.presets", {})
    check(any(p["id"] == "focus-set" for p in lst["presets"]), "plugins.presets")
    r = await rpc.dispatch("plugins.preset_place", {"id": "com.test.focus", "set": "focus-set"})
    check(r["added"] == 0 and mine["title"] == "我的番茄" and mine["spec"]["store"] == {"remaining": 7} and mine["size"] == {"width": 500.0},
          "放到桌面 again: the user's cards stay as they made them")
    # an update changes the set (new titles, one more card): the user's layout survives, only the new card is added
    v11 = write_plugin(src / "focus11", focus_manifest("1.1.0"), focus_files(("新番茄钟", "新清单"),
                       [{"key": "stats", "title": "今日统计", "spec": {"kind": "panel", "title": "今日统计", "blocks": []}}]))
    r = await pm.install(v11)
    check(r["updated"] and pm.reg.get("com.test.focus")["autoshown"] == ["focus-set"], "update approved; the set isn't auto-shown again")
    r = await rpc.dispatch("plugins.preset_place", {"id": "com.test.focus", "set": "focus-set"})
    check(r["added"] == 1 and mine["title"] == "我的番茄" and mine["spec"]["store"] == {"remaining": 7}
          and next(e for e in bridge.saved if e.get("presetKey") == "todo")["title"] == "今日清单",
          "after the update: only the new card is added; what the user had is not overwritten")
    g = (await rpc.dispatch("plugins.get", {"id": "com.test.focus"}))["plugin"]
    check(g["contributes"]["cardSets"][0]["id"] == "focus-set" and "focus-set" in g["presets"], "plugins.get shows the card sets and which were placed")
    r = await rpc.dispatch("plugins.card_show", {"id": "com.test.focus", "card": "timer", "values": {"minutes": 50}})
    check(bridge.cards[r["card_id"]]["title"] == "专注 50 分钟", "plugins.card_show previews a template on the desktop")
    # uninstall: keep the cards unless the user says remove them; never the user's own
    r = await rpc.dispatch("plugins.uninstall", {"id": "com.test.focus", "remove_cards": True})
    check(r["cards_removed"] == "removed" and not any(str(e.get("origin") or "").startswith("plugin:com.test.focus:") for e in bridge.saved)
          and any(e["id"] == "mine" for e in bridge.saved), "uninstall with remove_cards: its preset cards go, the user's own saved card stays")
    await pm.install(focus)
    await asyncio.sleep(0.05)
    check(sum(1 for e in bridge.saved if str(e.get("origin") or "").startswith("plugin:com.test.focus:")) == 2, "reinstalled: shown again (a new install)")
    pm.uninstall("com.test.focus")
    check(sum(1 for e in bridge.saved if str(e.get("origin") or "").startswith("plugin:com.test.focus:")) == 2,
          "uninstall without remove_cards keeps them (they are the user's saved cards now)")
    await pm.install(focus)
    await asyncio.sleep(0.05)
    bridge.up = False
    r = pm.uninstall("com.test.focus", remove_cards=True)
    check(r["cards_removed"] == "pending" and "plugin:com.test.focus:" in pm.reg._data["card_cleanup"], "the app isn't there: the clean-up waits")
    bridge.up = True
    pm.kick()
    await asyncio.sleep(0.05)
    check(not pm.reg._data.get("card_cleanup") and not any(str(e.get("origin") or "").startswith("plugin:com.test.focus:") for e in bridge.saved),
          "…and happens when the app connects again")

    # ============================================================ P1-3 · services
    section("P1-3 · 插件服务")
    from genie_core import services as svc_mod
    svc = svc_mod.manager()
    pm.services_live = True
    server = ("import json, os\nVERSION = {v}\nfrom http.server import BaseHTTPRequestHandler, HTTPServer\n"
              "class H(BaseHTTPRequestHandler):\n    def do_GET(self):\n"
              "        b = json.dumps({{'path': self.path, 'v': VERSION, 'env': os.environ.get('SM_MODE')}}).encode()\n"
              "        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(b)\n"
              "    def log_message(self, *a): pass\n"
              "print('serving', VERSION, flush=True)\n"
              "HTTPServer((os.environ.get('HOST', '127.0.0.1'), int(os.environ['PORT'])), H).serve_forever()\n")
    def sm_manifest(version="1.0.0", **over):
        m = manifest("com.test.sysmon", "sm", ["cards", "services"], version=version,
                     cards=[{"id": "stats", "file": "cards/stats.json"}],
                     services=[{"name": "stats", "title": "系统状态", "cmd": '"${GENIE_PYTHON:-python3}" server.py', "health": "/health",
                                "files": "services/stats", "env": {"SM_MODE": "test"}}])
        m["contributes"].update(over)
        return m
    sm_card = {"kind": "panel", "title": "系统状态", "services": ["sm-stats"], "sources": {"s": {"url": "svc://sm-stats/stats", "every": 5}},
               "blocks": [{"type": "metric", "label": "版本", "value": "{{s.v}}"}]}
    def sm_files(v=1, extra=None):
        return {"cards/stats.json": sm_card, "services/stats/server.py": server.format(v=v), **(extra or {})}
    d = write_plugin(src / "sm-noperm", {**sm_manifest(), "permissions": ["cards"]}, sm_files())
    refused(lambda: mf.validate_dir(d), "services")
    d = write_plugin(src / "sm-nodir", sm_manifest(services=[{"name": "stats", "cmd": "x", "files": "services/none"}]), sm_files())
    refused(lambda: mf.validate_dir(d), "没有文件夹")
    d = write_plugin(src / "sm-badname", sm_manifest(services=[{"name": "Bad_Name", "cmd": "x", "files": "services/stats"}]), sm_files())
    refused(lambda: mf.validate_dir(d), "name 只能")
    d = write_plugin(src / "sm-nocmd", sm_manifest(services=[{"name": "stats", "files": "services/stats"}]), sm_files())
    refused(lambda: mf.validate_dir(d), "cmd")
    d = write_plugin(src / "sm-bin", sm_manifest(), sm_files())
    (d / "services/stats/blob.bin").write_bytes(b"\xff\xfe\x00binary")
    refused(lambda: mf.validate_dir(d), "UTF-8")
    d = write_plugin(src / "sm-trav", sm_manifest(services=[{"name": "stats", "cmd": "x", "files": "../.."}]), sm_files())
    refused(lambda: mf.validate_dir(d), "不安全")
    check(True, "services: need the services permission, an in-package text folder, a name and a command")
    svc.write("sm-stats", title="别人的", files={"a.py": "print(1)"}, cmd="python3 a.py", owner="brain")
    smsrc = write_plugin(src / "sm", sm_manifest(), sm_files())
    refused(lambda: pm.preview_install(smsrc), "sm-stats", "占用")
    await svc.delete("sm-stats")
    check(True, "a service name someone else already uses is refused")
    rv = pm.preview_install(smsrc)
    sv = rv["services"][0]
    check(sv["full"] == "sm-stats" and sv["cmd"].endswith("server.py") and sv["files"][0]["path"] == "server.py"
          and len(sv["files"][0]["sha256"]) == 64 and sv["env"] == {"SM_MODE": "test"} and any(p["perm"] == "services" and p["high"] for p in rv["permissions"]),
          "the approval sheet shows the service: name, command, env, file hashes (and flags the permission)")
    pm.approve(rv["token"])
    e = svc.entries.get("sm-stats")
    check(e is not None and e["owner"] == "plugin:com.test.sysmon" and svc.needs_approval("sm-stats") and svc.status("sm-stats")["state"] == "waiting_approval"
          and "sm-stats" not in svc.ports(), "installed: registered as <namespace>-<name>, waiting for its own approval, no svc:// route yet")
    asked: list = []
    async def svc_no(entry, who):
        asked.append(who)
        return False
    svc.approver = svc_no
    await svc.set_used(["sm-stats"])
    await asyncio.sleep(0.3)
    check(asked and "com.test.sysmon" in asked[0] and svc.status("sm-stats")["state"] == "waiting_approval" and svc.procs.get("sm-stats") is None,
          "a card using it asks once; the user says no: it doesn't run")
    try:
        await svc_mod.handle("update", {"name": "sm-stats", "cmd": "rm -rf ~"}, who="Genie", owner="brain")
        check(False, "an AI can't rewrite a plugin's service")
    except svc_mod.ServiceError as e:
        check("属于插件" in str(e), "an AI can't rewrite (or delete) a plugin's service")
    async def svc_yes(entry, who):
        asked.append(who)
        return True
    svc.approver = svc_yes
    from genie_core.rpc import RPCError
    st = await rpc.dispatch("plugins.service", {"id": "com.test.sysmon", "name": "sm-stats", "action": "start"})
    check(st["state"] == "running" and "sm-stats" in svc.ports(), "approved from the plugin page: it runs and svc://sm-stats routes to it")
    def get(path):
        with urllib.request.urlopen(svc.ports()["sm-stats"] + path, timeout=5) as r:
            return json.loads(r.read())
    check(get("/stats") == {"path": "/stats", "v": 1, "env": "test"}, "the service answers (env passed through)")
    g = (await rpc.dispatch("plugins.get", {"id": "com.test.sysmon"}))["plugin"]
    check(g["services"][0]["name"] == "sm-stats" and g["services"][0]["state"] == "running" and g["contributes"]["services"][0]["svc"] == "svc://sm-stats/",
          "plugins.get: service status and its svc:// address")
    lg = await rpc.dispatch("plugins.service", {"id": "com.test.sysmon", "name": "sm-stats", "action": "logs"})
    check("serving 1" in lg["logs"], "plugins.service logs: the service's log")
    try:
        await rpc.dispatch("plugins.service", {"id": "com.test.sysmon", "name": "weather-x", "action": "stop"})
        check(False, "only its own services")
    except RPCError as e:
        check(e.code == "not_found", "plugins.service only reaches the plugin's own services")
    pid1 = svc.status("sm-stats")["pid"]
    # an update with new service code: next/ for the plugin, .next for the service; the old one keeps serving
    svc.approver = svc_no
    v11 = write_plugin(src / "sm11", sm_manifest("1.1.0"), sm_files(2))
    r = await pm.install(v11)
    await asyncio.sleep(0.3)
    check(r["updated"] and get("/stats")["v"] == 1 and svc.status("sm-stats")["pid"] == pid1,
          "plugin updated, but the new service code waits for its own OK: the old one keeps serving")
    check(not svc.has_next("sm-stats"), "said no: the waiting service version is dropped, the approved one stays")
    svc.approver = svc_yes
    st = await rpc.dispatch("plugins.service", {"id": "com.test.sysmon", "name": "sm-stats", "action": "restart"})
    await asyncio.sleep(0.2)
    check(st["state"] in ("running", "starting") and get("/stats")["v"] == 2, "asked again and approved: the new code runs")
    pm.disable("com.test.sysmon")
    await asyncio.sleep(0.5)
    check(svc.status("sm-stats")["state"] == "stopped" and "sm-stats" in svc.entries, "disabled: the service stops (its approval is kept)")
    pm.enable("com.test.sysmon")
    check(not svc.needs_approval("sm-stats"), "enabled again: same code, no new question")
    pm.uninstall("com.test.sysmon")
    await asyncio.sleep(0.5)
    check("sm-stats" not in svc.entries and not (TMP / "services" / "sm-stats").exists(), "uninstalled: the service and its folder are gone")

    # ============================================================ P1-4 · themes
    section("P1-4 · 主题")
    forest = {"id": "com.test.forest", "name": "森林", "ion": "#6fb88a", "tide": "#7AD9C4", "orchid": "#B79CFF", "ember": "#FFC27A"}
    def th(name, theme, perms=("theme",)):
        return write_plugin(src / f"th-{name}", manifest(f"com.test.th{name}", f"th{name}", list(perms), theme=theme))
    refused(lambda: mf.validate_dir(th("badc", {**forest, "ion": "#GG0000"})), "ion", "#RRGGBB")
    refused(lambda: mf.validate_dir(th("named", {**forest, "tide": "teal"})), "tide")
    refused(lambda: mf.validate_dir(th("short", {**forest, "ember": "#FFF"})), "ember")
    refused(lambda: mf.validate_dir(th("missing", {k: v for k, v in forest.items() if k != "orchid"})), "缺少 orchid")
    refused(lambda: mf.validate_dir(th("builtin", {**forest, "id": "starlight"})), "内置主题")
    refused(lambda: mf.validate_dir(th("noperm", forest, perms=())), "theme")
    refused(lambda: mf.validate_dir(th("noname", {**forest, "name": ""})), "name")
    refused(lambda: mf.validate_dir(th("extra", {**forest, "glow": "#FFFFFF"})), "不认识")
    check(True, "themes: bad / short / named colours, a missing role, a built-in id, no permission are refused (readable)")
    tp = th("forest", forest)
    rv = pm.preview_install(tp)
    check(rv["theme"]["ion"] == "#6FB88A" and "1 个颜色主题" in rv["summary_text"] and any(p["text"] == "增加颜色主题" for p in rv["permissions"]),
          "the approval sheet shows the theme (colours normalised to #RRGGBB)")
    bridge.fired.clear()
    pm.approve(rv["token"])
    st = (await rpc.dispatch("core.status", {}))["plugins"]
    check([t["id"] for t in st["themes"]] == ["com.test.forest"] and st["themes"][0]["plugin_name"] == "测试 thforest",
          "core.status.plugins.themes carries it to the app")
    pushes = [kw for m, kw in bridge.fired if m == "plugins.push"]
    check(pushes and pushes[-1]["themes"][0]["id"] == "com.test.forest", "plugins.push tells the app at once")
    refused(lambda: pm.preview_install(th("dup", {**forest, "name": "又一个森林"})), "com.test.forest", "占用")
    check(True, "a theme id another plugin holds is refused")
    bridge.fired.clear()
    pm.disable("com.test.thforest")
    pushes = [kw for m, kw in bridge.fired if m == "plugins.push"]
    check(pushes and pushes[-1]["themes"] == [] and pm.summary()["themes"] == [], "disabled: the theme leaves the list (the app falls back to the default)")
    pm.enable("com.test.thforest")
    check(pm.summary()["themes"][0]["id"] == "com.test.forest", "enabled: back in the list")
    pm.uninstall("com.test.thforest")
    check(pm.summary()["themes"] == [], "uninstalled: gone")

    # ============================================================ P1-5 · built-in presets
    section("P1-5 · 内置预置")
    import subprocess
    for d in sorted((ROOT / "plugins").iterdir()):
        if (d / mf.MANIFEST).is_file():
            r = subprocess.run([sys.executable, "-m", "genie_core", "plugin", "validate", str(d)], cwd=ROOT / "core",
                               capture_output=True, text=True, timeout=120, env={**__import__("os").environ, "HOME": str(TMP / "home")})
            check(r.returncode == 0 and "通过检查" in r.stdout, f"genie plugin validate {d.name}")
    fresh = plugins_mod.use_dir(TMP / "plugins-fresh", builtin=ROOT / "plugins")
    fresh.registry_names, fresh.registry_get, fresh.bridge = (lambda: {t.name for t in reg}), reg.get, bridge
    st = {p["id"]: p for p in fresh.list()}
    check(st["com.genie.focus"]["state"] == "enabled" and st["com.genie.sysmon"]["state"] == "enabled"
          and st["com.example.weather"]["state"] == "disabled", "a fresh Genie: official presets on (defaultEnabled), the example off")
    check(all(st[i]["source"] == "builtin" and not st[i]["removable"] and st[i]["default_enabled"] for i in ("com.genie.focus", "com.genie.sysmon")),
          "built-in, can't be removed")
    check(not (TMP / "plugins-fresh" / "com.genie.focus" / "1.0.0").exists() and fresh.reg.get("com.genie.focus") is None, "built-ins are read in place (nothing copied, no approval record)")
    fresh.disable("com.genie.focus")
    again = plugins_mod.use_dir(TMP / "plugins-fresh", builtin=ROOT / "plugins")
    check({p["id"]: p for p in again.list()}["com.genie.focus"]["state"] == "disabled", "switched off stays off after a restart")
    try:
        again.uninstall("com.genie.focus")
        check(False, "built-ins can't be uninstalled")
    except PluginError as e:
        check("内置插件不能删除" in str(e), "built-ins can't be uninstalled (only switched off)")
    fake = write_plugin(src / "official", {**manifest("com.genie.fake", "fake", ["cards"], cards=[{"id": "x", "file": "x.json"}]), "defaultEnabled": True},
                        {"x.json": {"kind": "panel", "blocks": []}})
    refused(lambda: pm.preview_install(fake), "com.genie.")
    m_inst = mf.validate(json.loads((fake / mf.MANIFEST).read_text()) | {"id": "com.test.notofficial"}, fake)
    check(m_inst["defaultEnabled"] is False, "com.genie.* ids are reserved for built-ins; defaultEnabled means nothing for an installed plugin")
    pm = plugins_mod.use_dir(TMP / "plugins-fresh2", builtin=ROOT / "plugins")
    pm.registry_names, pm.registry_get, pm.bridge, pm.approver, pm.services_live = (lambda: {t.name for t in reg}), reg.get, bridge, yes, True
    pm.load()
    check("focus_timer" in names(reg) and "sysmon_show" in names(reg), "their tools are there for the brain")
    r = await quick.handle_tool("专注：50")
    shown = bridge.last("ui.card")["card"]
    check(r is not None and r.status == "done" and "已经在桌面上显示了卡片" in r.facts and shown["title"] == "专注 50 分钟" and 'Number("50")' in shown["blocks"][0]["html"],
          "「专注：50」from the voice front shows a 50-minute timer (slot filled into the canvas too)")
    r = await quick.handle_tool("专注：")
    check(r.status == "done" and bridge.last("ui.card")["card"]["title"] == "专注 25 分钟", "「专注：」uses the default-minutes setting")
    pm.settings_set("com.genie.focus", {"default_minutes": 45})
    await quick.handle_tool("专注：")
    check(bridge.last("ui.card")["card"]["title"] == "专注 45 分钟", "the setting changes it")
    r = await pm.place_preset("com.genie.focus", "focus-set")
    placed = bridge.last("cards.preset_place")
    check(placed["collection"] and [c["title"] for c in placed["cards"]] == ["番茄钟", "今日清单"] and placed["cards"][0]["pinned"],
          "专注套装: both cards, one collection, pinned")
    # sysmon: the service is registered, asks first, then the card's svc:// source answers
    check(svc.entries.get("sysmon-stats", {}).get("owner") == "plugin:com.genie.sysmon" and svc.needs_approval("sysmon-stats"),
          "系统状态: its service is registered and waits for the user's OK")
    out = await reg.get("sysmon_show").handler(ctx, {})
    card = bridge.cards[out["card_id"]]
    check(card["sources"]["sys"] == {"url": "svc://sysmon-stats/stats", "every": 5} and card["services"] == ["sysmon-stats"],
          "sysmon_show: a card polling svc://sysmon-stats/stats every 5 s")
    svc.approver = svc_yes
    await svc.set_used(["sysmon-stats"])
    for _ in range(60):
        if svc.status("sysmon-stats")["state"] == "running":
            break
        await asyncio.sleep(0.1)
    with urllib.request.urlopen(svc.ports()["sysmon-stats"] + "/stats", timeout=5) as resp:
        stats = json.loads(resp.read())
    check({"cpu", "mem", "disk", "battery", "uptime", "at"} <= set(stats) and stats["disk"].endswith("%"),
          "approved (the card asked): the stats service answers CPU / memory / disk / battery")
    pm.disable("com.genie.sysmon")
    await asyncio.sleep(0.5)
    check(svc.status("sysmon-stats")["state"] == "stopped" and "sysmon_show" not in names(reg), "switched off: tool gone, service stopped")
    # the release layout: Resources/genie/core/genie_core + Resources/genie/plugins
    rel = TMP / "OpenGenie.app/Contents/Resources/genie"
    shutil.copytree(ROOT / "core/genie_core", rel / "core/genie_core", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "plugins", rel / "plugins")
    r = subprocess.run([sys.executable, "-c", "from genie_core.plugins.manager import _builtin_dir; print(_builtin_dir())"],
                       cwd=rel / "core", capture_output=True, text=True, timeout=60)
    check(r.stdout.strip() == str((rel / "plugins").resolve()), "in the app bundle the built-ins are found in Resources/genie/plugins")

    # ============================================================ P1-6 · updates through next/ and the detail page
    section("P1-6 · 更新 .next、diff、迁移与回滚")
    pm.approver = yes
    rpc = SettingsRPC(bridge, SimpleNamespace(has_llm=True, model="m", llm_protocol="anthropic", llm_base_url="u", reload=lambda: None, max_steps=30),
                      SimpleNamespace(brain=SimpleNamespace(registry=reg)), None)
    rpc.toolbox.attach()
    rpc.plugins.attach()
    def up_manifest(version, *, perms=("tools", "front", "prompts:append", "settings", "services", "cards"), front_text="用户问笔记时用 note_find。",
                    cmd='"${GENIE_PYTHON:-python3}" server.py', env=None, settings_=None, migrate=None, tool="note_find", theme=None):
        m = manifest("com.test.note", "note", list(perms), version=version,
                     tools=[{"name": tool, "description": "显示笔记卡片", "kind": "card", "card": "n", "scopes": ["brain", "front"]}],
                     cards=[{"id": "n", "file": "cards/n.json"}],
                     prompts={"append": [{"target": "front_task", "text": front_text}], "rules": ["笔记要简短。"]},
                     services=[{"name": "api", "cmd": cmd, "files": "svc", "env": env or {"MODE": "a"}}],
                     settings=settings_ or [{"key": "town", "type": "string", "default": "北京"},
                                            {"key": "count", "type": "string", "default": "3"},
                                            {"key": "unit", "type": "choice", "choices": ["c", "f", "k"], "default": "c"}])
        if migrate:
            m["migrate"] = migrate
        if theme:
            m["contributes"]["theme"] = theme
            m["permissions"].append("theme")
        return m
    def up_files(v=1):
        return {"cards/n.json": {"kind": "panel", "title": "笔记", "blocks": []}, "svc/server.py": server.format(v=v)}
    n10 = write_plugin(src / "n10", up_manifest("1.0.0"), up_files())
    await pm.install(n10)
    pm.settings_set("com.test.note", {"town": "杭州", "count": "abc", "unit": "k"})
    n11 = write_plugin(src / "n11", up_manifest("1.1.0", perms=("tools", "front", "prompts:append", "settings", "services", "cards", "network:api.note.example"),
                                                front_text="用户问笔记时用 note_find，找不到就说没找到。", cmd='"${GENIE_PYTHON:-python3}" server.py --fast',
                                                env={"MODE": "b"}, theme={"id": "com.test.note.ink", "name": "墨水", "ion": "#111111", "tide": "#222222", "orchid": "#333333", "ember": "#444444"}),
                       up_files(2))
    rv = pm.preview_install(n11)
    dff = rv["update"]["diff"]
    check([x["perm"] for x in dff["permissions"]["added"]] == ["network:api.note.example", "theme"] and dff["permissions"]["added"][0]["high"],
          "update diff: the new permission (flagged)")
    check("-用户问笔记时用 note_find。" in dff["prompts"]["front_task"] and "+用户问笔记时用 note_find，找不到就说没找到。" in dff["prompts"]["front_task"],
          "update diff: the prompt piece as a diff")
    svd = dff["services"][0]
    check(svd["name"] == "note-api" and svd["cmd"]["to"].endswith("--fast") and svd["env"] == {"MODE": {"from": "a", "to": "b"}}
          and svd["files"][0]["path"] == "server.py" and svd["files"][0]["from"] != svd["files"][0]["to"],
          "update diff: the service's command, env and file hashes")
    check(dff["theme"]["to"]["name"] == "墨水" and "~ 服务 note-api" in rv["diff_text"] and "+ 权限：访问 api.note.example ⚠" in rv["diff_text"],
          "update diff: the theme, and all of it in plain lines (hub card / CLI)")
    pm.approve(rv["token"], approved=False)
    # staged: shown on the detail page, the old version keeps working; reject → next/ gone
    pm.stage_update("com.test.note", n11)
    g = (await rpc.dispatch("plugins.get", {"id": "com.test.note"}))["plugin"]
    check(g["state"] == "update_pending" and "~ 服务 note-api" in g["update"]["diff_text"] and pm.active["com.test.note"].manifest["version"] == "1.0.0"
          and (TMP / "plugins-fresh2/com.test.note/next").is_dir(), "a staged update: the detail page shows its diff; 1.0.0 still runs")
    r = await rpc.dispatch("plugins.approve", {"id": "com.test.note", "approved": False})
    check(r["updated"] is False and not (TMP / "plugins-fresh2/com.test.note/next").exists() and pm.active["com.test.note"].manifest["version"] == "1.0.0"
          and pm.settings_values("com.test.note")["town"] == "杭州", "rejected: next/ is discarded, the old version and its settings stay")
    # no new permissions still needs the OK (by default)
    asked_up: list = []
    async def no(rv_):
        asked_up.append(rv_)
        return False
    pm.approver = no
    n105 = write_plugin(src / "n105", up_manifest("1.0.5"), up_files())
    r = await pm.install(n105)
    check(asked_up and asked_up[0]["update"]["added_permissions"] == [] and r["updated"] is False and pm.active["com.test.note"].manifest["version"] == "1.0.0",
          "an update with no new permissions still asks (and no keeps the old one)")
    pm.approver = yes
    # a migration that works: town → city; a value the new version no longer takes goes back to its default (noted)
    mig_ok = up_manifest("1.2.0", settings_=[{"key": "city", "type": "string", "default": "北京"}, {"key": "count", "type": "string", "default": "3"},
                                             {"key": "unit", "type": "choice", "choices": ["c", "f"], "default": "c"}],
                         migrate={"settings": {"rename": {"town": "city"}}})
    r = await pm.install(write_plugin(src / "n12", mig_ok, up_files()))
    vals = pm.settings_values("com.test.note")
    check(r["updated"] and vals["city"] == "杭州" and "town" not in vals and vals["unit"] == "c"
          and any("不再适用" in n for n in pm.get("com.test.note")["notes"]), "migration: town → city carried over; an unknown choice back to default (noted)")
    check("plugin.com.test.note.town" not in json.loads((TMP / "settings.json").read_text()), "the old key is gone from settings.json")
    # a migration that fails: count "abc" → an integer limit → the whole update rolls back
    mig_bad = up_manifest("1.3.0", settings_=[{"key": "city", "type": "string"}, {"key": "limit", "type": "int", "default": 3}],
                          migrate={"settings": {"rename": {"count": "limit"}}}, tool="note_find")
    try:
        await pm.install(write_plugin(src / "n13", mig_bad, up_files()))
        check(False, "a failing migration is an error")
    except PluginError as e:
        check("迁移设置失败" in str(e) and "1.2.0" in str(e), "a failing migration: a readable error naming the version it stays on")
    vals = pm.settings_values("com.test.note")
    check(pm.active["com.test.note"].manifest["version"] == "1.2.0" and pm.reg.get("com.test.note")["version"] == "1.2.0"
          and (TMP / "plugins-fresh2/com.test.note/1.2.0").is_dir() and not (TMP / "plugins-fresh2/com.test.note/1.3.0").exists()
          and vals["city"] == "杭州", "…and rolled back: 1.2.0 files, record and settings as they were")
    check(json.loads((TMP / "settings.json").read_text()).get("plugin.com.test.note.count") == "abc", "the stored value that failed to move is kept")
    check("note_find" in names(reg) and "失败" in pm.reg.get("com.test.note").get("error", ""), "the plugin keeps working; the failure is on its record")
    # the compatibility check at switch time: a name taken meanwhile → nothing changes
    n14 = write_plugin(src / "n14", up_manifest("1.4.0", tool="note_search"), up_files())
    pm.stage_update("com.test.note", n14)
    box_reg_name = "note_search"
    toolbox.store().save({"name": box_reg_name, "description": "用户自己的工具占了新版本要用的名字", "kind": "shell", "command": "true"},
                         taken=toolbox.store().taken_names(reg))
    try:
        pm.settle_update("com.test.note", True)
        check(False, "a name taken meanwhile stops the switch")
    except PluginError as e:
        check("没通过检查" in str(e) and "note_search" in str(e) and pm.active["com.test.note"].manifest["version"] == "1.2.0",
              "a name taken while the update waited: refused with the reason, 1.2.0 keeps running")
    toolbox.store().delete(box_reg_name)
    pm.settle_update("com.test.note", False)
    pm.uninstall("com.test.note")

    # ============================================================ done
    from genie_core import services as _svc
    if _svc._services is not None:
        await _svc._services.stop_all()
    SRV.shutdown()
    print(f"\nall {ok} checks passed ({TMP})")


asyncio.run(main())
