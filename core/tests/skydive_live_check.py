"""Real-machine check of the Skydive fast lane against the running OpenGenie.app (docs/12).

Default: read-only (connects as the core, reads sys.status / see.frontmost, runs the lane in dry-run: zero act.*).
With --yes-live: sends a few safe, reversible instant commands through the REAL Conductor.on_request path
(the same handler the app's `user.request` event calls) → real Genie Hands → real mouse/keyboard, records
timings and before/after screenshots, checks the confirm gate and that ordinary requests still fall through
to the Brain path (a stub Brain records the task; no model is called).

    PYTHONDONTWRITEBYTECODE=1 <python> core/tests/skydive_live_check.py             # dry-run only
    PYTHONDONTWRITEBYTECODE=1 <python> core/tests/skydive_live_check.py --yes-live  # real input

Live steps (in order): open Safari → press cmd+t → scroll down → a little more → scroll up (delegate path) →
press cmd+q (must NOT run: confirm gate → Brain route) → a normal request (Brain route) → cleanup: close the
tab we opened (direct act.key cmd+w) and bring the previous app back to the front.
Evidence (report JSON + screenshots) goes to --out (default /tmp/muse-skydive).
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core.bridge import Bridge  # noqa: E402
from genie_core.conductor import Conductor  # noqa: E402
from genie_core.config import Config  # noqa: E402
from genie_core.skydive import FastLane  # noqa: E402
from genie_core.tasks import Result  # noqa: E402

ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    if not cond:
        raise SystemExit(f"✗ {what}")
    ok += 1
    print(f"✓ {what}")


class Timed:
    """Wraps the real Bridge: times every call and records what was asked."""

    def __init__(self, bridge: Bridge):
        self.b = bridge
        self.calls: list[dict] = []
        self.fired: list[str] = []

    async def call(self, method, timeout=None, **params):
        t0 = time.perf_counter()
        try:
            r = await self.b.call(method, timeout=timeout, **params)
            self.calls.append({"method": method, "params": params,
                               "ms": round((time.perf_counter() - t0) * 1000, 1), "ok": True})
            return r
        except Exception as e:  # noqa: BLE001
            self.calls.append({"method": method, "params": params,
                               "ms": round((time.perf_counter() - t0) * 1000, 1), "ok": False,
                               "error": f"{getattr(e, 'code', '')} {getattr(e, 'message', '') or e}".strip()})
            raise

    def fire(self, method, **params):
        self.fired.append(method)
        return self.b.fire(method, **params)

    def on(self, event, handler):
        return self.b.on(event, handler)

    @property
    def connected(self):
        return self.b.connected

    def acts(self) -> list[dict]:
        return [c for c in self.calls if c["method"].startswith("act.")]


class StubBrain:
    async def run(self, task, conductor, blocks):
        return Result("done", say="brain-stub")


class LiveConductor(Conductor):
    """The real Conductor, with the Brain stubbed so no model is ever called."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.brain_tasks: list[str] = []
        self.stub_brain = StubBrain()

    async def _run(self, task):
        self.brain_tasks.append(task.text)
        task.status = "done"
        task.result = Result("done", say="brain-stub")


class Front:
    def __init__(self):
        self.said: list[str] = []

    async def say(self, text):
        self.said.append(text)

    async def done(self, task, result):
        self.said.append(result.say)


