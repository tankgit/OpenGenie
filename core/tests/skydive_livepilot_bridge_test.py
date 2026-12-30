"""Coverage for the bridge-backed LivePilot observer/executor.

The core process has no TCC permissions (AX / Screen Recording live in OpenGenie.app), so the planner
must observe and act through the bridge: `see.ax_elements` → candidates/lines, `see.screenshot` →
Observation.screenshot, `act.*` → actions. These tests drive `ax_dump_from_bridge`, `BridgeObserver`
and `BridgeExecutor` with a fake bridge and assert the exact bridge calls and planner-visible output.
"""
from __future__ import annotations

import asyncio
import base64
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.skydive.livepilot_backend.bridge_io import (  # noqa: E402
    BridgeExecutor,
    BridgeObserver,
    ax_dump_from_bridge,
)


class BridgeError(Exception):
    def __init__(self, code: str, message: str = ""):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class FakeBridge:
    def __init__(self, handlers=None, *, fail=None):
        self.calls: list[tuple[str, dict]] = []
        self.handlers = handlers or {}
        self.fail = fail or {}

    async def call(self, method, timeout=None, **params):
        self.calls.append((method, params))
        if method in self.fail:
            raise self.fail[method]
        h = self.handlers.get(method)
        if h is None:
            raise BridgeError("unknown", f"no fake for {method}")
        return h(params) if callable(h) else h

    def fire(self, *a, **k):
        pass


def _node(role, **kw):
    d = {"role": role}
    d.update(kw)
    return d


def sample_dump():
    focused_nodes = [
        _node("AXWindow", title="Documents", frame=[100, 80, 800, 600], kids=[
            _node("AXButton", title="OK", el="el_ok", frame=[120, 100, 60, 24]),
            _node("AXCheckBox", title="Remember me", value=1, el="el_chk", frame=[120, 140, 20, 20]),
            _node("AXTextField", ph="Search", value="", el="el_search", frame=[120, 180, 200, 24]),
            _node("AXStaticText", value="Hello", el="el_t1", frame=[120, 220, 40, 16]),
            _node("AXStaticText", value="A long paragraph " * 10, el="el_t2", frame=[120, 260, 400, 60]),
            _node("AXSlider", ident="Volume", value=24, vmin=0, vmax=100, el="el_slider", frame=[120, 340, 120, 20]),
            _node("AXRow", el="el_row", frame=[120, 380, 300, 20], kids=[
                _node("AXTextField", value="file.txt", el="el_rowtxt", frame=[140, 380, 120, 20]),
            ]),
            _node("AXRow", el="el_row2", frame=[120, 420, 300, 20], kids=[
                _node("AXStaticText", value="Folder", el="el_folder", frame=[140, 420, 80, 20]),
                _node("AXDisclosureTriangle", el="el_disc", frame=[122, 422, 14, 14]),
            ]),
            _node("AXButton", title="Offscreen", el="el_off", frame=[2000, 2000, 60, 24]),
        ]),
    ]
    aux_nodes = [
        _node("AXWindow", title="View Options", kids=[
            _node("AXButton", title="Apply", el="el_apply", frame=[520, 200, 60, 24]),
        ]),
    ]
    return {
        "app": "Finder", "bundle": "com.apple.finder", "pid": 321, "ax": True,
        "window_title": "Documents",
        "windows": [
            {"aux": True, "secondary": False, "prefix": "[浮动窗口「View Options」] ", "title": "View Options",
             "frame": [500, 180, 300, 200], "nodes": aux_nodes},
            {"aux": False, "secondary": False, "prefix": "", "title": "Documents",
             "frame": [100, 80, 800, 600], "nodes": focused_nodes},
        ],
        "menus": [
            {"el": "el_m1", "role": "AXMenuItem", "title": "Copy", "desc": "", "frame": [300, 40, 80, 20],
             "enabled": True, "menu_path": ["Edit", "Copy"]},
        ],
    }


