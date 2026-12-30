"""End-to-end test of plugins P2-4 (second half; docs/11 §4.2 ui, §4.4 connectors, §7.1): `contributes.ui` (the
sandboxed rich settings panel, `plugins.panel`) and `contributes.connectors` (connector templates, created only when
the user clicks) — headless: a temp support folder, a fake app bridge, a local connector port on 127.0.0.1:0.
Nothing appears on screen, nothing is spoken. The settings-page bridge (iframe + postMessage) is checked by
`core/tests/settings_panel_bridge_test.js` (node, pure helpers); a real WKWebView iframe is not driven here.

    core/.venv/bin/python core/tests/plugins_p24b_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="og-plugins-p24b-"))
config_mod.SUPPORT = TMP

from genie_core import connectors, settings, skills, toolbox  # noqa: E402
from genie_core import rpc as rpc_mod  # noqa: E402
from genie_core.connectors.server import Server  # noqa: E402
from genie_core.plugins import manager as plugins_mod  # noqa: E402
from genie_core.plugins import manifest as mf  # noqa: E402
from genie_core.plugins.manager import PluginError  # noqa: E402

ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    if not cond:
        raise SystemExit(f"✗ {what}")
    ok += 1
    print(f"✓ {what}")


def section(title: str) -> None:
    print(f"\n— {title}")


def write_plugin(dst: Path, manifest: dict, files: dict[str, str | bytes] | None = None) -> Path:
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    (dst / mf.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    for rel, data in (files or {}).items():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            (dst / rel).write_bytes(data)
        else:
            (dst / rel).write_text(data)
    return dst


def manifest(pid: str, ns: str, perms: list[str], contributes: dict, *, version: str = "1.0.0", name: str | None = None) -> dict:
    return {"schemaVersion": 1, "apiVersion": 1, "id": pid, "namespace": ns, "name": name or f"测试 {ns}", "version": version,
            "description": "P2-4b 测试插件", "genie": ">=0.4.0", "permissions": perms, "contributes": contributes}


def errors_of(m: dict, files: dict | None = None, name: str = "v") -> list[str]:
    d = write_plugin(TMP / "val" / name, m, files or {})
    try:
        mf.validate_dir(d)
        return []
    except mf.ManifestError as e:
        return e.errors


def has(errors: list[str], *needles: str) -> bool:
    return any(all(n in e for n in needles) for e in errors)


def install(pm, d: Path, **kw) -> dict:
    review = pm.preview_install(d)
    return {"review": review, **pm.approve(review["token"], **kw)}


async def expect_rpc_error(rpc, method: str, params: dict, *needles: str) -> bool:
    try:
        await rpc.dispatch(method, params)
    except rpc_mod.RPCError as e:
        msg = str(getattr(e, "message", "") or e)
        return all(n in msg for n in needles)
    return False


class FakeBridge:
    def __init__(self):
        self.fired: list[tuple[str, dict]] = []
        self.connected = SimpleNamespace(is_set=lambda: True)
        self.senses = {"hear": True, "speak": True, "see": True, "act": True, "mute": {}}

    def fire(self, method, **kw):
        self.fired.append((method, kw))

    def on(self, *a):
        pass

    async def call(self, method, timeout=None, **kw):
        if method == "sys.senses":
            return self.senses
        return {}


class FakeConductor:
    def __init__(self):
        self.submitted: list = []

    def submit(self, text, refs, pointer=None, origin="typed", source=None, **kw):
        t = SimpleNamespace(id=f"t{len(self.submitted) + 1}", source=source, text=text, origin=origin, result=None)
        self.submitted.append(t)
        return t


class FakeFront:
    def __init__(self):
        self.announced: list[str] = []
        self.state, self.detail, self.model = "live", "", "o5"
        self.on_state = None

    async def announce(self, text: str):
        self.announced.append(text)

    def request_restart(self, delay: float = 0.0):
        pass

    def reconfigure(self, restart=True, delay=0.0):
        pass


def http(method: str, url: str, body=None, token=None):
    data = json.dumps(body).encode() if body is not None else None
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw.startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        return e.code, (json.loads(raw) if raw.startswith("{") else raw)


async def ahttp(*a, **kw):
    return await asyncio.to_thread(http, *a, **kw)


# ---------------------------------------------------------------------------------------------------- A · contributes.ui

PANEL = """<!doctype html>
<html><head><meta charset="utf-8"><style>body{font:13px system-ui;color:#eee}</style></head>
<body><h3>天气面板</h3><input id="city"><button id="save">保存</button><span id="key"></span>
<script>
GenieSettings.get().then(function (s) { city.value = s.values.city; key.textContent = s.secrets.api_key ? '已填' : '未填'; });
save.onclick = function () { GenieSettings.set('city', city.value); };
</script></body></html>
"""
SETTINGS = [{"key": "city", "type": "string", "label": "城市", "default": "北京"},
            {"key": "api_key", "type": "secret", "label": "API Key"}]


async def ui_checks(pm, rpc) -> None:
    section("A · contributes.ui 清单校验")
    check("ui" not in mf.LATER_CONTRIBUTIONS and "connectors" not in mf.LATER_CONTRIBUTIONS
          and "ui" in mf.P0_CONTRIBUTIONS and "connectors" in mf.P0_CONTRIBUTIONS, "ui / connectors are no longer 'later'")
    um = lambda ui, perms=("ui:settings",): manifest("com.test.uiv", "uiv", list(perms), {"ui": ui})   # noqa: E731
    good = {"panel.html": PANEL}
    check(errors_of(um({"settings": {"panel": "panel.html", "title": "天气"}}), good) == [], "a panel with ui:settings passes")
    check(has(errors_of(um({"settings": {"panel": "panel.html"}}, perms=()), good), "ui:settings"),
          "ui:settings is inferred: without it the manifest is refused")
    check(has(errors_of(um({"settings": {"panel": "nope.html"}}), good), "没有文件 nope.html"), "a missing panel file is refused")
    check(has(errors_of(um({"settings": {"panel": "panel.js"}}), {"panel.js": "x"}), ".html"), "a non-.html panel is refused")
    check(has(errors_of(um({"settings": {"panel": "../panel.html"}}), good), "不安全"), "a path outside the package is refused")
    check(has(errors_of(um({"settings": {"panel": "panel.html"}}), {"panel.html": "<p>" + "x" * mf.MAX_PANEL + "</p>"}), "太大"),
          f"a panel over {mf.MAX_PANEL // 1024} KB is refused")
    check(has(errors_of(um({"settings": {"panel": "panel.html"}}), {"panel.html": b"<p>\xff\xfe</p>"}), "UTF-8"), "non-UTF-8 is refused")
    check(has(errors_of(um({"settings": {"panel": "panel.html"}}), {"panel.html": "  \n"}), "空文件"), "an empty panel is refused")
    check(has(errors_of(um({"settings": {"panel": "panel.html", "script": "x.js"}}), good), "不认识", "script"),
          "unknown keys in ui.settings are refused")
    check(has(errors_of(um({"blocks": []}), good), "不认识", "blocks"), "unknown ui keys (custom blocks: P3) are refused")
    check(has(errors_of(um({"settings": {"panel": "panel.html", "title": "长" * 41}}), good), "title"), "an over-long title is refused")
    check(has(errors_of(um("panel.html"), good), "应该是对象"), "ui must be an object")
    m = mf.validate_dir(write_plugin(TMP / "val" / "uiok", um({"settings": {"panel": "panel.html", "title": "天气"}}), good))
    ui = m["contributes"]["ui"]["settings"]
    check(ui["panel"] == "panel.html" and len(ui["sha256"]) == 64 and ui["size"] == len(PANEL.encode()) and ui["title"] == "天气",
          "normalised: path, sha256 of the approved bytes, size, title")
    check("自定义设置面板" in mf.summary_text(m) and mf.summary(m)["ui"] == {"panel": True, "title": "天气"}, "summary mentions the panel")

    section("A · plugins.panel")
    d = write_plugin(TMP / "src" / "uip", manifest("com.test.uip", "uip", ["ui:settings", "settings", "secrets"],
                                                    {"ui": {"settings": {"panel": "panel.html", "title": "天气"}}, "settings": SETTINGS},
                                                    name="面板插件"),
                     {"panel.html": PANEL, "secret.txt": "do-not-leak"})
    r = install(pm, d)
    rv = r["review"]
    check(rv["ui"]["settings"]["panel"] == "panel.html" and "自定义设置面板" in rv["summary_text"], "approval sheet shows the panel")
    check(any(p["perm"] == "ui:settings" and p["text"] == "在设置页显示自己的面板" for p in rv["permissions"]), "…and the permission in plain words")
    g = (await rpc.dispatch("plugins.get", {"id": "com.test.uip"}))["plugin"]
    check(g["ui"] == {"settings": {"panel": True, "title": "天气"}} and "html" not in json.dumps(g["ui"]),
          "plugins.get: metadata only (panel: true, title), never the HTML")
    p = await rpc.dispatch("plugins.panel", {"id": "com.test.uip"})
    check(p["html"] == PANEL and p["title"] == "天气", "plugins.panel returns exactly the approved HTML")
    check((await rpc.dispatch("plugins.panel", {"id": "com.test.uip", "path": "secret.txt", "panel": "secret.txt"}))["html"] == PANEL,
          "a caller-supplied path is ignored (the manifest's path only)")
    check(await expect_rpc_error(rpc, "plugins.panel", {"id": "com.test.nope"}, "没有这个插件"), "unknown id: refused")
    check(await expect_rpc_error(rpc, "plugins.panel", {}, "插件 id"), "no id: refused")
    # the file is changed after approval (the hash check at load already refuses the whole plugin; this is a live edit)
    (pm.reg.version_dir("com.test.uip", "1.0.0") / "panel.html").write_text(PANEL.replace("天气面板", "钓鱼页面"))
    check(await expect_rpc_error(rpc, "plugins.panel", {"id": "com.test.uip"}, "改动过"), "a panel edited after approval is not served")
    (pm.reg.version_dir("com.test.uip", "1.0.0") / "panel.html").write_text(PANEL)
    check((await rpc.dispatch("plugins.panel", {"id": "com.test.uip"}))["html"] == PANEL, "…the approved bytes again: served")
    pm.disable("com.test.uip")
    check(await expect_rpc_error(rpc, "plugins.panel", {"id": "com.test.uip"}, "没有启用"), "a disabled plugin's panel is refused")
    check((await rpc.dispatch("plugins.get", {"id": "com.test.uip"}))["plugin"].get("ui") in (None, {}), "disabled: plugins.get has no panel")
    pm.enable("com.test.uip")

    # the bridge's two calls land on this plugin's own settings only (secrets: written to the Keychain, never echoed)
    s = await rpc.dispatch("plugins.settings_get", {"id": "com.test.uip"})
    check(s["values"]["city"] == "北京" and s["values"]["api_key"] == "" and s["secrets"] == {"api_key": False},
          "settings_get (bridge get): values, secret only as filled / not filled")
    r2 = await rpc.dispatch("plugins.settings_set", {"id": "com.test.uip", "values": {"city": "上海"}})
    check(r2["values"]["city"] == "上海", "settings_set (bridge set) changes its own setting")
    try:
        await rpc.dispatch("plugins.settings_set", {"id": "com.test.uip", "values": {"assistant.name": "x"}})
        refused = False
    except rpc_mod.RPCError as e:
        refused = "没有设置项" in str(getattr(e, "message", e))
    check(refused, "a key the plugin didn't declare is refused by core")

    # no panel
    d2 = write_plugin(TMP / "src" / "nop", manifest("com.test.nop", "nop", ["settings"], {"settings": SETTINGS[:1]}))
    install(pm, d2)
    check(await expect_rpc_error(rpc, "plugins.panel", {"id": "com.test.nop"}, "没有自定义设置面板"), "a plugin without a panel: refused")
    check((await rpc.dispatch("plugins.get", {"id": "com.test.nop"}))["plugin"]["ui"] == {}, "…and plugins.get says ui: {}")

    section("A · 更新 diff")
    write_plugin(d, manifest("com.test.uip", "uip", ["ui:settings", "settings", "secrets"],
                             {"ui": {"settings": {"panel": "panel.html", "title": "天气"}}, "settings": SETTINGS},
                             version="1.1.0", name="面板插件"), {"panel.html": PANEL.replace("保存", "存下")})
    pm.stage_update("com.test.uip", d)
    rv = pm.update_review("com.test.uip")
    check("~ 自定义设置面板 panel.html" in rv["diff_text"], "update diff: the panel's content changed")
    pm.settle_update("com.test.uip", True)
    check("存下" in (await rpc.dispatch("plugins.panel", {"id": "com.test.uip"}))["html"], "after the update the new panel is served")
    write_plugin(d, manifest("com.test.uip", "uip", ["settings", "secrets"], {"settings": SETTINGS}, version="1.2.0", name="面板插件"))
    pm.stage_update("com.test.uip", d)
    dt = pm.update_review("com.test.uip")["diff_text"]
    check("- 自定义设置面板" in dt and "- 权限：ui:settings" in dt, "update diff: the panel and ui:settings removed")
    pm.settle_update("com.test.uip", True)
    check(await expect_rpc_error(rpc, "plugins.panel", {"id": "com.test.uip"}, "没有自定义设置面板"), "after it, no panel")
    write_plugin(d2, manifest("com.test.nop", "nop", ["settings", "ui:settings"], {"settings": SETTINGS[:1], "ui": {"settings": {"panel": "p.htm"}}},
                              version="1.1.0"), {"p.htm": "<p>hi</p>"})
    pm.stage_update("com.test.nop", d2)
    dt = pm.update_review("com.test.nop")["diff_text"]
    check("+ 自定义设置面板 p.htm" in dt and "在设置页显示自己的面板" in dt, "update diff: a panel added (with its permission)")
    pm.settle_update("com.test.nop", True)
    check((await rpc.dispatch("plugins.panel", {"id": "com.test.nop"}))["html"] == "<p>hi</p>", ".htm works too")
    pm.uninstall("com.test.nop", purge_data=True)
    check(await expect_rpc_error(rpc, "plugins.panel", {"id": "com.test.nop"}, "没有这个插件"), "uninstalled: refused")
    pm.uninstall("com.test.uip", purge_data=True)


# ---------------------------------------------------------------------------------------------------- B · contributes.connectors

TPL = {"id": "ci", "name": "构建机器人", "description": "CI 跑完告诉你结果", "color": "#3a7bd5",
       "triggers": [{"name": "build.done", "kind": "in", "description": "构建结束", "level": "speak"},
                    {"name": "rerun", "kind": "action", "description": "重跑一次"}],
       "perms": {"task": False, "secret": False, "card": True}, "callback_url": "https://ci.example.org/genie"}


async def connector_checks(pm, rpc, base: str, conductor) -> None:
    section("B · contributes.connectors 清单校验")
    cm = lambda tpls, perms=("connectors",): manifest("com.test.cxv", "cxv", list(perms), {"connectors": tpls})   # noqa: E731
    check(errors_of(cm([TPL])) == [], "a template with the connectors permission passes")
    check(has(errors_of(cm([TPL], perms=())), "connectors"), "connectors is inferred: without it the manifest is refused")
    check(has(errors_of(cm([{**TPL, "token": "gk_x"}])), "不认识", "token"), "a token in a template is refused")
    check(has(errors_of(cm([{**TPL, "secret": "x"}])), "不认识", "secret"), "a secret field is refused")
    check(has(errors_of(cm([{**TPL, "id": "Bad"}])), "id"), "a malformed id is refused")
    check(has(errors_of(cm([TPL, TPL])), "重复"), "duplicate ids are refused")
    check(has(errors_of(cm([{**TPL, "name": ""}])), "name"), "a missing name is refused")
    check(has(errors_of(cm([{**TPL, "name": "长" * 41}])), "name"), "a name over 40 is refused")
    check(has(errors_of(cm([{**TPL, "description": "长" * 201}])), "description"), "a description over 200 is refused")
    check(has(errors_of(cm([{**TPL, "color": "blue"}])), "#RRGGBB"), "a bad colour is refused")
    check(has(errors_of(cm([{**TPL, "callback_url": "ftp://x"}])), "callback_url"), "a non-http callback is refused")
    check(has(errors_of(cm([{**TPL, "perms": {"admin": True}}])), "perms", "admin"), "an unknown permission is refused")
    check(has(errors_of(cm([{**TPL, "perms": {"task": "yes"}}])), "true / false"), "a non-boolean permission is refused")
    check(has(errors_of(cm([{**TPL, "triggers": [{"name": "a b"}]}])), "触发器"), "a bad trigger name is refused")
    check(has(errors_of(cm([{**TPL, "triggers": [{"name": "a", "kind": "out"}]}])), "kind"), "a bad trigger kind is refused")
    check(has(errors_of(cm([{**TPL, "triggers": [{"name": "a", "level": "loud"}]}])), "level"), "a bad trigger level is refused")
    check(has(errors_of(cm([{**TPL, "triggers": [{"name": "a", "params": {}}]}])), "不认识", "params"), "unknown trigger keys are refused")
    check(has(errors_of(cm([{**TPL, "triggers": [{"name": "a"}, {"name": "a"}]}])), "重复"), "duplicate trigger names are refused")
    check(has(errors_of(cm([{**TPL, "triggers": [{"name": f"t{i}"} for i in range(11)]}])), "最多 10"), "more than 10 triggers are refused")
    check(has(errors_of(cm([{**TPL, "id": f"t{i}"} for i in range(6)])), "最多 5"), "more than 5 templates are refused")
    check(has(errors_of(cm([])), "非空列表"), "an empty list is refused")
    m = mf.validate_dir(write_plugin(TMP / "val" / "cxok", cm([TPL, {"id": "min", "name": "最简"}])))
    t0, t1 = m["contributes"]["connectors"]
    check(t0["color"] == "#3A7BD5" and t0["triggers"][1] == {"name": "rerun", "kind": "action", "description": "重跑一次", "level": "silent"}
          and t1 == {"id": "min", "name": "最简", "description": "", "triggers": [], "perms": {}, "callback_url": ""},
          "normalised: defaults filled the way connectors/store does (in → notify, action → silent)")
    st = mf.summary_text(m)
    check("2 个连接器模板（构建机器人、最简" in st and "点「添加」才会创建" in st, "summary names the templates and says nothing is auto-created")

    section("B · 模板列表 · 不会自动创建")
    n_before = len(connectors.store().all())
    d = write_plugin(TMP / "src" / "cxp", manifest("com.test.cxp", "cxp", ["connectors"], {"connectors": [TPL]}, name="CI 插件"))
    r = install(pm, d)
    rv = r["review"]
    check(rv["connectors"][0]["name"] == "构建机器人" and "让 Genie 开口转告" in rv["connectors"][0]["perms_text"]
          and "让 Genie 去做任务" not in rv["connectors"][0]["perms_text"] and rv["connectors"][0]["callback_url"] == TPL["callback_url"],
          "approval sheet: template, its permissions in plain words, its callback")
    check(len(connectors.store().all()) == n_before, "installing + enabling creates no connector")
    lst = await rpc.dispatch("connectors.list", {})
    check("connectors" in lst and "asks" in lst and "port" in lst, "connectors.list keeps its old keys")
    tp = [t for t in lst["templates"] if t["plugin_id"] == "com.test.cxp"]
    check(len(tp) == 1 and tp[0]["key"] == "com.test.cxp:ci" and tp[0]["plugin_name"] == "CI 插件" and tp[0]["plugin_enabled"]
          and tp[0]["triggers"][0]["name"] == "build.done" and tp[0]["created"] == 0, "connectors.list.templates lists it")
    g = pm.get("com.test.cxp")
    check(g["contributes"]["connectors"][0]["id"] == "ci", "plugins.get lists the template in its contributions")
    pm.disable("com.test.cxp")
    check(not [t for t in (await rpc.dispatch("connectors.list", {}))["templates"] if t["plugin_id"] == "com.test.cxp"],
          "disabled: the template disappears")
    check(await expect_rpc_error(rpc, "connectors.create_from_template", {"plugin": "com.test.cxp", "template": "ci"}, "停用"),
          "creating from a disabled plugin's template: refused")
    pm.enable("com.test.cxp")
    check(len(connectors.store().all()) == n_before, "enabling again still creates nothing")
    check(await expect_rpc_error(rpc, "connectors.create_from_template", {"plugin": "com.test.cxp", "template": "nope"}, "没有连接器模板"),
          "a missing template: refused")
    check(await expect_rpc_error(rpc, "connectors.create_from_template", {"plugin": "com.test.zzz", "template": "ci"}, "没有这个插件"),
          "a missing plugin: refused")
    check(await expect_rpc_error(rpc, "connectors.create_from_template", {"plugin": "com.test.cxp"}, "template"), "no template: refused")

    section("B · 从模板创建 → 普通连接器")
    r = await rpc.dispatch("connectors.create_from_template", {"plugin": "com.test.cxp", "template": "ci"})
    c = r["connector"]
    full = connectors.store().get(c["id"])
    check(c["name"] == "构建机器人" and c["description"] == "CI 跑完告诉你结果" and c["color"] == "#3A7BD5"
          and c["callback_url"] == TPL["callback_url"], "name, description, colour, callback from the template")
    check(c["origin"] == "plugin" and c["plugin"] == "com.test.cxp" and c["template"] == "ci" and c["plugin_version"] == "1.0.0",
          "provenance: origin plugin + plugin / template / version")
    check(full["token"].startswith("gk_") and "…" in c["token"] and full["token"] not in json.dumps(c),
          "it has its own fresh token (masked in the listing)")
    check(c["perms"]["task"] is False and c["perms"]["secret"] is False and c["perms"]["speak"] is True and c["perms"]["card"] is True,
          "permissions: template's choices over the defaults")
    check([(t["name"], t["kind"], t["level"]) for t in c["triggers"]] == [("build.done", "in", "speak"), ("rerun", "action", "silent")],
          "triggers from the template")
    check(any(a["kind"] == "created" and "CI 插件" in a["text"] for a in connectors.store().activity), "audit: the activity log says so")
    tp = [t for t in (await rpc.dispatch("connectors.list", {}))["templates"] if t["key"] == "com.test.cxp:ci"]
    check(tp[0]["created"] == 1, "the template shows it was used once")
    r2 = await rpc.dispatch("connectors.create_from_template", {"plugin": "com.test.cxp", "template": "ci"})
    check(r2["connector"]["name"] == "构建机器人 2", "the existing name de-duplication applies")
    await rpc.dispatch("connectors.delete", {"id": r2["connector"]["id"]})

    tok = full["token"]
    s, me = await ahttp("GET", base + "/v1/me", token=tok)
    check(s == 200 and me["connector"]["name"] == "构建机器人", "its token works on the connector port")
    s, nr = await ahttp("POST", base + "/v1/notify", {"text": "构建通过", "trigger": "build.done"}, token=tok)
    check(s == 200 and nr.get("delivered") in ("spoken", "subtitle"), "a notify on its trigger is delivered like any connector's")
    s, _ = await ahttp("POST", base + "/v1/task", {"text": "打开备忘录"}, token=tok)
    check(s == 403, "task is off (template said so): 403, the same rule as any connector")
    await rpc.dispatch("connectors.update", {"id": c["id"], "perms": {"task": True}})
    s, _ = await ahttp("POST", base + "/v1/task", {"text": "打开备忘录"}, token=tok)
    check(s == 202 and conductor.submitted, "the user turns task on: now accepted — fully editable like any connector")
    rot = await rpc.dispatch("connectors.rotate", {"id": c["id"]})
    s, _ = await ahttp("GET", base + "/v1/me", token=tok)
    check(s == 401 and connectors.store().get(c["id"])["token"] != tok, "rotate: the old token stops working")
    tok = connectors.store().get(c["id"])["token"]
    s, _ = await ahttp("GET", base + "/v1/me", token=tok)
    check(s == 200 and rot["connector"]["id"] == c["id"], "…the new one works")

    section("B · 更新 diff · 停用 / 卸载后连接器保留")
    write_plugin(d, manifest("com.test.cxp", "cxp", ["connectors"], {"connectors": [{**TPL, "perms": {"task": True}},
                                                                                     {"id": "ops", "name": "运维"}]},
                             version="1.1.0", name="CI 插件"))
    pm.stage_update("com.test.cxp", d)
    dt = pm.update_review("com.test.cxp")["diff_text"]
    check("+ 连接器模板 ops" in dt and "~ 连接器模板 ci（只影响以后添加的连接器）" in dt, "update diff: template added / changed")
    pm.settle_update("com.test.cxp", True)
    check(connectors.store().get(c["id"])["perms"]["task"] is True and len(connectors.store().all()) == n_before + 1,
          "an update doesn't touch connectors already made, nor create the new one")
    pm.disable("com.test.cxp")
    check(connectors.store().get(c["id"]) is not None, "disable: the connector made from it stays")
    s, _ = await ahttp("GET", base + "/v1/me", token=tok)
    check(s == 200, "…and keeps working")
    pm.enable("com.test.cxp")
    pm.uninstall("com.test.cxp", purge_data=True)
    check(connectors.store().get(c["id"]) is not None and not [t for t in (await rpc.dispatch("connectors.list", {}))["templates"]
                                                              if t["plugin_id"] == "com.test.cxp"],
          "uninstall: the templates go, the connector stays (an ordinary connector now)")
    s, _ = await ahttp("GET", base + "/v1/me", token=tok)
    check(s == 200, "…still working after uninstall")
    lc = next(x for x in (await rpc.dispatch("connectors.list", {}))["connectors"] if x["id"] == c["id"])
    check(lc["plugin"] == "com.test.cxp" and lc["origin"] == "plugin", "connectors.list still says where it came from")
    await rpc.dispatch("connectors.delete", {"id": c["id"]})
    check(connectors.store().get(c["id"]) is None, "and it can be deleted like any connector")
    try:
        pm.connector_template("com.test.cxp", "ci")
        gone = False
    except PluginError:
        gone = True
    check(gone, "connector_template after uninstall: PluginError")


# ---------------------------------------------------------------------------------------------------- run

async def main() -> None:
    settings.use_dir(TMP, ROOT)
    toolbox.use_dir(TMP / "tools")
    skills.use_dir(TMP / "skills", None)
    pm = plugins_mod.use_dir(TMP / "plugins")
    bridge = FakeBridge()
    pm.bridge = bridge
    front = FakeFront()
    conductor = FakeConductor()
    rpc = rpc_mod.SettingsRPC(bridge, SimpleNamespace(has_llm=True, model="m", llm_protocol="anthropic", llm_base_url="u", reload=lambda: None, max_steps=30),
                              None, front)
    rpc.push_status = lambda force=False: None
    rpc.toolbox.attach()
    rpc.plugins.attach()
    pm.ensure_loaded()
    hub = connectors.hub()
    hub.attach(bridge, conductor, front)
    hub.server = Server(hub, "127.0.0.1", 0)
    await hub.server.start()
    try:
        await ui_checks(pm, rpc)
        await connector_checks(pm, rpc, f"http://127.0.0.1:{hub.server.port}", conductor)
    finally:
        await hub.server.stop()
    print(f"\nall {ok} checks passed ({TMP})")


if __name__ == "__main__":
    asyncio.run(main())
