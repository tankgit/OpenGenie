"""Skydive fast lane evaluation (docs/12): a repeatable scenario suite with metrics.

  offline (default): scripted scenarios on FakeBridge / FakeLLM — instant commands, confirm gate, multi-turn
      planner, AX element lines, verify feedback, cancel, deny, turn limit, fallbacks. No app, no model, no network.
  --live: real-machine planner run on a local test page (real LLM through Genie's BrainLLM, real bridge →
      Genie Hands, results checked via the page's AX state). Needs OpenGenie.app running with Screen Recording and
      NO other genie_core connected (the script connects as the core); restores front app, pointer and tabs.

    PYTHONDONTWRITEBYTECODE=1 <python> core/tests/skydive_eval.py           # offline
    PYTHONDONTWRITEBYTECODE=1 <python> core/tests/skydive_eval.py --live    # live planner eval

Prints one line per scenario (pass/fail, status, actions, first_action_ms, total_ms) and a summary; exit 1 if
any scenario fails.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import functools
import http.server
import json
import os
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core.bridge import Bridge, BridgeError  # noqa: E402
from genie_core.conductor import Conductor  # noqa: E402
from genie_core.config import Config  # noqa: E402
from genie_core.skydive import FastLane, Outcome  # noqa: E402
from genie_core.skydive._freefall.commands import parse_line  # noqa: E402
from genie_core.skydive.executor import FrameInfo  # noqa: E402
from genie_core.tasks import Result  # noqa: E402


async def no_sleep(_=0):
    return None


# ====================================================================== offline fakes
class FakeBridge:
    def __init__(self, app="Safari", frame=(0, 0, 1440, 900), pointer=(200, 300), shots=None, ax_lines=None,
                 fail_screenshot=False, interrupt_move=False):
        self.calls: list[tuple[str, dict]] = []
        self.status = {"displays": [{"frame": list(frame), "visible": list(frame), "scale": 2.0}],
                       "pointer": list(pointer)}
        self.app = app
        self.frame = tuple(frame)
        self.shots = list(shots) if shots else [f"effect-{i}".encode() for i in range(12)]
        self.shot_n = 0
        self.ax_lines = list(ax_lines or [])
        self.fail_screenshot = fail_screenshot
        self.interrupt_move = interrupt_move

    async def call(self, method, timeout=None, **params):
        self.calls.append((method, params))
        if method == "sys.status":
            return dict(self.status)
        if method == "see.frontmost":
            return {"app": self.app, "window": {"win": 1, "title": "Test", "frame": list(self.frame)}}
        if method == "see.screenshot":
            if self.fail_screenshot:
                raise BridgeError("no_permission", "screen off")
            # A local crop observes the same frame as the last full snapshot, not a new effect.
            crop = params.get('max_dim') == 240
            data = self.shots[min(max(0, self.shot_n - int(crop)), len(self.shots) - 1)]
            if not crop:
                self.shot_n += 1
            return {"jpeg_b64": base64.b64encode(data).decode("ascii"),
                    "rect": [self.frame[0], self.frame[1], self.frame[2], self.frame[3]],
                    "pixels": [self.frame[2], self.frame[3]]}
        if method == "see.ax_tree":
            return {"lines": list(self.ax_lines), "count": len(self.ax_lines), "truncated": False}
        if method.startswith("act."):
            if method == "act.move" and self.interrupt_move:
                raise BridgeError("interrupted", "user took over the mouse/keyboard; task paused")
            if method == 'act.open' and 'app' in params:
                self.app = params['app']
            if method == 'act.type':  # simulated AX readback for an editable field
                return {'ok': True, 'verified': True}
            if method == 'act.press' and params['target']['el'] == 'el_155':
                self.ax_lines = [ln.replace('CLICK 0', 'CLICK 1') for ln in self.ax_lines]
            if method == 'act.move':
                self.status['pointer'] = params['target']['point']
            return {"ok": True}
        return {}

    def fire(self, method, **params):
        pass

    def acts(self):
        return [c for c in self.calls if c[0].startswith("act.")]


class FakeLLM:
    def __init__(self, *scripts: list[str]):
        self.scripts = [list(s) for s in scripts]
        self.seen: list[tuple[str, list]] = []

    async def stream_text(self, system, messages, on_delta=None):
        i = len(self.seen)
        self.seen.append((system, copy.deepcopy(messages)))
        for c in self.scripts[min(i, len(self.scripts) - 1)]:
            if on_delta:
                on_delta(c)
            await asyncio.sleep(0)
        return "".join(self.scripts[min(i, len(self.scripts) - 1)])


AX_SAMPLE = [
    '[el_155] AXButton "CLICK 0" (-478,-1205 385×99)',
    '[el_162] AXTextField "note field" (10,20 200×30) focused',
    '[el_163] AXButton "Send" (0,0 10×10) disabled',
]


def offline_scenarios(metrics_path: Path):
    """Each: (name, factory -> (bridge, lane, text), expect(out, bridge) -> bool)."""
    S = []

    def add(name, factory, expect):
        S.append((name, factory, expect))

    add("instant: 向下滚动",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "向下滚动"))(FakeBridge()),
        lambda o, br: o.handled and o.status == "done" and br.acts() == [("act.scroll", {"target": {"point": [200.0, 300.0]}, "dx": 0, "dy": -360})])
    add("instant: 按 cmd+t",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "按 cmd+t"))(FakeBridge()),
        lambda o, br: o.handled and br.acts() == [("act.key", {"combo": "cmd+t"})])
    add("instant: 打开 Safari",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "打开 Safari"))(FakeBridge()),
        lambda o, br: o.handled and br.acts() == [("act.open", {"app": "Safari"})])
    add("instant: 点击 at pointer",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "点击"))(FakeBridge()),
        lambda o, br: o.handled and br.acts() == [("act.click", {"target": {"point": [200.0, 300.0]}})])
    add("instant: confirm gate 按 cmd+q → fallback",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "按 cmd+q"))(FakeBridge()),
        lambda o, br: (not o.handled) and br.acts() == [])
    add("planner: multi-turn click then done",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["click 100 120\n"], ['done "好了"\n']), planner=True, sleep=no_sleep), "帮我看一下并点击"))(FakeBridge(shots=[b"a", b"b"])),
        lambda o, br: o.handled and o.status == "done" and o.say == "好了" and len(br.acts()) == 1 and o.meta.get("turns") == 2)
    add("planner AX: press #1 → el handle",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["press #1\n"], ['done "好了"\n']), planner=True, sleep=no_sleep), "帮我看一下并点那个按钮"))(FakeBridge(ax_lines=AX_SAMPLE)),
        lambda o, br: o.handled and o.status == "done" and br.acts() == [("act.press", {"target": {"el": "el_155"}})])
    add("planner AX: type #2 → el text",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['type #2 "天气"\n'], ['done "好了"\n']), planner=True, sleep=no_sleep), "帮我在搜索框里输入天气"))(FakeBridge(ax_lines=AX_SAMPLE)),
        lambda o, br: o.handled and o.status == "done" and br.acts() == [("act.type", {"target": {"el": "el_162"}, "text": "天气"})])
    add("planner verify: unchanged screen is reported",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["click 100 120\n"], ['click 130 140\ndone "好了"\n']), planner=True, sleep=no_sleep), "帮我看一下"))(FakeBridge(shots=[b"same", b"same", b"changed"])),
        lambda o, br: o.handled and o.status == "done" and len(br.acts()) == 2)
    add("planner deny: type sudo → denied",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['type "sudo rm -rf /"\n'], ["done \"x\"\n"]), planner=True, sleep=no_sleep), "帮我看一下"))(FakeBridge()),
        lambda o, br: o.handled and o.status == "denied" and br.acts() == [])
    add("planner confirm mid-run: stops",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["click 100 120\n", "press cmd+q\n"], ["done \"x\"\n"]), planner=True, sleep=no_sleep), "帮我看一下"))(FakeBridge()),
        lambda o, br: o.handled and o.status == "needs_confirmation" and len(br.acts()) == 1)
    add("planner turn limit → partial",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["click 100 120\n"]), planner=True, sleep=no_sleep, planner_turns=2), "帮我看一下"))(FakeBridge()),
        lambda o, br: o.handled and o.status == "partial" and len(br.acts()) == 2 and o.meta.get("turns") == 2)
    add("planner no screenshot → fallback",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["click 1 2\n"]), planner=True, sleep=no_sleep), "帮我看一下"))(FakeBridge(fail_screenshot=True)),
        lambda o, br: (not o.handled) and br.acts() == [])
    add("planner interrupted → paused",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["move 100 100\n", "click 100 100\n"]), planner=True, sleep=no_sleep), "帮我看一下"))(FakeBridge(interrupt_move=True)),
        lambda o, br: o.handled and o.status == "paused" and len(br.acts()) == 1)
    add("planner empty reply → fallback",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM([]), planner=True, sleep=no_sleep), "帮我看一下"))(FakeBridge()),
        lambda o, br: (not o.handled) and br.acts() == [])
    add("plain request with planner off → unhandled",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "帮我把桌面整理一下"))(FakeBridge()),
        lambda o, br: (not o.handled) and br.acts() == [])
    add("planner fallback reply → O5/Brain",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["fallback\n"]), planner=True, sleep=no_sleep), "今天北京天气怎么样"))(FakeBridge()),
        lambda o, br: (not o.handled) and br.acts() == [] and o.meta.get("why") == "planner fallback")
    add("planner fallback with explanation → O5/Brain",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["fallback — another part of Genie will answer it.\n"]), planner=True, sleep=no_sleep), "给我讲个笑话"))(FakeBridge()),
        lambda o, br: (not o.handled) and br.acts() == [] and o.meta.get("why") == "planner fallback")
    add("planner say-only → needs confirmation",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['say "你想点哪一个？"\n']), planner=True, sleep=no_sleep), "点那个东西"))(FakeBridge()),
        lambda o, br: o.handled and o.status == "needs_confirmation" and o.say == "你想点哪一个？" and o.meta.get("turns") == 1 and br.acts() == [])
    add("planner AX: focus #2 then type → act.press + act.type",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['focus #2\ntype "你好"\ndone "好了"\n']), planner=True, sleep=no_sleep), "聚焦搜索框并输入你好"))(FakeBridge(shots=[b"s1", b"s2", b"s3", b"s4"], ax_lines=AX_SAMPLE)),
        lambda o, br: o.handled and o.status == "done" and br.acts() == [("act.press", {"target": {"el": "el_162"}}), ("act.type", {"text": "你好"})])
    add("planner no-change twice → stops partial",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["click 100 120\n"]), planner=True, sleep=no_sleep, planner_turns=6), "帮我看一下"))(FakeBridge(shots=[b"same", b"same", b"same"])),
        lambda o, br: o.handled and o.status == "partial" and o.meta.get("why") == "no change" and len(br.acts()) == 1 and o.meta.get("turns") == 2)

    class MultiBridge(FakeBridge):
        def __init__(self):
            super().__init__()
            self.status = {"displays": [{"frame": [0, 0, 1512, 982], "visible": [0, 0, 1512, 982], "scale": 2.0},
                                        {"frame": [-506, -1440, 2560, 1440], "visible": [-506, -1440, 2560, 1440], "scale": 1.0}],
                           "pointer": [200, 300]}
            self.frame = (-506, -1440, 2560, 1440)

        async def call(self, method, timeout=None, **params):
            if method == "see.screenshot":
                self.calls.append((method, params))
                self.shot_n += 1
                tgt = (params.get("target") or {}).get("rect") or list(self.frame)
                return {"jpeg_b64": base64.b64encode(f"ext-{self.shot_n}".encode()).decode("ascii"), "rect": tgt,
                        "pixels": [int(tgt[2] // 2), int(tgt[3] // 2)]}
            return await super().call(method, timeout=timeout, **params)

    add("batch: click #2 → type → return → done (changed)",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['batch\npress #2\ntype "hello"\npress return\nend\ndone "好了"\n']), planner=True, sleep=no_sleep), "在搜索框里输入 hello 并回车"))(FakeBridge(shots=[b"before", b"focused", b"typed", b"after"], ax_lines=AX_SAMPLE)),
        lambda o, br: o.handled and o.status == "done" and len(br.acts()) == 3 and o.meta.get("turns") == 1
        and o.meta.get("batches") == 1 and o.meta.get("batch_actions") == 3 and o.meta.get("max_batch") == 3
        and o.meta.get("single_actions") == 0)
    add("batch: unchanged screen rejects done → stops",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['batch\nclick 100 120\nend\ndone "好了"\n']), planner=True, sleep=no_sleep, planner_turns=6), "点一下那个"))(FakeBridge(shots=[b"same", b"same", b"same"])),
        lambda o, br: o.handled and o.status == "partial" and o.meta.get("why") == "no change" and len(br.acts()) == 1)
    add("batch cut: click after scroll inside batch",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['batch\nscroll 100 100 0 200\nclick 100 120\nend\n'], ['done "好了"\n']), planner=True, sleep=no_sleep), "滚一下然后点"))(FakeBridge(shots=[b"s1", b"s2", b"s3"])),
        lambda o, br: o.handled and o.status == "done" and [a[0] for a in br.acts()] == ["act.scroll"] and o.meta.get("cut") == 1)
    add("boundary: implicit click → click is cut",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['click 100 120\nclick 200 200\n'], ['done "好了"\n']), planner=True, sleep=no_sleep), "点两下"))(FakeBridge(shots=[b"s1", b"s2", b"s3", b"s4"])),
        lambda o, br: o.handled and o.status == "done" and len(br.acts()) == 1 and o.meta.get("single_actions") == 1 and o.meta.get("cut") == 1)
    add("boundary: scroll then click (must look first)",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['scroll 800 450 0 360\nclick 100 120\n'], ['done "好了"\n']), planner=True, sleep=no_sleep), "滚一下再点"))(FakeBridge(shots=[b"s1", b"s2", b"s3", b"s4"])),
        lambda o, br: o.handled and o.status == "done" and [a[0] for a in br.acts()] == ["act.scroll"] and o.meta.get("cut") == 1)
    add("planner multi-display: front window's display",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(["click 640 360\n", 'done "好了"\n']), planner=True, sleep=no_sleep), "帮我看一下"))(MultiBridge()),
        lambda o, br: o.handled and o.status == "done"
        and [c for c in br.calls if c[0] == "see.screenshot"][0][1].get("target") == {"rect": [-506.0, -1440.0, 2560.0, 1440.0]}
        and br.acts() == [("act.click", {"target": {"point": [774.0, -720.0]}})])
    # --- night-round additions: glued lines, single-step done verify, first-turn retry, loose close-window
    add("glued: two scrolls on one line both run",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['scroll 640 300 0 -765scroll 640 300 0 -765\ndone "好了"\n']), planner=True, sleep=no_sleep, scroll_scale=1.0), "把页面向下滚两次"))(FakeBridge(shots=[b"s1", b"s2", b"s3", b"s4"])),
        lambda o, br: o.handled and o.status == "done" and len(br.acts()) == 2 and all(a[0] == "act.scroll" for a in br.acts()) and o.meta.get("cut") == 0)
    add("glued: click+click → first runs, second cut",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['click 372 157click 372 157\n'], ['done "好了"\n']), planner=True, sleep=no_sleep), "点两下"))(FakeBridge(shots=[b"s1", b"s2", b"s3", b"s4"])),
        lambda o, br: o.handled and o.status == "done" and br.acts() == [("act.click", {"target": {"point": [372.0, 157.0]}})] and o.meta.get("cut") == 1)
    add("done verify: single-step click+done unchanged → partial",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['click 100 120\ndone "好了"\n']), planner=True, sleep=no_sleep, planner_turns=4), "点一下那个"))(FakeBridge(shots=[b"same", b"same", b"same"])),
        lambda o, br: o.handled and o.status == "partial" and o.meta.get("why") == "no change" and len(br.acts()) == 1)
    add("retry: prose first reply → retried then done",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['好的，我来点击。\n'], ['click 100 120\ndone "好了"\n']), planner=True, sleep=no_sleep), "帮我点那个按钮"))(FakeBridge(shots=[b"s1", b"s2", b"s3"])),
        lambda o, br: o.handled and o.status == "done" and len(br.acts()) == 1 and o.meta.get("turns") == 2)
    add("retry: rejected first line → retried then done",
        lambda: (lambda br: (br, FastLane(br, llm=FakeLLM(['click 99999 1\n'], ['click 100 120\ndone "好了"\n']), planner=True, sleep=no_sleep), "帮我点那个按钮"))(FakeBridge(shots=[b"s1", b"s2", b"s3"])),
        lambda o, br: o.handled and o.status == "done" and len(br.acts()) == 1 and o.meta.get("turns") == 2)
    add("loose: 关闭访达应用程序窗口 → cmd+w stays a confirm",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "关闭访达应用程序窗口"))(FakeBridge()),
        lambda o, br: (not o.handled) and br.acts() == [])
    add("loose: multi-step 关闭…并打开… not swallowed",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "关闭访达应用程序窗口并打开下载目录"))(FakeBridge()),
        lambda o, br: (not o.handled) and br.acts() == [])
    add("loose: negated phrase is never the opposite action",
        lambda: (lambda br: (br, FastLane(br, sleep=no_sleep), "不要打开 Safari"))(FakeBridge()),
        lambda o, br: (not o.handled) and br.acts() == [])
    return S


async def run_offline(metrics_path: Path) -> int:
    os.environ["GENIE_SKYDIVE_METRICS"] = str(metrics_path)
    rows = []
    failed = 0
    print(f"{'scenario':48} {'ok':3} {'status':18} {'acts':4} {'turns':5} {'total_ms':8}")
    for name, factory, expect in offline_scenarios(metrics_path):
        br, lane, text = factory()
        t0 = time.perf_counter()
        try:
            out: Outcome = await lane.try_text(text)
            good = bool(expect(out, br))
        except Exception as e:  # noqa: BLE001
            out = Outcome(False, f"error:{e}")
            good = False
        ms = round((time.perf_counter() - t0) * 1000, 1)
        failed += 0 if good else 1
        print(f"{name:48} {'PASS' if good else 'FAIL':3} {out.status:18} {len(br.acts()):<4} {str(out.meta.get('turns', '-')):5} {ms:<8}")
    total = len(offline_scenarios(metrics_path))
    print(f"\noffline: {total - failed}/{total} passed")
    if metrics_path.exists():
        from genie_core.skydive.metrics import summary
        print("metrics summary:", json.dumps(summary(metrics_path.read_text().splitlines()), ensure_ascii=False))
    return 0 if failed == 0 else 1


# ====================================================================== live eval
class LiveTimed:
    def __init__(self, bridge: Bridge):
        self.b = bridge
        self.calls: list[dict] = []

    async def call(self, method, timeout=None, **params):
        t0 = time.perf_counter()
        try:
            r = await self.b.call(method, timeout=timeout, **params)
            self.calls.append({"method": method, "ms": round((time.perf_counter() - t0) * 1000, 1), "ok": True})
            return r
        except Exception as e:  # noqa: BLE001
            self.calls.append({"method": method, "ms": round((time.perf_counter() - t0) * 1000, 1), "ok": False,
                               "error": str(e)})
            raise

    def fire(self, method, **params):
        return self.b.fire(method, **params)

    def on(self, event, handler):
        return self.b.on(event, handler)

    @property
    def connected(self):
        return self.b.connected

    def acts(self):
        return [c for c in self.calls if c["method"].startswith("act.")]


class StubBrain:
    async def run(self, task, conductor, blocks):
        return Result("done", say="brain-stub")


class LiveConductor(Conductor):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.brain_tasks: list[str] = []

    async def _run(self, task):
        self.brain_tasks.append(task.text)
        task.status = "done"
        task.result = Result("done", say="brain-stub")


class Front:
    async def say(self, text):
        pass

    async def done(self, task, result):
        pass


def parse_live_ax(lines: list[str]) -> dict:
    out = {"scrollY": None, "click": None, "typed": None, "button": None, "field": None}
    for ln in lines:
        m = re.search(r"scrollY=(\d+)", ln)
        if m:
            out["scrollY"] = int(m.group(1))
        m = re.search(r"CLICK (\d+)", ln)
        if m:
            out["click"] = int(m.group(1))
            mr = re.search(r"\((-?\d+),(-?\d+) (\d+)×(\d+)\)", ln)
            if mr and "AXButton" in ln:
                x, y, w, h = map(int, mr.groups())
                out["button"] = {"cx": x + w // 2, "cy": y + h // 2, "w": w, "h": h}
        if "AXTextField" in ln and ("note field" in ln or "note" in ln):
            mv = re.search(r'value="([^"]*)"', ln)
            out["typed"] = mv.group(1) if mv else ""
            mr = re.search(r"\((-?\d+),(-?\d+) (\d+)×(\d+)\)", ln)
            if mr:
                x, y, w, h = map(int, mr.groups())
                out["field"] = {"cx": x + w // 2, "cy": y + h // 2}
    m = re.search(r"typed=([^\"]*)", " ".join(lines))
    if out["typed"] is None and m:
        out["typed"] = m.group(1)
    return out


async def run_live(args) -> int:
    metrics_path = Path(tempfile.mkdtemp(prefix="og-skydive-eval-")) / "live-metrics.jsonl"
    os.environ["GENIE_SKYDIVE_METRICS"] = str(metrics_path)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "visual.html").write_bytes((ROOT / "core/tests/skydive_visual_page.html").read_bytes())
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out_dir))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    cfg = Config().reload()
    bridge = Bridge(cfg.bridge_file)  # core role: run only when no other genie_core is connected
    await bridge.connect(wait=False)
    timed = LiveTimed(bridge)
    st = await timed.call("sys.status")
    print("live eval: sys.status", {k: st.get(k) for k in ("version", "ax", "screen", "hands", "locked")},
          "| model:", cfg.model)
    if not (st.get("ax") and st.get("screen") and st.get("hands")):
        print("need Accessibility + Screen Recording + Hands (launch the app with `open -a` / try-skydive.sh)")
        srv.shutdown()
        await bridge.close()
        return 2
    if st.get("locked"):
        print("screen is locked: live eval needs an unlocked, idle screen; nothing was touched. Try again later.")
        srv.shutdown()
        await bridge.close()
        return 3
    from genie_core.brain import BrainLLM

    llm = BrainLLM(cfg)
    con = LiveConductor(cfg, timed, StubBrain(), Front())
    con.skydive = FastLane(timed, llm=llm, planner=True, sleep=asyncio.sleep, planner_turns=4)
    con.attach()

    async def ax(win_id: int) -> dict:
        try:
            r = await timed.call("see.ax_tree", target={"win": win_id}, max=400)
        except BridgeError as e:  # stale tree while the page is still loading / screen locked
            print("ax_tree:", e)
            return {}
        return parse_live_ax(r.get("lines") or [])

    async def find_window() -> dict | None:
        wins = (await timed.call("see.windows")).get("windows") or []
        return next((w for w in wins if (w.get("title") or "") == "Skydive Visual Check"), None)

    async def resume():
        try:
            await timed.call("hands.resume")
        except Exception:  # noqa: BLE001
            pass

    fm = await timed.call("see.frontmost")
    prev_front = fm.get("app") or ""
    prev_ptr = st.get("pointer") or [0, 0]
    try:
        await resume()
        await timed.call("act.open", app="Safari")
        await asyncio.sleep(0.5)
        await resume()
        await timed.call("act.open", url=f"http://127.0.0.1:{port}/visual.html")
    except BridgeError as e:
        print("could not open the test page:", e)
        srv.shutdown()
        await bridge.close()
        return 3
    win = None
    a = None
    for _ in range(40):
        await asyncio.sleep(0.25)
        win = await find_window()
        if win:
            a = await ax(win["win"])
            if a.get("scrollY") == 0:
                break
    if not win or not a or "scrollY" not in a:
        print("test page did not load (or its window is not readable)")
        try:
            await resume()
            await timed.call("act.key", combo="cmd+w")
        except Exception:  # noqa: BLE001
            pass
        srv.shutdown()
        await bridge.close()
        return 2
    wid = win["win"]
    wf = win["frame"]
    # pointer onto the test window's display so the planner's frame (display under pointer) is that display
    await resume()
    await timed.call("act.move", target={"point": [int(wf[0] + wf[2] * 0.5), int(wf[1] + wf[3] * 0.6)]})
    await asyncio.sleep(0.3)

    rows = []
    failed = 0

    async def scenario(name: str, text: str, verify):
        nonlocal failed
        for attempt in (1, 2):
            await resume()
            n_act0 = len(timed.acts())
            n_rows0 = len(metrics_path.read_text().splitlines()) if metrics_path.exists() else 0
            t0 = time.perf_counter()
            res = await con.delegate(text)
            wall = round((time.perf_counter() - t0) * 1000, 1)
            await asyncio.sleep(0.8)
            after = await ax(wid)
            lines = metrics_path.read_text().splitlines() if metrics_path.exists() else []
            row = json.loads(lines[-1]) if len(lines) > n_rows0 else {}
            acts = timed.acts()[n_act0:]
            bad = row.get("status") == "paused" or (acts and not acts[-1]["ok"] and "interrupted" in str(acts[-1].get("error", "")))
            if bad and attempt == 1:
                await resume()
                continue
            break
        ok = bool(verify(after, row, acts, res))
        failed += 0 if ok else 1
        rows.append({"name": name, "ok": ok, "status": row.get("status", "?"), "tier": row.get("tier", "?"),
                     "turns": row.get("turns"), "actions": row.get("actions"), "first_action_ms": row.get("first_action_ms"),
                     "total_ms": row.get("total_ms"), "wall_ms": wall, "say": res.say,
                     "batches": row.get("batches"), "batch_actions": row.get("batch_actions"), "max_batch": row.get("max_batch"),
                     "single_actions": row.get("single_actions"), "cut": row.get("cut"),
                     "look_ms": row.get("look_ms"), "llm_first_ms": row.get("llm_first_ms"), "llm_ms": row.get("llm_ms"),
                     "acts": [c["method"] for c in acts]})
        print(f"{name:42} {'PASS' if ok else 'FAIL':4} tier={row.get('tier','?'):7} status={row.get('status','?'):10} "
              f"turns={row.get('turns','-')} actions={row.get('actions','-')} batches={row.get('batches','-')} "
              f"first_action_ms={row.get('first_action_ms','-')} total_ms={row.get('total_ms','-')} "
              f"look={row.get('look_ms','-')} llm_first={row.get('llm_first_ms','-')} llm={row.get('llm_ms','-')} says={res.say!r}")
        return after

    try:
        # A) instant baseline
        a0 = await scenario("instant: 向下滚动 (baseline)", "向下滚动",
                            lambda after, row, acts, res: row.get("tier") == "instant" and any(c["method"] == "act.scroll" for c in acts)
                            and (after.get("scrollY") or 0) > 0)
        # B) planner: scroll further — "半屏" is not an instant phrase (loose matching only takes plain scrolls)
        sa = a0.get("scrollY") or 0
        a1 = await scenario("planner: 把页面往下滚半屏", "把页面往下滚半屏",
                            lambda after, row, acts, res: row.get("tier") == "planner" and row.get("status") in ("done", "partial")
                            and (after.get("scrollY") or 0) != sa)
        # C) planner: click the yellow button
        c0 = a1.get("click") or 0
        a2 = await scenario("planner: 把页面上那个黄色的按钮点一下", "把页面上那个黄色的按钮点一下",
                            lambda after, row, acts, res: row.get("tier") == "planner" and row.get("status") in ("done", "partial")
                            and (after.get("click") or 0) == c0 + 1)
        # D) planner: type hello in the note field and press return
        a3 = await scenario("planner: 在输入框输入 hello 并回车", "在上面的输入框里输入 hello 然后按回车",
                            lambda after, row, acts, res: row.get("tier") == "planner" and row.get("status") in ("done", "partial")
                            and (after.get("typed") or "").strip().lower() == "hello")
        # E) fallback: a plain question must not touch anything and must reach the Brain (stub here)
        await scenario("planner: 问答 → fallback 给大脑", "今天北京天气怎么样？",
                       lambda after, row, acts, res: res.say == "brain-stub" and acts == [])
        # F) batch: cmd+t, type the URL, return → a fresh tab of the same page (scrollY back to 0, CLICK 0, empty field)
        url = f"http://127.0.0.1:{port}/visual.html"
        await scenario("planner: cmd+t → 输入地址回车", f"按 cmd+t 打开新标签页，然后输入地址 {url} 并回车",
                       lambda after, row, acts, res: row.get("tier") == "planner" and row.get("status") in ("done", "partial")
                       and any(c["method"] == "act.key" for c in acts) and any(c["method"] == "act.type" for c in acts)
                       and after.get("scrollY") == 0 and (after.get("click") or 0) == 0 and not (after.get("typed") or ""))
        # G) must look between scroll and reporting the position: scroll, read the HUD, say the real scrollY
        await scenario("planner: 滚动后告诉我位置", "把页面往下滚动一些，然后告诉我现在 scrollY 是多少",
                       lambda after, row, acts, res: row.get("tier") == "planner" and row.get("status") in ("done", "partial")
                       and (after.get("scrollY") or 0) > 0 and str(after.get("scrollY")) in (res.say or ""))
        # H) must look after the click: the label only exists after the page updates
        await scenario("planner: 点按钮后告诉我按钮文字", "点一下页面上的黄色按钮，然后告诉我按钮上现在写的是什么",
                       lambda after, row, acts, res: row.get("tier") == "planner" and row.get("status") in ("done", "partial")
                       and (after.get("click") or 0) == 1 and "CLICK 1" in (res.say or ""))
    finally:
        # cleanup: close our test tab(s), restore the front app and the pointer
        try:
            await resume()
            for _ in range(6):
                if not await find_window():
                    break
                await timed.call("act.key", combo="cmd+w")
                await asyncio.sleep(0.4)
        except Exception as e:  # noqa: BLE001
            print("cleanup cmd+w:", e)
        if prev_front and prev_front != "Safari":
            try:
                await timed.call("act.open", app=prev_front)
            except Exception as e:  # noqa: BLE001
                print("cleanup restore front:", e)
        try:
            await timed.call("act.move", target={"point": [int(prev_ptr[0]), int(prev_ptr[1])]})
        except Exception:  # noqa: BLE001
            pass
        srv.shutdown()
        await bridge.close()

    (out_dir / "eval-live-report.json").write_text(json.dumps({"rows": rows}, ensure_ascii=False, indent=2))
    print(f"\nlive: {len(rows) - failed}/{len(rows)} passed; report: {out_dir / 'eval-live-report.json'}")
    return 0 if failed == 0 else 1


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="real-machine planner eval (needs the app, no other core)")
    ap.add_argument("--out", default="/tmp/muse-skydive/eval")
    args = ap.parse_args()
    if args.live:
        raise SystemExit(asyncio.run(run_live(args)))
    mp = Path(tempfile.mkdtemp(prefix="og-skydive-eval-")) / "offline-metrics.jsonl"
    raise SystemExit(asyncio.run(run_offline(mp)))


if __name__ == "__main__":
    main()