def dump_from_bridge_formats_candidates():
    d = ax_dump_from_bridge(sample_dump(), max_elements=160)
    lines = d["lines"]
    assert d["window_title"] == "Documents", d["window_title"]
    assert d["window_frame"] == (100.0, 80.0, 800.0, 600.0), d.get("window_frame")
    # menus come first with their path, then aux-window controls, then main-window controls, then text
    assert lines[0].startswith('#1 AXMenuItem "Copy"'), lines[0]
    assert "（菜单: Edit > Copy）" in lines[0], lines[0]
    assert d["elements"][1].el == "el_m1"
    assert lines[1].startswith('#2 [浮动窗口「View Options」] AXButton "Apply"'), lines[1]
    assert d["elements"][2].el == "el_apply"
    body = "\n".join(lines)
    assert 'AXCheckBox "Remember me" [已勾选]' in body, body
    assert 'AXTextField "Search" 提示="Search"' in body, body
    assert 'AXSlider "Volume" 值=24（范围 0–100）' in body, body
    assert 'AXRow "file.txt"' in body, body
    assert 'AXDisclosureTriangle "Folder 展开/收起"' in body, body
    assert 'text "Hello" @120,220,40,16' in body, body
    assert 'text "A long paragraph' in body and 'A long paragraph' in body, body
    assert "Offscreen" not in body, "off-window element must be dropped"
    # every chosen element carries its bridge handle; ids are 1..N
    assert sorted(d["elements"]) == list(range(1, len(lines) + 1))
    for el in d["elements"].values():
        assert isinstance(el.el, str) and el.el.startswith("el_"), el
    assert d["interactive_n"] >= 5, d
    assert d["truncated"] is False
    assert d["self_drawn"] is False
    assert d["aux_windows"] and d["aux_windows"][0]["title"] == "View Options"

    # max_elements truncates and reports it
    small = ax_dump_from_bridge(sample_dump(), max_elements=3)
    assert len(small["lines"]) == 3 and small["truncated"] is True, small
    assert small["total"] > 3

    # error / no-window dumps stay well-formed
    err = ax_dump_from_bridge({"error": "no front app", "windows": []})
    assert err["error"] == "no front app" and err["lines"] == [] and err["elements"] == {}
    nw = ax_dump_from_bridge({"no_window": True, "windows": [], "window_title": ""})
    assert nw.get("win_err") is not None


def _observer_bridge(*, screenshot=True, ax=True, front_pid=321, front_app="Finder", ax_dump=None):
    jpeg = b"\xff\xd8\xff\xe0fakejpeg"
    handlers = {
        "sys.status": {"ax": ax, "screen": screenshot, "hands": True, "locked": False,
                       "displays": [{"frame": [0, 0, 1440, 900], "visible": [0, 25, 1440, 875], "scale": 2.0}],
                       "pointer": [10, 20], "idle": 0.0},
        "see.frontmost": {"app": front_app, "bundle": "com.apple.finder", "pid": front_pid,
                          "window": {"win": 7, "pid": front_pid, "app": front_app, "title": "Documents",
                                     "frame": [100, 80, 800, 600]},
                          "focused": {"el": "el_search", "role": "AXTextField", "subrole": "",
                                      "value": "abc", "value_len": 3, "title": "Search", "desc": "",
                                      "selected_text": "ab", "range": [0, 2], "label": "Search"}},
        "see.ax_elements": ax_dump if ax_dump is not None else sample_dump(),
        "see.windows": {"windows": [
            {"win": 7, "pid": 321, "app": "Finder", "title": "Documents", "frame": [100, 80, 800, 600]},
            {"win": 8, "pid": 321, "app": "Finder", "title": "Downloads", "frame": [0, 0, 400, 300]},
        ], "pointer": [10, 20]},
        "see.screenshot": {"jpeg_b64": base64.b64encode(jpeg).decode(), "rect": [0, 0, 1440, 900],
                           "pixels": [1440, 900]},
    }
    return FakeBridge(handlers), jpeg


