#!/usr/bin/env python3
"""Plugin system soak test (docs/11 §9.3 P2-3 acceptance: 24 h stability). Stdlib only, headless.

A small code plugin — one tool, a task.finished handler, a code automation (schedule event) and a declarative
automation (run.tool) — runs inside a throw-away support folder with a fake app bridge: nothing appears on screen,
nothing is spoken, the real Keychain / settings are never touched. Every --interval seconds it calls the tool, emits
a task.finished event and ticks the scheduler (whose clock runs --speed times faster, so a 30 s automation fires
often in a short run). It reports calls, events, automation runs, plugin-host starts / restarts / crashes, memory
(RSS of genie-core and of the plugin-host, via ps) and open file descriptors.

    core/.venv/bin/python scripts/plugin_soak.py                       # the 24 h acceptance run
    core/.venv/bin/python scripts/plugin_soak.py --duration 30s        # smoke
    core/.venv/bin/python scripts/plugin_soak.py --duration 2h --chaos 600   # kill the host every 10 min too
    core/.venv/bin/python scripts/plugin_soak.py --duration 60s --example --chaos 20   # + the example code plugin

--example also enables the repo's built-in example code plugin com.example.pulse (docs/11 §9.3 P2-5): every iteration
calls its pulse_stats tool, and the task.finished events go to its handler too; at the end its count must match.
The supervisor (auto-disable after 10 failures in a row) is active as in Genie: chaos kills must never trip it.

Exit code 0 when nothing failed: no tool / event errors, no unplanned crashes, the plugin never ended in state
error, events and automation runs all arrived, memory didn't keep growing (end RSS ≤ 2 × the RSS after warm-up + 50 MB).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core"))


def parse_duration(text: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([smhd]?)", text.strip())
    if not m:
        raise argparse.ArgumentTypeError("duration like 30s, 10m, 2h, 24h")
    return float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]


def rss_kb(pid: int | None) -> int | None:
    if not pid:
        return None
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip()
        return int(out) if out else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def open_fds() -> int:
    try:
        return len(os.listdir("/dev/fd"))
    except OSError:
        return -1


MAIN = r'''
import json
from genie_plugin import plugin

@plugin.tool("soak_echo")
def echo(ctx, args):
    n = ctx.storage.get("n") or 0
    ctx.storage.set("n", n + 1)
    return {"echo": args.get("x"), "n": n + 1}

@plugin.on("task.finished")
def finished(ctx, e):
    with open("events.log", "a") as f:
        f.write(e.get("task_id", "?") + "\n")

@plugin.on("schedule")
def tick(ctx, e):
    with open("ticks.log", "a") as f:
        f.write(e.get("automation", "?") + "\n")
'''

NOTE = '''
def run(args):
    with open("notes.log", "a") as f:
        f.write(str(args.get("text")) + "\\n")
    return {"ok": True}
'''


class FakeBridge:
    def __init__(self):
        self.calls = 0
        self.connected = SimpleNamespace(is_set=lambda: True)

    def fire(self, method, **kw):
        pass

    def on(self, *a):
        pass

    async def call(self, method, **kw):
        self.calls += 1
        return {"id": kw.get("id") or f"c_{self.calls}"} if method == "ui.card" else {}


def lines(p: Path) -> int:
    try:
        return len(p.read_text().splitlines())
    except OSError:
        return 0


async def soak(args) -> int:
    tmp = Path(tempfile.mkdtemp(prefix="og-plugin-soak-"))
    from genie_core import config as config_mod
    config_mod.SUPPORT = tmp
    from genie_core import journal as journal_mod
    from genie_core import settings, skills, toolbox
    from genie_core.plugins import contributions as contrib
    from genie_core.plugins import events as ev
    from genie_core.plugins import manager as plugins_mod
    from genie_core.plugins import manifest as mf
    from genie_core.plugins.runtime import Limits
    from genie_core.plugins.schedule import Scheduler
    settings.use_dir(tmp, ROOT)
    toolbox.use_dir(tmp / "tools")
    skills.use_dir(tmp / "skills", None)
    journal_mod.use_path(tmp / "journal.json")
    pm = plugins_mod.use_dir(tmp / "plugins", (ROOT / "plugins") if args.example else False)
    pm.bridge = FakeBridge()
    pm.runtime.limits = Limits(idle=args.idle)
    pid = "com.soak.plugin"
    src = tmp / "src"
    src.mkdir()
    (src / "main.py").write_text(MAIN)
    (src / "note.py").write_text(NOTE)
    (src / mf.MANIFEST).write_text(json.dumps({
        "schemaVersion": 1, "apiVersion": 1, "id": pid, "namespace": "soak", "name": "Soak", "version": "1.0.0",
        "description": "soak test plugin", "genie": ">=0.4.0", "runtime": {"entry": "main.py"},
        "permissions": ["tools", "exec:python", "events:tasks", "automations"],
        "contributes": {
            "tools": [{"name": "soak_echo", "description": "echo for the soak test", "kind": "python",
                       "params": {"type": "object", "properties": {"x": {"type": "integer"}}}},
                      {"name": "soak_note", "description": "write a note line", "kind": "python", "entry": "note.py",
                       "params": {"type": "object", "properties": {"text": {"type": "string"}}}}],
            "events": ["task.finished", "schedule"],
            "automations": [{"id": "tick", "title": "code tick", "every": 30},
                            {"id": "note", "title": "declarative note", "every": 60,
                             "run": {"tool": "soak_note", "args": {"text": "{{datetime}}"}}}]}}))
    pm.approve(pm.preview_install(src)["token"])
    a = pm.active[pid]
    ex_id = "com.example.pulse"
    if args.example:
        pm.enable(ex_id)
    data = pm.reg.data_dir(pid)
    t0 = time.time()
    clock = lambda: t0 + (time.time() - t0) * args.speed  # noqa: E731
    sch = Scheduler(pm, tmp / "plugins" / "automations.json", now=clock)

    async def senses():
        return {"silent": False, "speak": True}
    sch.senses = senses
    sch.conductor = SimpleNamespace(active=lambda: [])
    sch.grace = 1e12           # the sped-up clock jumps: never count a tick as "late"
    sch.start(run_loop=False)

    stats = {"calls": 0, "call_errors": 0, "events_sent": 0, "automation_runs": 0, "automation_other": {}, "chaos_kills": 0,
             "example_calls": 0, "example_errors": 0}
    errors: list[str] = []
    rss0 = rss_kb(os.getpid())
    rss_warm = None
    peak = {"core": rss0 or 0, "host": 0}
    fds0 = open_fds()
    end = time.monotonic() + args.duration
    next_report = time.monotonic() + args.report
    next_chaos = time.monotonic() + args.chaos if args.chaos else None
    warm_at = time.monotonic() + min(60.0, args.duration / 4)
    i = 0
    stop = {"now": False}
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: stop.update(now=True))
        except (NotImplementedError, RuntimeError):
            pass
    print(f"soak: {args.duration:.0f} s, every {args.interval} s, scheduler clock ×{args.speed}, support {tmp}", flush=True)
    try:
        while time.monotonic() < end and not stop["now"]:
            i += 1
            try:
                r = await contrib.run_tool(a, a.tool("soak_echo"), {"x": i})
                stats["calls"] += 1
                if r.get("echo") != i:
                    errors.append(f"call {i}: wrong echo {r}")
            except Exception as e:  # noqa: BLE001
                stats["call_errors"] += 1
                errors.append(f"call {i}: {e}")
            if args.example:
                try:
                    ea = pm.active.get(ex_id)
                    await contrib.run_tool(ea, ea.tool("pulse_stats"), {})
                    stats["example_calls"] += 1
                except Exception as e:  # noqa: BLE001
                    stats["example_errors"] += 1
                    errors.append(f"example call {i}: {e}")
            if pid in ev.emit("task.finished", {"task_id": f"t{i}", "status": "done", "say": "", "origin": "soak"}):
                stats["events_sent"] += 1
            for _key, outcome in await sch.tick():
                if outcome == "ran":
                    stats["automation_runs"] += 1
                else:
                    stats["automation_other"][outcome] = stats["automation_other"].get(outcome, 0) + 1
            if next_chaos and time.monotonic() >= next_chaos:
                h = pm.runtime.hosts.get(pid)
                if h is not None and h.alive():
                    os.kill(h.proc.pid, signal.SIGKILL)
                    stats["chaos_kills"] += 1
                next_chaos = time.monotonic() + args.chaos
            h = pm.runtime.hosts.get(pid)
            host_pid = h.proc.pid if h is not None and h.alive() else None
            core_rss, host_rss = rss_kb(os.getpid()), rss_kb(host_pid)
            peak["core"] = max(peak["core"], core_rss or 0)
            peak["host"] = max(peak["host"], host_rss or 0)
            if rss_warm is None and time.monotonic() >= warm_at:
                rss_warm = core_rss
            if time.monotonic() >= next_report:
                next_report = time.monotonic() + args.report
                st = h.status() if h is not None else {}
                print(f"[{time.strftime('%H:%M:%S')}] calls {stats['calls']} (err {stats['call_errors']}) · events "
                      f"{stats['events_sent']}→{lines(data / 'events.log')} · automations {stats['automation_runs']} · host "
                      f"starts {st.get('starts', 0)} restarts {st.get('restarts', 0)} · rss core {core_rss} KB host {host_rss} KB · "
                      f"fds {open_fds()}", flush=True)
            await asyncio.sleep(args.interval)
        await asyncio.sleep(1.5)      # the last events / automation runs land
    finally:
        h = pm.runtime.hosts.get(pid)
        st = h.status() if h is not None else {}
        state = pm.state.get(pid, {})
        ex_counted = None
        if args.example and ex_id in pm.active:
            try:
                ea = pm.active[ex_id]
                ex_counted = (await contrib.run_tool(ea, ea.tool("pulse_stats"), {"days": 2}))["done"]
            except Exception as e:  # noqa: BLE001
                errors.append(f"example final: {e}")
        ex_state = pm.state.get(ex_id, {}).get("state") if args.example else None
        await ev.shutdown(pm, timeout=2)
    got_events = lines(data / "events.log")
    got_ticks = lines(data / "ticks.log")
    got_notes = lines(data / "notes.log")
    rss_end = rss_kb(os.getpid())
    unplanned = max(0, int(st.get("restarts", 0)) - stats["chaos_kills"])
    if not args.example:
        stats.pop("example_calls"), stats.pop("example_errors")
    summary = {
        "duration_s": round(time.time() - t0, 1), "iterations": i, **stats,
        "events_delivered": got_events, "schedule_events_handled": got_ticks, "declarative_runs": got_notes,
        "host_starts": st.get("starts", 0), "host_restarts": st.get("restarts", 0), "unplanned_crashes": unplanned,
        "plugin_state": state.get("state"), "plugin_error": state.get("error") or "",
        "rss_kb": {"start": rss0, "warm": rss_warm, "end": rss_end, "peak_core": peak["core"], "peak_host": peak["host"]},
        "fds": {"start": fds0, "end": open_fds()}, "errors": errors[:20],
        "auto_disabled": [r["id"] for r in pm.reg.records() if r.get("auto_disabled")],
    }
    if args.example:
        summary["example"] = {"calls": summary.pop("example_calls"), "errors": summary.pop("example_errors"), "state": ex_state,
                              "tasks_counted": ex_counted}
    fail = []
    if stats["call_errors"] and not args.chaos:
        fail.append("tool calls failed")
    if unplanned:
        fail.append(f"{unplanned} unplanned plugin-host crash(es)")
    if state.get("state") != "enabled":
        fail.append(f"plugin ended in state {state.get('state')}")
    if got_events < stats["events_sent"] - (5 if args.chaos else 0) * max(1, stats["chaos_kills"]):
        fail.append(f"events lost: sent {stats['events_sent']}, handled {got_events}")
    code_runs = stats["automation_runs"] - got_notes
    if got_ticks < code_runs - (stats["chaos_kills"] if args.chaos else 0):
        fail.append(f"schedule events lost: {code_runs} fired, {got_ticks} handled")
    if stats["automation_runs"] == 0 and args.duration * args.speed >= 60:
        fail.append("no automation ever ran")
    if summary["auto_disabled"]:
        fail.append(f"auto-disabled: {summary['auto_disabled']}")
    if args.example:
        exs = summary["example"]
        if exs["errors"] or exs["state"] != "enabled":
            fail.append(f"example plugin: {exs['errors']} errors, state {exs['state']}")
        if exs["tasks_counted"] is None or exs["tasks_counted"] < stats["events_sent"] - 5:
            fail.append(f"example plugin counted {exs['tasks_counted']} of {stats['events_sent']} tasks")
    if rss_warm and rss_end and rss_end > 2 * rss_warm + 50_000:
        fail.append(f"memory grew: {rss_warm} → {rss_end} KB")
    summary["result"] = "PASS" if not fail else "FAIL"
    summary["problems"] = fail
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if not args.keep:
        shutil.rmtree(tmp, ignore_errors=True)
    return 0 if not fail else 1


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--duration", type=parse_duration, default=parse_duration("24h"), help="30s / 10m / 24h (default 24h)")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between iterations (default 1)")
    ap.add_argument("--speed", type=float, default=10.0, help="scheduler clock speed-up (default ×10)")
    ap.add_argument("--report", type=float, default=60.0, help="progress line every N seconds (default 60)")
    ap.add_argument("--idle", type=float, default=300.0, help="plugin-host idle exit, seconds (default 300 like Genie)")
    ap.add_argument("--chaos", type=float, default=0.0, help="SIGKILL the plugin-host every N seconds (0 = never)")
    ap.add_argument("--keep", action="store_true", help="keep the temp support folder")
    ap.add_argument("--example", action="store_true", help="also run the built-in example code plugin com.example.pulse")
    args = ap.parse_args()
    sys.exit(asyncio.run(soak(args)))


if __name__ == "__main__":
    main()
