"""End-to-end test of plugins P2-3 (docs/11 §4.3, §9.3 P2-3): the core event bus, contributes.events and
contributes.automations with plugins/schedule.py — headless: a temp support folder, a fake app bridge, a fake clock
for the scheduler, a local connector hub with no server. Nothing appears on screen, nothing is spoken.

    core/.venv/bin/python core/tests/plugins_p23_e2e.py
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="og-plugins-p23-"))
config_mod.SUPPORT = TMP

from genie_core import journal as journal_mod  # noqa: E402
from genie_core import rpc as rpc_mod  # noqa: E402
from genie_core import settings, skills, toolbox  # noqa: E402
from genie_core.conductor import Conductor  # noqa: E402
from genie_core.connectors.hub import Hub  # noqa: E402
from genie_core.connectors.store import Store  # noqa: E402
from genie_core.plugins import contributions as contrib  # noqa: E402
from genie_core.plugins import events as ev_mod  # noqa: E402
from genie_core.plugins import manager as plugins_mod  # noqa: E402
from genie_core.plugins import manifest as mf  # noqa: E402
from genie_core.plugins import schedule as sched  # noqa: E402
from genie_core.plugins.runtime import EVENT_PERMS, Limits, event_permission  # noqa: E402
from genie_core.tasks import Result, Task  # noqa: E402
from genie_core.tools import build_registry  # noqa: E402

ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    if not cond:
        raise SystemExit(f"✗ {what}")
    ok += 1
    print(f"✓ {what}")


def section(title: str) -> None:
    print(f"\n— {title}")


async def wait_until(cond, timeout: float = 6.0, step: float = 0.05) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(step)
    return cond()


def _alive(pid: int) -> bool:
    import subprocess
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def write_plugin(dst: Path, manifest: dict, files: dict[str, str] | None = None) -> Path:
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    (dst / mf.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    for rel, text in (files or {}).items():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        (dst / rel).write_text(text)
    return dst


def manifest(pid: str, ns: str, perms: list[str], contributes: dict, *, runtime: bool = True, version: str = "1.0.0") -> dict:
    m = {"schemaVersion": 1, "apiVersion": 1, "id": pid, "namespace": ns, "name": f"测试 {ns}", "version": version,
         "description": "P2-3 测试插件", "genie": ">=0.4.0", "permissions": perms, "contributes": contributes}
    if runtime:
        m["runtime"] = {"entry": "main.py"}
    return m


def errors_of(m: dict, files: dict | None = None, name: str = "v", strict: bool = False) -> list[str]:
    d = write_plugin(TMP / "val" / name, m, files if files is not None else {"main.py": "x = 1\n"})
    try:
        mf.validate_dir(d, strict_time=strict)
        return []
    except mf.ManifestError as e:
        return e.errors


class FakeBridge:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fired: list[tuple[str, dict]] = []
        self.handlers: dict[str, object] = {}
        self.n = 0
        self.connected = SimpleNamespace(is_set=lambda: True)

    def fire(self, method, **kw):
        self.fired.append((method, kw))

    def on(self, name, fn):
        self.handlers[name] = fn

    async def call(self, method, **kw):
        self.calls.append((method, kw))
        if method == "ui.card":
            cid = kw.get("id")
            if not cid:
                self.n += 1
                cid = f"c_{self.n}"
            return {"id": cid}
        return {}

    def ui(self) -> list[str]:
        """What reached the screen or the speaker."""
        return [m for m, _ in self.calls + self.fired if m in ("ui.card", "ui.say", "ui.notice", "ui.status", "show.emote")]


# ---------------------------------------------------------------------------------------------------- plugin code

TOPICS = list(mf.EVENT_TOPICS)

EV_MAIN = r'''
import json, os
from genie_plugin import plugin

def _rec(topic, e):
    with open("events.jsonl", "a") as f:
        f.write(json.dumps({"topic": topic, "e": e}, ensure_ascii=False) + "\n")

for _t in %r:
    def _h(ctx, e, _t=_t):
        if _t == "connector.reply" and (e.get("text") == "炸"):
            raise RuntimeError("handler blew up on purpose")
        _rec(_t, e)
    plugin.on(_t)(_h)

@plugin.on("settings.changed")
def own_or_core(ctx, e):
    if e.get("scope") == "plugin":
        _rec("own.settings", e)

@plugin.tool("ev_ping")
def ping(ctx, args):
    return {"pong": True}
'''

UNDECL_MAIN = r'''
import json
from genie_plugin import plugin

def _rec(topic, e):
    with open("events.jsonl", "a") as f:
        f.write(json.dumps({"topic": topic}) + "\n")

@plugin.on("task.finished")
def t(ctx, e):
    _rec("task.finished", e)

@plugin.on("lifecycle.startup")
def s(ctx, e):
    _rec("lifecycle.startup", e)

@plugin.on("card.action")
def c(ctx, e):
    _rec("card.action", e)
'''

SCHED_MAIN = r'''
import json
from genie_plugin import plugin

@plugin.on("schedule")
def tick(ctx, e):
    with open("ticks.jsonl", "a") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
'''

NOTE_PY = '''
import json, os
def run(args):
    with open("notes.jsonl", "a") as f:
        f.write(json.dumps(args, ensure_ascii=False) + "\\n")
    return {"ok": True}
'''

CARD_TPL = {"kind": "panel", "title": "{{$city}} 天气", "blocks": [
    {"type": "text", "md": "城市 {{$city}}"},
    {"type": "actions", "items": [{"label": "刷新", "tool": "ev_card", "args": {"city": "上海"}},
                                  {"label": "打开", "open": "https://example.com"}]}]}


def events_file(pm, pid: str) -> list[dict]:
    p = pm.reg.data_dir(pid) / "events.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()]


def topics_of(pm, pid: str) -> list[str]:
    return [x["topic"] for x in events_file(pm, pid)]


# ---------------------------------------------------------------------------------------------------- 1 · manifest

def manifest_checks() -> None:
    section("P2-3 · 清单：contributes.events")
    base_perms = ["tools", "exec:python", "cards", "automations", "events:tasks", "events:connectors",
                  "events:settings", "events:senses"]
    m = manifest("com.test.v1", "vone", base_perms, {"events": TOPICS})
    check(errors_of(m) == [], "all nine topics validate with their permissions")
    e = errors_of(manifest("com.test.v1", "vone", base_perms, {"events": ["task.finished", "disk.full"]}))
    check(any("disk.full" in x and "可以订阅" in x for x in e), "an unknown topic is refused, naming the allowed ones")
    e = errors_of(manifest("com.test.v1", "vone", base_perms, {"events": "task.finished"}))
    check(any("事件名列表" in x for x in e), "events must be a list")
    e = errors_of(manifest("com.test.v1", "vone", base_perms, {"events": ["schedule", "schedule"]}))
    check(any("写了两次" in x for x in e), "a duplicate topic is refused")
    e = errors_of(manifest("com.test.v1", "vone", ["cards"], {"events": ["card.action"]}, runtime=False), files={})
    check(any("要配合 runtime" in x for x in e), "events need a runtime (code plugins only)")
    for topic, perm in (("task.finished", "events:tasks"), ("connector.message", "events:connectors"),
                        ("connector.reply", "events:connectors"), ("settings.changed", "events:settings"),
                        ("sense.changed", "events:senses"), ("card.action", "cards"), ("schedule", "automations")):
        e = errors_of(manifest("com.test.v1", "vone", ["exec:python"], {"events": [topic]}))
        check(any("没声明的权限" in x and perm in x for x in e), f"{topic} requires {perm}")
    check(errors_of(manifest("com.test.v1", "vone", ["exec:python"], {"events": ["lifecycle.startup", "lifecycle.shutdown"]})) == [],
          "lifecycle topics need no permission")
    check(errors_of(manifest("com.test.v1", "vone", ["exec:python", "events:*"],
                             {"events": ["task.finished", "connector.message", "settings.changed", "sense.changed"]})) == [],
          "events:* covers every events:<topic>")
    check(EVENT_PERMS["settings.changed"] == "events:settings" and event_permission("settings.changed", set()) == "events:settings"
          and event_permission("settings.changed", {"events:*"}) is None and event_permission("card.action", {"events:*"}) == "cards",
          "runtime: settings.changed needs events:settings; events:* works for events:… only")
    for p in ("events:tasks", "events:connectors", "events:settings", "events:senses"):
        txt, high = mf.permission_text(p)
        check(not txt.startswith("收到 Genie 的") and not high, f"{p} reads as a plain sentence: {txt}")
    check("events" not in mf.LATER_CONTRIBUTIONS and "automations" not in mf.LATER_CONTRIBUTIONS,
          "events / automations are no longer refused as later contributions")

    section("P2-3 · 清单：contributes.automations")
    tools = [{"name": "vtwo_note", "description": "记一笔笔记", "kind": "python", "entry": "note.py",
              "params": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
             {"name": "vtwo_rm", "description": "删除临时文件", "kind": "shell", "command": "rm -f /tmp/x", "risk": "L2"}]
    sets = [{"key": "city", "type": "string", "default": "北京"}, {"key": "when", "type": "string", "default": "08:30"},
            {"key": "token", "type": "secret"}, {"key": "n", "type": "int", "default": 1}]
    perms = ["tools", "exec:python", "exec:shell", "settings", "automations", "secrets"]
    files = {"note.py": NOTE_PY}

    def autos(*items, runtime=False, events=None, perms_=None):
        c = {"tools": tools, "settings": sets, "automations": list(items)}
        if events is not None:
            c["events"] = events
        return errors_of(manifest("com.test.v2", "vtwo", perms_ or perms, c, runtime=runtime),
                         files={**files, **({"main.py": "x = 1\n"} if runtime else {})})
    good = {"id": "morning", "title": "早间", "every": "day", "at": "08:30",
            "run": {"tool": "vtwo_note", "args": {"text": "{{settings.city}} {{date}}"}},
            "condition": {"when": "idle", "skip_if": ["muted", "meeting"]}}
    check(autos(good) == [], "the doc's example shape validates (every day at, run.tool with templates, condition)")
    check(autos({**good, "id": "m2", "every": "week", "weekday": 6, "at": "{{settings.when}}"}) == [],
          "every week + weekday + at from a string setting")
    check(autos({"id": "c", "cron": "*/15 9-18 * * 1-5", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}) == [], "a cron schedule")
    check(autos({"id": "i", "every": 30, "run": {"tool": "vtwo_note", "args": {"text": "x"}}}) == [], "every 30 seconds (the minimum)")
    future = (dt.datetime.now() + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    check(autos({"id": "once", "at": future, "run": {"tool": "vtwo_note", "args": {"text": "x"}}}) == [], "a one-shot at (ISO with T)")
    bad = [
        ({"id": "x", "every": 10, "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "最短 30 秒"),
        ({"id": "x", "every": True, "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "every 只能是"),
        ({"id": "x", "every": "month", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "every 只能是"),
        ({"id": "x", "every": "day", "at": "25:00", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "HH:MM"),
        ({"id": "x", "every": "hour", "at": "08:00", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "只配合"),
        ({"id": "x", "every": "week", "weekday": 7, "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "weekday 是 0–6"),
        ({"id": "x", "every": "day", "at": "{{settings.n}}", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "string / choice"),
        ({"id": "x", "cron": "61 * * * *", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "0–59"),
        ({"id": "x", "cron": "* * *", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "正好 5 段"),
        ({"id": "x", "cron": "0 0 30 2 *", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "永远不会触发"),
        ({"id": "x", "cron": "5-1 * * * *", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "从小到大"),
        ({"id": "x", "every": "day", "cron": "* * * * *", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "只写一个"),
        ({"id": "x", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "只写一个"),
        ({"id": "x", "at": "2026/01/01 08:00", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "YYYY-MM-DD HH:MM"),
        ({"id": "Bad", "every": "day", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "小写字母开头"),
        ({"id": "x", "every": "day", "when": "now", "run": {"tool": "vtwo_note", "args": {"text": "x"}}}, "不认识 when"),
        ({"id": "x", "every": "day", "run": {"tool": "other_tool"}}, "本插件自己的工具"),
        ({"id": "x", "every": "day", "run": {"tool": "vtwo_rm"}}, "L2"),
        ({"id": "x", "every": "day", "run": {"tool": "vtwo_note", "args": {"text": "{{settings.token}}"}}}, "密钥类设置"),
        ({"id": "x", "every": "day", "run": {"tool": "vtwo_note", "args": {"text": "{{settings.nope}}"}}}, "不是本插件的设置项"),
        ({"id": "x", "every": "day", "run": {"tool": "vtwo_note", "args": {"text": "{{weather}}"}}}, "不认识 {{weather}}"),
        ({"id": "x", "every": "day", "run": {"tool": "vtwo_note", "args": {}}}, "必填参数：text"),
        ({"id": "x", "every": "day", "run": {"tool": "vtwo_note", "args": {"text": "x"}, "extra": 1}}, "run 写成"),
        ({"id": "x", "every": "day"}, "没有 runtime 的插件要写 run"),
        ({"id": "x", "every": "day", "run": {"tool": "vtwo_note", "args": {"text": "x"}}, "condition": {"when": "busy"}}, "只能是 \"idle\""),
        ({"id": "x", "every": "day", "run": {"tool": "vtwo_note", "args": {"text": "x"}}, "condition": {"skip_if": ["loud"]}}, "muted"),
    ]
    for item, needle in bad:
        e = autos(item)
        check(any(needle in x for x in e), f"refused: {needle}  ← {json.dumps(item, ensure_ascii=False)[:70]}")
    e = autos({**good}, {**good, "title": "又一个"})
    check(any("id 重复了" in x for x in e), "automation ids are unique within a plugin")
    past = (dt.datetime.now() - dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    once_past = {"id": "once", "at": past, "run": {"tool": "vtwo_note", "args": {"text": "x"}}}
    check(any("已经过去了" in x for x in errors_of(manifest("com.test.v2", "vtwo", perms, {"tools": tools, "settings": sets,
          "automations": [once_past]}, runtime=False), files=files, strict=True)), "a past one-shot is refused when installing / validating")
    check(autos(once_past) == [], "…but not when loading an installed plugin (it fired or expired: the scheduler knows)")
    e = autos({"id": "x", "every": "day"}, runtime=True, perms_=perms)
    check(any("contributes.events 里加上 \"schedule\"" in x for x in e), "a code automation needs schedule in contributes.events")
    check(autos({"id": "x", "every": "day"}, runtime=True, events=["schedule"]) == [], "…and with it, run may be left out (schedule event)")
    e = autos({**good}, perms_=[p for p in perms if p != "automations"])
    check(any("automations" in x and "没声明的权限" in x for x in e), "automations need the automations permission")
    m = mf.validate_dir(write_plugin(TMP / "val" / "sum", manifest("com.test.v2", "vtwo", perms + ["events:tasks"],
                        {"tools": tools, "settings": sets, "events": ["task.finished"], "automations": [good]}, runtime=True),
                        {**files, "main.py": "x = 1\n"}))
    s, st = mf.summary(m), mf.summary_text(m)
    check(s["events"] == ["task.finished"] and s["automations"][0]["id"] == "morning" and s["automations"][0]["when"] == "每天 08:30",
          "summary() lists events and automations (with the schedule in words)")
    check("订阅 1 种事件" in st and "1 个自动化" in st and "早间：每天 08:30" in st, f"summary_text shows them: {st}")


# ---------------------------------------------------------------------------------------------------- 2 · schedule math

def schedule_math() -> None:
    section("P2-3 · 定时计算（本机时间）")

    def ts(*a) -> float:
        return dt.datetime(*a).timestamp()

    def nx(auto: dict, after: float, last=None, values=None):
        r = sched.next_run(auto, after, last, values)
        return dt.datetime.fromtimestamp(r) if r is not None else None
    now = ts(2027, 3, 10, 8, 29, 30)   # a Wednesday
    check(nx({"kind": "every", "every": "minute"}, now) == dt.datetime(2027, 3, 10, 8, 30), "every minute → the next whole minute")
    check(nx({"kind": "every", "every": "hour"}, now) == dt.datetime(2027, 3, 10, 9, 0), "every hour → the next whole hour")
    check(nx({"kind": "every", "every": "day", "at": "08:30"}, now) == dt.datetime(2027, 3, 10, 8, 30), "every day at 08:30, later today")
    check(nx({"kind": "every", "every": "day", "at": "08:30"}, ts(2027, 3, 10, 8, 30)) == dt.datetime(2027, 3, 11, 8, 30),
          "…exactly at 08:30 → tomorrow (strictly after)")
    check(nx({"kind": "every", "every": "day"}, now) == dt.datetime(2027, 3, 10, 9, 0), "every day without at → 09:00")
    check(nx({"kind": "every", "every": "week", "weekday": 0, "at": "09:00"}, now) == dt.datetime(2027, 3, 15, 9, 0),
          "every week on Monday (weekday 0)")
    check(nx({"kind": "every", "every": "week", "weekday": 2, "at": "07:00"}, now) == dt.datetime(2027, 3, 17, 7, 0),
          "every week on Wednesday at 07:00, already past today → next week")
    check(nx({"kind": "every", "every": "day", "at": "{{settings.when}}"}, now, values={"when": "18:05"}) == dt.datetime(2027, 3, 10, 18, 5),
          "at from a setting")
    check(nx({"kind": "every", "every": "day", "at": "{{settings.when}}"}, now, values={"when": "soon"}) is None,
          "a setting that isn't HH:MM → not scheduled")
    check(sched.next_run({"kind": "interval", "every": 60}, now) == now + 60, "every 60 s: first run 60 s after set-up")
    check(sched.next_run({"kind": "interval", "every": 60}, now, last=now - 10) == now + 50, "…then on its grid from the last run")
    check(sched.next_run({"kind": "interval", "every": 60}, now, last=now - 3600 - 10) == now + 50,
          "…a long gap skips the missed points (never replayed)")
    check(nx({"kind": "cron", "cron": "*/15 9-18 * * 1-5"}, now) == dt.datetime(2027, 3, 10, 9, 0), "cron */15 9-18 on weekdays")
    check(nx({"kind": "cron", "cron": "30 8 * * 0"}, now) == dt.datetime(2027, 3, 14, 8, 30), "cron dow 0 = Sunday")
    check(nx({"kind": "cron", "cron": "30 8 * * 7"}, now) == dt.datetime(2027, 3, 14, 8, 30), "cron dow 7 = Sunday too")
    check(nx({"kind": "cron", "cron": "0 12 1 * 1"}, now) == dt.datetime(2027, 3, 15, 12, 0), "cron dom + dow restricted: either matches")
    check(nx({"kind": "cron", "cron": "0 0 29 2 *"}, now) == dt.datetime(2028, 2, 29, 0, 0), "cron Feb 29 finds the leap year")
    check(nx({"kind": "cron", "cron": "5,35 * * * *"}, now) == dt.datetime(2027, 3, 10, 8, 35), "cron lists")
    check(nx({"kind": "cron", "cron": "0-10/5 9 * * *"}, now) == dt.datetime(2027, 3, 10, 9, 0), "cron range with step")
    check(nx({"kind": "at", "at": "2027-03-10 12:00"}, now) == dt.datetime(2027, 3, 10, 12, 0), "a one-shot in the future")
    check(nx({"kind": "at", "at": "2027-03-10 08:00"}, now) is None, "a one-shot in the past → never")
    vals = {"city": "杭州", "n": 3}
    r = sched.render({"a": "{{settings.city}} {{date}} {{time}}", "n": "{{settings.n}}", "l": ["{{datetime}}"]}, vals, now)
    check(r == {"a": "杭州 2027-03-10 08:29", "n": 3, "l": ["2027-03-10 08:29"]}, "arg templates: settings (typed when whole), date, time")
    check(sched.schedule_text({"kind": "interval", "every": 300}) == "每 5 分钟" and sched.schedule_text(
          {"kind": "every", "every": "week", "weekday": 6, "at": "10:00"}) == "每周日 10:00", "schedules in words")


# ---------------------------------------------------------------------------------------------------- 3 · events

async def event_checks(pm, bridge) -> None:
    src = TMP / "src"
    pid, upid, other = "com.test.ev", "com.test.undecl", "com.test.other"
    perms = ["tools", "exec:python", "cards", "automations", "events:tasks", "events:connectors", "events:settings",
             "events:senses", "settings"]
    d = write_plugin(src / "ev", manifest(pid, "ev", perms, {
        "tools": [{"name": "ev_ping", "description": "测试 ping", "kind": "python"},
                  {"name": "ev_card", "description": "显示天气卡", "kind": "card", "card": "weather", "risk": "L0"}],
        "cards": [{"id": "weather", "file": "cards/weather.json", "slots": {"city": {"type": "string", "default": "北京"}}}],
        "settings": [{"key": "unit", "type": "choice", "choices": ["c", "f"], "default": "c"}],
        "events": TOPICS}), {"main.py": EV_MAIN % (TOPICS,), "cards/weather.json": json.dumps(CARD_TPL, ensure_ascii=False)})
    pm.approve(pm.preview_install(d)["token"])
    # one with events:* and cards but only lifecycle.startup listed: handlers for other topics must stay silent
    du = write_plugin(src / "undecl", manifest(upid, "undecl", ["exec:python", "events:*", "cards"],
                                               {"events": ["lifecycle.startup"]}), {"main.py": UNDECL_MAIN})
    pm.approve(pm.preview_install(du)["token"])
    # a declarative plugin (no runtime): never gets events
    do = write_plugin(src / "other", manifest(other, "other", ["tools", "exec:python"], {"tools": [
        {"name": "other_note", "description": "记一笔笔记", "kind": "python", "entry": "note.py"}]}, runtime=False), {"note.py": NOTE_PY})
    pm.approve(pm.preview_install(do)["token"])
    check(pm.get(pid)["contributes"]["events"] == TOPICS and pm.get(pid)["summary"]["events"] == TOPICS,
          "plugins.get shows the subscribed events")

    section("P2-3 · 事件投递：只给声明 + 有权限的代码插件")
    check(sorted(pm.event_targets("lifecycle.startup")) == [pid, upid], "lifecycle.startup → both code plugins that list it")
    check(pm.event_targets("task.finished") == [pid], "task.finished → only the plugin that lists it (events:* alone is not enough)")
    sent = ev_mod.emit("lifecycle.startup", {"plugins": 3})
    check(sorted(sent) == [pid, upid], "emit() queues and returns at once")
    await wait_until(lambda: "lifecycle.startup" in topics_of(pm, pid) and "lifecycle.startup" in topics_of(pm, upid))
    check(events_file(pm, pid)[0]["e"]["plugins"] == 3 and events_file(pm, pid)[0]["e"]["topic"] == "lifecycle.startup"
          and isinstance(events_file(pm, pid)[0]["e"]["at"], float), "lifecycle.startup reached the handler with topic and at")
    r = await pm.runtime.dispatch_event(upid, "task.finished", {"task_id": "x"}, wait=True)
    check(r.get("skipped") == "not listed in contributes.events", "a direct dispatch of an undeclared topic is skipped too")
    check("task.finished won't be delivered: not listed in contributes.events" in pm.logs(upid),
          "the plugin log says why its @plugin.on(\"task.finished\") stays silent")

    # ---- task.finished from the conductor
    section("P2-3 · task.finished（conductor._finish）")
    said = []

    async def done(task, r):
        said.append(r.say)
    conductor = Conductor(SimpleNamespace(has_llm=False), bridge, SimpleNamespace(), SimpleNamespace(done=done, say=done))
    t = Task(id="t42", text="查天气", origin="typed")
    t.result = Result("done", say="上海 21 度")
    t.status = "done"
    await conductor._finish(t)
    await wait_until(lambda: "task.finished" in topics_of(pm, pid))
    evs = [x["e"] for x in events_file(pm, pid) if x["topic"] == "task.finished"]
    check(len(evs) == 1 and evs[0]["task_id"] == "t42" and evs[0]["status"] == "done" and evs[0]["say"] == "上海 21 度"
          and evs[0]["origin"] == "typed", "one task.finished per finished task: {task_id, status, say, origin, at}")
    await asyncio.sleep(0.3)
    check("task.finished" not in topics_of(pm, upid), "…not to the plugin that didn't list it")

    # ---- card.action
    section("P2-3 · card.action：只给卡片自己的插件")
    a = pm.active[pid]
    cid = (await contrib.run_tool(a, a.tool("ev_card"), {"city": "杭州"}))["card_id"]
    spec = {"origin": pm.card_origins[cid], "title": "杭州 天气"}
    await conductor.on_ui_action({"card": cid, "action": {"label": "刷新", "tool": "ev_card", "args": {"city": "上海"}}, "spec": spec})
    await wait_until(lambda: "card.action" in topics_of(pm, pid))
    ca = [x["e"] for x in events_file(pm, pid) if x["topic"] == "card.action"]
    check(len(ca) == 1 and ca[0]["card_id"] == cid and ca[0]["tool"] == "ev_card" and ca[0]["status"] == "ran"
          and ca[0]["args"] == {"city": "上海"} and ca[0]["origin"].startswith(f"plugin:{pid}:"),
          "a tool button: one card.action with tool, args and how it went (ran)")
    await conductor.on_ui_action({"card": cid, "action": {"label": "打开", "open": "https://example.com"}, "spec": spec})
    await wait_until(lambda: len([1 for x in events_file(pm, pid) if x["topic"] == "card.action"]) == 2)
    ca = [x["e"] for x in events_file(pm, pid) if x["topic"] == "card.action"]
    check(len(ca) == 2 and ca[1]["action"].get("open") == "https://example.com" and "status" not in ca[1] and "tool" not in ca[1],
          "a non-tool action (open) on the plugin's card emits card.action with the action")
    check(any(m == "act.open" for m, _ in bridge.calls), "…and the open still happens (the event doesn't take over)")
    await conductor.on_ui_action({"card": cid, "action": {"label": "看", "tool": "ev_nope"}, "spec": spec})
    await wait_until(lambda: len([1 for x in events_file(pm, pid) if x["topic"] == "card.action"]) == 3)
    ca = [x["e"] for x in events_file(pm, pid) if x["topic"] == "card.action"]
    check(ca[2]["status"] == "refused", "a refused button reports status refused")
    await asyncio.sleep(0.3)
    check("card.action" not in topics_of(pm, upid), "card.action never reaches another plugin (even with cards + events:*)")
    n_before = len(events_file(pm, pid))
    await conductor.on_ui_action({"card": "c_foreign", "action": {"label": "x", "open": "https://e.com"}, "spec": {"title": "x"}})
    await asyncio.sleep(0.3)
    check(len(events_file(pm, pid)) == n_before, "an action on a card that isn't a plugin's emits nothing")

    # ---- connectors
    section("P2-3 · connector.message / connector.reply")
    store = Store(TMP / "connectors.json")
    hub = Hub(store)
    c = store.create("构建机器人", "CI", perms={"ask": True, "speak": False, "card": False})
    await hub.receive(c, {"type": "ping"})
    st, body = await hub.receive(c, {"type": "notify", "text": "构建好了" + "长" * 5000, "trigger": "build", "token": "SECRET-TOKEN"})
    await wait_until(lambda: "connector.message" in topics_of(pm, pid))
    cm = [x["e"] for x in events_file(pm, pid) if x["topic"] == "connector.message"]
    check(st == 200 and len(cm) == 1 and cm[0]["kind"] == "notify" and cm[0]["connector_id"] == c["id"]
          and cm[0]["connector"] == "构建机器人" and cm[0]["trigger"] == "build", "an accepted notify → connector.message (ping isn't one)")
    check(len(cm[0]["text"]) <= ev_mod.MAX_TEXT and "SECRET-TOKEN" not in json.dumps(cm[0]), "text clipped to 4000, no tokens")
    await hub.receive(c, {"type": "bogus"})
    st, body = await hub.receive(c, {"type": "ask", "question": "部署吗？", "options": ["好", "不"]})
    ask_id = body["ask_id"]
    await wait_until(lambda: len([1 for x in events_file(pm, pid) if x["topic"] == "connector.message"]) == 2)
    cm = [x["e"] for x in events_file(pm, pid) if x["topic"] == "connector.message"]
    check(len(cm) == 2 and cm[1]["kind"] == "ask" and cm[1]["text"] == "部署吗？", "an ask is a connector.message too; a refused type isn't")
    hub.reply(ask_id, choice="好")
    await wait_until(lambda: "connector.reply" in topics_of(pm, pid))
    cr = [x["e"] for x in events_file(pm, pid) if x["topic"] == "connector.reply"]
    check(len(cr) == 1 and cr[0]["ask_id"] == ask_id and cr[0]["choice"] == "好" and cr[0]["connector_id"] == c["id"]
          and cr[0]["connector"] == "构建机器人" and cr[0]["by"] == "user", "the user's answer → connector.reply")
    # a handler that raises: logged in the plugin's log, core and later events unaffected
    st, body = await hub.receive(c, {"type": "ask", "question": "再问一次", "free_text": True})
    hub.reply(body["ask_id"], text="炸")
    await wait_until(lambda: "handler blew up on purpose" in pm.logs(pid))
    check("event connector.reply failed" in pm.logs(pid), "a handler that raises is a line in the plugin log, nothing more")
    ev_mod.emit("lifecycle.startup", {"plugins": 4})
    await wait_until(lambda: topics_of(pm, pid).count("lifecycle.startup") == 2)
    check(pm.runtime.hosts[pid].alive() and pm.state[pid]["state"] == "enabled", "…the plugin keeps running and gets the next event")
    fut_q = Hub(Store(TMP / "c2.json"))
    fut_q.asks["ask_g"] = SimpleNamespace(id="ask_g", cid="genie", options=[], future=asyncio.get_running_loop().create_future(),
                                          msg_id=None)
    fut_q.reply("ask_g", text="私密回答")
    await asyncio.sleep(0.4)
    check(not any(x["e"].get("text") == "私密回答" for x in events_file(pm, pid)), "Genie's own questions (plugins' ctx.ask) are not broadcast")

    # ---- settings.changed
    section("P2-3 · settings.changed（不含密钥、不含插件自己的键）")
    rpc = rpc_mod.SettingsRPC(bridge, SimpleNamespace(reload=lambda: None, max_steps=8), None, None)
    rpc.push_status = lambda force=False: None
    effect = rpc.apply_values({"behavior.verbosity": "detailed", "brain.api_key": "mock-key"})
    check(effect != "none", "apply_values saved and applied the change")
    await wait_until(lambda: "settings.changed" in topics_of(pm, pid))
    sc = [x["e"] for x in events_file(pm, pid) if x["topic"] == "settings.changed"]
    check(len(sc) == 1 and sc[0]["keys"] == ["behavior.verbosity"] and sc[0]["values"] == {"behavior.verbosity": "detailed"}
          and sc[0]["source"] == "conversation" and sc[0]["scope"] == "genie", "settings.changed: changed keys + new values, source")
    check("mock-key" not in json.dumps(events_file(pm, pid)) and "brain.api_key" not in json.dumps(sc),
          "a secret setting appears neither as a key nor as a value")
    rpc.apply_values({"behavior.verbosity": "detailed"})
    rpc_mod._settings_event({"brain.api_key", "plugin.com.test.ev.unit"}, "settings")
    await asyncio.sleep(0.4)
    check(len([1 for x in events_file(pm, pid) if x["topic"] == "settings.changed"]) == 1,
          "nothing changed / only secret or plugin.* keys → no settings.changed")
    pm.settings_set(pid, {"unit": "f"})
    await wait_until(lambda: "own.settings" in topics_of(pm, pid))
    own = [x["e"] for x in events_file(pm, pid) if x["topic"] == "own.settings"]
    check(own and own[0]["keys"] == ["unit"] and len([1 for x in events_file(pm, pid) if x["topic"] == "settings.changed"]) == 2,
          "the plugin's own settings keep their hook (scope plugin), not the core event")

    # ---- sense.changed
    section("P2-3 · sense.changed")
    fb = FakeBridge()
    journal_mod.attach(fb, None)
    await fb.handlers["sense.changed"]({"sense": "see", "on": False, "by": "user", "until": 1234.5, "frame": "RAW"})
    await fb.handlers["sense.changed"]({"sense": "smell", "on": True})
    await wait_until(lambda: "sense.changed" in topics_of(pm, pid))
    await asyncio.sleep(0.2)
    se = [x["e"] for x in events_file(pm, pid) if x["topic"] == "sense.changed"]
    check(len(se) == 1 and se[0]["sense"] == "see" and se[0]["on"] is False and se[0]["by"] == "user" and se[0]["until"] == 1234.5
          and "frame" not in se[0], "sense.changed: {sense, on, by, until} for real senses only, nothing else passed through")

    # ---- bounded payloads
    big = ev_mod.payload("x", {"s": "a" * 10000, "l": list(range(500)), "deep": {"a": {"b": {"c": {"d": {"e": {"f": 1}}}}}},
                               "obj": object(), "nan": float("nan")})
    check(len(big["s"]) == ev_mod.MAX_TEXT and len(big["l"]) == ev_mod.MAX_ITEMS and json.dumps(big) and big["nan"] is None,
          "payloads are JSON-safe and bounded (strings, lists, depth, odd objects)")

    # ---- lifecycle.shutdown
    section("P2-3 · lifecycle.shutdown（优雅退出）")
    check(pm.runtime.hosts[pid].alive(), "the plugin-host runs before shutdown")
    t0 = time.monotonic()
    await ev_mod.shutdown(pm, timeout=1.5)
    took = time.monotonic() - t0
    check("lifecycle.shutdown" in topics_of(pm, pid), "lifecycle.shutdown reached the running plugin before it stopped")
    check(not pm.runtime.hosts and took < 4.5, f"…then every plugin-host stopped, in {took:.1f} s (bounded)")
    check(ev_mod.emit("lifecycle.startup", {}) == [] or pm.runtime.closed, "after shutdown nothing new is delivered")
    pm.runtime.closed = False   # (the test goes on with the same manager)
    for p in (pid, upid, other):
        pm.uninstall(p, purge_data=True)


# ---------------------------------------------------------------------------------------------------- 4 · automations

async def automation_checks(pm, bridge) -> None:
    src = TMP / "src"
    dpid, cpid = "com.test.decl", "com.test.sched"
    clock = {"t": dt.datetime(2027, 3, 10, 8, 0, 0).timestamp()}
    quiet = {"silent": False, "speak": True}
    busy: list = []
    meeting = {"on": False}

    async def senses():
        return dict(quiet)

    async def in_meeting():
        return meeting["on"]

    def new_sched(path: Path) -> sched.Scheduler:
        s = sched.Scheduler(pm, path, now=lambda: clock["t"])
        s.senses, s.meeting = senses, in_meeting
        s.conductor = SimpleNamespace(active=lambda: list(busy))
        return s
    state_path = TMP / "plugins" / "automations.json"
    s = new_sched(state_path)
    s.start(run_loop=False)
    check(pm.scheduler is s and not s.passive, "the scheduler starts (holds the lock) and registers with the manager")
    s2 = new_sched(state_path)
    s2.start(run_loop=False)
    check(s2.passive and await s2.tick() == [], "a second scheduler on the same folder stays passive (no double firing)")
    await s2.stop()
    pm.scheduler = s

    section("P2-3 · 声明式自动化（没有 runtime，core 直接执行）")
    once = dt.datetime(2027, 3, 20, 12, 0).strftime("%Y-%m-%d %H:%M")
    autos = [
        {"id": "morning", "title": "早间天气", "every": "day", "at": "{{settings.when}}",
         "run": {"tool": "decl_note", "args": {"text": "{{settings.city}} {{date}}", "n": "{{settings.n}}"}},
         "condition": {"when": "idle", "skip_if": ["muted", "meeting"]}},
        {"id": "pulse", "every": 60, "run": {"tool": "decl_card", "args": {"city": "{{settings.city}}"}}},
        {"id": "once", "at": once, "run": {"tool": "decl_note", "args": {"text": "一次"}}},
        {"id": "shell", "cron": "*/5 * * * *", "run": {"tool": "decl_sh", "args": {}}},
    ]
    dm = manifest(dpid, "decl", ["tools", "exec:python", "exec:shell", "cards", "settings", "automations"], {
        "tools": [{"name": "decl_note", "description": "记一笔笔记", "kind": "python", "entry": "note.py",
                   "params": {"type": "object", "properties": {"text": {"type": "string"}, "n": {"type": "integer"}}, "required": ["text"]}},
                  {"name": "decl_card", "description": "显示天气卡", "kind": "card", "card": "weather", "risk": "L0"},
                  {"name": "decl_sh", "description": "跑一条命令", "kind": "shell", "command": "echo hi > sh.txt"}],
        "cards": [{"id": "weather", "file": "cards/weather.json", "slots": {"city": {"type": "string", "default": "北京"}}}],
        "settings": [{"key": "city", "type": "string", "default": "北京"}, {"key": "when", "type": "string", "default": "08:30"},
                     {"key": "n", "type": "int", "default": 2}],
        "automations": autos}, runtime=False)
    tpl = json.loads(json.dumps(CARD_TPL).replace("ev_card", "decl_card"))
    d = write_plugin(src / "decl", dm, {"note.py": NOTE_PY, "cards/weather.json": json.dumps(tpl, ensure_ascii=False)})
    rv = pm.preview_install(d)
    check("4 个自动化" in rv["summary_text"], f"the approval sheet shows the automations: {rv['summary_text'][-80:]}")
    pm.approve(rv["token"])
    data = pm.reg.data_dir(dpid)
    notes = lambda: [json.loads(x) for x in (data / "notes.jsonl").read_text().splitlines()] if (data / "notes.jsonl").exists() else []  # noqa: E731
    nxt = s.next_for(dpid)
    check(dt.datetime.fromtimestamp(nxt["morning"]) == dt.datetime(2027, 3, 10, 8, 30) and nxt["pulse"] == clock["t"] + 60
          and dt.datetime.fromtimestamp(nxt["once"]) == dt.datetime(2027, 3, 20, 12, 0),
          "enabling the plugin schedules its automations (picked up via the manager's change listener)")
    info = {x["id"]: x for x in pm.get(dpid)["contributes"]["automations"]}
    check(info["morning"]["when"] == "每天 {{settings.when}}" and info["morning"]["next"] == nxt["morning"],
          "plugins.get lists the automations with their next run")
    check(await s.tick() == [], "nothing is due yet")
    clock["t"] = nxt["morning"]
    out = dict(await s.tick())
    check(out.get(f"{dpid}/morning") == "ran" and notes() and notes()[-1] == {"text": "北京 2027-03-10", "n": 2},
          "at 08:30 the declarative tool ran with its settings / date templates filled in")
    check("automation morning: ran" in pm.logs(dpid), "…one audit line in the plugin's log")
    jr = (TMP / "journal.json").read_text() if (TMP / "journal.json").exists() else ""
    check("automation morning: ran" in jr, "…and in Genie's journal")
    check(dt.datetime.fromtimestamp(s.next_for(dpid)["morning"]) == dt.datetime(2027, 3, 11, 8, 30), "…next run tomorrow 08:30")
    st = json.loads(state_path.read_text())["items"][f"{dpid}/morning"]
    check(st["last"] == clock["t"] and st["runs"] == 1 and oct(state_path.stat().st_mode & 0o777) == "0o600",
          "its state is on disk (last run, runs; 0600)")

    # pulse (a card tool) every 60 s; the shell tool needs confirmation (act) only when confirm_all is on
    clock["t"] = s.next_for(dpid)["pulse"]
    out = dict(await s.tick())
    check(out.get(f"{dpid}/pulse") == "ran" and any(m == "ui.card" for m, _ in bridge.calls), "every 60 s: the card tool showed its card")
    settings.store().set({"behavior.confirm_all": True})
    clock["t"] = s.next_for(dpid)["shell"]
    out = dict(await s.tick())
    check(out.get(f"{dpid}/shell") == "skipped: needs confirmation" and not (data / "sh.txt").exists(),
          "an act tool under 动手前都先确认 is skipped (no one to confirm with), never run")
    settings.store().set({"behavior.confirm_all": False})

    section("P2-3 · 条件：空闲 / 静音 / 会议")
    clock["t"] = s.next_for(dpid)["morning"]
    busy.append(object())
    out = dict(await s.tick())
    check(out.get(f"{dpid}/morning") == "skipped: busy" and len(notes()) == 1, "when: idle — skipped while the brain has a task")
    check(out.get(f"{dpid}/pulse", "").startswith("skipped: late"), "a run found far past its time (the Mac slept) is skipped as late")
    busy.clear()
    clock["t"] = s.next_for(dpid)["morning"]
    quiet["speak"] = False
    out = dict(await s.tick())
    check(out.get(f"{dpid}/morning") == "skipped: muted" and len(notes()) == 1, "skip_if muted — skipped while Genie may not speak")
    quiet["speak"] = True
    clock["t"] = s.next_for(dpid)["morning"]
    meeting["on"] = True
    out = dict(await s.tick())
    check(out.get(f"{dpid}/morning") == "skipped: meeting" and len(notes()) == 1, "skip_if meeting — skipped while in a meeting")
    meeting["on"] = False
    check("automation morning: skipped: busy" in pm.logs(dpid) and "skipped: meeting" in pm.logs(dpid),
          "each skip is one clear line in the plugin log")

    section("P2-3 · 静默模式只记不弹")
    quiet["silent"] = True
    bridge.calls.clear()
    bridge.fired.clear()
    clock["t"] = s.next_for(dpid)["pulse"]
    out = dict(await s.tick())
    check(out.get(f"{dpid}/pulse") == "skipped: silent", "in 静默模式 the card automation is skipped even without skip_if")
    check(bridge.ui() == [], "…no ui.card, no ui.say, no notice, no emote reached the app")
    check("automation pulse: skipped: silent" in pm.logs(dpid), "…only a line in the log / journal")
    quiet["silent"] = False

    section("P2-3 · 设置变化重新排期；一次性任务")
    pm.settings_set(dpid, {"when": "07:15"})
    check(dt.datetime.fromtimestamp(s.next_for(dpid)["morning"]).strftime("%H:%M") == "07:15",
          "changing the setting the schedule reads reschedules it")
    pm.settings_set(dpid, {"city": "杭州"})
    clock["t"] = s.next_for(dpid)["morning"]
    await s.tick()
    check(notes()[-1]["text"].startswith("杭州 "), "…and the args read the new setting at run time")
    clock["t"] = dt.datetime(2027, 3, 20, 12, 0).timestamp()
    s.refresh()
    out = dict(await s.tick())
    check(out.get(f"{dpid}/once") == "ran" and notes()[-1] == {"text": "一次"}, "the one-shot fired at its time")
    clock["t"] += 3600
    check(f"{dpid}/once" not in dict(await s.tick()) and s.next_for(dpid)["once"] is None, "…and never again")
    await s.stop()
    s3 = new_sched(state_path)
    s3.start(run_loop=False)
    check(s3.next_for(dpid)["once"] is None and json.loads(state_path.read_text())["items"][f"{dpid}/once"]["fired"],
          "after a restart the fired one-shot stays fired (persisted)")
    check(s3.next_for(dpid)["morning"] > clock["t"], "…regular schedules wait for their next future occurrence (no replay)")
    await s3.stop()
    # a one-shot missed while Genie was off: expired, logged, not fired
    st = json.loads(state_path.read_text())
    st["items"].pop(f"{dpid}/once", None)
    state_path.write_text(json.dumps(st))
    n_notes = len(notes())
    s4 = new_sched(state_path)
    s4.start(run_loop=False)
    out = dict(await s4.tick())
    check(f"{dpid}/once" not in out and len(notes()) == n_notes and "was missed" in pm.logs(dpid)
          and json.loads(state_path.read_text())["items"][f"{dpid}/once"]["expired"], "a one-shot missed while off is expired + logged, not fired late")
    s = s4

    section("P2-3 · 代码插件的 schedule 事件")
    cm = manifest(cpid, "sched", ["exec:python", "automations"], {
        "events": ["schedule"], "automations": [{"id": "tick", "title": "滴答", "every": 30}]})
    dc = write_plugin(src / "sched", cm, {"main.py": SCHED_MAIN})
    pm.approve(pm.preview_install(dc)["token"])
    cdata = pm.reg.data_dir(cpid)
    clock["t"] = s.next_for(cpid)["tick"]
    out = dict(await s.tick())
    await wait_until(lambda: (cdata / "ticks.jsonl").exists())
    tk = [json.loads(x) for x in (cdata / "ticks.jsonl").read_text().splitlines()]
    check(out.get(f"{cpid}/tick") == "ran" and tk and tk[0]["automation"] == "tick" and tk[0]["title"] == "滴答" and tk[0]["topic"] == "schedule",
          "a code automation wakes its plugin-host with the schedule event {automation, title, at, scheduled_for}")
    check(pm.event_targets("schedule") == [cpid], "schedule only goes to its own plugin (no one else declares it)")

    section("P2-3 · 停用 / 卸载 撤掉定时；坏自动化不拖垮调度")
    pm.disable(dpid)
    check(not s.next_for(dpid), "disabling a plugin stops its timers")
    clock["t"] += 7 * 86400
    out = dict(await s.tick())
    check(not any(k.startswith(dpid) for k in out), "…nothing of it runs while it is off")
    pm.enable(dpid)
    check(s.next_for(dpid)["morning"] > clock["t"], "enabling again schedules it from now (missed runs not replayed)")

    async def boom(*a, **k):
        raise RuntimeError("tool exploded")
    real = contrib.run_tool
    contrib.run_tool = boom
    try:
        clock["t"] = s.next_for(dpid)["pulse"]
        out = dict(await s.tick())
    finally:
        contrib.run_tool = real
    check(out.get(f"{dpid}/pulse", "").startswith("failed: RuntimeError"), "a tool that raises → outcome failed, logged")
    clock["t"] = s.next_for(dpid)["pulse"]
    check(dict(await s.tick()).get(f"{dpid}/pulse") == "ran", "…and the scheduler keeps going")
    pm.uninstall(dpid, purge_data=True)
    check(not s.next_for(dpid) and not any(k.startswith(dpid) for k in json.loads(state_path.read_text())["items"]),
          "uninstalling removes its timers and its saved state")

    section("P2-3 · 调度循环 start / stop（真实时钟）")
    await s.stop()
    real_s = sched.Scheduler(pm, TMP / "plugins" / "auto2.json")
    real_s.senses = senses
    real_s.max_sleep = 0.2
    real_s.start()
    e = real_s.entries[f"{cpid}/tick"]
    e.next = time.time() - 1     # due now
    real_s._wake.set()
    await wait_until(lambda: len((cdata / "ticks.jsonl").read_text().splitlines()) >= 2, timeout=5)
    check(len((cdata / "ticks.jsonl").read_text().splitlines()) >= 2, "the real loop fires a due automation on its own")
    await real_s.stop()
    check(real_s._task is None and pm.scheduler is None and real_s._listener not in pm.listeners, "stop() ends the loop and unhooks it")
    h = pm.runtime.hosts.get(cpid)
    host_pid = h.proc.pid if h is not None and h.alive() else None
    pm.uninstall(cpid, purge_data=True)
    await pm.runtime.stop_all()      # right after the uninstall, while its host is still being stopped
    gone = await wait_until(lambda: host_pid is None or not _alive(host_pid), timeout=3)
    settled = await wait_until(lambda: not pm.runtime.retiring, timeout=3)
    check(host_pid is not None and gone and settled,
          "a host stopped in the background (uninstall) is still reaped when Genie quits right after")
    pm.runtime.closed = False


async def main() -> None:
    settings.use_dir(TMP, ROOT)
    toolbox.use_dir(TMP / "tools")
    skills.use_dir(TMP / "skills", None)
    journal_mod.use_path(TMP / "journal.json")
    pm = plugins_mod.use_dir(TMP / "plugins")
    reg = build_registry()
    pm.registry_get = reg.get
    bridge = FakeBridge()
    pm.bridge = bridge
    pm.runtime.limits = Limits(idle=60, backoff=(0.05, 0.1, 0.2), crash_window=120, crash_limit=5, ready=10,
                               lifecycle=3, event=5, stop_grace=2)
    try:
        manifest_checks()
        schedule_math()
        await event_checks(pm, bridge)
        await automation_checks(pm, bridge)
    finally:
        await pm.runtime.stop_all()
    print(f"\nall {ok} checks passed ({TMP})")


if __name__ == "__main__":
    asyncio.run(main())