async def observer_observe_uses_bridge():
    bridge, jpeg = _observer_bridge()
    cfg = SimpleNamespace(screenshot="always", image_min_elements=8, ax_max_elements=160, jpeg_quality=70)
    obs_obj = BridgeObserver(cfg, bridge)
    obs = await obs_obj.observe()
    methods = [m for m, _ in bridge.calls]
    for need in ("sys.status", "see.frontmost", "see.ax_elements", "see.windows", "see.screenshot"):
        assert need in methods, (need, methods)
    shot_call = next(p for m, p in bridge.calls if m == "see.screenshot")
    assert shot_call["target"] == {"rect": [0, 0, 1440, 900]}, shot_call
    assert shot_call["skydive_hide_cursor"] is True
    assert obs_obj.screen_w == 1440 and obs_obj.screen_h == 900
    assert obs.app_name == "Finder" and obs.pid == 321 and obs.window_title == "Documents"
    assert obs.trusted is True
    assert obs.n_elements == len(obs.elements) > 0
    assert obs.screenshot == jpeg and obs.shot_w == 1440 and obs.shot_h == 900
    assert obs.image_reason == "always"
    assert "AXButton \"OK\"" in obs.ax_text
    assert "当前选区" in obs.focused_text and "ab" in obs.focused_text, obs.focused_text
    assert obs.desktop_summary and "Finder ×2" in obs.desktop_summary, obs.desktop_summary
    assert obs.ax_sig and obs.sig and obs.ax_sig != obs.sig
    assert obs.pointer == (10.0, 20.0)
    # recent() serves the same observation briefly, invalidate() clears it
    assert obs_obj.recent(max_age=5) is obs
    obs_obj.invalidate()
    assert obs_obj.recent(max_age=5) is None

    # screenshot off: no capture call, reason "off"
    bridge2, _ = _observer_bridge()
    cfg_off = SimpleNamespace(screenshot="off", image_min_elements=8, ax_max_elements=160, jpeg_quality=70)
    obs2 = await BridgeObserver(cfg_off, bridge2).observe()
    assert obs2.screenshot is None and obs2.image_reason == "off"
    assert not any(m == "see.screenshot" for m, _ in bridge2.calls)

    # screen-recording permission missing: no capture, reason explains
    bridge3, _ = _observer_bridge(screenshot=False)
    obs3 = await BridgeObserver(cfg, bridge3).observe()
    assert obs3.screenshot is None
    assert "no-screen-recording-permission" in obs3.image_reason, obs3.image_reason
    assert not any(m == "see.screenshot" for m, _ in bridge3.calls)

    # AX error from the bridge: visible in ax_text, observation still returns
    bridge4, _ = _observer_bridge()
    bridge4.handlers["see.ax_elements"] = {"error": "boom"}
    obs4 = await BridgeObserver(cfg, bridge4).observe()
    assert obs4.ax_text.startswith("(AX 不可用: boom)"), obs4.ax_text
    assert obs4.n_elements == 0


class FakeEngine:
    def __init__(self, bridge):
        self.bridge = bridge
        self.fired = []


class FakeOverlay:
    def __init__(self):
        self.actions = []

    def action(self, op="", **kw):
        self.actions.append((op, kw))


def _exec_bridge(*, front_pid=321, front_app="Finder", menus=None, locked=False, hands=True, act_result=None):
    state = {"front_pid": front_pid, "front_app": front_app}
    calls: list[tuple[str, dict]] = []

    async def call(method, timeout=None, **params):
        calls.append((method, params))
        if method == "sys.status":
            return {"ax": True, "screen": True, "hands": hands, "locked": locked, "displays": [], "pointer": [0, 0]}
        if method == "see.frontmost":
            return {"app": state["front_app"], "bundle": "com.apple.finder", "pid": state["front_pid"],
                    "window": {"win": 7, "title": "Documents"}, "focused": {}}
        if method == "see.ax_elements":
            return {"app": "Finder", "pid": 321, "menus": menus or [], "windows": []}
        if method.startswith("act."):
            if act_result and method in act_result:
                return act_result[method]
            if method == "act.set_value":
                return {"ok": True, "verified": True, "value": 50.0}
            if method == "act.window_frame":
                return {"ok": True, "verified": True, "frame": [0, 0, 716, 900]}
            if method == "act.press":
                return {"ok": True, "via": "ax"}
            return {"ok": True}
        raise BridgeError("unknown", method)

    b = FakeBridge()
    b.calls = calls
    b.call = call
    b.state = state
    return b


def _obs_with_elements():
    from genie_core.skydive.livepilot_backend.observe import Element, Observation
    obs = Observation(app_name="Finder", pid=321, window_title="Documents", screen_w=1440, screen_h=900)
    obs.elements = {
        1: Element(id=1, el="el_ok", role="AXButton", title="OK", frame=(120, 100, 60, 24)),
        2: Element(id=2, el="el_search", role="AXTextField", title="Search", frame=(120, 180, 200, 24)),
        3: Element(id=3, el="el_slider", role="AXSlider", title="Volume", frame=(120, 340, 120, 20)),
    }
    return obs