def bmp_stats(jpg_a: Path, jpg_b: Path) -> dict:
    """Mean absolute pixel-byte difference of two screenshots via BMP (sips, stdlib parse)."""
    bmps = []
    for p in (jpg_a, jpg_b):
        out = p.with_suffix(".bmp")
        subprocess.run(["/usr/bin/sips", "-s", "format", "bmp", str(p), "--out", str(out)],
                       check=True, capture_output=True)
        bmps.append(out.read_bytes())
    a, b = bmps
    if len(a) != len(b):
        return {"same_size": False, "mean_abs_diff": None, "changed": True}
    if a == b:
        return {"same_size": True, "mean_abs_diff": 0.0, "changed": False}
    off = struct.unpack_from("<I", a, 10)[0]
    pa, pb = a[off:], b[off:]
    step = max(1, len(pa) // 200_000)  # sample ~200k bytes
    sa, sb = pa[::step], pb[::step]
    diff = sum(abs(x - y) for x, y in zip(sa, sb)) / len(sa)
    changed = sum(1 for x, y in zip(sa, sb) if abs(x - y) > 6) / len(sa)
    return {"same_size": True, "mean_abs_diff": round(diff, 2), "changed_fraction": round(changed, 3),
            "changed": changed > 0.005}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes-live", action="store_true", help="allow real act.* input (safe actions only)")
    ap.add_argument("--out", default="/tmp/muse-skydive")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"live": args.yes_live, "steps": [], "calls": []}
    cfg = Config().reload()
    bridge = Bridge(cfg.bridge_file)
    await bridge.connect(wait=False)
    timed = Timed(bridge)
    st = await timed.call("sys.status")
    print("sys.status:", json.dumps({k: st.get(k) for k in ("version", "ax", "screen", "hands", "locked", "ears")},
                                    ensure_ascii=False))
    report["status"] = {k: st.get(k) for k in ("version", "build", "ax", "screen", "hands", "locked")}
    check(bool(st.get("ax")) and bool(st.get("hands")), "app has Accessibility + Hands enabled")
    check(not st.get("locked"), "screen is not locked")
    fm = await timed.call("see.frontmost")
    prev_front = fm.get("app") or ""
    prev_title = (fm.get("window") or {}).get("title") or ""
    print(f"frontmost: {prev_front!r} / {prev_title!r}")
    report["frontmost_before"] = {"app": prev_front, "title": prev_title}

    async def event(text: str) -> dict:
        """Deliver a user request exactly the way the app's `user.request` event does."""
        t0 = time.perf_counter()
        for h in bridge._handlers.get("user.request", []):
            await h({"text": text})
        return {"ms": round((time.perf_counter() - t0) * 1000, 1)}

    async def resume() -> None:
        """Hands pauses when physical input arrives (Genie's preemption); a real user says 继续 → hands.resume."""
        try:
            await timed.call("hands.resume")
        except Exception as e:  # noqa: BLE001
            report.setdefault("anomalies", []).append(f"hands.resume failed: {e}")

    async def live_event(text: str) -> dict:
        """event() with one retry after a user-input halte: resume, then send again."""
        r = await event(text)
        return r

    async def snap(name: str) -> Path | None:
        if not st.get("screen"):
            return None
        r = await timed.call("see.screenshot", max_dim=480)
        p = out / f"{name}.jpg"
        p.write_bytes(base64.b64decode(r["jpeg_b64"]))
        return p

    # ------------------------------------------------------------ dry-run: read-only planning on the real status
    before_calls = len(timed.acts())
    dry = FastLane(timed, dry_run=True)
    o = await dry.try_text("scroll down")
    check(o.handled and o.status == "done" and o.steps and o.steps[0].status == "dry_run",
          "dry-run lane: 'scroll down' planned on the real frame")
    check(len(timed.acts()) == before_calls, "dry-run lane: zero act.* calls on the real bridge")
    print("  dry-run lines:", o.lines, "frame pointer:", timed.calls[-1]["params"].get("pointer", "?") if False else "")
    report["steps"].append({"step": "dry-run scroll down", "outcome": o.status, "lines": o.lines,
                            "calls": [c for c in timed.calls if c["method"] in ("sys.status", "see.frontmost")]})

    if not args.yes_live:
        report["calls"] = timed.calls
        (out / "live-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(f"\ndry-run only ({ok} checks). Re-run with --yes-live for real input.")
        await bridge.close()
        return

    # ------------------------------------------------------------ live: the real conductor path
    front = Front()
    con = LiveConductor(cfg, timed, StubBrain(), front)
    con.skydive = FastLane(timed, dry_run=False, llm=None, planner=False)
    con.attach()  # registers conductor.on_request as the bridge's `user.request` handler, like serve() does
    check(bool(bridge._handlers.get("user.request")), "conductor attached: user.request → on_request")

    def step(name: str, **kw) -> None:
        kw["step"] = name
        report["steps"].append(kw)
        print(f"• {name}: {json.dumps({k: v for k, v in kw.items() if k != 'step'}, ensure_ascii=False)[:300]}")

    async def live(text: str, *, expect: list[str], check_fn):
        """Resume Hands, send through the real event path; if Hands was halted by physical input, resume and retry once."""
        await resume()
        n0 = len(timed.acts())
        r = await event(text)
        await asyncio.sleep(0.05)
        acts = timed.acts()[n0:]
        if acts and not acts[-1]["ok"] and any(w in acts[-1].get("error", "") for w in ("halted", "interrupted")):
            report.setdefault("anomalies", []).append(f"{text}: {acts[-1]['error']} (user input during run) → resumed + retried")
            await resume()
            n0 = len(timed.acts())
            r = await event(text)
            await asyncio.sleep(0.05)
            acts = timed.acts()[n0:]
        check_fn(acts)
        return r, acts

    # 1) open Safari (real act.open)
    r, acts = await live("open Safari", expect=[], check_fn=lambda a: check(
        len(a) == 1 and a[0]["method"] == "act.open" and a[0]["ok"], "live: 'open Safari' → act.open on the real bridge"))
    fm2 = await timed.call("see.frontmost")
    check((fm2.get("app") or "") == "Safari", "live: Safari is frontmost after 'open Safari'")
    step("open Safari", request_ms=r["ms"], act_ms=acts[0]["ms"], frontmost=fm2.get("app"),
         title=(fm2.get("window") or {}).get("title"))

    p_open = await snap("01_after_open_safari")
    title0 = (fm2.get("window") or {}).get("title") or ""

    # 2) press cmd+t → new tab in Safari
    r, acts = await live("press cmd+t", expect=[], check_fn=lambda a: check(
        len(a) == 1 and a[0]["method"] == "act.key" and a[0]["params"].get("combo") == "cmd+t" and a[0]["ok"],
        "live: 'press cmd+t' → act.key cmd+t on the real bridge"))
    await asyncio.sleep(0.6)  # let the new tab draw
    fm3 = await timed.call("see.frontmost")
    title1 = (fm3.get("window") or {}).get("title") or ""
    p_tab = await snap("02_after_cmd_t")
    diff_tab = bmp_stats(p_open, p_tab) if (p_open and p_tab) else None
    step("press cmd+t", request_ms=r["ms"], act_ms=acts[0]["ms"], title_before=title0, title_after=title1,
         screen_diff=diff_tab)

    # 3) scroll down at the pointer
    r, acts = await live("scroll down", expect=[], check_fn=lambda a: check(
        len(a) == 1 and a[0]["method"] == "act.scroll" and a[0]["params"].get("dy") == -360 and a[0]["ok"],
        "live: 'scroll down' → act.scroll dy=-360 on the real bridge"))
    await asyncio.sleep(0.5)
    p_scroll = await snap("03_after_scroll_down")
    diff_scroll = bmp_stats(p_tab, p_scroll) if (p_tab and p_scroll) else None
    step("scroll down", request_ms=r["ms"], act_ms=acts[0]["ms"], args=acts[0]["params"], screen_diff=diff_scroll)

    # 4) a little more → half scroll again
    r, acts = await live("a little more", expect=[], check_fn=lambda a: check(
        len(a) == 1 and a[0]["method"] == "act.scroll" and a[0]["params"].get("dy") == -180 and a[0]["ok"],
        "live: 'a little more' → act.scroll dy=-180"))
    step("a little more", request_ms=r["ms"], act_ms=acts[0]["ms"], args=acts[0]["params"])

    # 5) the O5 delegate path: delegate("scroll up")
    await resume()
    n0 = len(timed.acts())
    t0 = time.perf_counter()
    res = await con.delegate("scroll up")
    dms = round((time.perf_counter() - t0) * 1000, 1)
    acts = timed.acts()[n0:]
    if acts and not acts[-1]["ok"] and any(w in acts[-1].get("error", "") for w in ("halted", "interrupted")):
        report.setdefault("anomalies", []).append("delegate scroll up: user input during run → resumed + retried")
        await resume()
        n0 = len(timed.acts())
        t0 = time.perf_counter()
        res = await con.delegate("scroll up")
        dms = round((time.perf_counter() - t0) * 1000, 1)
        acts = timed.acts()[n0:]
    check(len(acts) == 1 and acts[0]["method"] == "act.scroll" and acts[0]["params"].get("dy") == 360
          and acts[0]["ok"] and res.status == "done",
          "live: delegate('scroll up') (O5 path) → act.scroll dy=360")
    step("delegate scroll up", total_ms=dms, act_ms=acts[0]["ms"], say=res.say)

    # 6) a confirm-listed command must NOT run: falls through to the Brain route
    n0 = len(timed.acts())
    brain_n = len(con.brain_tasks)
    await event("press cmd+q")
    await asyncio.sleep(0.15)
    acts = timed.acts()[n0:]
    check(acts == [], "live: 'press cmd+q' made ZERO bridge calls (confirm gate)")
    check(con.brain_tasks[brain_n:] == ["press cmd+q"], "live: 'press cmd+q' fell through to the Brain route")
    fm4 = await timed.call("see.frontmost")
    check((fm4.get("app") or "") == "Safari", "live: Safari is still running/frontmost (cmd+q was not pressed)")
    step("press cmd+q (confirm gate)", acts=len(acts), brain_tasks=con.brain_tasks[brain_n:], frontmost=fm4.get("app"))

    # 7) a normal request falls through to the Brain route
    n0 = len(timed.acts())
    brain_n = len(con.brain_tasks)
    r = await event("帮我整理一下桌面上的文件")
    await asyncio.sleep(0.15)
    acts = timed.acts()[n0:]
    check(acts == [] and con.brain_tasks[brain_n:] == ["帮我整理一下桌面上的文件"],
          "live: a normal request fell through to the Brain route with no fast-lane action")
    step("normal request → Brain route", request_ms=r["ms"], acts=len(acts), brain_tasks=con.brain_tasks[brain_n:])

    # 8) cleanup we chose ourselves: close the Safari tab we opened (direct bridge call, not the lane) and
    #    bring the previous app back to the front.
    n0 = len(timed.acts())
    try:
        await timed.call("act.key", combo="cmd+w")
        await asyncio.sleep(0.3)
    except Exception as e:  # noqa: BLE001
        print("  cleanup cmd+w failed:", e)
    if prev_front and prev_front != "Safari":
        try:
            await timed.call("act.open", app=prev_front)
        except Exception as e:  # noqa: BLE001
            print("  cleanup restore focus failed:", e)
    fm5 = await timed.call("see.frontmost")
    step("cleanup (cmd+w + restore front app)", frontmost=fm5.get("app"),
         calls=[{"method": c["method"], "ok": c["ok"], "ms": c["ms"]} for c in timed.acts()[n0:]])

    report["calls"] = timed.calls
    report["frontmost_after"] = fm5.get("app")
    (out / "live-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"\nall {ok} live checks passed; report: {out / 'live-report.json'}")
    print("timings (ms):", [(c["method"], c["ms"]) for c in timed.acts()])
    await bridge.close()


if __name__ == "__main__":
    asyncio.run(main())
