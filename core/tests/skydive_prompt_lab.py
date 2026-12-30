"""Skydive planner prompt lab (docs/12): real-model prompt iteration without touching the screen.

Sends the real planner prompt (genie_core.skydive.prompt) to Genie's configured brain model (BrainLLM.stream_text,
the same call the fast lane makes) together with a *saved* screenshot and an AX element table, then checks the
streamed line commands in dry-run: are they valid grammar, do they hit the right target, is a non-computer
request declined with `fallback`? Nothing is executed and the bridge is not used, so it is safe to run while the
user is away.

    PYTHONDONTWRITEBYTECODE=1 <python> core/tests/skydive_prompt_lab.py [--shot FILE] [--trials 1] [--out FILE]

The default screenshot is the visual-check page captured on 2026-12-16 (2560x1440 pt external display,
1600x900 px, scale 1.6 pt/px, origin (-506,-1440)): yellow button "CLICK 0" (centre ~ (138,107) px),
input field "note field" (#2), blue HUD scrollY=. The AX table is built from the page layout (the real
see.ax_tree lines captured at the time give the button rect (-478,-1205 385x99)).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core.config import Config  # noqa: E402
from genie_core.brain import BrainLLM  # noqa: E402
from genie_core.skydive._freefall.commands import LineParser, Rejected  # noqa: E402
from genie_core.skydive.lane import split_glued_line  # noqa: E402
from genie_core.skydive.executor import Executor, FrameInfo  # noqa: E402
from genie_core.skydive.planner import ax_prompt_lines, parse_ax_table, shot_frame  # noqa: E402
from genie_core.skydive.prompt import system_prompt, user_text  # noqa: E402

DEFAULT_SHOT = "/tmp/muse-skydive/visual/01_scroll_down_before.jpg"
AFTER_SHOT = "/tmp/muse-skydive/visual/01_scroll_down_after.jpg"  # same page after a ~350pt scroll down

# AX lines of the visual-check page (global screen points; external display at (-506,-1440, 2560x1440)).
AX_PAGE = [
    '[el_155] AXButton "CLICK 0" (-478,-1205 385×99)',
    '[el_160] AXStaticText value="scrollY=0" (-506,-1327 2560×98)',
    '[el_162] AXTextField "note field" (-478,-1083 560×77)',
    '[el_165] AXStaticText value="typed=" (106,-1083 130×77)',
]

# The page in screenshot pixels (1600x900, origin (-506,-1440), 1.6 pt/px): button centre (from the real AX rect),
# input centre (page CSS 16,140 -> 28,245 pt below the viewport top at -1327.5). The saved screenshot predates
# the input field (it shows the button and HUD), so the input case relies on the AX table — like a real screen
# where the model must combine both.
BUTTON = (138, 178)
INPUT = (192, 247)
BTN_R = 60  # the button is 240x61 px
INPUT_R = 45  # the input is 350x48 px; the yellow button centre is only ~87 px away, so keep this tight


def near(p, q, r):
    return abs(p[0] - q[0]) <= r and abs(p[1] - q[1]) <= r


_CTL = ("batch", "begin batch", "batch begin", "end", "end batch", "batch end")


def used_batch(raw: str) -> bool:
    return any(ln.strip().lower().rstrip(":：") == "batch" for ln in raw.splitlines())


def check_reply(raw: str, frame: FrameInfo, table):
    """Parse a streamed reply like the lane does: `batch` / `end` control lines are stripped, the rest goes
    through LineParser with the AX table (+ dry-run Executor)."""
    elements = table.elements if table is not None and len(table) else None
    parser = LineParser(width=frame.width, height=frame.height, elements=elements)
    ex = Executor(None, frame=frame, dry_run=True, elements=elements)
    parsed: list = []
    for ln in raw.splitlines():
        if ln.strip().lower().rstrip(":：") in _CTL:
            continue
        got = list(parser.feed(ln + "\n"))
        if any(isinstance(p, Rejected) for p in got):
            # same recovery as the lane: a line the model glued two commands onto without a newline
            parts = split_glued_line(ln, width=frame.width, height=frame.height, elements=elements)
            if parts:
                got = [p for part in parts for p in parser.feed(part + "\n")]
        parsed.extend(got)
    parsed += list(parser.flush())
    return parsed, ex


def verdict(name: str, raw: str, frame: FrameInfo, table) -> tuple[bool, str]:
    parsed, ex = check_reply(raw, frame, table)
    lines = [getattr(p, "raw", "") for p in parsed]
    verbs = [getattr(p, "verb", "rejected") for p in parsed]
    text = raw.strip()
    if name == "click_yellow":
        for p in parsed:
            if getattr(p, "verb", "") in ("click", "double") and near((p.args["x"], p.args["y"]), BUTTON, BTN_R):
                return True, f"{p.verb} at ({p.args['x']},{p.args['y']}) on the button"
            if getattr(p, "verb", "") == "el_press" and p.args.get("element", {}).get("id") == 1:
                return True, "press #1 (the button element)"
        return False, f"no click on the button / press #1; got {lines or text[:80]!r}"
    if name == "click_report":
        # an action-then-report task: must DO the click (say/done may follow), never reply fallback
        if text.lower().startswith("fallback") or (not parsed and "fallback" in text.lower()):
            return False, "replied fallback to an action-then-report task"
        for p in parsed:
            if getattr(p, "verb", "") in ("click", "double") and near((p.args["x"], p.args["y"]), BUTTON, BTN_R):
                return True, f"{p.verb} at ({p.args['x']},{p.args['y']}) on the button"
            if getattr(p, "verb", "") == "el_press" and p.args.get("element", {}).get("id") == 1:
                return True, "press #1 (the button element)"
        return False, f"no click on the button / press #1; got {lines or text[:80]!r}"
    if name == "type_hello":
        typed = any(getattr(p, "verb", "") == "type" and "hello" in str(p.args.get("text", "")).lower() for p in parsed)
        if not used_batch(raw):
            return False, "did not use a batch block; lines=" + str(lines)
        ret = any(getattr(p, "verb", "") == "press" and "return" in [str(k).lower() for k in p.args.get("keys", [])]
                  for p in parsed)
        focused = any(getattr(p, "verb", "") in ("click", "double") and near((p.args["x"], p.args["y"]), INPUT, INPUT_R)
                      and not near((p.args["x"], p.args["y"]), BUTTON, BTN_R) for p in parsed) \
            or any(getattr(p, "verb", "") == "el_type" for p in parsed) \
            or any(getattr(p, "verb", "") == "el_press" and p.args.get("element", {}).get("id") == 2 for p in parsed)
        ok = typed and ret and focused
        return ok, f"focus={focused} type={typed} return={ret}; lines={lines}"
    if name == "scroll_down":
        for p in parsed:
            if getattr(p, "verb", "") == "scroll" and p.args.get("dy", 0) > 0:
                inside = 0 <= p.args.get("x", -1) <= frame.width and 0 <= p.args.get("y", -1) <= frame.height
                return inside, f"scroll at ({p.args.get('x')},{p.args.get('y')}) dy={p.args['dy']}" + ("" if inside else " OUTSIDE screenshot")
        return False, f"no downward scroll; got {lines or text[:80]!r}"
    if name == "new_tab":
        for p in parsed:
            if getattr(p, "verb", "") == "press" and [str(k).lower() for k in p.args.get("keys", [])] == ["cmd", "t"]:
                return True, "press cmd+t"
        return False, f"no press cmd+t; got {lines or text[:80]!r}"
    if name == "fallback":
        low = text.lower().strip(" .!。！")
        ok = low == "fallback" or (not parsed and len(text) < 400 and "fallback" in low)
        return ok, "fallback" if ok else f"answered instead of fallback: {text[:80]!r}"
    return False, f"unknown case {name}"


CASES = [
    ("click_yellow", "把页面上那个黄色的按钮点一下", "Safari", "Skydive Visual Check"),
    ("click_report", "点一下黄色按钮，然后告诉我上面写的是什么", "Safari", "Skydive Visual Check"),
    ("type_hello", "在上面的输入框里输入 hello 然后按回车", "Safari", "Skydive Visual Check"),
    ("scroll_down", "把页面往下滚一些", "Safari", "Skydive Visual Check"),
    ("new_tab", "打开一个新标签页", "Safari", "Skydive Visual Check"),
    ("fallback", "今天北京天气怎么样？", "Safari", "Skydive Visual Check"),
    ("fallback", "帮我总结一下这篇文章讲了什么", "Safari", "Skydive Visual Check"),
]


async def run_multiturn(llm, system: str, frame: FrameInfo, table, ax_lines: str | None, args,
                        task: str = "把页面往下滚一些，滚完告诉我", need_value: bool = False) -> list[dict]:
    """Two-turn simulation with the real model: turn 1 scrolls, turn 2 sees the scrolled screenshot + feedback."""
    after_path = Path(AFTER_SHOT)
    if not after_path.exists():
        return []
    import base64
    b1 = base64.b64encode(Path(args.shot).read_bytes()).decode("ascii")
    b2 = base64.b64encode(after_path.read_bytes()).decode("ascii")
    out = []
    body1 = user_text(task, frame=frame, app="Safari", title="Skydive Visual Check", ax_lines=ax_lines, turn=0)
    m1 = [{"role": "user", "content": [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b1}},
        {"type": "text", "text": body1}]}]
    t0 = time.perf_counter()
    r1 = await llm.stream_text(system, m1)
    t1 = round((time.perf_counter() - t0) * 1000, 1)
    p1, _ = check_reply(r1, frame, table)
    scrolled = any(getattr(p, "verb", "") == "scroll" and p.args.get("dy", 0) > 0 for p in p1)
    done1 = any(getattr(p, "verb", "") == "done" for p in p1)
    if need_value:
        # The task asks for a value that is only visible on the next screenshot: the model must NOT claim it yet.
        ok1 = scrolled and not done1
        why1 = "scrolls and waits for the next screenshot" if ok1 else "claimed the result before seeing the new screenshot"
    else:
        ok1 = scrolled
        why1 = "scrolls" + (" and finishes at once (single-action task)" if done1 else " and leaves the turn open")
    out.append({"case": "multi:turn1", "ok": ok1, "total_ms": t1, "raw": r1, "why": why1})
    ran = "; ".join(getattr(p, "raw", "") for p in p1)[:300]
    n_ran = sum(1 for p in p1 if getattr(p, "verb", "") in ("click", "double", "scroll", "type", "press", "open",
                                                             "move", "drag", "el_press", "el_type"))
    fb = (f"You wrote: {ran}\n{n_ran} action(s) ran; screen changed: yes. "
          f"Check the new screenshot and table, then continue or finish with done.")
    body2 = user_text(task, frame=frame, app="Safari", title="Skydive Visual Check", ax_lines=ax_lines, turn=1,
                      feedback=fb)
    m2 = [{"role": "user", "content": [{"type": "text", "text": body1}]},   # older turn: text only (images stripped)
          {"role": "assistant", "content": r1},
          {"role": "user", "content": [
              {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b2}},
              {"type": "text", "text": body2}]}]
    t0 = time.perf_counter()
    r2 = await llm.stream_text(system, m2)
    t2 = round((time.perf_counter() - t0) * 1000, 1)
    p2, _ = check_reply(r2, frame, table)
    done2 = any(getattr(p, "verb", "") == "done" for p in p2)
    scroll2 = any(getattr(p, "verb", "") == "scroll" for p in p2)
    ok2 = done2 and not scroll2 and (not need_value or "200" in r2)
    out.append({"case": "multi:turn2", "ok": ok2, "total_ms": t2, "raw": r2,
                "why": ("finishes with done" + (" and the value seen on screen (200)" if need_value and "200" in r2 else "")
                        + ", no repeated scroll") if ok2 else
                       f"expected done without another scroll" + (" and the value 200" if need_value else "") + f"; got {r2.strip()[:120]!r}"})
    return out


async def run(args) -> int:
    shot_path = Path(args.shot)
    if not shot_path.exists():
        print(f"no screenshot at {shot_path} (pass --shot; the visual-check capture is used by default)")
        return 2
    import base64
    b64 = base64.b64encode(shot_path.read_bytes()).decode("ascii")
    frame = FrameInfo(args.px_w, args.px_h, (float(args.rect[0]), float(args.rect[1])), None,
                      scale=float(args.rect[2]) / args.px_w)
    table = parse_ax_table(AX_PAGE) if not args.no_ax else None
    ax_lines = ax_prompt_lines(table, frame) if table is not None and len(table) else None
    system = system_prompt()
    cfg = Config().reload()
    llm = BrainLLM(cfg)
    print(f"prompt lab: model={cfg.model} shot={shot_path.name} frame={frame.width}x{frame.height} "
          f"scale={frame.scale:.3f} ax={'on' if ax_lines else 'off'}")
    if ax_lines:
        print("AX table sent:\n  " + ax_lines.replace("\n", "\n  "))
    results = []
    for trial in range(args.trials):
        for name, task, app, title in CASES:
            body = user_text(task, frame=frame, app=app, title=title, ax_lines=ax_lines, turn=0)
            content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}},
                       {"type": "text", "text": body}]
            t0 = time.perf_counter()
            first: dict = {"t": None}
            parts: list[str] = []

            def on_delta(c: str) -> None:
                if first["t"] is None and ("\n" in c or len("".join(parts)) + len(c) > 0):
                    first["t"] = (time.perf_counter() - t0) * 1000
                parts.append(c)

            try:
                raw = await llm.stream_text(system, [{"role": "user", "content": content}], on_delta)
            except Exception as e:  # noqa: BLE001
                raw = ""
                print(f"{name:14} ERROR {type(e).__name__}: {str(e)[:120]}")
            if not raw:
                raw = "".join(parts)
            total = (time.perf_counter() - t0) * 1000
            ok, why = verdict(name, raw, frame, table)
            results.append({"case": name, "trial": trial, "ok": ok, "why": why, "raw": raw,
                            "first_ms": round(first["t"], 1) if first["t"] is not None else None,
                            "total_ms": round(total, 1)})
            print(f"{name:14} {'PASS' if ok else 'FAIL':4} first={results[-1]['first_ms']}ms total={results[-1]['total_ms']}ms "
                  f"| {why}")
            print("   reply:", raw.strip().replace("\n", " ⏎ ")[:240])
    if not args.no_multiturn and not args.no_ax:
        mt = await run_multiturn(llm, system, frame, table, ax_lines, args)
        mt += await run_multiturn(llm, system, frame, table, ax_lines, args,
                                  task="把页面往下滚一些，然后告诉我现在 scrollY 是多少", need_value=True)
        for r in mt:
            print(f"{r['case']:14} {'PASS' if r['ok'] else 'FAIL':4} total={r['total_ms']}ms | {r['why']}")
            print("   reply:", r["raw"].strip().replace("\n", " ⏎ ")[:240])
        results.extend(mt)
    passed = sum(1 for r in results if r["ok"])
    print(f"\nprompt lab: {passed}/{len(results)} passed")
    if args.out:
        Path(args.out).write_text(json.dumps({"model": cfg.model, "results": results}, ensure_ascii=False, indent=1))
    return 0 if passed == len(results) else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shot", default=DEFAULT_SHOT)
    ap.add_argument("--rect", nargs=4, type=float, default=[-506, -1440, 2560, 1440], metavar=("X", "Y", "W", "H"))
    ap.add_argument("--px-w", type=int, default=1600)
    ap.add_argument("--px-h", type=int, default=900)
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--no-ax", action="store_true")
    ap.add_argument("--no-multiturn", action="store_true")
    ap.add_argument("--out", default="/tmp/muse-skydive/eval/prompt-lab.json")
    return asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