async def executor_maps_ops_to_bridge_actions():
    bridge = _exec_bridge()
    eng = FakeEngine(bridge)
    ov = FakeOverlay()
    obs_obj = SimpleNamespace(screen_w=1440, screen_h=900, invalidate=lambda: None)
    ex = BridgeExecutor(eng, overlay=ov, observer=obs_obj)
    obs = _obs_with_elements()

    def last(method):
        hits = [p for m, p in bridge.calls if m == method]
        assert hits, (method, [m for m, _ in bridge.calls])
        return hits[-1]

    # click by coordinates
    r = await ex.execute({"op": "click", "x": 200, "y": 150}, obs=obs)
    assert r["ok"] and r["label"] == "click (200,150)", r
    p = last("act.click")
    assert p["target"] == {"point": [200.0, 150.0]} and p["count"] == 1 and p["button"] == "left", p
    assert "skydive" not in p, "skydive=True requires expected_pid/win bindings the planner does not have"

    # click by element id → center of its frame
    r = await ex.execute({"op": "click", "id": 1}, obs=obs)
    assert r["ok"] and r["label"] == "click (150,112)", r
    assert last("act.click")["target"] == {"point": [150.0, 112.0]}

    # double / right click
    r = await ex.execute({"op": "double_click", "x": 10, "y": 20}, obs=obs)
    assert r["ok"] and last("act.click")["count"] == 2
    r = await ex.execute({"op": "right_click", "x": 10, "y": 20}, obs=obs)
    assert r["ok"] and last("act.click")["button"] == "right"

    # move / drag
    r = await ex.execute({"op": "move", "x": 30, "y": 40}, obs=obs)
    assert r["ok"] and last("act.move")["target"] == {"point": [30.0, 40.0]}
    r = await ex.execute({"op": "drag", "x": 1, "y": 2, "to_x": 100, "to_y": 200}, obs=obs)
    assert r["ok"], r
    p = last("act.drag")
    assert p["from"] == {"point": [1.0, 2.0]} and p["to"] == {"point": [100.0, 200.0]}, p

    # type + submit → act.type then act.key enter
    r = await ex.execute({"op": "type", "text": "hello", "submit": True}, obs=obs)
    assert r["ok"] and "enter" in r["label"], r
    assert last("act.type") == {"text": "hello"}
    assert last("act.key") == {"combo": "enter", "repeat": 1}

    # key
    r = await ex.execute({"op": "key", "combo": "cmd+f"}, obs=obs)
    assert r["ok"] and last("act.key") == {"combo": "cmd+f", "repeat": 1}
    r = await ex.execute({"op": "key", "combo": "not-a-key"}, obs=obs)
    assert not r["ok"] and "unknown key" in r["error"], r

    # close shortcut gate still applies (goal is not about closing)
    r = await ex.execute({"op": "key", "combo": "cmd+w"}, obs=obs, task=SimpleNamespace(goal="看文档", cancel_event=None))
    assert not r["ok"] and "安全闸" in r["error"], r

    # scroll: down = negative dy, at pointer when no x/y; point target when given
    r = await ex.execute({"op": "scroll", "direction": "down", "amount": 400}, obs=obs)
    assert r["ok"], r
    p = last("act.scroll")
    assert p["dy"] == -400 and p["dx"] == 0 and p["target"] == {"pointer": True}, p
    r = await ex.execute({"op": "scroll", "direction": "right", "amount": 200, "x": 50, "y": 60}, obs=obs)
    assert r["ok"] and last("act.scroll")["dx"] == -200 and last("act.scroll")["target"] == {"point": [50.0, 60.0]}

    # axpress: button → act.press by handle; text field → real click at its center
    r = await ex.execute({"op": "axpress", "id": 1}, obs=obs)
    assert r["ok"] and last("act.press")["target"] == {"el": "el_ok"}, r
    r = await ex.execute({"op": "axpress", "id": 2}, obs=obs)
    assert r["ok"] and last("act.click")["target"] == {"point": [220.0, 192.0]}, r
    r = await ex.execute({"op": "axpress", "id": 99}, obs=obs)
    assert not r["ok"] and "不在本轮" in r["error"], r

    # axset slider → act.set_value text, feedback carries the readback value
    r = await ex.execute({"op": "axset", "id": 3, "value": 50}, obs=obs)
    assert r["ok"] and last("act.set_value") == {"target": {"el": "el_slider"}, "text": "50", "lead_ms": 30}, r
    assert "50" in r.get("feedback", ""), r

    # open / activate → act.open + front verification
    r = await ex.execute({"op": "open", "app": "Finder"}, obs=obs)
    assert r["ok"] and r["verified"] and r["feedback"] == "已切到前台", r
    assert last("act.open") == {"app": "Finder"}
    r = await ex.execute({"op": "activate", "app": "Finder"}, obs=obs)
    assert r["ok"] and last("act.open") == {"app": "Finder", "skydive_exact": True}, r

    # window layout returns a concrete frame and tells the planner to advance
    r = await ex.execute({"op": "window_frame", "layout": "left"}, obs=obs)
    assert r["ok"] and r["verified"] is True and r["frame"] == [0.0, 0.0, 716.0, 900.0], r
    assert "已核实生效" in r["feedback"] and "不要重复" in r["feedback"], r

    # wait / look / done / ask are local (no act.* call)
    n_before = len([m for m, _ in bridge.calls if m.startswith("act.")])
    for a in ({"op": "wait", "ms": 5}, {"op": "look"}, {"op": "done", "say": "好了"}, {"op": "ask", "say": "哪个？"}):
        r = await ex.execute(a, obs=obs)
        assert r["ok"], (a, r)
    assert len([m for m, _ in bridge.calls if m.startswith("act.")]) == n_before

    # unknown op is rejected
    r = await ex.execute({"op": "fly"}, obs=obs)
    assert not r["ok"] and "unknown op" in r["error"], r

    # after open/activate, queued follow-up steps may act on the app we just brought to front
    bridge.state["front_pid"] = 555
    bridge.state["front_app"] = "Calculator"
    r = await ex.execute({"op": "open", "app": "Calculator"}, obs=obs)
    assert r["ok"] and r["verified"] is True, r
    r = await ex.execute({"op": "type", "text": "1*3+8"}, obs=obs)
    assert r["ok"], r
    assert last("act.type") == {"text": "1*3+8"}


