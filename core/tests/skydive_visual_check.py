"""Real-machine VISUAL check of the Skydive fast lane (docs/12): screen capture + controlled test page.

Needs OpenGenie.app running with Screen Recording granted (the app captures with ScreenCaptureKit; the bridge
answers `sys.status` with `screen: true`). Launch it with `open --env OPENGENIE_NO_CORE=1 -a /Applications/OpenGenie.app`
so the permission belongs to the app bundle, then run this with --yes-live.

It serves `skydive_visual_page.html` on 127.0.0.1, opens it in Safari through the real Conductor.on_request path,
and measures everything relative to the page's own window (so it works whatever display the window is on):
  - screen capture works: `see.screenshot` of the desktop decodes to real content (luminance mean/std, not black)
  - scroll direction & amount: the page's `scrollY=` HUD (AX) before/after 向下滚动 / 多来一点 / 向上滚动 /
    向下滚动 with scroll_scale=0.7; before/after screenshots of the page window are compared by the vertical
    gradient-band shift (points scrolled = shift px / screenshot scale)
  - move accuracy: `move X Y` to the window centre and to the button centre, then `see.pointer`
  - click accuracy: `see.element_at` at the button centre is the button; instant 点击 → button counter 0 → 1;
    双击 → counter → 3
  - latencies for every act.* call; screenshots + report JSON saved under --out

    PYTHONDONTWRITEBYTECODE=1 <python> core/tests/skydive_visual_check.py --yes-live
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import functools
import http.server
import json
import re
import struct
import subprocess
import sys
import threading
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
                               "error": f"{getattr(e, 'code', '')} {getattr(e, 'message', '') or e}".strip()})
            raise

    def fire(self, method, **params):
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


# ------------------------------------------------------------------ images (sips -> BMP, stdlib parse)
def jpg_to_bmp(jpg: Path) -> bytes:
    out = jpg.with_suffix(".bmp")
    subprocess.run(["/usr/bin/sips", "-s", "format", "bmp", str(jpg), "--out", str(out)], check=True, capture_output=True)
    return out.read_bytes()


def bmp_pixels(bmp: bytes) -> dict:
    """BMP header fields for a 24/32-bit BMP; height is the absolute row count, `top_down` when stored top-down."""
    off = struct.unpack_from("<I", bmp, 10)[0]
    w, h = struct.unpack_from("<ii", bmp, 18)
    bpp = struct.unpack_from("<H", bmp, 28)[0]
    top_down = h < 0  # sips writes top-down BMPs (negative height)
    h = abs(h)
    bpc = bpp // 8
    stride = (w * bpc + 3) // 4 * 4
    return {"w": w, "h": h, "bpc": bpc, "stride": stride, "off": off, "top_down": top_down, "data": bmp[off:]}


def _row_base(m: dict, y: int) -> int:
    row = y if m["top_down"] else (m["h"] - 1 - y)
    return row * m["stride"]


def bmp_luma_stats(jpg: Path) -> dict:
    m = bmp_pixels(jpg_to_bmp(jpg))
    w, h, bpc, data = m["w"], m["h"], m["bpc"], m["data"]
    ys = list(range(0, h, max(1, h // 300)))
    xs = list(range(0, w, max(1, w // 200)))
    vals = []
    for y in ys:
        row = _row_base(m, y)
        for x in xs:
            p = row + x * bpc
            vals.append(0.114 * data[p] + 0.587 * data[p + 1] + 0.299 * data[p + 2])
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / len(vals)
    return {"w": w, "h": h, "mean": round(mean, 1), "std": round(var ** 0.5, 1)}


def row_profile(jpg: Path, top_px: int = 0) -> list[float]:
    """Per-row mean luminance below `top_px` (skips the browser toolbar and the page's fixed HUD/button)."""
    m = bmp_pixels(jpg_to_bmp(jpg))
    w, h, bpc, data = m["w"], m["h"], m["bpc"], m["data"]
    top = max(0, min(h - 1, int(top_px)))
    xs = list(range(0, w, max(1, w // 120)))
    prof = []
    for y in range(top, h):
        row = _row_base(m, y)
        s = 0.0
        for x in xs:
            p = row + x * bpc
            s += 0.114 * data[p] + 0.587 * data[p + 1] + 0.299 * data[p + 2]
        prof.append(s / len(xs))
    return prof


def vertical_shift(prof_a: list[float], prof_b: list[float], max_shift: int = 600) -> tuple[int, float]:
    """Shift s (screenshot px) with b[y] ≈ a[y + s]: the content moved UP by s when s > 0."""
    n = min(len(prof_a), len(prof_b))
    best, best_err = 0, None
    for s in range(-max_shift, max_shift + 1):
        err, cnt = 0.0, 0
        for y in range(max(0, -s), min(n, n - s), 2):
            err += abs(prof_b[y] - prof_a[y + s])
            cnt += 1
        if cnt:
            err /= cnt
            if best_err is None or err < best_err:
                best, best_err = s, err
    return best, round(best_err or 0.0, 2)


def parse_ax(lines: list[str]) -> dict:
    out = {"scrollY": None, "click": None, "button": None}
    for ln in lines:
        m = re.search(r"scrollY=(\d+)", ln)
        if m:
            out["scrollY"] = int(m.group(1))
        m = re.search(r"CLICK (\d+)", ln)
        if m:
            out["click"] = int(m.group(1))
            if "AXButton" in ln:
                mr = re.search(r"\((-?\d+),(-?\d+) (\d+)×(\d+)\)", ln)
                if mr:
                    x, y, w, h = map(int, mr.groups())
                    out["button"] = {"x": x, "y": y, "w": w, "h": h, "cx": x + w // 2, "cy": y + h // 2}
    return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes-live", action="store_true", help="allow real act.* input (test page only)")
    ap.add_argument("--out", default="/tmp/muse-skydive/visual")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    page = ROOT / "core/tests/skydive_visual_page.html"
    (out / "visual.html").write_bytes(page.read_bytes())
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(out))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    cfg = Config().reload()
    bridge = Bridge(cfg.bridge_file)
    await bridge.connect(wait=False)
    timed = Timed(bridge)
    report: dict = {"steps": [], "calls": []}
    st = await timed.call("sys.status")
    report["status"] = {k: st.get(k) for k in ("version", "ax", "screen", "hands", "locked", "displays", "pointer")}
    print("sys.status:", {k: st.get(k) for k in ("version", "ax", "screen", "hands", "locked")})
    print("displays:", st.get("displays"))
    if not st.get("screen"):
        print("screen permission is FALSE for this launch: start the app through LaunchServices "
              "(`open --env OPENGENIE_NO_CORE=1 -a /Applications/OpenGenie.app`); grant Screen Recording to OpenGenie "
              "in System Settings > Privacy & Security > Screen Recording.")
        srv.shutdown()
        await bridge.close()
        raise SystemExit(2)
    check(bool(st.get("ax")) and bool(st.get("hands")), "app has Accessibility + Hands enabled, Screen Recording granted")
    if not args.yes_live:
        srv.shutdown()
        await bridge.close()
        raise SystemExit("dry check only: pass --yes-live to run the test page")

    win: dict = {"id": None, "frame": None}

    async def event(text: str) -> dict:
        t0 = time.perf_counter()
        for h in bridge._handlers.get("user.request", []):
            await h({"text": text})
        return {"ms": round((time.perf_counter() - t0) * 1000, 1)}

    async def ax() -> dict:
        r = await timed.call("see.ax_tree", target={"win": win["id"]}, max=400)
        return parse_ax(r.get("lines") or [])

    async def snap(name: str, target=None, max_dim: int = 1600) -> tuple[Path, dict]:
        if target:
            r = await timed.call("see.screenshot", target=target, max_dim=max_dim)
        else:
            r = await timed.call("see.screenshot", max_dim=max_dim)
        p = out / f"{name}.jpg"
        p.write_bytes(base64.b64decode(r["jpeg_b64"]))
        rect, px = r.get("rect", [0, 0, 0, 0]), r.get("pixels", [0, 0])
        return p, {"rect": rect, "pixels": px, "scale": round(px[1] / max(rect[3], 1), 3)}

    async def find_page_window() -> dict | None:
        wins = (await timed.call("see.windows")).get("windows") or []
        for w in wins:
            if (w.get("title") or "") == "Skydive Visual Check":
                return w
        return None

    async def resume():
        try:
            await timed.call("hands.resume")
        except Exception:  # noqa: BLE001
            pass

    async def wait_idle(need: float = 2.0, timeout: float = 15.0) -> None:
        """Wait for a calm moment (no physical input for `need` s) so Hands is not preempted mid-action."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            st2 = await timed.call("sys.status")
            if float(st2.get("idle") or 0.0) >= need:
                return
            await asyncio.sleep(0.4)

    def last_error(calls: list[dict]) -> str:
        for c in reversed(calls):
            if not c["ok"]:
                return c.get("error", "")
        return ""

    def interrupted(err: str) -> bool:
        return "interrupted" in err or "halted" in err

    # ------------------------------------------------------------ 1) capture sanity: real content, not black
    p0, m0 = await snap("00_desktop")
    stats = bmp_luma_stats(p0)
    print(f"desktop screenshot: {m0['pixels']} px, rect {m0['rect']}, luma mean={stats['mean']} std={stats['std']}")
    check(stats["std"] > 8 and 2 < stats["mean"] < 253, "screen capture returns real content (not black/blank)")
    report["capture"] = {"file": str(p0), "meta": m0, "luma": stats}

    # ------------------------------------------------------------ 2) real conductor path, open the test page
    con = LiveConductor(cfg, timed, StubBrain(), Front())
    con.skydive = FastLane(timed, dry_run=False, llm=None, planner=False)
    con.attach()
    fm = await timed.call("see.frontmost")
    prev_front = fm.get("app") or ""
    await resume()
    n0 = len(timed.acts())
    await event("打开 Safari")
    acts = timed.acts()[n0:]
    check(acts and acts[-1]["method"] == "act.open" and acts[-1]["ok"], "打开 Safari → act.open on the real bridge")
    url = f"http://127.0.0.1:{port}/visual.html"
    await resume()
    n0 = len(timed.acts())
    await event(f"打开 {url}")
    acts = timed.acts()[n0:]
    check(len(acts) == 1 and acts[0]["method"] == "act.open" and acts[0]["ok"],
          "打开 <http://127.0.0.1/…/visual.html> → act.open url")
    pw = None
    a = None
    for _ in range(40):
        await asyncio.sleep(0.25)
        pw = await find_page_window()
        if pw:
            win["id"], win["frame"] = pw["win"], pw["frame"]
            a = await ax()
            if a.get("scrollY") is not None and a.get("button"):
                break
    check(pw is not None and a is not None and a.get("scrollY") == 0 and a.get("button") is not None,
          f"test page loaded in window {win['id']} {win['frame']}: AX shows scrollY=0 and the CLICK button")
    report["page"] = {"url": url, "window": win["id"], "frame": win["frame"], "ax": a}
    print("page window:", win["id"], win["frame"], "ax:", a)
    # The lane's frame is the display under the pointer. If the test window is on another display, move the
    # pointer onto the window's display first (global point via a raw act.move); then the lane frame is that
    # display and frame-relative line coordinates address the page. The pointer is restored in cleanup.
    orig_pointer = list(st.get("pointer") or [0, 0])
    wf0, wf1, wfw, wfh = win["frame"]
    ptr = st.get("pointer") or [0, 0]
    target_disp = next((d for d in st.get("displays", [])
                        if d["frame"][0] <= ptr[0] <= d["frame"][0] + d["frame"][2]
                        and d["frame"][1] <= ptr[1] <= d["frame"][1] + d["frame"][3]), None)
    df = target_disp["frame"] if target_disp else [0, 0, 1512, 982]
    on_pointer_display = df[0] <= wf0 <= df[0] + df[2] and df[1] <= wf1 <= df[1] + df[3]
    if not on_pointer_display:
        mid = [int(wf0 + wfw * 0.5), int(wf1 + wfh * 0.62)]
        await resume()
        await timed.call("act.move", target={"point": mid})
        await asyncio.sleep(0.4)
        report["pointer_moved_to_window_display"] = mid
        print("pointer moved onto the test window's display:", mid, "(was", [round(x, 1) for x in ptr], ")")
    wf = win["frame"]

    def crop_top(btn: dict, scale: float) -> int:
        # below the browser toolbar and the fixed blue HUD + yellow button (relative to the window top)
        return int(((btn["y"] + btn["h"] + 28) - wf[1]) * scale)

    async def move_to(gx: int, gy: int):
        """Move the pointer to GLOBAL screen point (gx, gy): line coordinates are frame pixels, so subtract the
        frame origin of the display under the pointer first (Executor adds it back)."""
        for attempt in range(1, 5):
            await wait_idle()
            await resume()
            fr = await con.skydive.frame()
            fx, fy = round(gx - fr.origin[0]), round(gy - fr.origin[1])
            n0 = len(timed.acts())
            out = await con.skydive.run_lines([f"move {fx} {fy}"], frame=fr)
            acts = timed.acts()[n0:]
            err = last_error(acts) or (out.steps[-1].detail if out.steps else "")
            if interrupted(err) and attempt < 4:
                report.setdefault("anomalies", []).append(f"move {gx},{gy}: {err} (physical input) → retry")
                continue
            return out, acts
        return out, acts

    # pointer into the page (window centre) so scroll lands on the web content
    cx, cy = int(wf[0] + wf[2] * 0.5), int(wf[1] + wf[3] * 0.62)
    out_move, acts = await move_to(cx, cy)
    pt = (await timed.call("see.pointer")).get("point") or [0, 0]
    md = (round(pt[0] - cx, 1), round(pt[1] - cy, 1))
    check(out_move.handled and acts and acts[-1]["method"] == "act.move" and acts[-1]["ok"]
          and abs(md[0]) <= 3 and abs(md[1]) <= 3,
          f"move {cx} {cy} → pointer at {pt} (error {md} pt)")
    report["move"] = {"target": [cx, cy], "pointer": pt, "error": md, "act_ms": acts[-1]["ms"]}
    print(f"• move {cx},{cy}: pointer {pt} error {md} pt, act {acts[-1]['ms']} ms")

    # ------------------------------------------------------------ 3) scroll direction & amount, with screenshots
    async def scroll_step(name: str, text: str, asked: int, lane: FastLane | None = None, shot: str | None = None):
        """asked = the scroll amount in points the command line asks for (freefall dy, positive = down)."""
        for attempt in range(1, 5):
            await wait_idle()
            await resume()
            pt_now = (await timed.call("see.pointer")).get("point") or [0, 0]
            if not (wf[0] <= pt_now[0] <= wf[0] + wf[2] and wf[1] <= pt_now[1] <= wf[1] + wf[3]):
                await move_to(cx, cy)  # scroll lands at the pointer: keep it inside our test window
            before = await ax()
            bshot = None
            if shot:
                bshot, _ = await snap(f"{shot}_before", target={"win": win["id"]})
            n0 = len(timed.acts())
            t0 = time.perf_counter()
            if lane is not None:
                out = await lane.try_text(text)
                check(out.handled, f"scroll step '{text}' handled by the fast lane")
            else:
                await event(text)
            req_ms = round((time.perf_counter() - t0) * 1000, 1)
            await asyncio.sleep(1.2)
            acts = timed.acts()[n0:]
            err = last_error(acts)
            if interrupted(err) and attempt < 4:
                report.setdefault("anomalies", []).append(f"scroll '{text}': {err} (physical input) → retry")
                continue
            break
        after = await ax()
        act = next((c for c in acts if c["method"] == "act.scroll"), None)
        dy = (after["scrollY"] or 0) - (before["scrollY"] or 0)
        rec = {"step": text, "asked_points": asked, "scrollY_before": before["scrollY"], "scrollY_after": after["scrollY"],
               "scrollY_delta": dy, "act_ms": act["ms"] if act else None, "request_ms": req_ms}
        if shot:
            ashot, meta = await snap(f"{shot}_after", target={"win": win["id"]})
            sc = meta["scale"]
            bt = (await ax()).get("button") or a["button"]
            top_px = crop_top(bt, sc)
            shift, err2 = vertical_shift(row_profile(bshot, top_px), row_profile(ashot, top_px))
            rec.update({"shot_shift_px": shift, "shot_scale": sc, "shifted_points": round(shift / sc, 1),
                        "profile_err": err2, "screenshot_before": str(bshot), "screenshot_after": str(ashot)})
        return rec

    s1 = await scroll_step("scroll_down", "向下滚动", 360, shot="01_scroll_down")
    print("• 向下滚动:", {k: s1.get(k) for k in ("scrollY_delta", "shifted_points", "act_ms", "request_ms")})
    check(s1["scrollY_delta"] > 0, "向下滚动 increases scrollY (page scrolls down)")
    check(s1["shot_shift_px"] > 0 and abs(s1["shifted_points"] - 360) <= 360 * 0.2,
          f"before/after screenshots: content shifted up {s1['shot_shift_px']} px = {s1['shifted_points']} pt "
          f"(asked 360 pt)")

    s2 = await scroll_step("little_more", "多来一点", 180, shot="02_little_more")
    print("• 多来一点:", {k: s2.get(k) for k in ("scrollY_delta", "shifted_points", "act_ms")})
    check(s2["scrollY_delta"] > 0 and s2["shot_shift_px"] > 0
          and abs(s2["shifted_points"] - 180) <= 180 * 0.25,
          f"多来一点 repeats about half: shifted {s2['shifted_points']} pt (asked 180 pt)")

    s3 = await scroll_step("scroll_up", "向上滚动", -360, shot="03_scroll_up")
    print("• 向上滚动:", {k: s3.get(k) for k in ("scrollY_delta", "shifted_points", "act_ms")})
    check(s3["scrollY_delta"] < 0 and s3["shot_shift_px"] < 0
          and abs(s3["shifted_points"] + 360) <= 360 * 0.2,
          f"向上滚动 scrolls up: shifted {s3['shifted_points']} pt (asked -360 pt)")

    lane_tuned = FastLane(timed, dry_run=False, scroll_scale=0.7)
    s4 = await scroll_step("scroll_down_scale_0.7", "向下滚动", 252, lane=lane_tuned, shot="04_scale_07")
    s4["scroll_scale"] = 0.7
    print("• 向下滚动 (scroll_scale=0.7):", {k: s4.get(k) for k in ("scrollY_delta", "shifted_points", "act_ms")})
    check(s4["shot_shift_px"] > 0 and abs(s4["shifted_points"] - 252) <= 252 * 0.2,
          f"scroll_scale=0.7 scrolls {s4['shifted_points']} pt (asked 252 pt = 70% of 360)")

    # ------------------------------------------------------------ 4) click / move accuracy on the button
    bt = (await ax())["button"]
    bx, by = bt["cx"], bt["cy"]
    out_m2, acts_m2 = await move_to(bx, by)
    pt2 = (await timed.call("see.pointer")).get("point") or [0, 0]
    e2 = (round(pt2[0] - bx, 1), round(pt2[1] - by, 1))
    check(out_m2.handled and abs(e2[0]) <= 3 and abs(e2[1]) <= 3,
          f"move to button centre ({bx},{by}) → pointer {pt2} (error {e2} pt)")
    el = await timed.call("see.element_at", point=[bx, by])
    label = f"{el.get('role', '')} {el.get('label', '')} {el.get('value', '')}".strip()
    check("CLICK 0" in label, f"see.element_at at the button centre is the button: {label}")

    async def click_event(text: str, want: int, gx: int, gy: int):
        for attempt in range(1, 5):
            await wait_idle()
            await resume()
            pt_now = (await timed.call("see.pointer")).get("point") or [0, 0]
            if abs(pt_now[0] - gx) > 3 or abs(pt_now[1] - gy) > 3:
                await move_to(gx, gy)  # instant 点击 clicks at the pointer: keep it on the button
            n0 = len(timed.acts())
            t0 = time.perf_counter()
            await event(text)
            req = round((time.perf_counter() - t0) * 1000, 1)
            await asyncio.sleep(0.5)
            st_after = await ax()
            acts = timed.acts()[n0:]
            err = last_error(acts)
            if st_after.get("click") != want and interrupted(err) and attempt < 4:
                report.setdefault("anomalies", []).append(f"'{text}': {err} (physical input) → retry")
                continue
            return st_after, acts, req
        return st_after, acts, req

    after_click, acts, req_click = await click_event("点击", 1, bx, by)
    click_act = next((c for c in acts if c["method"] == "act.click"), None)
    check(after_click.get("click") == 1 and click_act and click_act["ok"],
          f"点击 at the pointer hit the button: CLICK 0 → CLICK {after_click.get('click')}")
    p_click, _ = await snap("05_after_click", target={"win": win["id"]})
    report["click"] = {"button": bt, "pointer": pt2, "error": e2, "element_at": label,
                       "count_after": after_click.get("click"), "act_ms": click_act["ms"] if click_act else None,
                       "request_ms": req_click, "screenshot": str(p_click)}
    print(f"• 点击: CLICK 0 → {after_click.get('click')}, act {click_act['ms']} ms, request {req_click} ms")

    after_dbl, acts, req_dbl = await click_event("双击", 3, bx, by)
    dbl = next((c for c in acts if c["method"] == "act.click"), None)
    check(after_dbl.get("click") == 3 and dbl and dbl["ok"],
          f"双击 hit the button twice: CLICK 1 → CLICK {after_dbl.get('click')}")
    report["double_click"] = {"count_after": after_dbl.get("click"), "act_ms": dbl["ms"] if dbl else None,
                              "request_ms": req_dbl}
    print(f"• 双击: CLICK 1 → {after_dbl.get('click')}, act {dbl['ms']} ms")

    report["scroll_steps"] = [s1, s2, s3, s4]
    report["calls"] = timed.calls

    # ------------------------------------------------------------ cleanup: close our test tabs, restore the front app and pointer
    try:
        await resume()
        for _ in range(6):
            pw2 = await find_page_window()
            if not pw2:
                break
            await timed.call("act.key", combo="cmd+w")
            await asyncio.sleep(0.4)
    except Exception as e:  # noqa: BLE001
        print("cleanup cmd+w failed:", e)
    if prev_front and prev_front != "Safari":
        try:
            await timed.call("act.open", app=prev_front)
        except Exception as e:  # noqa: BLE001
            print("cleanup restore front app failed:", e)
    try:
        await timed.call("act.move", target={"point": [int(orig_pointer[0]), int(orig_pointer[1])]})
    except Exception as e:  # noqa: BLE001
        print("cleanup restore pointer failed:", e)
    (out / "visual-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    srv.shutdown()
    await bridge.close()
    print(f"\nall {ok} visual checks passed; report: {out / 'visual-report.json'}")


if __name__ == "__main__":
    asyncio.run(main())
