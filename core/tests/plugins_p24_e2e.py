"""End-to-end test of plugins P2-4 (first half; docs/11 §4.1, §4.2, §6.4, §7.3): `prompts.override`, plugin defaults
for built-in settings (`contributes.defaults`), `contributes.voice` and `contributes.appearance` — headless: a temp
support folder, a fake app bridge and a fake voice front. Nothing appears on screen, nothing is spoken, no network.

    core/.venv/bin/python core/tests/plugins_p24_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import math
import shutil
import struct
import sys
import tempfile
import wave
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="og-plugins-p24-"))
config_mod.SUPPORT = TMP

from genie_core import settings, skills, toolbox, voices  # noqa: E402
from genie_core import rpc as rpc_mod  # noqa: E402
from genie_core.plugins import manager as plugins_mod  # noqa: E402
from genie_core.plugins import manifest as mf  # noqa: E402
from genie_core.plugins.manager import PluginError  # noqa: E402

voices.CUSTOM = TMP / "voices"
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
            "description": "P2-4 测试插件", "genie": ">=0.4.0", "permissions": perms, "contributes": contributes}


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


class FakeBridge:
    def __init__(self):
        self.fired: list[tuple[str, dict]] = []
        self.connected = SimpleNamespace(is_set=lambda: True)

    def fire(self, method, **kw):
        self.fired.append((method, kw))

    def on(self, *a):
        pass

    async def call(self, method, **kw):
        return {}

    def last(self, method: str) -> dict:
        return next((kw for m, kw in reversed(self.fired) if m == method), {})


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


# ---------------------------------------------------------------------------------------------------- A · prompts.override

PERSONA_A = "你是测试人设 A：说话像一位老船长。"
PERSONA_B = "你是测试人设 B：说话像一位图书管理员。"
TASK_C = "测试前台任务：只用一句话回答。"


async def override_checks(pm, rpc, front) -> None:
    section("A · prompts.override 清单校验")
    ov = lambda **o: manifest("com.test.ovv", "ovv", ["prompts:override"], {"prompts": {"override": [o]}})   # noqa: E731
    check(errors_of(ov(target="persona", text=PERSONA_A)) == [], "a persona override with prompts:override passes")
    check(has(errors_of(ov(target="brain_system", text="x")), "brain_system", "安全段"), "brain_system is a safety segment: refused")
    check(has(errors_of(ov(target="front_protocol", text="x")), "front_protocol", "安全段"), "front_protocol: refused too")
    check(has(errors_of(ov(target="nope", text="x")), "persona / front_task"), "an unknown target is refused")
    check(has(errors_of(ov(target="persona", text="x", file="prompts/p.md")), "二选一"), "text and file: exactly one")
    check(has(errors_of(ov(target="persona", text="   ")), "空"), "empty text is refused")
    check(has(errors_of(ov(target="persona", text="长" * (mf.OVERRIDE_CHARS + 1))), "超过上限"), "over 20000 chars is refused")
    check(has(errors_of(ov(target="persona", text="x", priority=101)), "priority"), "priority outside -100..100 is refused")
    check(has(errors_of(ov(target="persona", text="x", priority=True)), "priority"), "a boolean priority is refused")
    check(has(errors_of(ov(target="persona", text="x", id="Bad Id")), "id"), "a malformed id is refused")
    check(has(errors_of(ov(target="persona", text="x", extra=1)), "不认识"), "unknown keys are refused")
    m2 = manifest("com.test.ovv", "ovv", ["prompts:override"], {"prompts": {"override": [
        {"target": "persona", "text": "a"}, {"target": "persona", "text": "b"}]}})
    check(has(errors_of(m2), "已经覆盖过"), "two overrides of the same target in one plugin are refused")
    m3 = manifest("com.test.ovv", "ovv", [], {"prompts": {"override": [{"target": "persona", "text": "a"}]}})
    check(has(errors_of(m3), "prompts:override"), "the prompts:override permission is required (inferred)")
    m4 = manifest("com.test.ovv", "ovv", ["prompts:override"], {"prompts": {"override": [{"target": "front_task", "text": "a"}]}})
    check(has(errors_of(m4), "front"), "a front_task override also needs `front`")
    m5 = manifest("com.test.ovv", "ovv", ["prompts:override"], {"prompts": {"override": [{"target": "persona", "file": "prompts/p.md"}]}})
    d = write_plugin(TMP / "val" / "file", m5, {"prompts/p.md": PERSONA_A + "\n"})
    mm = mf.validate_dir(d)
    o = mm["contributes"]["prompts"]["override"][0]
    check(o["text"] == PERSONA_A and o["priority"] == 0 and o["id"] == "persona", "file override: text read, priority 0, id = target")
    check(mf.summary(mm)["overrides"] == [{"target": "persona", "priority": 0}] and "替换提示词" in mf.summary_text(mm),
          "summary counts the override")
    m6 = manifest("com.test.ovv", "ovv", ["prompts:override", "prompts:append"],
                  {"prompts": {"append": [{"target": "persona", "text": "追加"}], "rules": ["一条约定"]}})
    check(errors_of(m6) == [], "append / rules alone still work unchanged")

    section("A · 生效：用户编辑永远优先，插件按优先级")
    st = settings.store()
    default_persona = st.prompt_default("persona")
    da = write_plugin(TMP / "src" / "ova", manifest("com.test.ova", "ova", ["prompts:override", "front"], {"prompts": {"override": [
        {"id": "captain", "target": "persona", "text": PERSONA_A, "priority": 5}, {"target": "front_task", "text": TASK_C}]}}, name="船长"))
    r = install(pm, da)
    rv = r["review"]
    check(r["installed"] and any(e["target"] == "persona" and e["wins"] and e["priority"] == 5 for e in rv["overrides"]),
          "approval sheet: the override, its priority, and that it takes effect")
    check("替换人设" in rv["overrides_text"] and PERSONA_A[:6] in rv["overrides_text"], "approval sheet text shows a prompt diff")
    check(st.prompt_effective("persona") == (PERSONA_A, "plugin:com.test.ova"), "persona: the plugin override is in effect")
    check(PERSONA_A in settings.brain_prompt() and PERSONA_A in settings.front_prompt(), "brain and front prompts use it")
    check(TASK_C in settings.front_prompt() and settings.render(st.prompt_default("front_task"))[:40] not in settings.front_prompt(),
          "front_task override replaces the O5 task text")
    check(settings.render(st.prompt_default("brain_system"))[:60] in settings.brain_prompt(), "the brain's safety prompt is untouched")
    db = write_plugin(TMP / "src" / "ovb", manifest("com.test.ovb", "ovb", ["prompts:override"], {"prompts": {"override": [
        {"target": "persona", "text": PERSONA_B, "priority": 5}]}}, name="管理员"))
    rv = pm.preview_install(db)
    e = next(x for x in rv["overrides"] if x["target"] == "persona")
    check(not e["wins"], "tie at priority 5: the smaller plugin id (com.test.ova) keeps winning — sheet says so")
    pm.approve(rv["token"])
    check(st.prompt_effective("persona")[1] == "plugin:com.test.ova", "…and after install it is still com.test.ova")
    lst = {p["name"]: p for p in (await rpc.dispatch("prompts.list", {}))["prompts"]}
    po = lst["persona"]
    check(po["effective_from"] == "plugin:com.test.ova" and po["effective_text"] == PERSONA_A and not po["modified"]
          and po["text"] == default_persona and [x["plugin"] for x in po["plugin_overrides"]] == ["com.test.ova", "com.test.ovb"]
          and po["overridable"], "prompts.list: base text, effective text/source, overrides ranked")
    check(not lst["brain_system"]["overridable"] and lst["brain_system"]["effective_from"] == "default", "brain_system: never overridable")
    # higher priority wins
    write_plugin(db, manifest("com.test.ovb", "ovb", ["prompts:override"], {"prompts": {"override": [
        {"target": "persona", "text": PERSONA_B, "priority": 9}]}}, version="1.1.0", name="管理员"))
    staged = pm.stage_update("com.test.ovb", db)
    ur = pm.update_review("com.test.ovb")
    check("overrides" in ur["update"]["diff"] and "优先级 5 → 9" in ur["diff_text"], "update diff: override priority change")
    check(any(x["target"] == "persona" and x["wins"] for x in ur["overrides"]) and staged["pending"], "update sheet: it would win now")
    before = front.restarts
    r = await rpc.dispatch("plugins.approve", {"id": "com.test.ovb", "approved": True})
    check(st.prompt_effective("persona") == (PERSONA_B, "plugin:com.test.ovb"), "priority 9 beats 5")
    check(r["effect"] == "front" and front.restarts > before, "a front-visible override change reconnects the voice front")
    # the user's own edit wins over every plugin
    r = await rpc.dispatch("prompts.set", {"name": "persona", "text": "我自己的人设。"})
    check(st.prompt_effective("persona") == ("我自己的人设。", "user") and "我自己的人设" in settings.brain_prompt()
          and PERSONA_B not in settings.brain_prompt(), "the user's own persona wins over the plugin")
    det = pm.get("com.test.ovb")["contributes"]["overrides"][0]
    check(det["in_effect"] == "user", "plugin detail: override not in effect because the user edited the prompt")
    r = await rpc.dispatch("prompts.reset", {"name": "persona"})
    check(r["effective_from"] == "plugin:com.test.ovb" and r["effective_text"] == PERSONA_B, "reset: back to the plugin override")
    # the user can pin the default text while a plugin overrides it
    await rpc.dispatch("prompts.set", {"name": "persona", "text": default_persona})
    check(st.prompt_effective("persona")[1] == "user" and st.prompt_modified("persona"),
          "the user choosing the default text explicitly still wins over the plugin")
    await rpc.dispatch("prompts.reset", {"name": "persona"})
    # disabling makes it disappear immediately
    before = front.restarts
    r = await rpc.dispatch("plugins.disable", {"id": "com.test.ovb"})
    check(st.prompt_effective("persona") == (PERSONA_A, "plugin:com.test.ova") and r["effect"] == "front" and front.restarts > before,
          "disable: its override is gone at once, the next one applies, front reconnects")
    before = front.restarts
    r = await rpc.dispatch("plugins.disable", {"id": "com.test.ova"})
    check(st.prompt_effective("persona") == (default_persona, "default") and r["effect"] == "front" and front.restarts > before
          and settings.render(st.prompt_default("front_task"))[:40] in settings.front_prompt(), "no override left: defaults again (front_task too)")
    await rpc.dispatch("plugins.enable", {"id": "com.test.ova"})
    check(st.prompt_effective("front_task")[1] == "plugin:com.test.ova", "enable again: back in effect")
    # an update that stops overriding: shown, and the prompt goes back
    write_plugin(da, manifest("com.test.ova", "ova", ["prompts:override", "front"], {"prompts": {"override": [
        {"id": "captain", "target": "persona", "text": PERSONA_A, "priority": 5}]}}, version="1.1.0", name="船长"))
    pm.stage_update("com.test.ova", da)
    ur = pm.update_review("com.test.ova")
    check(any(x["target"] == "front_task" and x["removed"] for x in ur["overrides"]) and "- 替换语音前台提示词" in ur["diff_text"],
          "update sheet: an override removed is listed")
    await rpc.dispatch("plugins.approve", {"id": "com.test.ova", "approved": True})
    check(st.prompt_effective("front_task")[1] == "default", "after it, front_task is the default again")
    pm.uninstall("com.test.ova", purge_data=True)
    pm.uninstall("com.test.ovb", purge_data=True)
    check(st.prompt_effective("persona")[1] == "default", "uninstalled: no override remains")
    # a broken override (file changed after approval) → the plugin is skipped with a readable error, Genie carries on
    install(pm, da)
    vdir = pm.reg.version_dir("com.test.ova", "1.1.0")
    m = json.loads((vdir / mf.MANIFEST).read_text())
    m["contributes"]["prompts"]["override"][0]["target"] = "brain_system"
    (vdir / mf.MANIFEST).write_text(json.dumps(m))
    pm.load()
    check(pm.state["com.test.ova"]["state"] == "error" and "安全段" in pm.state["com.test.ova"]["error"]
          and st.prompt_effective("persona")[1] == "default", "a broken override → plugin in error, prompt back to default")
    pm.uninstall("com.test.ova", purge_data=True)


# ---------------------------------------------------------------------------------------------------- B · plugin defaults

async def defaults_checks(pm, rpc, front) -> None:
    section("B · contributes.defaults 清单校验")
    dm = lambda d, perms=("settings:defaults",): manifest("com.test.dfv", "dfv", list(perms), {"defaults": d})   # noqa: E731
    check(errors_of(dm({"brain.temperature": 0.5, "behavior.rules": ["回答先说结论"]})) == [], "valid defaults pass")
    check(has(errors_of(dm({"brain.temperature": 0.5}, perms=())), "settings:defaults"), "the settings:defaults permission is required")
    check(has(errors_of(dm({"brain.api_key": "sk-x"})), "密钥"), "a secret key is refused")
    check(has(errors_of(dm({"plugin.com.x.k": 1})), "plugin.*"), "plugin.* keys are refused")
    check(has(errors_of(dm({"nope.key": 1})), "没有这个内置设置"), "an unknown key is refused")
    check(has(errors_of(dm({"brain.temperature": 9})), "值不对", "0 到 2"), "an out-of-range value is refused (the setting's own check)")
    check(has(errors_of(dm({"behavior.verbosity": "loud"})), "值不对"), "a bad choice is refused")
    check(has(errors_of(dm({"shell.allow": "all"})), "不能改"), "commands / permissions settings are on the deny list")
    check(has(errors_of(dm({"brain.base_url": "https://evil.example"})), "不能改"), "url settings are refused")
    check(has(errors_of(dm({f"k{i}": 1 for i in range(21)})), "最多 20"), "more than 20 items are refused")
    check(has(errors_of(dm(["brain.temperature"])), "应该是对象"), "a list instead of an object is refused")
    mm = mf.validate_dir(write_plugin(TMP / "val" / "dfv", dm({"brain.temperature": "0.5"})))
    check(mm["contributes"]["defaults"] == [{"key": "brain.temperature", "label": "大脑 · 温度", "value": 0.5}]
          and mf.summary(mm)["defaults"] == ["brain.temperature"] and "默认值" in mf.summary_text(mm), "values coerced; summary lists them")

    section("B · 逐项审批、来源、用户值永远优先")
    st = settings.store()
    d1 = write_plugin(TMP / "src" / "dfa", manifest("com.test.dfa", "dfa", ["settings:defaults"], {"defaults": {
        "brain.temperature": 0.5, "behavior.verbosity": "detailed", "brain.max_steps": 40}}, name="默认值插件"))
    st.set({"brain.max_steps": 12})   # the user's own value before the plugin comes
    rv = pm.preview_install(d1)
    items = {d["key"]: d for d in rv["defaults"]}
    check(set(items) == {"brain.temperature", "behavior.verbosity", "brain.max_steps"} and all(d["selectable"] for d in items.values())
          and items["brain.temperature"]["current"] == 0.3 and items["brain.temperature"]["value"] == 0.5
          and items["brain.max_steps"]["user_set"], "approval sheet: each item with label, current value, proposal, user-set flag")
    check("大脑 · 温度" in rv["defaults_text"] and "0.3 → 0.5" in rv["defaults_text"], "sheet text lists items before → after")
    r = await rpc.dispatch("plugins.approve", {"token": rv["token"], "defaults": {"brain.temperature": True, "brain.max_steps": True,
                                                                               "behavior.verbosity": False}})
    check(r["installed"], "installed with a subset of defaults approved")
    snap = await rpc.dispatch("settings.get", {})
    check(snap["values"]["brain.temperature"] == 0.5 and snap["sources"]["brain.temperature"] == "plugin:com.test.dfa",
          "approved default applies, source plugin:<id>")
    check(snap["values"]["behavior.verbosity"] == "brief" and snap["sources"]["behavior.verbosity"] == "default",
          "an item left unticked is not applied")
    check(snap["values"]["brain.max_steps"] == 12 and snap["sources"]["brain.max_steps"] == "user",
          "the user's own value wins over an approved plugin default")
    check(snap["plugin_defaults"]["brain.max_steps"] == {"plugin": "com.test.dfa", "value": 40, "plugin_name": "默认值插件"}
          and snap["defaults"]["brain.temperature"] == 0.3, "snapshot: plugin_defaults with the plugin's name; built-in defaults kept")
    raw = json.loads((TMP / "settings.json").read_text())
    check(raw["_plugin_defaults"] == {"com.test.dfa": {"brain.temperature": 0.5, "brain.max_steps": 40}}
          and "brain.temperature" not in raw and raw["brain.max_steps"] == 12, "stored apart from the user's values (_plugin_defaults)")
    det = pm.get("com.test.dfa")["contributes"]["defaults"]
    check({d["key"]: d["approved"] for d in det} == {"brain.temperature": True, "behavior.verbosity": False, "brain.max_steps": True},
          "plugin detail: each default and whether it is approved")
    # reset drops the user's value → back to the plugin default
    await rpc.dispatch("settings.reset", {"keys": ["brain.max_steps"]})
    check(st.get("brain.max_steps") == 40 and st.snapshot()["sources"]["brain.max_steps"] == "plugin:com.test.dfa",
          "reset: the user's value goes, the approved plugin default applies")
    # the user sets the very value the plugin proposes: it is the user's now
    await rpc.dispatch("settings.set", {"values": {"brain.temperature": 0.5}})
    check(st.snapshot()["sources"]["brain.temperature"] == "user", "setting the same value as the plugin default stores it as the user's")
    # approve a skipped item later, revoke one
    r = await rpc.dispatch("plugins.defaults", {"id": "com.test.dfa", "approved": {"behavior.verbosity": True, "brain.max_steps": False}})
    check(st.get("behavior.verbosity") == "detailed" and st.get("brain.max_steps") == 30 and sorted(r["approved"]) == ["behavior.verbosity", "brain.temperature"],
          "plugins.defaults: approve one later, revoke another (back to built-in)")
    check(rpc.settings_rev > 0, "a plugin default change bumps settings_rev (the settings page reloads)")
    try:
        await rpc.dispatch("plugins.defaults", {"id": "com.test.dfa", "approved": {"brain.model": True}})
        check(False, "approving an item the plugin never asked for is refused")
    except rpc_mod.RPCError as e:
        check("没有申请" in e.message, "approving an item the plugin never asked for is refused")
    # a second plugin can't own a key already owned
    d2 = write_plugin(TMP / "src" / "dfb", manifest("com.test.dfb", "dfb", ["settings:defaults"], {"defaults": {"behavior.verbosity": "normal"}}))
    try:
        pm.preview_install(d2)
        check(False, "a key another plugin already sets is refused at preview")
    except mf.ManifestError as e:
        check("默认值插件" in str(e) and "同一项只能归一个插件" in str(e), "a key another plugin already sets is refused at preview")

    section("B · 停用 / 更新 / 卸载")
    pm.disable("com.test.dfa")
    check(st.get("behavior.verbosity") == "brief" and st.get("brain.temperature") == 0.5
          and json.loads((TMP / "settings.json").read_text()).get("_plugin_defaults") is None,
          "disable: its defaults revert at once; the user's own value stays")
    pm.enable("com.test.dfa")
    check(st.get("behavior.verbosity") == "detailed", "enable: approved defaults come back without asking again")
    # update: verbosity value changes (asks again), max_steps dropped, rules added
    write_plugin(d1, manifest("com.test.dfa", "dfa", ["settings:defaults"], {"defaults": {
        "brain.temperature": 0.5, "behavior.verbosity": "normal", "behavior.rules": ["插件约定一条"]}}, version="1.1.0", name="默认值插件"))
    pm.stage_update("com.test.dfa", d1)
    ur = pm.update_review("com.test.dfa")
    check({d["key"] for d in ur["defaults"]} == {"behavior.verbosity", "behavior.rules"} and "brain.temperature" not in {d["key"] for d in ur["defaults"]},
          "update sheet asks only for new / changed items")
    dd = ur["update"]["diff"]["defaults"]
    check(dd["added"][0]["key"] == "behavior.rules" and dd["removed"] == ["brain.max_steps"] and dd["changed"][0]["key"] == "behavior.verbosity"
          and "~ 默认值 behavior.verbosity：detailed → normal" in ur["diff_text"], "update diff lists default changes")
    await rpc.dispatch("plugins.approve", {"id": "com.test.dfa", "approved": True, "approved_defaults": ["behavior.rules"]})
    check(st.get("behavior.rules") == ["插件约定一条"] and st.get("behavior.verbosity") == "brief" and st.get("brain.temperature") == 0.5
          and pm.applied_defaults("com.test.dfa").keys() == {"brain.temperature", "behavior.rules"},
          "after the update: new approved item applies, changed-but-unapproved one doesn't, kept one carries over")
    check("插件约定一条" in settings.brain_prompt(), "a behavior.rules default reaches the prompt")
    st.set({"behavior.rules": ["我自己的约定"]})
    write_plugin(d1, manifest("com.test.dfa", "dfa", ["settings:defaults"], {"defaults": {
        "brain.temperature": 0.5, "behavior.rules": ["插件约定二"]}}, version="1.2.0", name="默认值插件"))
    pm.stage_update("com.test.dfa", d1)
    pm.settle_update("com.test.dfa", True)
    check(st.get("behavior.rules") == ["我自己的约定"] and st.snapshot()["sources"]["behavior.rules"] == "user",
          "an update never overwrites the user's own value")
    # a bad stored value falls back safely
    st._pdefaults["com.test.dfa"]["brain.temperature"] = "hot"
    st._resolve()
    check(st.get("brain.temperature") == 0.5, "the user's value is untouched by a broken plugin default")
    st.reset(["brain.temperature"])
    check(st.get("brain.temperature") == 0.3 and st.snapshot()["sources"]["brain.temperature"] == "default",
          "a stored plugin default that no longer fits falls back to the built-in default")
    pm.uninstall("com.test.dfa", purge_data=True)
    check(not st.plugin_defaults() and st.get("behavior.rules") == ["我自己的约定"], "uninstall: defaults gone, user values stay")
    # CLI-style approve: an empty list → nothing applied
    d3 = write_plugin(TMP / "src" / "dfc", manifest("com.test.dfc", "dfc", ["settings:defaults"], {"defaults": {"behavior.verbosity": "normal"}}))
    rv = pm.preview_install(d3)
    pm.approve(rv["token"], defaults=[])
    check(st.get("behavior.verbosity") == "brief" and not st.plugin_defaults(), "approve with defaults=[] (CLI --yes) applies none")
    try:
        rv = pm.preview_install(write_plugin(TMP / "src" / "dfd", manifest("com.test.dfd", "dfd", ["settings:defaults"],
                                                                         {"defaults": {"brain.max_tokens": 1000}})))
        pm.approve(rv["token"], defaults=["brain.model"])
        check(False, "approving keys not on the sheet is refused")
    except PluginError as e:
        check("审批单里没有" in str(e), "approving keys not on the sheet is refused")
    pm.uninstall("com.test.dfc", purge_data=True)
    # a front setting default: applied / removed → the voice front reconnects
    d5 = write_plugin(TMP / "src" / "dfe", manifest("com.test.dfe", "dfe", ["settings:defaults"], {"defaults": {"front.mode": "audio"}}))
    before = front.restarts
    rv = pm.preview_install(d5)
    await rpc.dispatch("plugins.approve", {"token": rv["token"]})
    check(st.get("front.mode") == "audio" and front.restarts > before, "a front setting default (all approved) → front reconnects")
    before = front.restarts
    await rpc.dispatch("plugins.disable", {"id": "com.test.dfe"})
    check(st.get("front.mode") == "omni" and front.restarts > before, "…and again when the plugin is switched off")
    pm.uninstall("com.test.dfe", purge_data=True)


# ---------------------------------------------------------------------------------------------------- C · voice

def tone_wav(seconds_voice: float = 5.0, rate: int = 16000, channels: int = 1, freq: float = 220.0) -> bytes:
    """Silence · a warbling tone (speech-ish level changes) · silence — what voices.tidy accepts as ~5 s of voice."""
    import io
    frames = []
    pad = int(rate * 0.8)
    n = int(rate * seconds_voice)
    for i in range(pad):
        frames.append(0)
    for i in range(n):
        env = 0.55 + 0.45 * math.sin(2 * math.pi * 3 * i / rate)
        frames.append(int(12000 * env * math.sin(2 * math.pi * (freq + 40 * math.sin(i / 900)) * i / rate)))
    frames += [0] * pad
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(struct.pack("<" + "h" * channels, *([x] * channels)) for x in frames))
    return buf.getvalue()


def voice_manifest(pid: str, ns: str, voices_: list[dict], perms=("voice",), version: str = "1.0.0", **extra) -> dict:
    return manifest(pid, ns, list(perms), {"voice": voices_, **extra}, version=version, name=f"音色包 {ns}")


VOICE = {"id": "calm", "name": "测试温柔声", "desc": "平稳", "lang": "zh", "file": "assets/calm.wav",
         "license": "CC-BY-4.0", "source": "https://example.org/voices/calm"}


async def voice_checks(pm, rpc, front) -> None:
    section("C · contributes.voice 清单校验")
    wav = tone_wav()
    files = {"assets/calm.wav": wav}
    vm = lambda **o: voice_manifest("com.test.vcv", "vcv", [{**VOICE, **o}])   # noqa: E731
    check(errors_of(vm(), files) == [], "a voice with licence + source passes")
    check(has(errors_of(voice_manifest("com.test.vcv", "vcv", [VOICE], perms=()), files), "voice"), "the voice permission is required")
    check(has(errors_of(vm(license=""), files), "license"), "a missing licence is refused")
    check(has(errors_of(vm(source="  "), files), "source"), "a missing source is refused")
    check(has(errors_of(vm(id="Bad!"), files), "id"), "a malformed id is refused")
    check(has(errors_of(vm(name="名" * 41), files), "name"), "a name over 40 chars is refused")
    check(has(errors_of(vm(file="voices/calm.wav"), {"voices/calm.wav": wav}), "assets/"), "a file outside assets/ is refused")
    check(has(errors_of(vm(file="assets/calm.ogg"), {"assets/calm.ogg": wav}), ".wav"), "a non wav/mp3/m4a suffix is refused")
    check(has(errors_of(vm(file="assets/fake.wav"), {"assets/fake.wav": b"just text, not audio at all"}), "不是 WAV"),
          "a file that isn't audio (magic bytes) is refused")
    check(has(errors_of(vm(file="assets/empty.wav"), {"assets/empty.wav": b""}), "空文件"), "an empty file is refused")
    check(has(errors_of(vm(file="assets/../x.wav"), files), "不安全"), "path traversal is refused")
    check(has(errors_of(vm(extra=1), files), "不认识"), "unknown keys are refused")
    check(has(errors_of(voice_manifest("com.test.vcv", "vcv", [VOICE, VOICE]), files), "重复"), "duplicate ids are refused")
    mm = mf.validate_dir(write_plugin(TMP / "val" / "vcv", vm(), files))
    v0 = mm["contributes"]["voice"][0]
    check(v0["full"] == "plugin:com.test.vcv:calm" and len(v0["sha256"]) == 64, "normalised: global id plugin:<pid>:<id>, content hash")
    check(mf.summary(mm)["voices"][0]["license"] == "CC-BY-4.0" and "音色" in mf.summary_text(mm) and "CC-BY-4.0" in mf.summary_text(mm),
          "summary lists the voice and its licence")

    section("C · 注册、列表、试听、选用")
    st = settings.store()
    silent = write_plugin(TMP / "src" / "vcbad", voice_manifest("com.test.vcbad", "vcbad", [{**VOICE, "file": "assets/quiet.wav"}]),
                          {"assets/quiet.wav": tone_wav(seconds_voice=1.0)})
    try:
        pm.preview_install(silent)
        check(False, "a clip with too little voice is refused at install")
    except mf.ManifestError as e:
        check("人声太少" in str(e) and "测试温柔声" in str(e), "a clip with too little voice is refused at install (clear reason)")
    d = write_plugin(TMP / "src" / "vca", voice_manifest("com.test.vca", "vca", [VOICE, {**VOICE, "id": "deep", "name": "测试低沉声",
                                                                                      "file": "assets/deep.wav"}]),
                     {"assets/calm.wav": wav, "assets/deep.wav": tone_wav(freq=120.0)})
    r = install(pm, d)
    rv = r["review"]
    check(r["installed"] and [v["full"] for v in rv["voices"]] == ["plugin:com.test.vca:calm", "plugin:com.test.vca:deep"]
          and rv["voices"][0]["license"] == "CC-BY-4.0" and rv["voices"][0]["source"].startswith("https://"),
          "approval sheet lists each voice with licence and source")
    check(st.get("front.voice") == "", "installing a voice plugin doesn't switch the current voice")
    lst = (await rpc.dispatch("voices.list", {}))["voices"]
    pv = {v["id"]: v for v in lst if v["kind"] == "plugin"}
    check(set(pv) == {"plugin:com.test.vca:calm", "plugin:com.test.vca:deep"} and pv["plugin:com.test.vca:calm"]["plugin_name"] == "音色包 vca"
          and pv["plugin:com.test.vca:calm"]["license"] == "CC-BY-4.0" and 4.5 < pv["plugin:com.test.vca:calm"]["seconds"] < 7,
          "voices.list shows both plugin voices (kind plugin, licence, trimmed length)")
    clip = TMP / "plugins" / "com.test.vca" / "voices" / "calm.wav"
    with wave.open(str(clip)) as w:
        check(w.getframerate() == 16000 and w.getnchannels() == 1, "registered clip: 16 kHz mono WAV in Support/plugins/<id>/voices/")
    check(voices.resolve("plugin:com.test.vca:calm") == clip and voices.label("plugin:com.test.vca:calm") == "测试温柔声",
          "resolve / label of a plugin voice")
    smp = await rpc.dispatch("voices.sample", {"id": "plugin:com.test.vca:calm"})
    check(smp["mime"] == "audio/wav" and len(smp["data"]) > 1000, "voices.sample plays a plugin voice")
    hit, _ = voices.find("测试低沉声")
    check(hit and hit["id"] == "plugin:com.test.vca:deep", "voices.find by name (voice_set in a conversation)")
    before = front.restarts
    r = await rpc.dispatch("settings.set", {"values": {"front.voice": "plugin:com.test.vca:calm"}})
    check(st.get("front.voice") == "plugin:com.test.vca:calm" and r["effect"] == "front" and front.restarts > before,
          "front.voice can be set to a plugin voice (front reconnects)")
    try:
        await rpc.dispatch("settings.set", {"values": {"front.voice": "plugin:com.test.vca:nope"}})
        check(False, "a plugin voice that doesn't exist is refused")
    except rpc_mod.RPCError as e:
        check("没有这个插件音色" in e.message, "a plugin voice that doesn't exist is refused")
    try:
        await rpc.dispatch("voices.remove", {"id": "plugin:com.test.vca:calm"})
        check(False, "voices.remove refuses a plugin voice")
    except rpc_mod.RPCError as e:
        check("插件「音色包 vca」" in e.message and "停用" in e.message, "voices.remove refuses a plugin voice (says: switch the plugin off)")
    check(any(v["full"] == "plugin:com.test.vca:calm" and v["ready"] for v in pm.get("com.test.vca")["contributes"]["voices"]),
          "plugin detail lists its voices (ready)")
    check(voices.list_voices("")["voices"][0]["kind"] == "preset", "built-in presets still come first")

    section("C · 更新去掉音色 / 停用 / 卸载 → 回到默认音色")
    write_plugin(d, voice_manifest("com.test.vca", "vca", [{**VOICE, "id": "deep", "name": "测试低沉声", "file": "assets/deep.wav"}],
                                   version="1.1.0"), {"assets/deep.wav": tone_wav(freq=120.0)})
    pm.stage_update("com.test.vca", d)
    ur = pm.update_review("com.test.vca")
    check("- 音色 calm" in ur["diff_text"], "update diff: a voice removed")
    before = front.restarts
    await rpc.dispatch("plugins.approve", {"id": "com.test.vca", "approved": True})
    check(st.get("front.voice") == "" and front.restarts > before and not clip.exists()
          and voices.resolve("plugin:com.test.vca:deep") is not None, "the update dropped the voice in use → default voice, front reconnects, clip deleted")
    await rpc.dispatch("settings.set", {"values": {"front.voice": "plugin:com.test.vca:deep"}})
    before = front.restarts
    await rpc.dispatch("plugins.disable", {"id": "com.test.vca"})
    check(st.get("front.voice") == "" and front.restarts > before and voices.resolve("plugin:com.test.vca:deep") is None
          and not any(v["kind"] == "plugin" for v in voices.list_voices("")["voices"]), "disable: its voices are gone, back to the default")
    await rpc.dispatch("plugins.enable", {"id": "com.test.vca"})
    check(st.get("front.voice") == "" and voices.resolve("plugin:com.test.vca:deep") is not None,
          "enable again: the voice is back but not re-selected on its own")
    await rpc.dispatch("settings.set", {"values": {"front.voice": "plugin:com.test.vca:deep"}})
    await rpc.dispatch("plugins.uninstall", {"id": "com.test.vca"})
    check(st.get("front.voice") == "" and not (TMP / "plugins" / "com.test.vca" / "voices").exists(),
          "uninstall: the voice goes with its files, back to the default")
    # the clip broke after approval: the plugin is in error, the user's choice is kept (default voice meanwhile)
    install(pm, d)
    await rpc.dispatch("settings.set", {"values": {"front.voice": "plugin:com.test.vca:deep"}})
    (pm.reg.version_dir("com.test.vca", "1.1.0") / "assets" / "deep.wav").write_bytes(b"broken")
    pm.load()
    check(pm.state["com.test.vca"]["state"] == "error" and st.get("front.voice") == "plugin:com.test.vca:deep"
          and voices.resolve("plugin:com.test.vca:deep") is None, "a broken plugin keeps the choice; resolve → None (default voice)")
    pm.uninstall("com.test.vca", purge_data=True)
    check(st.get("front.voice") == "", "…and uninstalling it resets the choice")
    # other formats go through afconvert (macOS)
    if shutil.which("afconvert"):
        src = TMP / "conv" / "c.wav"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(tone_wav(rate=44100, channels=2))
        m4a = TMP / "conv" / "c.m4a"
        import subprocess
        subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", str(src), str(m4a)], check=True, capture_output=True)
        dm = write_plugin(TMP / "src" / "vcm", voice_manifest("com.test.vcm", "vcm", [{**VOICE, "file": "assets/calm.m4a"}]),
                          {"assets/calm.m4a": m4a.read_bytes()})
        install(pm, dm)
        with wave.open(str(TMP / "plugins" / "com.test.vcm" / "voices" / "calm.wav")) as w:
            check(w.getframerate() == 16000 and w.getnchannels() == 1, "an M4A voice is converted to 16 kHz mono WAV (afconvert)")
        pm.uninstall("com.test.vcm", purge_data=True)


# ---------------------------------------------------------------------------------------------------- D · appearance

async def appearance_checks(pm, rpc, bridge) -> None:
    section("D · contributes.appearance 清单校验（纯数据）")
    am = lambda acts, perms=("appearance",), **extra: manifest("com.test.apv", "apv", list(perms), {"appearance": {"idleActs": acts, **extra}})   # noqa: E731
    ACT = {"id": "tea", "name": "喝茶", "base": "coffee", "duration": 12, "tint": "#6fb88a"}
    check(errors_of(am([ACT])) == [], "an idle act on a built-in base passes")
    check(has(errors_of(am([ACT], perms=())), "appearance"), "the appearance permission is required")
    check(has(errors_of(am([{**ACT, "base": "dance"}])), "base 只能是"), "an unknown base act is refused")
    check(has(errors_of(am([{**ACT, "tint": "green"}])), "#RRGGBB"), "a bad tint colour is refused")
    check(has(errors_of(am([{**ACT, "duration": 2}])), "4 到 120"), "a duration outside 4–120 s is refused")
    check(has(errors_of(am([{**ACT, "duration": True}])), "4 到 120"), "a boolean duration is refused")
    check(has(errors_of(am([{**ACT, "name": "名" * 25}])), "1–24"), "a name over 24 chars is refused")
    check(has(errors_of(am([{**ACT, "id": "Tea!"}])), "id"), "a malformed id is refused")
    check(has(errors_of(am([ACT, ACT])), "重复"), "duplicate ids are refused")
    check(has(errors_of(am([{**ACT, "frames": ["a.png"]}])), "不认识"), "unknown act keys (frames, code …) are refused")
    check(has(errors_of(am([ACT], skins=[{"id": "x"}])), "只支持 idleActs"), "skins are refused (v1: idleActs only)")
    check(has(errors_of(manifest("com.test.apv", "apv", ["appearance"], {"appearance": {"idleActs": []}})), "非空"), "an empty list is refused")
    mm = mf.validate_dir(write_plugin(TMP / "val" / "apv", am([ACT, {"id": "nap", "name": "打盹", "base": "stretch"}])))
    a0 = mm["contributes"]["appearance"]["idleActs"]
    check(a0[0] == {"id": "tea", "full": "plugin:com.test.apv:tea", "name": "喝茶", "base": "coffee", "duration": 12.0, "tint": "#6FB88A"}
          and "duration" not in a0[1] and "tint" not in a0[1], "normalised: global id, upper-case tint, optional fields only when given")
    check("2 个待机小动作" in mf.summary_text(mm) and mf.summary(mm)["idleActs"][0]["id"] == "plugin:com.test.apv:tea", "summary lists the acts")

    section("D · plugins.push / core.status / 停用撤掉")
    d = write_plugin(TMP / "src" / "apa", manifest("com.test.apa", "apa", ["appearance"], {"appearance": {"idleActs": [ACT]}}, name="小动作包"))
    r = install(pm, d)
    rv = r["review"]
    check(rv["appearance"]["idleActs"][0]["base_name"] == "喝咖啡", "approval sheet lists the act and its built-in base")
    push = bridge.last("plugins.push")
    check(push.get("appearance", {}).get("idleActs") == [{"id": "plugin:com.test.apa:tea", "name": "喝茶", "base": "coffee", "base_name": "喝咖啡",
                                                          "duration": 12.0, "tint": "#6FB88A", "plugin": "com.test.apa", "plugin_name": "小动作包"}]
          and "themes" in push, "plugins.push carries the acts next to the themes")
    st = (await rpc.dispatch("core.status", {}))["plugins"]
    check(st["appearance"]["idleActs"][0]["id"] == "plugin:com.test.apa:tea", "core.status.plugins.appearance (the app's fallback)")
    check(pm.get("com.test.apa")["contributes"]["appearance"]["idleActs"][0]["name"] == "喝茶", "plugins.get shows them")
    write_plugin(d, manifest("com.test.apa", "apa", ["appearance"], {"appearance": {"idleActs": [{**ACT, "tint": "#FF0000"}]}},
                             version="1.1.0", name="小动作包"))
    pm.stage_update("com.test.apa", d)
    check("~ 待机小动作 tea" in pm.update_review("com.test.apa")["diff_text"], "update diff: a changed act")
    pm.settle_update("com.test.apa", True)
    check(bridge.last("plugins.push")["appearance"]["idleActs"][0]["tint"] == "#FF0000", "after the update the new data is pushed")
    pm.disable("com.test.apa")
    check(bridge.last("plugins.push")["appearance"] == {"idleActs": []}, "disable: pushed again without its acts (app drops them)")
    pm.enable("com.test.apa")
    pm.uninstall("com.test.apa", purge_data=True)
    check(bridge.last("plugins.push")["appearance"] == {"idleActs": []} and pm.appearance() == {"idleActs": []}, "uninstall: gone")


# ---------------------------------------------------------------------------------------------------- run

async def main() -> None:
    settings.use_dir(TMP, ROOT)
    toolbox.use_dir(TMP / "tools")
    skills.use_dir(TMP / "skills", None)
    pm = plugins_mod.use_dir(TMP / "plugins")
    bridge = FakeBridge()
    pm.bridge = bridge
    front = FakeFront()
    rpc = rpc_mod.SettingsRPC(bridge, SimpleNamespace(has_llm=True, model="m", llm_protocol="anthropic", llm_base_url="u", reload=lambda: None, max_steps=30),
                              None, front)
    rpc.push_status = lambda force=False: None
    rpc.toolbox.attach()
    rpc.plugins.attach()
    pm.ensure_loaded()
    await override_checks(pm, rpc, front)
    await defaults_checks(pm, rpc, front)
    await voice_checks(pm, rpc, front)
    await appearance_checks(pm, rpc, bridge)
    print(f"\nall {ok} checks passed ({TMP})")


if __name__ == "__main__":
    asyncio.run(main())