async def executor_guards_and_menu():
    # front app changed since the observation → refuse to act blindly
    bridge = _exec_bridge(front_pid=999, front_app="Safari")
    ex = BridgeExecutor(FakeEngine(bridge), observer=SimpleNamespace(screen_w=1440, screen_h=900))
    obs = _obs_with_elements()
    r = await ex.execute({"op": "click", "x": 10, "y": 10}, obs=obs)
    assert not r["ok"] and "前台应用" in r["error"], r
    assert not any(m == "act.click" for m, _ in bridge.calls)

    # locked screen / hands off
    for kw, want in (({"locked": True}, "屏幕已锁定"), ({"hands": False}, "操作权限已关闭")):
        b = _exec_bridge(**kw)
        e = BridgeExecutor(FakeEngine(b), observer=SimpleNamespace(screen_w=1440, screen_h=900))
        r = await e.execute({"op": "click", "x": 10, "y": 10}, obs=obs)
        assert not r["ok"] and want in r["error"], (kw, r)

    # bridge errors become readable action errors
    b = _exec_bridge()
    async def failing(method, timeout=None, **params):
        if method == "sys.status":
            return {"ax": True, "screen": True, "hands": True, "locked": False}
        if method == "see.frontmost":
            return {"app": "Finder", "pid": 321, "window": {"win": 7}}
        if method == "act.click":
            raise BridgeError("cancelled", "cancelled by the user (Esc)")
        raise BridgeError("unknown", method)
    b.call = failing
    e = BridgeExecutor(FakeEngine(b), observer=SimpleNamespace(screen_w=1440, screen_h=900))
    r = await e.execute({"op": "click", "x": 10, "y": 10}, obs=obs)
    assert not r["ok"] and "用户已取消" in r["error"], r

    # menu: picks the item from see.ax_elements menus; submenu parents use show_menu
    menus = [{"el": "el_open", "title": "Open With", "enabled": True, "menu_path": ["Open With"]},
             {"el": "el_vsc", "title": "Visual Studio Code", "enabled": True, "menu_path": ["Open With", "Visual Studio Code"]}]
    calls = []
    async def call(method, timeout=None, **params):
        calls.append((method, params))
        if method == "sys.status":
            return {"ax": True, "screen": True, "hands": True, "locked": False}
        if method == "see.frontmost":
            return {"app": "Finder", "pid": 321, "window": {"win": 7}}
        if method == "see.ax_elements":
            return {"menus": menus, "windows": []}
        if method == "act.press":
            return {"ok": True}
        raise BridgeError("unknown", method)
    b = FakeBridge()
    b.call = call
    e = BridgeExecutor(FakeEngine(b), observer=SimpleNamespace(screen_w=1440, screen_h=900))
    r = await e.execute({"op": "menu", "items": ["Open With", "Visual Studio Code"]}, obs=obs)
    assert r["ok"], r
    presses = [p for m, p in calls if m == "act.press"]
    assert presses[0]["target"] == {"el": "el_open"} and presses[0]["show_menu"] is True, presses
    assert presses[1]["target"] == {"el": "el_vsc"} and presses[1]["show_menu"] is False, presses

    # missing menu item explains what is visible
    r = await e.execute({"op": "menu", "items": ["Nope"]}, obs=obs)
    assert not r["ok"] and "没找到菜单项" in r["error"] and "Open With" in r["error"], r



