"""Desktop action executor: mouse / keyboard / scroll / AX / app launch, with overlay hooks.

All coordinates are global screen points on the main display (top-left origin), the same
frame the AX tree and the downscaled screenshot use. Every action is quick and non-blocking
except `open`/`activate` (subprocess) and `wait`/`drag` (interruptible sleeps).
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import Quartz as Q

from typing import Protocol

class OverlayClient(Protocol):
    def action(self, op: str, **kw): ...

OPS = ("click", "double_click", "right_click", "drag", "type", "key", "select_all", "select_line", "select_text",
       "scroll", "move", "open", "activate", "menu", "window_frame", "window_tile",
       "window_min", "window_close", "window_fullscreen", "screenshot", "axpress", "axset", "shell",
       "card", "card_patch", "card_list", "card_read", "card_status", "card_close", "cards_close_all", "effect", "wait", "look", "done", "ask")

KEYCODES = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
    "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
    "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "return": 36,
    "enter": 36, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44, "n": 45, "m": 46,
    ".": 47, "tab": 48, "space": 49, "`": 50, "delete": 51, "backspace": 51, "escape": 53, "esc": 53,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
    "f11": 103, "f12": 111, "home": 115, "pageup": 116, "forwarddelete": 117, "end": 119, "pagedown": 121,
    "left": 123, "right": 124, "down": 125, "up": 126, "plus": 24,
}
MODS = {
    "cmd": Q.kCGEventFlagMaskCommand, "command": Q.kCGEventFlagMaskCommand, "⌘": Q.kCGEventFlagMaskCommand,
    "shift": Q.kCGEventFlagMaskShift, "⇧": Q.kCGEventFlagMaskShift,
    "opt": Q.kCGEventFlagMaskAlternate, "option": Q.kCGEventFlagMaskAlternate, "alt": Q.kCGEventFlagMaskAlternate, "⌥": Q.kCGEventFlagMaskAlternate,
    "ctrl": Q.kCGEventFlagMaskControl, "control": Q.kCGEventFlagMaskControl, "⌃": Q.kCGEventFlagMaskControl,
    "fn": Q.kCGEventFlagMaskSecondaryFn,
}


class ActionError(Exception):
    pass


WAIT_SECONDS = (2, 4, 8, 16)


async def wait_for_ui(seconds: int, cancel: asyncio.Event | None) -> None:
    """Only a planner-selected backoff, never an arbitrary sleep from the model."""
    if seconds not in WAIT_SECONDS:
        raise ActionError('无效等待时长')
    if cancel is None:
        await asyncio.sleep(seconds)
        return
    try:
        await asyncio.wait_for(cancel.wait(), timeout=seconds)
    except TimeoutError:
        return
    raise ActionError('已取消等待')


# AX hit-test roles that mean "nothing draggable is under the point" (a missed slider drag lands on one of these)
_GENERIC_HIT_ROLES = {"", "AXGroup", "AXWindow", "AXScrollArea", "AXUnknown", "AXSplitGroup", "AXSplitter"}


def _fmt_num(v) -> str:
    if isinstance(v, bool) or v is None:
        return str(v)
    if isinstance(v, (int, float)):
        return f"{round(float(v), 2):g}"
    return str(v)


def _values_differ(a, b) -> bool:
    if (isinstance(a, (int, float)) and isinstance(b, (int, float))
            and not isinstance(a, bool) and not isinstance(b, bool)):
        return abs(float(a) - float(b)) > 1e-6
    return a != b


def _parse_combo(combo: str) -> tuple[int, int]:
    parts = [p.strip().lower() for p in str(combo).replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ActionError("empty combo")
    flags = 0
    key = None
    for p in parts:
        if p in MODS:
            flags |= MODS[p]
        else:
            key = p
    if key is None:
        raise ActionError(f"no key in combo {combo!r}")
    if key in KEYCODES:
        return KEYCODES[key], flags
    if len(key) == 1 and key.upper() in KEYCODES:
        return KEYCODES[key.upper()], flags | (Q.kCGEventFlagMaskShift if key.isupper() else 0)
    raise ActionError(f"unknown key {key!r}")


def _code_editor_app(name: str = "", bundle: str = "") -> bool:
    """VS Code family (Code / Visual Studio Code / Cursor / VSCodium / Windsurf) — supports ctrl+g Go to Line."""
    n = (name or "").strip().lower()
    b = (bundle or "").strip().lower()
    if any(k in b for k in ("vscode", "vscodium", "cursor", "windsurf")):
        return True
    return n in ("code", "visual studio code", "cursor", "vscodium", "windsurf") or "visual studio code" in n


def app_matches(app, want: str) -> bool:
    """Does a running NSRunningApplication match a user-facing app name (handles VS Code: 'Visual Studio Code' vs 'Code')?"""
    w = str(want or "").strip().lower()
    if not w:
        return False
    try:
        ln = str(app.localizedName() or "").lower()
        bid = str(app.bundleIdentifier() or "").lower()
    except Exception:
        return False
    code_family = w in ("visual studio code", "vs code", "vscode", "code", "cursor", "vscodium", "windsurf")
    if code_family:
        if any(k in bid for k in ("vscode", "visualstudio", "vscodium", "cursor", "windsurf")):
            return True
        if ln in ("code", "visual studio code", "cursor", "vscodium", "windsurf"):
            return True
        return w != "code" and any(k in ln for k in ("visual studio code", "vscode", "cursor"))
    for n in (ln, bid):
        if not n:
            continue
        if w == n:
            return True
        if len(w) >= 4 and (w in n or (len(n) >= 4 and n in w)):
            return True
    return False


def app_is_regular(app) -> bool:
    """activationPolicy() == 0: a normal windowed app. Helper/agent bundles ('Lark Helper',
    'ThemeWidgetControlViewService (Feishu)', 'Code Helper'…) also match substring names but can never
    be brought to the front."""
    try:
        from AppKit import NSApplicationActivationPolicyRegular
        return int(app.activationPolicy()) == int(NSApplicationActivationPolicyRegular)
    except Exception:
        return False


def activate_priority(app, want: str) -> tuple[int, int]:
    """Sort key for `activate`: regular app process first, then exact name/bundle-id matches before
    substring matches."""
    try:
        ln = str(app.localizedName() or "").strip().lower()
        bid = str(app.bundleIdentifier() or "").strip().lower()
    except Exception:
        ln = bid = ""
    w = str(want or "").strip().lower()
    exact = 0 if ln == w else (1 if bid == w else 2)
    return (0 if app_is_regular(app) else 1, exact)


def _norm_menu_title(s: str) -> str:
    import re as _re
    return _re.sub(r"[\s…\.&：:]+", "", str(s or "")).lower()


def _parse_key_event(combo: str) -> tuple[int, int]:
    """Keycode + CGEvent flags for a combo, with the macOS arrow-key Fn flag added for Control+arrows.

    Hardware arrow keys on Mac keyboards arrive with kCGEventFlagMaskSecondaryFn set; WindowServer's
    Space-switching / Mission Control global hotkeys (Ctrl+Left/Right/Up/Down) only match events that
    include it. Synthetic Ctrl+arrow without Fn is delivered to apps but never switches Spaces."""
    code, flags = _parse_combo(combo)
    parts = [p.strip().lower() for p in str(combo).replace(" ", "").split("+") if p.strip()]
    has_ctrl = any(p in ("ctrl", "control", "⌃") for p in parts)
    if has_ctrl and code in (123, 124, 125, 126):
        flags |= Q.kCGEventFlagMaskSecondaryFn
    return code, flags


def _space_switch_direction(combo: str) -> str | None:
    """'left' / 'right' when combo is macOS Control+Left/Right (switch Space), else None."""
    parts = [p.strip().lower() for p in str(combo).replace(" ", "").split("+") if p.strip()]
    if not parts:
        return None
    has_ctrl = any(p in ("ctrl", "control", "⌃") for p in parts)
    key = parts[-1]
    if has_ctrl and key in ("left", "right") and not any(p in ("cmd", "command", "⌘", "opt", "option", "alt", "⌥") for p in parts[:-1]):
        return key
    return None


def _num(a: dict, k: str, lo: float = -10000, hi: float = 10000) -> float:
    try:
        v = float(a[k])
    except Exception:
        raise ActionError(f"missing/invalid {k}")
    if not (lo <= v <= hi):
        raise ActionError(f"{k}={v} out of range")
    return v


_MOD_ALIAS = {"command": "cmd", "command": "cmd", "⌘": "cmd", "cmd": "cmd", "shift": "shift", "⇧": "shift",
              "opt": "opt", "option": "opt", "alt": "opt", "⌥": "opt", "ctrl": "ctrl", "control": "ctrl", "⌃": "ctrl",
              "fn": "fn"}
CLOSE_COMBOS = {frozenset({"cmd", "w"}), frozenset({"cmd", "shift", "w"}), frozenset({"cmd", "opt", "w"}),
                frozenset({"cmd", "q"}), frozenset({"cmd", "shift", "q"})}
_DIALOG_WORDS = ("登录界面", "登录框", "登录页", "登录窗口", "登录弹窗", "登录弹层", "弹窗", "弹框", "对话框", "提示框",
                 "浮层", "遮罩", "模态", "modal", "dialog", "popup", "弹层", "确认框", "警告框")
_CLOSE_WORDS = ("关", "关闭", "关掉", "退出", "收起", "close", "quit")
_QUIT_WORDS = ("退出", "quit", "关掉应用", "关闭应用", "退出应用", "关应用", "关闭程序", "退出程序", "关闭该应用",
               "关闭这个应用", "关闭此应用", "退出程序", "关掉程序", "退出该应用")
_MULTI_CLOSE_WORDS = ("多个", "多个窗口", "多个标签", "多个页面", "全部", "所有", "每个", "每一个", "几个", "两个", "三个",
                      "四个", "五个", "这些", "all", "multiple")


def combo_parts(combo: str) -> frozenset:
    """Normalized set of modifiers + key for a combo string (e.g. 'cmd+w' -> {'cmd','w'})."""
    parts = [p.strip().lower() for p in str(combo).replace(" ", "").split("+") if p.strip()]
    out = set()
    for p in parts:
        out.add(_MOD_ALIAS.get(p, p))
    return frozenset(out)


def close_shortcut_gate(combo: str, goal: str) -> str | None:
    """Safety gate for window/app-closing shortcuts (cmd+w / cmd+q / cmd+shift+w ...). Pure function.

    Returns an error message when the shortcut must NOT fire for this task goal:
    - the goal is not about closing anything (cmd+w would close an unrelated tab/window);
    - the goal targets a dialog / popup / login overlay (these must be closed with their own close/cancel
      button or esc, never with cmd+w which closes the whole tab/window);
    - cmd+q when the goal is not about quitting the application."""
    parts = combo_parts(combo)
    if parts not in CLOSE_COMBOS:
        return None
    g = str(goal or "")
    gl = g.lower()
    if not any(k in gl for k in _CLOSE_WORDS):
        return "安全闸：cmd+w/cmd+q 会关闭整个标签页/窗口/应用，但任务目标不是关闭操作，已拦截；请改用具体控件操作（如 axpress 关闭按钮）。"
    if any(k in gl for k in _DIALOG_WORDS):
        return "安全闸：不要用 cmd+w/cmd+q 关闭登录界面/对话框/弹窗（会关掉整个标签页/窗口/应用）；请 axpress 弹窗里的关闭/取消按钮，或按 esc。"
    if "q" in parts and not any(k in g for k in _QUIT_WORDS):
        return "安全闸：cmd+q 会退出整个应用；任务目标不是退出应用，已拦截（关闭窗口请用窗口关闭按钮或 cmd+w）。"
    return None


def close_repeat_gate(combo: str, goal: str, used_count: int) -> str | None:
    """Allow at most one cmd+w / cmd+q per task unless the goal explicitly asks to close several things."""
    parts = combo_parts(combo)
    if parts not in CLOSE_COMBOS or used_count < 1:
        return None
    if any(k in str(goal or "").lower() for k in _MULTI_CLOSE_WORDS):
        return None
    return ("安全闸：本次任务已执行过一次关闭快捷键，且目标只需要关闭一个窗口/标签页/应用；已拦截第二次，"
            "避免误关其它页面。若目标已经关闭，请直接 done；若确实要关闭多个，请在目标里写明。")


class Executor:
    def __init__(self, overlay: OverlayClient | None = None, screen_w: int = 1512, screen_h: int = 982, observer=None):
        self.overlay = overlay
        self.observer = observer
        self.screen_w, self.screen_h = screen_w, screen_h
        self.source = Q.CGEventSourceCreate(Q.kCGEventSourceStateHIDSystemState)

    # ------------------------------------------------------------------ primitives
    def _post(self, ev) -> None:
        Q.CGEventPost(Q.kCGHIDEventTap, ev)

    def _mouse(self, etype: int, x: float, y: float, button: int = Q.kCGMouseButtonLeft, count: int = 1) -> None:
        ev = Q.CGEventCreateMouseEvent(self.source, etype, (x, y), button)
        if count > 1:
            Q.CGEventSetIntegerValueField(ev, Q.kCGMouseEventClickState, count)
        self._post(ev)

    def _move_pointer(self, x: float, y: float) -> None:
        self._mouse(Q.kCGEventMouseMoved, x, y)

    def _click_sync(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        self._move_pointer(x, y)
        time.sleep(0.012)
        if button == "right":
            down, up, b = Q.kCGEventRightMouseDown, Q.kCGEventRightMouseUp, Q.kCGMouseButtonRight
        else:
            down, up, b = Q.kCGEventLeftMouseDown, Q.kCGEventLeftMouseUp, Q.kCGMouseButtonLeft
        for i in range(1, count + 1):
            self._mouse(down, x, y, b, i)
            time.sleep(0.022)
            self._mouse(up, x, y, b, i)
            if i < count:
                time.sleep(0.045)

    @staticmethod
    def _pb_lib():
        from AppKit import NSPasteboard, NSPasteboardItem, NSPasteboardTypeString
        from Foundation import NSData
        return NSPasteboard, NSPasteboardItem, NSPasteboardTypeString, NSData

    @classmethod
    def _pb_snapshot(cls):
        NSPasteboard, _, _, _ = cls._pb_lib()
        pb = NSPasteboard.generalPasteboard()
        snap = []
        for it in pb.pasteboardItems() or []:
            d = {}
            for t in it.types():
                data = it.dataForType_(t)
                if data is not None:
                    try:
                        d[str(t)] = bytes(data)
                    except Exception:
                        pass
            snap.append(d)
        return snap

    @classmethod
    def _pb_restore(cls, snap) -> None:
        NSPasteboard, NSPasteboardItem, _, NSData = cls._pb_lib()
        try:
            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            if not snap:
                return
            items = []
            for d in snap:
                item = NSPasteboardItem.alloc().init()
                for t, data in d.items():
                    item.setData_forType_(NSData.dataWithBytes_length_(data, len(data)), t)
                items.append(item)
            if items:
                pb.writeObjects_(items)
        except Exception:
            pass

    @classmethod
    def _pb_set_text(cls, text: str) -> None:
        NSPasteboard, _, NSPasteboardTypeString, _ = cls._pb_lib()
        pb = NSPasteboard.generalPasteboard()
        pb.clearContents()
        pb.setString_forType_(text, NSPasteboardTypeString)

    def _type_unicode_sync(self, text: str) -> None:
        """Direct Unicode key events (fast path; some input-method/filter taps swallow plain key events)."""
        units = text.encode("utf-16-le")
        n_units = len(units) // 2
        step = 16
        for i in range(0, n_units, step):
            chunk = units[i * 2:(i + step) * 2].decode("utf-16-le", "surrogatepass")
            for down in (True, False):
                ev = Q.CGEventCreateKeyboardEvent(self.source, 0, down)
                Q.CGEventKeyboardSetUnicodeString(ev, len(chunk.encode("utf-16-le")) // 2, chunk)
                self._post(ev)
            time.sleep(0.003)

    def _type_sync(self, text: str) -> None:
        """Type text by pasting through the clipboard (works for ASCII + CJK + emoji in every app),
        then restore the user's clipboard in the background. Plain Unicode key events are only a fallback."""
        try:
            snap = self._pb_snapshot()
            self._pb_set_text(text)
            self._key_sync("cmd+v")
            threading.Timer(0.6, self._pb_restore, args=(snap,)).start()
        except Exception:
            self._type_unicode_sync(text)

    def _key_sync(self, combo: str) -> None:
        code, flags = _parse_key_event(combo)
        for down in (True, False):
            ev = Q.CGEventCreateKeyboardEvent(self.source, code, down)
            Q.CGEventSetFlags(ev, flags)
            self._post(ev)
            time.sleep(0.012)

    def _scroll_sync(self, direction: str, amount: float) -> None:
        # CGEvent scroll deltas: positive wheel1 scrolls content down (view moves toward top) on macOS.
        # We expose direction = where the *content view* goes: "down" = look further down the page.
        sign = {"down": -1, "up": 1, "right": -1, "left": 1}.get(direction)
        if sign is None:
            raise ActionError("direction must be up/down/left/right")
        total = sign * abs(int(amount))
        vertical = direction in ("up", "down")
        remaining = total
        while remaining != 0:
            step = max(-60, min(60, remaining))
            if vertical:
                ev = Q.CGEventCreateScrollWheelEvent(self.source, Q.kCGScrollEventUnitPixel, 1, step)
            else:
                ev = Q.CGEventCreateScrollWheelEvent(self.source, Q.kCGScrollEventUnitPixel, 2, 0, step)
            self._post(ev)
            remaining -= step
            time.sleep(0.006)

    def _drag_sync(self, x: float, y: float, x2: float, y2: float, duration_ms: float) -> None:
        self._move_pointer(x, y)
        time.sleep(0.015)
        self._mouse(Q.kCGEventLeftMouseDown, x, y)
        steps = max(6, min(60, int(duration_ms / 12)))
        for i in range(1, steps + 1):
            t = i / steps
            # ease-out for a natural drag
            e = 1 - (1 - t) ** 2
            self._mouse(Q.kCGEventLeftMouseDragged, x + (x2 - x) * e, y + (y2 - y) * e)
            time.sleep(max(0.002, duration_ms / 1000 / steps))
        time.sleep(0.02)
        self._mouse(Q.kCGEventLeftMouseUp, x2, y2)

    @staticmethod
    def _focused_value():
        """AXValue of the system-wide focused UI element, or None when not a value-bearing element."""
        try:
            from ApplicationServices import AXUIElementCreateSystemWide, AXUIElementCopyAttributeValue
            sw = AXUIElementCreateSystemWide()
            err, fe = AXUIElementCopyAttributeValue(sw, "AXFocusedUIElement", None)
            if err == 0 and fe is not None:
                err, v = AXUIElementCopyAttributeValue(fe, "AXValue", None)
                if err == 0 and isinstance(v, str):
                    return v
        except Exception:
            pass
        return None

    @staticmethod
    def _focused_subrole() -> str:
        try:
            from ApplicationServices import AXUIElementCreateSystemWide, AXUIElementCopyAttributeValue
            sw = AXUIElementCreateSystemWide()
            err, fe = AXUIElementCopyAttributeValue(sw, "AXFocusedUIElement", None)
            if err == 0 and fe is not None:
                err, sub = AXUIElementCopyAttributeValue(fe, "AXSubrole", None)
                return str(sub) if err == 0 and sub else ""
        except Exception:
            pass
        return ""

    # ------------------------------------------------------------------ public
    @staticmethod
    def _ax_value(el):
        try:
            from ApplicationServices import AXUIElementCopyAttributeValue
            err, v = AXUIElementCopyAttributeValue(el, "AXValue", None)
            return v if err == 0 else None
        except Exception:
            return None

    @staticmethod
    def _ax_selected(el):
        try:
            from ApplicationServices import AXUIElementCopyAttributeValue
            err, v = AXUIElementCopyAttributeValue(el, "AXSelected", None)
            return v if err == 0 else None
        except Exception:
            return None

    @staticmethod
    def _slider_hit(x: float, y: float):
        """AX hit-test at (x, y): the role of the element under the point and, when the point is on a slider /
        incrementor (the track, its thumb AXValueIndicator, or a child), that control's element, role, title
        and current numeric value. Used for drag readback (did the slider move? did the drag miss?)."""
        try:
            from ApplicationServices import (AXUIElementCreateSystemWide, AXUIElementCopyElementAtPosition)
            from .observe import _raw_attr, _role_of, _identifier_label, clean_text
            sw = AXUIElementCreateSystemWide()
            err, el = AXUIElementCopyElementAtPosition(sw, float(x), float(y), None)
            if err != 0 or el is None:
                return None
            role = _role_of(el)
            ctrl = None
            cur = el
            for _ in range(4):
                if cur is None:
                    break
                r = _role_of(cur)
                if r in ("AXSlider", "AXIncrementor"):
                    ctrl = cur
                    break
                cur = _raw_attr(cur, "AXParent")
            if ctrl is None:
                return {"role": role, "ctrl_role": "", "ctrl_value": None, "ctrl_el": None, "ctrl_title": ""}
            t = _raw_attr(ctrl, "AXTitle") or _raw_attr(ctrl, "AXDescription")
            title = clean_text(t) if isinstance(t, str) else ""
            if not title:
                title = _identifier_label(_raw_attr(ctrl, "AXIdentifier"))
            v = Executor._ax_value(ctrl)
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                v = None
            return {"role": role, "ctrl_role": _role_of(ctrl), "ctrl_value": float(v) if v is not None else None,
                    "ctrl_el": ctrl, "ctrl_title": title}
        except Exception:
            return None

    @staticmethod
    def _state_str(role: str, value) -> str:
        if isinstance(value, bool):
            on = value
        elif isinstance(value, (int, float)):
            on = value != 0
        else:
            return ""
        if role in ("AXCheckBox", "AXSwitch"):
            return "[已勾选]" if on else "[未勾选]"
        if role in ("AXRadioButton", "AXImage", "AXRow", "AXCell"):
            return "[已选中]" if on else "[未选中]"
        return ""

    @staticmethod
    def _toggle_at(x: float, y: float):
        """AX hit-test at a screen point; returns {role,title,value,attr} for check/switch/radio controls
        or selectable items (AXImage/AXRow/AXCell, e.g. Finder file icons/rows), else None.

        Climbing AXParent is needed in Finder list view: the point hits the filename AXTextField, while
        AXSelected lives on the enclosing AXRow/AXCell."""
        try:
            from ApplicationServices import (AXUIElementCreateSystemWide, AXUIElementCopyElementAtPosition,
                                             AXUIElementCopyAttributeValue)
            sw = AXUIElementCreateSystemWide()
            err, el = AXUIElementCopyElementAtPosition(sw, x, y, None)
            if err != 0 or el is None:
                return None
            for _ in range(5):
                if el is None:
                    return None
                err, role = AXUIElementCopyAttributeValue(el, "AXRole", None)
                role = str(role) if err == 0 and role else ""
                if role in ("AXCheckBox", "AXSwitch", "AXRadioButton"):
                    _, t = AXUIElementCopyAttributeValue(el, "AXTitle", None)
                    _, d = AXUIElementCopyAttributeValue(el, "AXDescription", None)
                    _, v = AXUIElementCopyAttributeValue(el, "AXValue", None)
                    return {"role": role, "title": str(t or d or "")[:24], "value": v, "el": el, "attr": "AXValue"}
                if role in ("AXImage", "AXRow", "AXCell"):
                    err2, v = AXUIElementCopyAttributeValue(el, "AXSelected", None)
                    if err2 == 0 and v is not None:
                        _, t = AXUIElementCopyAttributeValue(el, "AXTitle", None)
                        _, d = AXUIElementCopyAttributeValue(el, "AXDescription", None)
                        title = str(t or d or "")[:24]
                        if not title and role in ("AXRow", "AXCell"):
                            try:
                                from .observe import _row_label
                                title = _row_label(el)[:24]
                            except Exception:
                                pass
                        return {"role": role, "title": title, "value": v, "el": el, "attr": "AXSelected"}
                errp, parent = AXUIElementCopyAttributeValue(el, "AXParent", None)
                if errp != 0 or parent is None:
                    return None
                el = parent
            return None
        except Exception:
            return None

    @staticmethod
    def _wait_front(app, timeout: float) -> bool:
        """Did `app` really become the front app? Checked live from the WindowServer (owner of the topmost
        on-screen normal window), with NSRunningApplication.isActive() as a secondary signal."""
        import Quartz as _Q
        try:
            pid = int(app.processIdentifier())
        except Exception:
            return False
        until = time.monotonic() + max(0.1, timeout)
        while True:
            try:
                wins = _Q.CGWindowListCopyWindowInfo(
                    _Q.kCGWindowListOptionOnScreenOnly | _Q.kCGWindowListExcludeDesktopElements, _Q.kCGNullWindowID) or []
                for w in wins:
                    if int(w.get("kCGWindowLayer", 0)) != 0:
                        continue
                    b = w.get("kCGWindowBounds") or {}
                    if float(b.get("Width") or 0) < 40 or float(b.get("Height") or 0) < 40:
                        continue
                    if "overlay" in str(w.get("kCGWindowOwnerName") or "").lower():
                        continue
                    if int(w.get("kCGWindowOwnerPID", 0)) == pid:
                        return True
                    break
            except Exception:
                pass
            try:
                if app.isActive():
                    return True
            except Exception:
                pass
            if time.monotonic() >= until:
                return False
            time.sleep(0.1)

    @staticmethod
    def _ax_windows(pid: int) -> list:
        from ApplicationServices import AXUIElementCreateApplication, AXUIElementCopyAttributeValue
        try:
            el = AXUIElementCreateApplication(pid)
            err, wins = AXUIElementCopyAttributeValue(el, "AXWindows", None)
            if err == 0 and wins and len(wins) > 0:
                return list(wins)
        except Exception:
            pass
        return []

    @staticmethod
    def _activate_running(app_name: str) -> str:
        """Bring an already-running app WITH at least one window to the front. Never launches the app and
        never re-opens a closed window (unlike `open -a`, which is what `open` is for).

        Electron/Chromium apps (飞书, VS Code, Chrome…) may expose no AXWindows at all while they are hidden,
        on another desktop, or mid-transition, and helper processes ('… Helper', '… ViewService') match the
        name too. So: target only the real app process; always send a real activate() even when AX shows no
        window yet; then verify the app actually came to the front (and has a window) before reporting ok."""
        from AppKit import NSWorkspace, NSApplicationActivationOptions
        from ApplicationServices import (AXUIElementCreateApplication, AXUIElementCopyAttributeValue,
                                         AXUIElementSetAttributeValue, AXUIElementPerformAction)
        want = str(app_name).strip().lower()
        if not want:
            raise ActionError("activate needs app")
        ws = NSWorkspace.sharedWorkspace()
        cands = [a for a in ws.runningApplications() if app_matches(a, want)]
        if not cands:
            raise ActionError(f"应用 {app_name!r} 当前没有运行；activate 不会新开应用（要打开请用 open app {app_name}）")
        cands.sort(key=lambda a: activate_priority(a, want))
        regular = [a for a in cands if app_is_regular(a)]
        pool = regular or cands
        deadline = time.monotonic() + 0.6          # a just-launched app may take a moment to create its window
        while True:
            with_windows = []
            for a in pool:
                try:
                    el = AXUIElementCreateApplication(a.processIdentifier())
                    err, wins = AXUIElementCopyAttributeValue(el, "AXWindows", None)
                    if err == 0 and wins and len(wins) > 0:
                        with_windows.append((a, el, wins[0]))
                except Exception:
                    continue
            if with_windows or time.monotonic() >= deadline:
                break
            time.sleep(0.12)
        if with_windows:
            a, el, win = with_windows[0]
            try:
                AXUIElementPerformAction(win, "AXRaise")
                AXUIElementSetAttributeValue(el, "AXFrontmost", True)
            except Exception:
                pass
        else:
            a = pool[0]
        try:
            a.unhide()                              # no-op unless the app was hidden (cmd+h)
        except Exception:
            pass
        try:
            a.activateWithOptions_(NSApplicationActivationOptions(3))
        except Exception:
            pass
        if not Executor._wait_front(a, 1.6 if with_windows else 1.4):
            if not with_windows:
                raise ActionError(f"应用 {app_name!r} 正在运行但没有打开的窗口；activate 不会新开窗口（要打开窗口请用 open app {app_name}）")
            raise ActionError(f"已请求切换到 {app_name!r}，但它没有来到前台（窗口可能在其他桌面或被隐藏）；"
                              f"可以再试一次 activate，或直接 click 它的窗口 / 用 open app {app_name}")
        if not with_windows:
            # came to the front without AX having shown a window yet (e.g. Space switch): confirm it has one
            pid = int(a.processIdentifier())
            until = time.monotonic() + 0.8
            while True:
                if Executor._ax_windows(pid):
                    break
                if time.monotonic() >= until:
                    raise ActionError(f"应用 {app_name!r} 正在运行但没有打开的窗口；activate 不会新开窗口（要打开窗口请用 open app {app_name}）")
                time.sleep(0.1)
        return str(a.localizedName() or app_name)

    def overlay_action(self, d: dict) -> None:
        if self.overlay:
            self.overlay.action(**d)

    @staticmethod
    def _resolve_point(a: dict, obs, scr_w: float, scr_h: float) -> tuple[float, float]:
        """x/y coordinates, or the center of AX element #id (when x/y are omitted)."""
        if a.get("x") is not None or a.get("y") is not None:
            return _num(a, "x", 0, scr_w), _num(a, "y", 0, scr_h)
        eid = a.get("id")
        if eid is not None and obs is not None:
            try:
                el = obs.elements.get(int(eid))
            except Exception:
                el = None
            if el is not None and el.frame:
                fx, fy, fw, fh = el.frame
                return fx + fw / 2.0, fy + fh / 2.0
            raise ActionError(f"元素 #{eid} 没有可用的坐标框；请给 x,y 或先用 look")
        raise ActionError("missing/invalid x")

    @staticmethod
    def _front_pid(app_name: str | None = None) -> int:
        from AppKit import NSWorkspace
        if app_name:
            for a in NSWorkspace.sharedWorkspace().runningApplications():
                if app_matches(a, app_name):
                    return int(a.processIdentifier())
            return 0
        try:
            from .observe import Observer
            a = Observer.front_app()
            return int(a.processIdentifier()) if a is not None else 0
        except Exception:
            return 0

    @staticmethod
    def _front_app_meta() -> tuple[str, str]:
        try:
            from .observe import Observer
            a = Observer.front_app()
            if a is not None:
                return str(a.localizedName() or ""), str(a.bundleIdentifier() or "")
        except Exception:
            pass
        return "", ""

    def _menu_path_sync(self, items: list[str], app_name: str | None = None) -> str:
        """Walk an already-open menu hierarchy by AX titles (handles nested submenus like Open With > App)."""
        from ApplicationServices import AXUIElementPerformAction
        from .observe import collect_menu_items
        pid = self._front_pid(app_name)
        if not pid:
            raise ActionError(f"menu: 找不到目标应用 {app_name or '（前台应用）'}")
        for idx, label in enumerate(items):
            last = idx == len(items) - 1
            target = _norm_menu_title(label)
            item = None
            deadline = time.monotonic() + 1.3
            while True:
                cands = collect_menu_items(pid)
                exact = [c for c in cands if _norm_menu_title(c.get("title")) == target]
                if not exact:
                    exact = [c for c in cands if target and (target in _norm_menu_title(c.get("title"))
                                                              or _norm_menu_title(c.get("title")) in target)]
                if exact:
                    item = exact[0]
                    break
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.06)
            if item is None:
                avail = [c.get("title") for c in collect_menu_items(pid)][:12]
                raise ActionError(f"menu: 没找到菜单项 {label!r}（当前可见菜单项: {avail or '无'}）；"
                                  f"确认菜单已打开（可先 right_click），或改用 open app+path")
            node = item["node"]
            if not last:
                err = AXUIElementPerformAction(node, "AXShowMenu")
                if err != 0:
                    err = AXUIElementPerformAction(node, "AXPress")
                fr = item.get("frame")
                if err != 0 and fr:
                    self._move_pointer(fr[0] + fr[2] / 2.0, fr[1] + fr[3] / 2.0)
                if err != 0 and not fr:
                    raise ActionError(f"menu: 无法展开菜单项 {label!r}（AXShowMenu/AXPress 失败 {err}）")
                time.sleep(0.10)
            else:
                if item.get("enabled") is False:
                    raise ActionError(f"menu: 菜单项 {label!r} 当前是禁用状态，无法选择")
                err = AXUIElementPerformAction(node, "AXPress")
                if err != 0:
                    fr = item.get("frame")
                    if fr:
                        self._click_sync(fr[0] + fr[2] / 2.0, fr[1] + fr[3] / 2.0, "left", 1)
                    else:
                        raise ActionError(f"menu: AXPress 菜单项 {label!r} 失败({err})，且没有坐标可点击")
                time.sleep(0.10)
        return "menu " + " > ".join(items)

    @staticmethod
    def _app_front_pid(app_name: str) -> int:
        """PID of the app that is currently front and owns a window, matching app_name; 0 if not front yet."""
        import AppKit
        try:
            from .observe import Observer
            front = Observer.front_app()
            if front is None or not app_matches(front, app_name):
                return 0
            pid = int(front.processIdentifier())
            from ApplicationServices import AXUIElementCreateApplication, AXUIElementCopyAttributeValue
            err, wins = AXUIElementCopyAttributeValue(AXUIElementCreateApplication(pid), "AXWindows", None)
            if err == 0 and wins and len(wins) > 0:
                return pid
        except Exception:
            pass
        return 0

    async def _wait_app_front(self, app_name: str, timeout: float = 1.8) -> bool:
        """Wait until `app_name` is front with at least one window (after open/launch, activation is async)."""
        deadline = time.monotonic() + timeout
        while True:
            if await asyncio.to_thread(self._app_front_pid, app_name):
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(0.08)

    async def execute(self, a: dict, obs=None, task=None) -> dict:
        """Execute one action dict. Returns {ok, error?, ms, label}."""
        t0 = time.perf_counter()
        op = str(a.get("op") or "").strip().lower()
        cancel: asyncio.Event | None = getattr(task, "cancel_event", None)
        goal = str(getattr(task, "goal", "") or "")
        label = op
        toggle = None
        feedback = ""
        try:
            if op not in OPS:
                raise ActionError(f"unknown op {op!r}; use one of {', '.join(OPS)}")
            if op.startswith('card') or op == 'effect':
                raise ActionError('Genie 卡片和特效需要 App 桥接执行器')
            if op in ("click", "double_click", "right_click"):
                x, y = self._resolve_point(a, obs, self.screen_w, self.screen_h)
                if op == "double_click":
                    count, button = 2, "left"
                    label = f"double_click ({int(x)},{int(y)})"
                elif op == "right_click":
                    count, button = 1, "right"
                    label = f"right_click ({int(x)},{int(y)})"
                else:
                    count = int(a.get("count") or 1)
                    if count not in (1, 2, 3):
                        count = max(1, min(3, count))
                    button = "right" if str(a.get("button") or "").lower() == "right" else "left"
                    label = f"click ({int(x)},{int(y)})" + (f" ×{count}" if count in (2, 3) else "") + (" right" if button == "right" else "")
                tog0 = None
                sl0 = None
                if button == "left" and count == 1:
                    tog0 = await asyncio.to_thread(self._toggle_at, x, y)
                    if tog0:
                        b_s = self._state_str(tog0["role"], tog0["value"])
                        label += f" [{tog0['role']} \"{tog0['title']}\" {b_s}]"
                    else:
                        sl0 = await asyncio.to_thread(self._slider_hit, x, y)
                        if sl0 and sl0.get("ctrl_el") is not None:
                            label += f" [AXSlider \"{sl0.get('ctrl_title') or sl0.get('ctrl_role') or ''}\" 值={_fmt_num(sl0.get('ctrl_value'))}]"
                self.overlay_action(dict(op="click", x=x, y=y, label=label))
                await asyncio.to_thread(self._click_sync, x, y, button, count)
                if tog0:
                    await asyncio.sleep(0.07)
                    if tog0.get("attr") == "AXSelected":
                        after_v = await asyncio.to_thread(self._ax_selected, tog0["el"])
                    else:
                        after_v = await asyncio.to_thread(self._ax_value, tog0["el"])
                    a_s = self._state_str(tog0["role"], after_v)
                    label += f" → {a_s}"
                    toggle = {"role": tog0["role"], "title": tog0["title"],
                              "before": tog0["value"] if isinstance(tog0["value"], (int, float)) else None,
                              "after": after_v if isinstance(after_v, (int, float)) else None}
                elif sl0 is not None and sl0.get("ctrl_el") is not None:
                    # clicking a slider track does not move the thumb on macOS: read the value back and say so
                    await asyncio.sleep(0.10)
                    v1 = await asyncio.to_thread(self._ax_value, sl0["ctrl_el"])
                    if isinstance(v1, (int, float)) and not isinstance(v1, bool):
                        v1 = float(v1)
                        sname = sl0.get("ctrl_title") or sl0.get("ctrl_role") or "滑动条"
                        if _values_differ(sl0.get("ctrl_value"), v1):
                            feedback = f"滑动条「{sname}」的值 {_fmt_num(sl0.get('ctrl_value'))} → {_fmt_num(v1)}"
                            label += f" → 值 {_fmt_num(sl0.get('ctrl_value'))}→{_fmt_num(v1)}"
                        else:
                            feedback = (f"点击滑动条没有改变值（仍为 {_fmt_num(v1)}）：点轨道不会移动滑块；"
                                        f"请改用 axset 设值，或按住滑块(thumb)拖动")
                            label += " → 值未变化"
                elif op in ("double_click", "click") and count in (2, 3):
                    await asyncio.sleep(0.06)
                    try:
                        from .observe import focused_info, selection_summary
                        fb0 = await asyncio.to_thread(focused_info)
                        if fb0.get("selected_text") or fb0.get("range"):
                            feedback = selection_summary(fb0)
                            label += f" → {feedback[:80]}"
                    except Exception:
                        pass
            elif op == "move":
                x, y = _num(a, "x", 0, self.screen_w), _num(a, "y", 0, self.screen_h)
                label = f"move ({int(x)},{int(y)})"
                self.overlay_action(dict(op="move", label=label))
                await asyncio.to_thread(self._move_pointer, x, y)
            elif op == "drag":
                x, y = _num(a, "x", 0, self.screen_w), _num(a, "y", 0, self.screen_h)
                x2, y2 = _num(a, "to_x", 0, self.screen_w), _num(a, "to_y", 0, self.screen_h)
                dur = max(80.0, min(1500.0, float(a.get("duration_ms") or 260)))
                label = f"drag ({int(x)},{int(y)})→({int(x2)},{int(y2)})"
                self.overlay_action(dict(op="drag", **{"from": [x, y], "to": [x2, y2], "label": label}))
                # readback so a missed slider drag is visible to the model instead of looking like "nothing happened"
                hit_s0 = await asyncio.to_thread(self._slider_hit, x, y)
                hit_e0 = await asyncio.to_thread(self._slider_hit, x2, y2)
                ctrl0, ctrl_at = None, None
                if hit_s0 and hit_s0.get("ctrl_el") is not None:
                    ctrl0, ctrl_at = hit_s0, (x, y)
                elif hit_e0 and hit_e0.get("ctrl_el") is not None:
                    ctrl0, ctrl_at = hit_e0, (x2, y2)
                await asyncio.to_thread(self._drag_sync, x, y, x2, y2, dur)
                try:
                    await asyncio.sleep(0.12)
                    if ctrl0 is not None:
                        v_before = ctrl0.get("ctrl_value")
                        v_after = await asyncio.to_thread(self._ax_value, ctrl0["ctrl_el"])
                        if not isinstance(v_after, (int, float)) or isinstance(v_after, bool):
                            after_hit = await asyncio.to_thread(self._slider_hit, ctrl_at[0], ctrl_at[1])
                            v_after = after_hit.get("ctrl_value") if after_hit else None
                        name = ctrl0.get("ctrl_title") or ctrl0.get("ctrl_role") or "滑动条"
                        if v_after is not None and _values_differ(v_before, v_after):
                            feedback = f"滑动条「{name}」的值 {_fmt_num(v_before)} → {_fmt_num(v_after)}（拖拽生效）"
                            label += f" → {name} 值 {_fmt_num(v_before)}→{_fmt_num(v_after)}"
                        else:
                            fb = f"滑动条「{name}」值未变化（仍为 {_fmt_num(v_after)}）"
                            if hit_s0 is not None and hit_s0.get("ctrl_el") is None and (hit_s0.get("role") or "") in _GENERIC_HIT_ROLES:
                                fb += f"：起点 ({int(x)},{int(y)}) 命中的是 {hit_s0.get('role') or '空白'}，没落在滑动条上"
                            else:
                                fb += "：起点可能没按在滑块(thumb)上或拖动距离不对"
                            feedback = fb + "；改用 axset 设值，或按 AXSlider @frame 里滑块当前位置重拖，不要原样重试同一坐标"
                            label += f" → {name} 值未变化"
                    elif hit_s0 is not None and (hit_s0.get("role") or "") in _GENERIC_HIT_ROLES:
                        r0 = hit_s0.get("role") or "空白"
                        feedback = (f"拖拽起点 ({int(x)},{int(y)}) 命中的是 {r0}，不是滑动条/可调控件。若目标是滑动条，说明拖歪了："
                                    f"请用观察里 AXSlider 元素的 @frame 重新取起点，或直接用 axset 设值")
                except Exception:
                    pass
            elif op == "type":
                text = str(a.get("text") or "")
                if not text:
                    raise ActionError("type needs text")
                sub = await asyncio.to_thread(self._focused_subrole)
                if sub == "AXSecureTextField":
                    raise ActionError("focused field is a secure password field; refusing to type")
                label = f"type \"{text[:60]}\""
                sel_before = ""
                try:
                    from .observe import focused_info, selection_summary
                    info0 = await asyncio.to_thread(focused_info)
                    if info0.get("selected_text"):
                        sel_before = str(info0["selected_text"])
                        label += f"（替换选区 {sel_before[:40]!r}）"
                except Exception:
                    pass
                self.overlay_action(dict(op="type", text=text[:60]))
                before = await asyncio.to_thread(self._focused_value)
                await asyncio.to_thread(self._type_sync, text)
                if before is not None:
                    await asyncio.sleep(0.07)
                    after = await asyncio.to_thread(self._focused_value)
                    if after is not None and after == before and text.strip():
                        # the paste did not land (or the field is not editable); try direct Unicode key events
                        await asyncio.to_thread(self._type_unicode_sync, text)
                if a.get("submit") is True or str(a.get("submit")).lower() == "true":
                    await asyncio.to_thread(self._key_sync, "enter")
                    label += " + enter"
                try:
                    from .observe import focused_info, selection_summary
                    await asyncio.sleep(0.05)
                    info1 = await asyncio.to_thread(focused_info)
                    feedback = selection_summary(info1)
                except Exception:
                    feedback = ""
            elif op == "key":
                combo = str(a.get("combo") or "")
                _parse_combo(combo)   # validate before overlay
                gate = close_shortcut_gate(combo, goal)
                if gate:
                    raise ActionError(gate)
                if combo_parts(combo) in CLOSE_COMBOS and task is not None:
                    used = int(getattr(task, "close_shortcuts_used", 0))
                    gate2 = close_repeat_gate(combo, goal, used)
                    if gate2:
                        raise ActionError(gate2)
                label = f"key {combo}"
                space_dir = _space_switch_direction(combo)
                space_before = None
                if space_dir:
                    from .observe import visible_space_signature
                    space_before = await asyncio.to_thread(visible_space_signature)
                self.overlay_action(dict(op="key", label=label))
                await asyncio.to_thread(self._key_sync, combo)
                if combo_parts(combo) in CLOSE_COMBOS and task is not None:
                    task.close_shortcuts_used = int(getattr(task, "close_shortcuts_used", 0)) + 1
                if combo_parts(combo) in (frozenset({"cmd", "c"}), frozenset({"cmd", "x"})):
                    feedback = "已发送复制/剪切快捷键（界面不会变化是正常的；下一步切到目标位置按 cmd+v 粘贴，不要重复按）"
                if space_dir:
                    # desktop-switch animation takes ~0.5-1.2 s; wait for visible windows to change so the
                    # next observation sees the new Space (otherwise the model thinks the key failed and
                    # starts ping-ponging ctrl+left / ctrl+right).
                    from .observe import visible_space_signature, space_owner_summary
                    changed = False
                    await asyncio.sleep(1.05)          # Space slide animation takes ~0.8-1.2 s
                    deadline = time.monotonic() + 1.2
                    after = await asyncio.to_thread(visible_space_signature)
                    while time.monotonic() < deadline and after == space_before:
                        await asyncio.sleep(0.10)
                        after = await asyncio.to_thread(visible_space_signature)
                    if after != space_before and after:
                        changed = True
                    # wait until the visible-window set stops changing (animation finished) so the next
                    # observation sees the final desktop, not a half-slid mix of both spaces
                    settle_until = time.monotonic() + 0.4
                    last = after
                    while time.monotonic() < settle_until:
                        await asyncio.sleep(0.10)
                        cur = await asyncio.to_thread(visible_space_signature)
                        if cur != last:
                            last = cur
                            settle_until = time.monotonic() + 0.35
                        after = cur
                    if after != space_before and after:
                        changed = True
                    if changed:
                        feedback = f"桌面已切换（当前可见窗口：{space_owner_summary(after)}）"
                        label += " → 桌面已切换"
                    else:
                        feedback = "桌面未变化（可能已经在最左/最右桌面，或当前只有一个桌面）"
                        label += " → 桌面未变化"
            elif op == "select_all":
                label = "select_all (cmd+a)"
                self.overlay_action(dict(op="key", label=label))
                await asyncio.to_thread(self._key_sync, "cmd+a")
                await asyncio.sleep(0.08)
                from .observe import focused_info, selection_summary
                feedback = await asyncio.to_thread(selection_summary, await asyncio.to_thread(focused_info))
                label += f" → {feedback[:90]}"
            elif op == "select_line":
                line_val = a.get("line")
                line_n = None
                if line_val not in (None, ""):
                    try:
                        line_n = int(line_val)
                    except Exception:
                        raise ActionError("select_line: line 必须是整数")
                    if not (1 <= line_n <= 1000000):
                        raise ActionError("select_line: line 超出范围")
                    app_name, bundle = await asyncio.to_thread(self._front_app_meta)
                    if not _code_editor_app(app_name, bundle):
                        raise ActionError(f"select_line 带行号目前只支持 VS Code 类编辑器（当前前台：{app_name or '?'}）；"
                                          f"其他应用请用 key/type/click 定位")
                    self.overlay_action(dict(op="key", label=f"select_line {line_n}"))
                    await asyncio.to_thread(self._key_sync, "ctrl+g")
                    await asyncio.sleep(0.12)
                    await asyncio.to_thread(self._type_sync, str(line_n))
                    await asyncio.sleep(0.05)
                    await asyncio.to_thread(self._key_sync, "enter")
                    await asyncio.sleep(0.14)
                    label = f"select_line {line_n}"
                else:
                    label = "select_line"
                self.overlay_action(dict(op="key", label=label))
                await asyncio.to_thread(self._key_sync, "cmd+left")
                await asyncio.sleep(0.03)
                await asyncio.to_thread(self._key_sync, "cmd+shift+right")
                await asyncio.sleep(0.08)
                from .observe import focused_info, selection_summary
                feedback = await asyncio.to_thread(selection_summary, await asyncio.to_thread(focused_info))
                label += f" → {feedback[:90]}"
            elif op == "select_text":
                text = str(a.get("text") or "")
                if not text:
                    raise ActionError("select_text needs text")
                self.overlay_action(dict(op="key", label=f'select_text "{text[:30]}"'))
                await asyncio.to_thread(self._key_sync, "cmd+f")
                await asyncio.sleep(0.16)
                await asyncio.to_thread(self._key_sync, "cmd+a")
                await asyncio.sleep(0.03)
                await asyncio.to_thread(self._type_sync, text)
                await asyncio.sleep(0.16)
                await asyncio.to_thread(self._key_sync, "enter")
                await asyncio.sleep(0.10)
                await asyncio.to_thread(self._key_sync, "esc")
                await asyncio.sleep(0.10)
                label = f'select_text "{text[:40]}"'
                from .observe import focused_info, selection_summary
                feedback = await asyncio.to_thread(selection_summary, await asyncio.to_thread(focused_info))
                label += f" → {feedback[:90]}"
            elif op == "scroll":
                direction = str(a.get("direction") or "down").lower()
                amount = float(a.get("amount") or 400)
                amount = max(20.0, min(6000.0, amount))
                if a.get("x") is not None and a.get("y") is not None:
                    await asyncio.to_thread(self._move_pointer, _num(a, "x", 0, self.screen_w), _num(a, "y", 0, self.screen_h))
                    await asyncio.sleep(0.02)
                label = f"scroll {direction} {int(amount)}px"
                self.overlay_action(dict(op="scroll", label=label))
                await asyncio.to_thread(self._scroll_sync, direction, amount)
            elif op == "menu":
                items = a.get("items")
                if items is None:
                    items = a.get("menu_path") or a.get("path")
                if isinstance(items, str):
                    items = [items]
                if not isinstance(items, (list, tuple)) or not items:
                    raise ActionError("menu needs items: 菜单项标题路径，例如 [\"Open With\", \"Visual Studio Code\"]")
                clean_items = [str(x).strip() for x in items if str(x).strip()]
                if not clean_items:
                    raise ActionError("menu needs items")
                label = "menu " + " > ".join(clean_items)
                self.overlay_action(dict(op="open", label=label))
                await asyncio.to_thread(self._menu_path_sync, clean_items, a.get("app"))
            elif op == "activate":
                app = a.get("app")
                if not app:
                    raise ActionError("activate needs app")
                label = f"activate app {app}"
                self.overlay_action(dict(op="open", label=label))
                await asyncio.to_thread(self._activate_running, str(app))
            elif op == "open":
                app, url, path = a.get("app"), a.get("url"), a.get("path")
                import os as _os
                if path and not url:
                    path = _os.path.expanduser(str(path))
                if app and (path or url):
                    tgt = str(path or url)
                    if str(app).startswith("-") or tgt.startswith("-") or len(tgt) > 2000:
                        raise ActionError("open: app/path 参数不合法")
                    args = ["/usr/bin/open", "-a", str(app), tgt]
                    label = f"open {tgt[:48]} with app {app}"
                elif app:
                    if str(app).startswith("-"):
                        raise ActionError("open: app 参数不合法")
                    args = ["/usr/bin/open", "-a", str(app)]
                    label = f"open app {app}"
                elif url:
                    if str(url).startswith("-"):
                        raise ActionError("open: url 参数不合法")
                    args = ["/usr/bin/open", str(url)]
                    label = f"open url {str(url)[:60]}"
                elif path:
                    if str(path).startswith("-"):
                        raise ActionError("open: path 参数不合法")
                    args = ["/usr/bin/open", str(path)]
                    label = f"open {str(path)[:60]}"
                else:
                    raise ActionError(f"{op} needs app, url or path")
                self.overlay_action(dict(op="open", label=label))
                proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                try:
                    out, err = await asyncio.wait_for(proc.communicate(), timeout=8)
                except asyncio.TimeoutError:
                    proc.kill()
                    raise ActionError("open timed out")
                if proc.returncode != 0:
                    raise ActionError((err or out or b"").decode("utf-8", "replace").strip()[:160] or f"open failed rc={proc.returncode}")
                if app:
                    ok_front = await self._wait_app_front(str(app), 1.8)
                    if ok_front:
                        label += "（已到前台）"
                    else:
                        label += "（启动/激活中，请稍候观察）"
            elif op == "shell":
                command = str(a.get("command") or "").strip()
                if not command:
                    raise ActionError("shell needs command")
                from ...tools import shell as shell_tool
                ask, tier = shell_tool.needs_asking(command)
                if ask:
                    word = shell_tool.TIER_WORD.get(tier, tier)
                    raise ActionError(
                        f"这条命令需要用户确认（{word}）：{command[:120]}。"
                        f"请先调用 ask 向用户说明要运行的命令和影响，用户同意后再执行；不要用别的工具绕过确认。")
                label = f"shell {command[:60]}"
                self.overlay_action(dict(op="shell", label=label))
                try:
                    out = await shell_tool._execute(command, str(a.get("cwd") or ""), int(a.get("timeout") or 20))
                except Exception as exc:  # ToolError / OSError
                    raise ActionError(f"shell 执行失败: {exc}")
                feedback = " ".join(str(out or "").split())[:500]
            elif op in ("axpress", "axset", "axfocus"):
                eid = int(a.get("id") or 0)
                el = obs.elements.get(eid) if obs is not None else None
                if el is None:
                    raise ActionError(f"元素 #{eid} 不在本轮 AX 元素表里")
                if el.frame:
                    self.overlay_action(dict(op="box", rect=list(el.frame), label=f"{el.role} \"{el.title[:24]}\""))
                if op == "axpress":
                    label = f"axpress #{eid} {el.role} \"{el.title[:24]}\""
                    tog_roles = ("AXCheckBox", "AXSwitch", "AXRadioButton")
                    before_v = self._ax_value(el.el) if el.role in tog_roles else None
                    if el.role in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox") and el.frame:
                        # AXPress on a web/app text field often sets AXFocused without real keyboard focus;
                        # a real click at its center reliably focuses it so the next `type` lands.
                        cx = el.frame[0] + el.frame[2] / 2
                        cy = el.frame[1] + el.frame[3] / 2
                        await asyncio.to_thread(self._click_sync, cx, cy, "left", 1)
                    else:
                        from ApplicationServices import AXUIElementPerformAction
                        err = AXUIElementPerformAction(el.el, "AXPress")
                        if err == 0 and el.role == "AXMenuItem":
                            # a menu item that owns a submenu needs AXShowMenu to open it; AXPress alone
                            # often just highlights/closes it (root cause of the Open With flapping)
                            try:
                                kids = AXUIElementCopyAttributeValue(el.el, "AXChildren", None)
                                sub = kids[1] if isinstance(kids, tuple) and len(kids) > 1 else None
                                if sub and len(sub) > 0:
                                    e2 = AXUIElementPerformAction(el.el, "AXShowMenu")
                                    if e2 == 0:
                                        label += "（展开子菜单）"
                            except Exception:
                                pass
                        if err != 0:
                            hint = ""
                            if el.frame:
                                hint = f"；可改用 click x={int(el.frame[0] + el.frame[2] / 2)} y={int(el.frame[1] + el.frame[3] / 2)}"
                            raise ActionError(f"AXPress 失败({err}){hint}")
                    if el.role in tog_roles:
                        await asyncio.sleep(0.06)
                        after_v = self._ax_value(el.el)
                        label += f" {self._state_str(el.role, before_v)}→{self._state_str(el.role, after_v)}"
                        toggle = {"role": el.role, "title": el.title,
                                  "before": before_v if isinstance(before_v, (int, float)) else None,
                                  "after": after_v if isinstance(after_v, (int, float)) else None}
                    elif el.role in ("AXMenuItem", "AXTextField", "AXTextArea"):
                        await asyncio.sleep(0.06)
                        try:
                            from .observe import focused_info, selection_summary
                            fb = await asyncio.to_thread(focused_info)
                            if el.role == "AXMenuItem" and not fb.get("selected_text"):
                                pass
                            elif fb.get("selected_text") or fb.get("range"):
                                feedback = selection_summary(fb)
                                label += f" → {feedback[:70]}"
                        except Exception:
                            pass
                elif op == "axfocus":
                    label = f"axfocus #{eid} {el.role} \"{el.title[:24]}\""
                    from ApplicationServices import AXUIElementSetAttributeValue
                    err = AXUIElementSetAttributeValue(el.el, "AXFocused", True)
                    if err != 0:
                        raise ActionError(f"AXFocused 设置失败({err})；可改用 click 其中心坐标")
                else:
                    value = a.get("value")
                    if value is None:
                        value = ""
                    label = f"axset #{eid} = \"{str(value)[:30]}\""
                    from ApplicationServices import AXUIElementSetAttributeValue
                    cur_v = self._ax_value(el.el)
                    set_v: Any = str(value)
                    if el.role in ("AXSlider", "AXIncrementor"):
                        # sliders take a numeric AXValue; a string fails with -25205 on Finder panels
                        try:
                            set_v = float(str(value).strip())
                        except Exception:
                            raise ActionError(f"axset: {el.role} 需要数字值（当前值 {_fmt_num(cur_v)}）；"
                                              f"例如 value=\"60\" 或 \"0.5\"")
                    err = AXUIElementSetAttributeValue(el.el, "AXValue", set_v)
                    if err != 0:
                        raise ActionError(f"AXValue 设置失败({err})；可改用 click 后 type")
                    if el.role in ("AXSlider", "AXIncrementor"):
                        await asyncio.sleep(0.08)
                        after_v = await asyncio.to_thread(self._ax_value, el.el)
                        if isinstance(after_v, (int, float)) and not isinstance(after_v, bool):
                            feedback = f"{el.title or el.role} 的值 {_fmt_num(cur_v)} → {_fmt_num(after_v)}"
                            label += f" → 值 {_fmt_num(cur_v)}→{_fmt_num(after_v)}"
            elif op == "wait":
                seconds = WAIT_SECONDS[getattr(task, 'wait_streak', 0)]
                label = f'wait {seconds}s'
                await wait_for_ui(seconds, cancel)
            elif op == "look":
                label = "look（看截图）"
            elif op in ("done", "ask"):
                label = op
            if op not in ("done", "ask", "look") and self.observer is not None and hasattr(self.observer, "invalidate"):
                self.observer.invalidate()      # any stale prefetched observation is no longer valid
            ms = round((time.perf_counter() - t0) * 1000, 1)
            out = {"ok": True, "ms": ms, "label": label, "op": op}
            if toggle is not None:
                out["toggle"] = toggle
            if feedback:
                out["feedback"] = feedback
            return out
        except ActionError as e:
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"ok": False, "error": str(e), "ms": ms, "label": label, "op": op}
        except Exception as e:  # noqa: BLE001
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"ok": False, "error": f"{type(e).__name__}: {e}", "ms": ms, "label": label, "op": op}