async def executor_screenshot_validation_and_bridge_receipt():
    calls = []
    class ScreenshotBridge:
        async def call(self, method, **params):
            calls.append((method, params))
            if method == "sys.status":
                return {"locked": False, "hands": True}
            if method == "act.screenshot":
                return {"ok": True, "scope": params["scope"], "rect": [10, 20, 300, 200],
                        "pixels": [600, 400], "copied": params.get("copy", False)}
            raise AssertionError((method, params))
    e = BridgeExecutor(SimpleNamespace(bridge=ScreenshotBridge()), observer=SimpleNamespace(screen_w=1440, screen_h=900))
    r = await e.execute({"op": "screenshot", "scope": "rect", "rect": [10, 20, 300, 200], "copy": True})
    assert r["ok"] and r["copied"] and "剪贴板" in r["feedback"], r
    assert calls[-1] == ("act.screenshot", {"scope": "rect", "copy": True, "max_dim": 2400, "rect": [10.0, 20.0, 300.0, 200.0]}), calls
    bad = await e.execute({"op": "screenshot", "scope": "rect", "rect": [1, 2, 0, 4]})
    assert not bad["ok"] and "宽高" in bad["error"], bad


async def executor_screenshot_element_and_image_guard():
    calls = []
    class ScreenshotBridge:
        async def call(self, method, **params):
            calls.append((method, params))
            if method == "sys.status":
                return {"locked": False, "hands": True}
            if method == "act.screenshot":
                return {"ok": True, "scope": params["scope"], "rect": [100, 120, 300, 200],
                        "pixels": [600, 400], "copied": params.get("copy", False)}
            raise AssertionError((method, params))
    obs = _obs_with_elements()
    from genie_core.skydive.livepilot_backend.observe import Element
    obs.elements[9] = Element(id=9, el="el_image", role="AXImage", title="PDF cover", frame=(100, 120, 300, 200))
    obs.window_frame = (80.0, 80.0, 800.0, 700.0)
    e = BridgeExecutor(FakeEngine(ScreenshotBridge()), observer=SimpleNamespace(screen_w=1440, screen_h=900))
    goal = "保存 PDF 首页的图片到备忘录"
    r = await e.execute({"op": "screenshot", "scope": "element", "id": 9, "copy": True}, obs=obs,
                        task=SimpleNamespace(goal=goal))
    assert r["ok"] and r["scope"] == "element", r
    assert calls[-1][1]["target"] == {"el": "el_image"}, calls
    bad_screen = await e.execute({"op": "screenshot", "scope": "screen", "copy": True}, obs=obs,
                                 task=SimpleNamespace(goal=goal))
    assert not bad_screen["ok"] and "禁止整屏" in bad_screen["error"], bad_screen
    bad_rect = await e.execute({"op": "screenshot", "scope": "rect", "rect": [80, 80, 800, 700], "copy": True}, obs=obs,
                               task=SimpleNamespace(goal=goal))
    assert not bad_rect["ok"] and "接近整个窗口" in bad_rect["error"], bad_rect


async def executor_cards_and_effects():
    calls = []

    class CardBridge:
        shown = False

        async def call(self, method, **params):
            calls.append((method, params))
            if method == "ui.card":
                self.shown = True
                self.title = params['card'].get('title', '')
                return {"id": params.get("id") or "c_livepilot"}
            if method == 'ui.card_read':
                return dict(id=params['id'], shown=self.shown, title=self.title, state='shown', blocks=[])
            if method == 'ui.card_patch':
                self.title = params['ops'][0]['value']
                return {'id': params['id']}
            if method == 'ui.card_health':
                return {'shown': self.shown, 'health': {'errors': []}}
            if method == 'ui.card_close':
                self.shown = False
            if method in {"ui.card_close", "show.emote", "show.frame"}:
                return {"ok": True, "key": "fx-1"}
            raise AssertionError((method, params))

    from genie_core.skydive.livepilot_backend.compat import Task
    from genie_core.skydive.livepilot_backend.observe import Element
    task = Task("cards-1", "展示结果")
    obs = _obs_with_elements()
    obs.elements[8] = Element(id=8, el="el_target", role="AXButton", title="结果", frame=(10, 20, 80, 24))
    ex = BridgeExecutor(SimpleNamespace(bridge=CardBridge()), observer=SimpleNamespace(screen_w=1440, screen_h=900))

    result = await ex.execute({"op": "card", "card": {"kind": "panel", "title": "结果", "blocks": []},
                               "anchor": {"id": 8}}, obs=obs, task=task)
    assert result["ok"] and result["card_id"] == "c_livepilot", result
    assert task.cards == ["c_livepilot"] and not task.card_transient["c_livepilot"]
    assert calls[-2:] == [("ui.card", {"card": {"kind": "panel", "title": "结果", "blocks": []},
                                       "anchor": {"el": "el_target"}}),
                          ('ui.card_read', dict(id='c_livepilot', offset=0))]
    assert result['observation']['title'] == '结果'

    result = await ex.execute({"op": "card", "card": {"kind": "fullscreen", "blocks": [{"type": "canvas", "html": "<b>ok</b>"}]}},
                              obs=obs, task=task)
    assert result["ok"] and task.card_transient["c_livepilot"], result
    assert calls[-1][0] == 'ui.card_health'
    fullscreen = calls[-2][1]["card"]
    assert fullscreen["ttl"] == 8 and fullscreen["dock"] == "discard" and fullscreen["transient"] is True, fullscreen

    result = await ex.execute({"op": "card_patch", "card_id": "c_livepilot", "ops": [{"op": "title", "value": "完成"}]}, task=task)
    assert result["ok"] and calls[-2:] == [("ui.card_patch", {"id": "c_livepilot", "ops": [{"op": "title", "value": "完成"}]}),
                                          ('ui.card_read', dict(id='c_livepilot', offset=0))]
    assert result['observation']['title'] == '完成'

    result = await ex.execute({"op": "effect", "effect": "frame", "target": {"id": 8}, "key": "target", "ttl": 2}, obs=obs, task=task)
    assert result["ok"] and calls[-1] == ("show.frame", {"target": {"el": "el_target"}, "key": "target", "ttl": 2}), calls[-1]

    result = await ex.execute({"op": "card_close", "card_id": "c_livepilot"}, task=task)
    assert result["ok"] and not task.cards and not task.card_transient
    assert calls[-2] == ("ui.card_close", {"id": "c_livepilot"}) and result['verified']
    assert calls[-1][0] == 'ui.card_health'
    bad = await ex.execute({"op": "card_close"}, task=task)
    assert not bad["ok"] and "不能关闭所有卡片" in bad["error"], bad

async def main() -> None:
    dump_from_bridge_formats_candidates()
    await observer_observe_uses_bridge()
    await executor_maps_ops_to_bridge_actions()
    await executor_guards_and_menu()
    await executor_screenshot_validation_and_bridge_receipt()
    await executor_screenshot_element_and_image_guard()
    await executor_cards_and_effects()
    print("livepilot bridge checks passed")


if __name__ == "__main__":
    asyncio.run(main())
