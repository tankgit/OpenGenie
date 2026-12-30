"""Observation for the backend planner: a compact AX element tree + an on-demand screenshot.

AX (Accessibility) is the fast channel: every interactive control with its role, title and frame in
global screen points (typically 20–70 ms, text only). The screenshot is captured **on demand**:
- auto (default): only when AX is sparse (< image_min_elements elements) or when the planner asks
  for it (the model emits `look`), because a text-only turn skips ~180 ms of capture and ~350–450 ms
  of image prefill/TTFT at the model;
- always: attach every observation (old behaviour); off: never; file:<path>: fixed image (tests).
When a screenshot is attached it is downscaled to point size so 1 px == 1 pt, and the overlay window
is hidden for the capture so the model never sees LivePilot's own pill/ripple.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

try:
    from ApplicationServices import (AXUIElementCreateApplication, AXUIElementCopyAttributeValue,
                                     AXUIElementCopyMultipleAttributeValues, AXValueGetValue, AXValueGetType,
                                     AXIsProcessTrusted)
    from AppKit import NSWorkspace
    from Quartz import (CGPreflightScreenCaptureAccess, CGEventCreate, CGEventGetLocation, CGMainDisplayID,
                        CGDisplayBounds, CGWindowListCopyWindowInfo, kCGWindowListOptionOnScreenOnly,
                        kCGWindowListExcludeDesktopElements, kCGNullWindowID)
except Exception as _imp_err:  # pragma: no cover - only on non-macOS
    raise

from PIL import Image, ImageChops

from .layout import rect_text

AX_ATTRS = ["AXRole", "AXSubrole", "AXTitle", "AXValue", "AXDescription", "AXPosition", "AXSize",
            "AXEnabled", "AXFocused", "AXChildren", "AXPlaceholderValue", "AXSelected", "AXIdentifier"]
# Auxiliary windows of the front app (Finder "View Options" floating panel, inspectors, sheets, dialogs).
# They are separate AXWindows that never show up in AXFocusedWindow, so walking only the focused window
# hides their controls (e.g. the icon-size slider) from the planner.
AUX_WINDOW_SUBROLES = {"AXSystemFloatingWindow", "AXFloatingWindow", "AXDialog", "AXSystemDialog",
                       "AXSheet", "AXPanel", "AXPopUpWindow", "AXDrawer"}
AUX_WINDOW_ROLES = {"AXSheet", "AXDialog"}
AUX_WINDOW_LABEL = {"AXSystemFloatingWindow": "浮动窗口", "AXFloatingWindow": "浮动窗口", "AXDialog": "对话框",
                    "AXSystemDialog": "对话框", "AXSheet": "表单", "AXPanel": "面板", "AXPopUpWindow": "弹出窗口",
                    "AXDrawer": "抽屉"}
PT, SZ = 1, 2
# small discrete text items (calendar day cells, popup labels, tags…) print their @frame so the model can
# click them directly (click {id:N} or the centre); long paragraph text stays frame-less to save prompt space
TEXT_FRAME_MAX_W = 140
TEXT_FRAME_MAX_H = 32
INTERACTIVE = {
    "AXButton", "AXCheckBox", "AXRadioButton", "AXMenuButton", "AXPopUpButton", "AXTextField",
    "AXTextArea", "AXSearchField", "AXComboBox", "AXSlider", "AXTab", "AXLink", "AXMenuItem",
    "AXDisclosureTriangle", "AXIncrementor", "AXColorWell", "AXSwitch",
}
TEXT_ROLES = {"AXStaticText", "AXHeading"}
SELECT_ROLES = {"AXRow", "AXCell", "AXImage", "AXOutline"}
SKIP_ROLES = {"AXScrollBar", "AXSplitter", "AXGrowArea", "AXValueIndicator", "AXRuler", "AXHelpTag",
              "AXMenuBar", "AXUnknown"}
# Invisible bidi / zero-width control characters that macOS puts into some AX values (e.g. Calculator's "‎1‎×‎3")
_INVISIBLE = dict.fromkeys(map(ord, "‎‏‪‫‬‭‮⁦⁧⁨⁩​‌‍﻿"), None)


@dataclass
class Element:
    id: int
    el: object
    role: str
    title: str
    frame: tuple[float, float, float, float] | None


@dataclass
class Observation:
    t_ms: float = 0.0
    ax_ms: float = 0.0
    shot_ms: float = 0.0
    app_name: str = ""
    app_bundle: str = ""
    pid: int = 0
    window_title: str = ""
    window_id: int = 0
    window_frame: tuple[float, float, float, float] | None = None
    screen_w: int = 0
    screen_h: int = 0
    pointer: tuple[float, float] | None = None
    elements: dict[int, Element] = field(default_factory=dict)
    ax_text: str = ""
    n_elements: int = 0
    screenshot: bytes | None = None
    shot_w: int = 0
    shot_h: int = 0
    shot_note: str = ""
    shot_fp: bytes = b""             # downscaled grayscale fingerprint of the screenshot (perceptual diff)
    shot_fp_size: tuple[int, int] = (0, 0)
    image_reason: str = ""          # why an image is attached / why not: look|sparse|always|file|off|ax_sufficient|disabled
    sig: str = ""
    focused_text: str = ""
    trusted: bool = True
    candidates: list = field(default_factory=list)
    no_window: bool = False
    truncated: bool = False
    ax_total: int = 0
    interactive_n: int = 0
    desktop_summary: str = ""
    desktop_sig: str = ""
    ax_sig: str = ""                 # state signature WITHOUT screenshot (for progress/no-change checks)
    windows: dict[int, dict] = field(default_factory=dict)
    visible_areas: list[tuple] = field(default_factory=list)
    group_input: str | None = None  # App input sequence at capture, not part of the model prompt

    @property
    def has_image(self) -> bool:
        return bool(self.screenshot)


def clean_text(s: str) -> str:
    """Strip invisible bidi/zero-width marks and collapse whitespace."""
    return " ".join(str(s).translate(_INVISIBLE).split())


def should_capture_screenshot(mode: str, n_elements: int, force_image: bool, min_elements: int = 8,
                              allow_image: bool = True, self_drawn: bool = False) -> tuple[bool, str]:
    """Pure policy: (capture?, reason)."""
    mode = (mode or "auto").strip()
    if mode == "off":
        return False, "off"
    if mode.startswith("file:"):
        return True, "file"
    if not allow_image:
        return False, "idle"
    if mode == "always":
        return True, "always"
    if force_image:
        return True, "look"
    if n_elements < min_elements:
        return True, "sparse"
    if self_drawn:
        return True, "self_drawn"
    return False, "ax_sufficient"


def is_self_drawn(chosen: list[dict], interactive: int, win_frame) -> bool:
    """A window whose AX tree is basically one large image + a few buttons/texts (custom-drawn dialog /
    webview form, e.g. Feishu's create-event dialog). Its fields are not in AX at all, so the screenshot
    is the only way to see them — attach it automatically even when the element count looks 'sufficient'."""
    if not win_frame or not chosen:
        return False
    try:
        _wx, _wy, ww, wh = [float(v) for v in win_frame]
    except Exception:
        return False
    if ww <= 0 or wh <= 0:
        return False
    big_img = False
    for c in chosen:
        fr = c.get("frame")
        if c.get("role") == "AXImage" and fr and fr[2] * fr[3] >= 0.45 * ww * wh:
            big_img = True
            break
    if not big_img:
        return False
    n_text = sum(1 for c in chosen if c.get("kind") == "text")
    return n_text <= 4 and int(interactive or 0) <= 16


def _cv(v):
    """Convert an AX attribute value to plain Python."""
    if v is None or isinstance(v, (str, bool, int, float)):
        return v
    if isinstance(v, (list, tuple)):
        return list(v)
    tn = type(v).__name__
    if "Array" in tn:            # PyObjC bridges AXChildren as NSArray / NSMutableArray
        try:
            return list(v)
        except Exception:
            return None
    if tn == "AXValueRef" or tn == "AXValue":
        try:
            t = AXValueGetType(v)
        except Exception:
            return None
        if t == PT:
            ok, p = AXValueGetValue(v, PT, None)
            return (float(p.x), float(p.y)) if ok else None
        if t == SZ:
            ok, s = AXValueGetValue(v, SZ, None)
            return (float(s.width), float(s.height)) if ok else None
        return None
    return None


def _multi(el) -> dict:
    try:
        err, vals = AXUIElementCopyMultipleAttributeValues(el, AX_ATTRS, 0, None)
    except Exception:
        return {}
    if err != 0 or not vals:
        return {}
    return {k: _cv(v) for k, v in zip(AX_ATTRS, vals)}


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s).translate(_INVISIBLE).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _frame(pos, size):
    if isinstance(pos, tuple) and isinstance(size, tuple):
        return (round(pos[0], 1), round(pos[1], 1), round(size[0], 1), round(size[1], 1))
    return None


def _raw_attr(el, name: str):
    """Raw AX attribute value (AST-typed), or None."""
    try:
        err, v = AXUIElementCopyAttributeValue(el, name, None)
        return v if err == 0 else None
    except Exception:
        return None


def _children(el) -> list:
    """AXChildren converted to a Python list (PyObjC returns NSArray)."""
    kids = _cv(_raw_attr(el, "AXChildren"))
    return kids if isinstance(kids, list) else []


def _role_of(el) -> str:
    r = _raw_attr(el, "AXRole")
    return str(r) if isinstance(r, str) else ""


def _cf_range(v):
    """Parse an AXSelectedTextRange AXValue into (location, length) or None."""
    if v is None:
        return None
    try:
        from ApplicationServices import AXValueGetValue, kAXValueCFRangeType
        ok, r = AXValueGetValue(v, kAXValueCFRangeType, None)
        if ok and r is not None:
            if hasattr(r, "location"):
                return (int(r.location), int(r.length))
            if isinstance(r, (tuple, list)) and len(r) == 2:
                return (int(r[0]), int(r[1]))
    except Exception:
        pass
    return None


def focused_info() -> dict:
    """System-wide focused UI element: role, value (truncated), selected text, selection range."""
    try:
        from ApplicationServices import AXUIElementCreateSystemWide
        sw = AXUIElementCreateSystemWide()
        err, fe = AXUIElementCopyAttributeValue(sw, "AXFocusedUIElement", None)
        if err != 0 or fe is None:
            return {}
        a = _multi(fe)
        role = str(a.get("AXRole") or "")
        sub = str(a.get("AXSubrole") or "")
        val = a.get("AXValue")
        val = val if isinstance(val, str) else None
        sel = _raw_attr(fe, "AXSelectedText")
        sel = str(sel) if isinstance(sel, str) else ""
        rng = _cf_range(_raw_attr(fe, "AXSelectedTextRange"))
        title = clean_text(a.get("AXTitle") or "") if isinstance(a.get("AXTitle"), str) else ""
        desc = clean_text(a.get("AXDescription") or "") if isinstance(a.get("AXDescription"), str) else ""
        return {"role": role, "subrole": sub, "value": val, "selected_text": sel, "range": rng,
                "title": title, "desc": desc, "value_len": len(val) if val is not None else None}
    except Exception:
        return {}


def _selection_excerpt(info: dict, radius: int = 60) -> str:
    """Short excerpt of the focused value around the current selection (or its head)."""
    val = info.get("value")
    if not isinstance(val, str) or not val:
        return ""
    rng = info.get("range")
    start = rng[0] if rng else 0
    start = max(0, min(len(val), start))
    a = max(0, start - radius)
    b = min(len(val), start + max(radius, (rng[1] if rng else 0) + radius))
    txt = _clip(val[a:b], 160)
    return ("…" if a > 0 else "") + txt + ("…" if b < len(val) else "")


def selection_summary(info: dict | None = None) -> str:
    """Compact state of the focused element's text selection (for action feedback / observation)."""
    info = focused_info() if info is None else info
    if not info:
        return "当前选区：无焦点文本元素"
    sel = str(info.get("selected_text") or "")
    rng = info.get("range")
    if sel:
        return f"当前选区：{_clip(sel, 80)!r}" + (f"（范围 {rng[0]}–{rng[0] + rng[1]}）" if rng else "")
    if rng and rng[1] > 0:
        return f"当前选区：范围 {rng[0]}–{rng[0] + rng[1]}（{rng[1]} 字符）"
    return "当前选区：空（未选中文本）"


def _focused_text_from_info(info: dict) -> str:
    if not info:
        return ""
    role = info.get("role") or ""
    sub = info.get("subrole") or ""
    val = info.get("value")
    sel = info.get("selected_text") or ""
    rng = info.get("range")
    textish = role in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox") or sel or rng
    if not textish:
        return ""
    parts = [("/".join(x for x in (role, sub) if x) or "AXElement").strip("/")]
    if info.get("title"):
        parts.append(f"标题={_clip(info['title'], 40)!r}")
    if info.get("desc"):
        parts.append(f"说明={_clip(info['desc'], 120)!r}")
    if val is not None:
        if sel:
            parts.append(f"当前选区：{_clip(sel, 100)!r}")
        elif rng and rng[1] > 0:
            parts.append(f"当前选区：范围 {rng[0]}–{rng[0] + rng[1]}（未读到选中文字）")
        else:
            parts.append("当前选区：空（未选中文本）")
        if info.get("value_len") is not None:
            parts.append(f"值长度={info['value_len']}")
        ex = _selection_excerpt(info)
        if ex:
            parts.append("值上下文=" + repr(ex))
    elif sel:
        parts.append(f"当前选区：{_clip(sel, 100)!r}")
    return " ".join(parts)


def _ax_focused_text() -> str:
    """Focused UI element of the system (role + current selection + value context)."""
    return _focused_text_from_info(focused_info())


def _frame_inside(frame, win, margin: float = 6.0) -> bool:
    """Is an element frame visible inside the window frame (window coords are global screen points)?"""
    if frame is None or win is None:
        return True
    x, y, w, h = frame
    wx, wy, ww, wh = win
    if w <= 0 or h <= 0:
        return False
    cx, cy = x + w / 2.0, y + h / 2.0          # centre must be inside the window
    return (wx - margin) <= cx <= (wx + ww + margin) and (wy - margin) <= cy <= (wy + wh + margin)


def _same_ax(a, b) -> bool:
    """Identity of two AX elements (PyObjC wrappers around the same AXUIElementRef)."""
    if a is None or b is None:
        return False
    if a is b:
        return True
    try:
        from CoreFoundation import CFEqual
        return bool(CFEqual(a, b))
    except Exception:
        return False


def select_ax_candidates(cands: list[dict], max_elements: int = 160, win=None) -> tuple[list[dict], dict]:
    """Pick the elements to show the model (pure function, unit-testable).

    Priority: open **menu items first** (with their full hierarchy/path), then controls of an auxiliary
    window (floating panel/dialog/sheet, marked aux — usually the thing the user just opened), then visible
    interactive controls of the main window (buttons, checkboxes, fields, links, tabs, menu items…), one
    after another, then visible text; elements scrolled outside their window are dropped (menu items are
    exempt — popup menus can sit outside the owner window). Each candidate may carry its own window frame
    (`win_frame`), so aux-window controls are checked against the aux window, not the main window."""
    visible, offscreen = [], 0
    for c in cands:
        wf = c.get("win_frame") or win
        if c.get("kind") == "menu" or _frame_inside(c.get("frame"), wf):
            visible.append(c)
        else:
            offscreen += 1
    menus = [c for c in visible if c.get("kind") == "menu"]
    aux_inter = [c for c in visible if c.get("kind") == "interactive" and c.get("aux")]
    aux_text = [c for c in visible if c.get("kind") == "text" and c.get("aux")]
    # secondary = the companion main window shown while an auxiliary panel has focus: lowest priority
    inter = [c for c in visible if c.get("kind") == "interactive" and not c.get("aux") and not c.get("secondary")]
    texts = [c for c in visible if c.get("kind") == "text" and not c.get("aux") and not c.get("secondary")]
    sec_inter = [c for c in visible if c.get("kind") == "interactive" and c.get("secondary")]
    sec_text = [c for c in visible if c.get("kind") == "text" and c.get("secondary")]
    ordered = menus + aux_inter + aux_text + inter + texts + sec_inter + sec_text
    selected = ordered[:max_elements]
    total_visible = len(ordered)
    stats = {"total": total_visible, "shown": len(selected), "truncated": total_visible > len(selected),
             "interactive": len(inter) + len(menus) + len(aux_inter),
             "interactive_n": len(inter) + len(menus) + len(aux_inter),
             "menus": len(menus), "offscreen": offscreen, "aux": len(aux_inter) + len(aux_text)}
    return selected, stats


def _identifier_label(ident) -> str:
    """Human label from AXIdentifier ('Icon size:' → 'Icon size')."""
    t = clean_text(ident) if isinstance(ident, str) else ""
    return t.rstrip(":：").strip()[:30]


def _ax_name_and_line(c: dict) -> tuple[str, str]:
    role, title, desc, value, ph, frame = c["role"], c["title"], c["desc"], c["value"], c["ph"], c["frame"]
    name = clean_text(title) or clean_text(desc) or (clean_text(ph) if role in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox") else "")
    if not name:
        name = _identifier_label(c.get("ident"))
    if role in TEXT_ROLES:
        txt = value if isinstance(value, str) else (title or desc)
        line = (c.get("prefix") or "") + "text \"" + _clip(str(txt), 100) + "\""
        if (frame and frame[2] > 0 and frame[3] > 0
                and frame[2] <= TEXT_FRAME_MAX_W and frame[3] <= TEXT_FRAME_MAX_H):
            line += f" @{int(frame[0])},{int(frame[1])},{int(frame[2])},{int(frame[3])}"
        return name, line
    seg = [f"{role}"]
    if title and clean_text(title):
        seg.append(f"\"{_clip(title, 42)}\"")
    elif desc and clean_text(desc):
        seg.append(f"\"{_clip(desc, 42)}\"")
    elif name:
        seg.append(f"\"{_clip(name, 42)}\"")
    if isinstance(value, str) and clean_text(value) and role not in ("AXStaticText", "AXLink"):
        seg.append(f"值=\"{_clip(value, 48)}\"")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if role in ("AXCheckBox", "AXSwitch"):
            seg.append("[已勾选]" if value else "[未勾选]")
        elif role == "AXDisclosureTriangle":
            seg.append("[已展开]" if value else "[已收起]")
        elif role == "AXSlider":
            rng = ""
            vmin, vmax = c.get("vmin"), c.get("vmax")
            if isinstance(vmin, (int, float)) and isinstance(vmax, (int, float)):
                rng = f"（范围 {vmin:g}–{vmax:g}）"
            seg.append(f"值={value:g}{rng}" if isinstance(value, float) else f"值={value}{rng}")
        elif role == "AXRadioButton":
            seg.append("[已选中]" if value else "[未选中]")
        elif role == "AXIncrementor":
            seg.append(f"值={value:g}" if isinstance(value, float) else f"值={value}")
    if ph and clean_text(ph):
        seg.append(f"提示=\"{_clip(ph, 30)}\"")
    sel = c.get("selected")
    if sel is not None and role in ("AXImage", "AXRow", "AXCell", "AXMenuItem", "AXOutline"):
        seg.append("[已选中]" if sel else "[未选中]")
    if c.get("focused") is True:
        seg.append("聚焦")
    if c.get("enabled") is False:
        seg.append("禁用")
    mp = c.get("menu_path")
    if mp:
        seg.append("（菜单: " + " > ".join(str(x) for x in mp) + "）")
    if frame:
        seg.append(f"@{int(frame[0])},{int(frame[1])},{int(frame[2])},{int(frame[3])}")
    return name, (c.get("prefix") or "") + " ".join(seg)


def _menu_item_walk(node, path_prefix: list[str], out: list[dict], seen: set, max_items: int = 80,
                    depth: int = 0) -> None:
    """Collect AXMenuItem nodes from an open AXMenu subtree, tracking nested submenu paths."""
    if depth > 8 or len(out) >= max_items:
        return
    children = _children(node)
    if not children:
        return
    for ch in children:
        if len(out) >= max_items:
            return
        role = _role_of(ch)
        if role == "AXMenu":
            _menu_item_walk(ch, path_prefix, out, seen, max_items, depth + 1)
            continue
        if role not in ("AXMenuItem", "AXMenuBarItem"):
            continue
        a = _multi(ch)
        title = clean_text(a.get("AXTitle") or "")
        desc = clean_text(a.get("AXDescription") or "")
        if not title:
            title = desc
        path = path_prefix + ([title] if title else [])
        key = (id(ch), title)
        if title and key not in seen:
            seen.add(key)
            value = a.get("AXValue")
            value = value if isinstance(value, (str, int, float, bool)) else None
            out.append({"node": ch, "role": role, "kind": "menu", "title": title, "desc": desc, "value": value,
                        "ph": "", "frame": _frame(a.get("AXPosition"), a.get("AXSize")),
                        "focused": a.get("AXFocused"), "enabled": a.get("AXEnabled"),
                        "menu_path": path})
        # submenu: either AXMenu child, or direct AXMenuItem children (some shells flatten it)
        sub = _children(ch)
        if sub:
            for sm in sub:
                sr = _role_of(sm)
                if sr == "AXMenu":
                    _menu_item_walk(sm, path, out, seen, max_items, depth + 1)
                elif sr in ("AXMenuItem", "AXMenuBarItem") and len(path_prefix) < 8:
                    # wrap direct item children as a pseudo menu
                    _menu_item_walk(ch, path, out, seen, max_items, depth + 1)
                    break


def collect_menu_items(pid: int | None = None, extra_roots: list | None = None, max_items: int = 80) -> list[dict]:
    """Find currently open AXMenu subtrees (context menus / submenus) and return their items with paths.

    Sources: system-wide focused element + ancestors, the app's non-menubar children / focused window, and
    any extra roots (e.g. the window currently walked by ax_dump). Never walks AXMenuBar (global menus)."""
    out: list[dict] = []
    seen: set = set()
    roots: list = []

    def add_root(el):
        if el is not None and not any(el is r for r in roots):
            roots.append(el)

    # system-wide focused element: climb AXParent to the containing AXMenu
    try:
        from ApplicationServices import AXUIElementCreateSystemWide
        sw = AXUIElementCreateSystemWide()
        cur = _raw_attr(sw, "AXFocusedUIElement")
        for _ in range(10):
            if cur is None:
                break
            role = _role_of(cur)
            if role == "AXMenu":
                add_root(cur)
                break
            parent = _raw_attr(cur, "AXParent")
            if parent is None:
                # some elements expose AXWindow; try it once
                w = _raw_attr(cur, "AXWindow")
                if w is not None and _role_of(w) == "AXMenu":
                    add_root(w)
                break
            cur = parent
    except Exception:
        pass

    def search_menus(el, depth: int, budget: list[int], path_prefix: list[str], from_menubar: bool = False):
        if el is None or budget[0] <= 0 or depth > 8:
            return
        budget[0] -= 1
        role = _role_of(el)
        if role in ("AXMenuBar", "AXMenuBarItem") or from_menubar:
            return
        if role == "AXMenu":
            _menu_item_walk(el, path_prefix, out, seen, max_items)
            return
        kids = _children(el)
        if kids:
            for k in kids[:60]:
                search_menus(k, depth + 1, budget, path_prefix, from_menubar)

    if pid:
        try:
            app = AXUIElementCreateApplication(pid)
            kids = _children(app)
            budget = [320]
            if kids:
                for k in kids[:40]:
                    search_menus(k, 0, budget, [])
            for attr in ("AXFocusedWindow", "AXFocusedUIElement"):
                el = _raw_attr(app, attr)
                if el is not None:
                    search_menus(el, 0, [80], [])
        except Exception:
            pass
    for r in (extra_roots or []):
        try:
            search_menus(r, 0, [120], [])
        except Exception:
            pass
    for r in roots:
        try:
            _menu_item_walk(r, [], out, seen, max_items)
        except Exception:
            pass
    return out[:max_items]


def _row_label(node) -> str:
    """Best-effort label for a selectable AXRow/AXCell (Finder list view: filename lives in a child AXTextField)."""
    try:
        for ch in _children(node)[:10]:
            role = _role_of(ch)
            if role not in ("AXTextField", "AXStaticText", "AXImage"):
                continue
            a = _multi(ch)
            for k in ("AXValue", "AXTitle", "AXDescription"):
                v = a.get(k)
                if isinstance(v, str) and clean_text(v):
                    return clean_text(v)[:80]
    except Exception:
        pass
    return ""


def _aux_window_roots(app, focused, focused_attrs) -> list[tuple]:
    """Secondary windows of the app to walk besides the focused one, as
    [(window, attrs, frame, prefix, is_aux, title, label)]:

    - auxiliary windows (floating panels like Finder 显示视图选项, dialogs, sheets) get is_aux=True and a
      `[浮动窗口「title」]` prefix — their controls are ranked right after open menus;
    - when the focused window itself is an auxiliary panel, the app's largest standard window is added too
      (is_aux=False, prefix `[窗口「title」]`) so the folder/document contents are not lost from view."""
    aux: list[tuple] = []
    companion: list[tuple] = []
    try:
        err, wins = AXUIElementCopyAttributeValue(app, "AXWindows", None)
        wins = list(wins) if (err == 0 and wins) else []
    except Exception:
        wins = []
    try:
        b = CGDisplayBounds(CGMainDisplayID())
        screen_area = float(b.size.width) * float(b.size.height)
    except Exception:
        screen_area = 0.0
    fsub = str((focused_attrs or {}).get("AXSubrole") or "")
    frole = str((focused_attrs or {}).get("AXRole") or "")
    focused_is_aux = fsub in AUX_WINDOW_SUBROLES or frole in AUX_WINDOW_ROLES
    for w in wins:
        try:
            if _same_ax(w, focused):
                continue
            a = _multi(w)
            role = a.get("AXRole") or ""
            sub = a.get("AXSubrole") or ""
            if not isinstance(role, str):
                role = ""
            if not isinstance(sub, str):
                sub = ""
            if a.get("AXMinimized") is True or _raw_attr(w, "AXHidden") is True:
                continue
            fr = _frame(a.get("AXPosition"), a.get("AXSize"))
            if not fr or fr[2] < 40 or fr[3] < 24:
                continue
            if screen_area and fr[2] * fr[3] > 0.92 * screen_area:
                continue
            title = clean_text(a.get("AXTitle") or "") or clean_text(a.get("AXDescription") or "") or "无标题"
            if sub in AUX_WINDOW_SUBROLES or role in AUX_WINDOW_ROLES:
                label = AUX_WINDOW_LABEL.get(sub) or AUX_WINDOW_LABEL.get(role) or "浮动窗口"
                aux.append((w, a, fr, f"[{label}「{title}」] ", True, title, label))
            elif focused_is_aux and role == "AXWindow" and fr[2] >= 200 and fr[3] >= 150 and not companion:
                companion.append((w, a, fr, f"[窗口「{title}」] ", False, title, "窗口"))
        except Exception:
            continue
    return (aux[:2] + companion[:1])[:3]


def ax_dump(pid: int, max_elements: int = 160, max_nodes: int = 700, max_depth: int = 18) -> dict:
    """Walk the focused window's AX tree plus visible auxiliary windows (floating panel/dialog/sheet) of
    the same app; return compact lines + element map (blocking). Aux-window controls are tagged with a
    prefix like `[浮动窗口「View Options」]` and ranked right after open menus, so a panel that AXFocusedWindow
    never reports (Finder View Options) is observed and operable by #id like any other control.

    Controls first (visible, interactive), then visible text — see select_ax_candidates()."""
    t0 = time.perf_counter()
    out: dict = {"lines": [], "elements": {}, "window_title": "", "texts": [], "visited": 0,
                 "total": 0, "truncated": False, "offscreen": 0, "interactive_n": 0, "aux_windows": []}
    try:
        app = AXUIElementCreateApplication(pid)
    except Exception as e:
        out["error"] = str(e)
        return out
    err, win = AXUIElementCopyAttributeValue(app, "AXFocusedWindow", None)
    if err != 0 or win is None:
        err, wins = AXUIElementCopyAttributeValue(app, "AXWindows", None)
        win = wins[0] if (err == 0 and wins) else None
    if win is None:
        out["win_err"] = int(err) if isinstance(err, int) else -1
        out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return out
    wa = _multi(win)
    out["window_title"] = clean_text(wa.get("AXTitle") or "")
    wframe = _frame(wa.get("AXPosition"), wa.get("AXSize"))
    aux_roots = _aux_window_roots(app, win, wa)
    out["aux_windows"] = [{"title": t, "label": lb, "frame": fr} for (_w, _a, fr, _p, ia, t, lb) in aux_roots if ia]
    # open menus (context menus, submenus) get first-class, path-annotated candidates
    menu_cands = collect_menu_items(pid, extra_roots=[win] + [x[0] for x in aux_roots])
    cands: list[dict] = []
    visited = 0
    # auxiliary windows first (small, and usually the thing the user just opened), then the main window
    roots = [(w, a, fr, prefix, ia) for (w, a, fr, prefix, ia, _t, _lb) in aux_roots] + [(win, wa, wframe, "", False)]
    for root_node, root_attrs, root_frame, prefix, is_aux in roots:
        stack: list[tuple[object, int]] = [(root_node, 0)]
        first = True
        while stack and visited < max_nodes:
            node, depth = stack.pop()
            visited += 1
            if first:
                a = root_attrs
                first = False
            else:
                a = _multi(node)
            role = a.get("AXRole") or ""
            if not isinstance(role, str):
                role = ""
            children = a.get("AXChildren")
            if depth < max_depth and isinstance(children, list) and children:
                for ch in reversed(children[:80]):
                    stack.append((ch, depth + 1))
            if role in SKIP_ROLES or not role or role in ("AXWindow", "AXSheet", "AXDialog"):
                continue
            title = a.get("AXTitle")
            title = title if isinstance(title, str) else ""
            desc = a.get("AXDescription")
            desc = desc if isinstance(desc, str) else ""
            value = a.get("AXValue")
            if not isinstance(value, (str, int, float, bool)):
                value = None
            ph = a.get("AXPlaceholderValue")
            ph = ph if isinstance(ph, str) else ""
            ident = a.get("AXIdentifier")
            ident = ident if isinstance(ident, str) else ""
            if role in ("AXSlider", "AXPopUpButton", "AXComboBox", "AXIncrementor") and not (clean_text(title) or clean_text(desc)):
                lbl = _identifier_label(ident)
                if lbl:
                    title = lbl
            frame = _frame(a.get("AXPosition"), a.get("AXSize"))
            if role in ("AXRow", "AXCell") and not (clean_text(title) or clean_text(desc) or (isinstance(value, str) and clean_text(value))):
                lbl = _row_label(node)
                if lbl:
                    title = lbl
            if role == "AXDisclosureTriangle" and not (clean_text(title) or clean_text(desc)):
                # Finder list/outline rows: the triangle sits inside a row whose text names the folder being expanded
                try:
                    par = node
                    for _ in range(4):
                        par = _raw_attr(par, "AXParent")
                        if par is None:
                            break
                        pr = _role_of(par)
                        lbl = _row_label(par) if pr in ("AXRow", "AXCell", "AXGroup", "AXOutline") else ""
                        if not lbl and pr in ("AXRow", "AXCell"):
                            lbl = clean_text(str(_multi(par).get("AXTitle") or ""))
                        if lbl:
                            title = lbl[:60] + " 展开/收起"
                            break
                        if pr in ("AXRow", "AXCell"):
                            break
                except Exception:
                    pass
            kind = None
            if role in INTERACTIVE:
                kind = "interactive"
            elif role in TEXT_ROLES:
                txt = value if isinstance(value, str) else (title or "")
                if not txt and desc:
                    txt = desc
                if txt and clean_text(txt):
                    kind = "text"
            elif role in SELECT_ROLES:
                if title or desc or (isinstance(value, str) and clean_text(value)):
                    kind = "interactive"
            if kind is None:
                continue
            c = {"node": node, "role": role, "kind": kind, "title": title, "desc": desc, "value": value,
                 "ph": ph, "frame": frame, "focused": a.get("AXFocused"), "enabled": a.get("AXEnabled"),
                 "selected": a.get("AXSelected"), "ident": ident, "aux": is_aux, "prefix": prefix,
                 "win_frame": root_frame, "secondary": bool(prefix) and not is_aux}
            if role == "AXSlider":
                vmin, vmax = _raw_attr(node, "AXMinValue"), _raw_attr(node, "AXMaxValue")
                if isinstance(vmin, (int, float)) and not isinstance(vmin, bool):
                    c["vmin"] = float(vmin)
                if isinstance(vmax, (int, float)) and not isinstance(vmax, bool):
                    c["vmax"] = float(vmax)
            cands.append(c)
    if menu_cands:
        menu_keys = {(c.get("title"), c.get("frame")) for c in menu_cands}
        cands = [c for c in cands if not (c.get("role") in ("AXMenuItem", "AXMenuBarItem")
                                           and (c.get("title"), c.get("frame")) in menu_keys)]
        cands = menu_cands + cands
    chosen, stats = select_ax_candidates(cands, max_elements, wframe)
    out["self_drawn"] = is_self_drawn(chosen, stats.get("interactive", 0), wframe)
    lines: list[str] = []
    elements: dict[int, Element] = {}
    texts: list[str] = []
    eid = 0
    for c in chosen:
        eid += 1
        name, line = _ax_name_and_line(c)
        lines.append(f"#{eid} {line}")
        if c["kind"] == "text":
            txt = c["value"] if isinstance(c["value"], str) else (c["title"] or c["desc"])
            texts.append(_clip(str(txt), 100))
        elements[eid] = Element(id=eid, el=c["node"], role=c["role"], title=name, frame=c["frame"])
    out["lines"] = lines
    out["elements"] = elements
    out["texts"] = texts
    out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
    out["visited"] = visited
    out.update(stats)
    return out


def visible_space_signature() -> tuple:
    """Fingerprint of the current Space: ordered on-screen layer-0 normal windows (pid, owner, number, title).

    Two different desktops almost always show different windows; used to detect whether a Space-switch
    hotkey took effect and to include the current desktop in Observation.sig."""
    out: list[tuple] = []
    try:
        wins = CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
                                          kCGNullWindowID) or []
    except Exception:
        return ()
    for w in wins:
        try:
            if int(w.get("kCGWindowLayer", 0)) != 0:
                continue
            b = w.get("kCGWindowBounds") or {}
            if float(b.get("Width") or 0) < 40 or float(b.get("Height") or 0) < 40:
                continue
            owner = str(w.get("kCGWindowOwnerName") or "")
            if "overlay" in owner.lower():
                continue
            out.append((int(w.get("kCGWindowOwnerPID") or 0), owner, int(w.get("kCGWindowNumber") or 0),
                        str(w.get("kCGWindowName") or "")[:80]))
        except Exception:
            continue
    return tuple(out)


def space_owner_summary(sig, limit: int = 6) -> str:
    """Compact human label for a visible_space_signature(), e.g. 'Safari ×1、Finder ×2' (or 无可见窗口)."""
    sig = sig or ()
    counts: list[list] = []
    for item in sig:
        owner = str(item[1] if len(item) > 1 else "?") or "?"
        for c in counts:
            if c[0] == owner:
                c[1] += 1
                break
        else:
            counts.append([owner, 1])
    if not counts:
        return "无可见窗口"
    return "、".join(f"{name} ×{n}" for name, n in counts[:limit])


def state_sig(obs: Observation) -> str:
    """Interface-state signature independent of whether a screenshot happens to be attached.

    Two observations show the same interface state iff their AX/app/window/focus/desktop are identical;
    the presence of an image (e.g. after a `look` turn) must not look like progress."""
    return getattr(obs, "ax_sig", "") or getattr(obs, "sig", "") or ""


# Perceptual screenshot comparison. Raw JPEG bytes differ on every capture of an animated/self-drawn
# window (blinking caret, hover shimmer, the menu-bar clock, encoder dithering), which used to make
# every turn look like progress and silently disabled the no-progress / loop guards. Instead compare
# a downscaled grayscale fingerprint and only count *meaningful* pixel differences:
# - the top menu-bar strip is ignored (system clock / status icons are not the app UI);
# - a pixel counts when the downscaled difference exceeds SHOT_PIX_THRESHOLD (caret: ~8 px at 1/3,
#   one typed character: ~80–150 px, measured on Feishu's self-drawn dialog; real UI changes 20+ px).
SHOT_FP_DIV = 3                 # fingerprint downscale factor (1512x982 → 504x327)
SHOT_MENU_BAR_PX = 26           # top screen strip ignored (menu bar)
SHOT_PIX_THRESHOLD = 24         # per-pixel difference (0–255) counted as changed
SHOT_CHANGED_MIN_PX = 20        # changed pixels needed to call the screen visually different


def make_shot_fingerprint(screenshot: bytes | None) -> tuple[bytes, tuple[int, int]]:
    """(fingerprint bytes, (w, h)) of a screenshot, or (b'', (0, 0)) when it cannot be decoded."""
    if not screenshot:
        return b"", (0, 0)
    try:
        img = Image.open(io.BytesIO(screenshot)).convert("L")
        sw, sh = max(1, img.width // SHOT_FP_DIV), max(1, img.height // SHOT_FP_DIV)
        return img.resize((sw, sh), Image.BOX).tobytes(), (sw, sh)
    except Exception:  # noqa: BLE001 - not a decodable image (tests may use fake bytes)
        return b"", (0, 0)


def _shot_fp_of(obs: Observation) -> tuple[bytes, tuple[int, int]]:
    fp, size = getattr(obs, "shot_fp", b""), getattr(obs, "shot_fp_size", (0, 0))
    if fp and size:
        return fp, size
    fp, size = make_shot_fingerprint(obs.screenshot)
    if fp:
        obs.shot_fp, obs.shot_fp_size = fp, size
    return fp, size


def screenshot_changed(prev: Observation | None, cur: Observation | None) -> bool | None:
    """Do two observations show a *meaningful* visual difference? None when not comparable
    (one side has no screenshot). Small flicker (caret, clock, dithering) is NOT a change."""
    if prev is None or cur is None or not prev.screenshot or not cur.screenshot:
        return None
    fa, sa = _shot_fp_of(prev)
    fb, sb = _shot_fp_of(cur)
    if not fa or not fb or sa != sb:
        return prev.screenshot != cur.screenshot          # undecodable/fake bytes: raw comparison
    diff = ImageChops.difference(Image.frombytes("L", sa, fa), Image.frombytes("L", sb, fb))
    top = max(1, SHOT_MENU_BAR_PX // SHOT_FP_DIV)
    if sa[1] > top:
        diff.paste(0, (0, 0, sa[0], top))
    hist = diff.histogram()
    return sum(hist[SHOT_PIX_THRESHOLD + 1:]) >= SHOT_CHANGED_MIN_PX


def state_changed(prev: Observation | None, cur: Observation | None) -> bool:
    """Did the interface state really change between two observations?"""
    if prev is None or cur is None:
        return True
    if state_sig(prev) != state_sig(cur):
        return True
    # if both observations carry screenshots, a meaningful visual difference also counts (UI changes
    # that AX misses); one-sided screenshots (look attached on only one side) are ignored.
    return bool(screenshot_changed(prev, cur))


_LINE_INDEX_RE = re.compile(r"^#\d+\s+")
_LINE_FRAME_RE = re.compile(r"\s+@-?\d+,-?\d+,-?\d+,-?\d+$")


def _line_key(line: str) -> str:
    """AX line without the per-turn #index and trailing @frame (stable across observations)."""
    t = _LINE_INDEX_RE.sub("", str(line or "").strip())
    return _LINE_FRAME_RE.sub("", t)


def state_diff(prev: Observation | None, cur: Observation | None, max_items: int = 4) -> str:
    """Human-readable before→after summary of what changed between two observations (for reflection)."""
    if prev is None or cur is None:
        return "（无上一轮观察）"
    bits: list[str] = []
    if (prev.app_name, prev.window_title) != (cur.app_name, cur.window_title):
        bits.append(f"前台/窗口: {prev.app_name}「{prev.window_title}」→ {cur.app_name}「{cur.window_title}」")
    for win, w in cur.windows.items():
        old = prev.windows.get(win)
        if old and old['pid'] == w['pid'] and old['frame'] != w['frame']:
            bits.append(f"win={win} {rect_text(old['frame'])} → {rect_text(w['frame'])}")
            if len(bits) >= max_items:
                break
    if prev.focused_text != cur.focused_text:
        a = (prev.focused_text or "无")[:60]
        b = (cur.focused_text or "无")[:60]
        bits.append(f"焦点/选区: {a} → {b}")
    if prev.desktop_summary != cur.desktop_summary:
        bits.append(f"桌面可见窗口: {prev.desktop_summary} → {cur.desktop_summary}")
    pl = [_line_key(x) for x in (prev.ax_text or "").splitlines() if x.strip()]
    cl = [_line_key(x) for x in (cur.ax_text or "").splitlines() if x.strip()]
    ps, cs = set(pl), set(cl)
    added = [x for x in cl if x not in ps]
    gone = [x for x in pl if x not in cs]
    if prev.n_elements != cur.n_elements or prev.truncated != cur.truncated:
        bits.append(f"AX 元素数: {prev.n_elements} → {cur.n_elements}" + ("（截断）" if cur.truncated else ""))
    if added:
        bits.append("新增: " + " | ".join(_clip(x, 60) for x in added[:max_items]) + ("…" if len(added) > max_items else ""))
    if gone:
        bits.append("消失: " + " | ".join(_clip(x, 60) for x in gone[:max_items]) + ("…" if len(gone) > max_items else ""))
    if screenshot_changed(prev, cur):
        bits.append("截图画面有变化")
    if not bits:
        return "无明显变化（前台/窗口/AX/焦点选区/桌面均与上一轮相同）"
    return "；".join(bits)


class Observer:
    def __init__(self, cfg, overlay=None):
        self.cfg = cfg
        self.overlay = overlay
        self.screen_w, self.screen_h = self._screen_points()
        self.shot_reason = ""
        self.recent_obs: Observation | None = None
        self.recent_at: float = 0.0

    @staticmethod
    def _screen_points() -> tuple[int, int]:
        try:
            b = CGDisplayBounds(CGMainDisplayID())
            return int(b.size.width), int(b.size.height)
        except Exception:
            return 1512, 982

    @staticmethod
    def live_window_owners(limit: int = 6) -> list[tuple[int, str, str]]:
        """Owners of on-screen normal-layer windows, front-to-back, straight from the WindowServer.

        Unlike NSWorkspace.frontmostApplication() this is live even in a long-running background process
        without an AppKit run loop (whose NSWorkspace notion of the frontmost app can stay stale)."""
        out: list[tuple[int, str, str]] = []
        try:
            wins = CGWindowListCopyWindowInfo(kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements,
                                              kCGNullWindowID) or []
            running = {a.processIdentifier(): a for a in NSWorkspace.sharedWorkspace().runningApplications()}
        except Exception:
            return out
        for w in wins:
            try:
                if int(w.get("kCGWindowLayer", 0)) != 0:
                    continue
                b = w.get("kCGWindowBounds") or {}
                if float(b.get("Width") or 0) < 40 or float(b.get("Height") or 0) < 40:
                    continue
                pid = int(w.get("kCGWindowOwnerPID", 0))
                oname = str(w.get("kCGWindowOwnerName") or "")
                if pid <= 0 or "overlay" in oname.lower() or any(c[0] == pid for c in out):
                    continue
                ra = running.get(pid)
                name = str((ra.localizedName() if ra is not None else "") or oname)
                bundle = str((ra.bundleIdentifier() if ra is not None else "") or "")
                out.append((pid, name, bundle))
            except Exception:
                continue
        return out[:limit]

    @classmethod
    def front_app(cls):
        """The app currently in front: owner of the frontmost on-screen normal window (live), else NSWorkspace."""
        from AppKit import NSRunningApplication
        for pid, _, _ in cls.live_window_owners(limit=1):
            try:
                app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
                if app is not None:
                    return app
            except Exception:
                pass
        ws = NSWorkspace.sharedWorkspace()
        return ws.menuBarOwningApplication() or ws.frontmostApplication()

    @staticmethod
    def ax_candidates() -> list[tuple[int, str, str]]:
        """App candidates for AX, front-first: owners of on-screen layer-0 windows front-to-back (live
        WindowServer order — works even when NSWorkspace's frontmost app is stale in a long-running
        process), then frontmostApplication / menu-bar owner as fallback. This also keeps AX working when
        the frontmost/menu-bar app has no accessible window (Finder desktop, Spotlight, system agents…)."""
        out: list[tuple[int, str, str]] = []

        def add(pid, name, bundle=""):
            try:
                pid = int(pid)
            except Exception:
                return
            if pid <= 0 or any(c[0] == pid for c in out):
                return
            if "overlay" in str(name).lower():
                return
            out.append((pid, str(name or ""), str(bundle or "")))

        for pid, name, bundle in Observer.live_window_owners(limit=6):
            add(pid, name, bundle)
        ws = NSWorkspace.sharedWorkspace()
        for app in (ws.frontmostApplication(), ws.menuBarOwningApplication()):
            if app is not None:
                try:
                    add(app.processIdentifier(), app.localizedName(), app.bundleIdentifier())
                except Exception:
                    pass
        return out

    def _ax_observe(self) -> dict:
        cands = self.ax_candidates()
        if not cands:
            return {"error": "no front app"}
        pointer = None
        try:
            p = CGEventGetLocation(CGEventCreate(None))
            pointer = (round(float(p.x), 1), round(float(p.y), 1))
        except Exception:
            pass
        tried = []
        # The front app is the owner of the topmost on-screen window (live WindowServer order). When its AX
        # reads empty for a moment (Chromium/Electron webview not exposed yet, a custom-drawn dialog, an app
        # mid-switch), NEVER fall through to a window *behind* it (e.g. Finder) or to NSWorkspace's
        # frontmostApplication (which can be stale in a long-running process): the observation would then
        # describe the wrong app and the model starts clicking around on the wrong screen. Retry the front
        # app once; if it is still empty, keep it with an empty AX list — the screenshot gets attached and
        # the planner works from coordinates instead.
        fpid, fname, fbundle = cands[0]
        dump = ax_dump(fpid, max_elements=self.cfg.ax_max_elements)
        if not dump.get("lines"):
            time.sleep(0.12)          # Chromium/Electron webviews can be briefly empty mid-transition
            dump = ax_dump(fpid, max_elements=self.cfg.ax_max_elements)
        tried.append({"pid": fpid, "name": fname or dump.get("app_name", ""), "lines": len(dump.get("lines", [])),
                      "win": dump.get("window_title", ""), "win_err": dump.get("win_err")})
        return {"app_name": fname or dump.get("app_name", ""), "app_bundle": fbundle, "pid": fpid,
                "pointer": pointer, "candidates": tried, **dump}

    def _hide_overlay(self, on: bool) -> None:
        if self.overlay is not None and self.overlay.alive() and getattr(self.overlay, "set_hidden", None):
            try:
                self.overlay.set_hidden(on)
            except Exception:
                pass

    def _screenshot(self) -> tuple[bytes | None, str, int, int]:
        mode = (self.cfg.screenshot or "auto").strip()
        t0 = time.perf_counter()
        img: Image.Image | None = None
        note = ""
        if mode.startswith("file:"):
            try:
                img = Image.open(mode[5:]).convert("RGB")
                note = "provided"
            except Exception as e:
                return None, f"file error: {e}", 0, 0
        else:
            try:
                if not CGPreflightScreenCaptureAccess():
                    self.shot_reason = "no-screen-recording-permission"
                    return None, self.shot_reason, 0, 0
            except Exception:
                return None, "preflight error", 0, 0
            hid = False
            try:
                with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
                    tmp = f.name
                self._hide_overlay(True)
                hid = True
                if hid:
                    time.sleep(0.035)
                subprocess.run(["/usr/sbin/screencapture", "-x", "-t", "jpg", tmp], timeout=5,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                img = Image.open(tmp).convert("RGB")
                Path(tmp).unlink(missing_ok=True)
                note = "screencapture"
            except Exception as e:
                return None, f"capture error: {type(e).__name__}", 0, 0
            finally:
                if hid:
                    self._hide_overlay(False)
        try:
            if img.size != (self.screen_w, self.screen_h):
                # multiple displays or HiDPI: crop the main display at top-left, then scale to points
                if img.width >= self.screen_w * 2 and abs(img.width / max(1, img.height) - self.screen_w / self.screen_h) < 0.2:
                    img = img.crop((0, 0, self.screen_w * 2, self.screen_h * 2))
                img = img.resize((self.screen_w, self.screen_h), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=self.cfg.jpeg_quality)
            return buf.getvalue(), note, img.width, img.height
        except Exception as e:
            return None, f"encode error: {e}", 0, 0

    async def observe(self, force_image: bool = False, allow_image: bool = True) -> Observation:
        t0 = time.perf_counter()
        d = await asyncio.to_thread(self._ax_observe)
        try:
            trusted = bool(AXIsProcessTrusted())
        except Exception:
            trusted = True
        obs = Observation(ax_ms=d.get("ms", 0.0), app_name=d.get("app_name", ""), app_bundle=d.get("app_bundle", ""),
                          pid=d.get("pid", 0), window_title=d.get("window_title", ""), pointer=d.get("pointer"),
                          screen_w=self.screen_w, screen_h=self.screen_h, trusted=trusted,
                          candidates=d.get("candidates") or [], no_window=bool(d.get("win_err") is not None))
        obs.elements = d.get("elements", {})
        obs.n_elements = len(obs.elements)
        try:
            dsig = await asyncio.to_thread(visible_space_signature)
            obs.desktop_summary = space_owner_summary(dsig)
            obs.desktop_sig = hashlib.md5(repr(dsig).encode("utf-8", "replace")).hexdigest()
        except Exception:
            pass
        obs.truncated = bool(d.get("truncated"))
        obs.ax_total = int(d.get("total") or 0)
        obs.interactive_n = int(d.get("interactive_n") or 0)
        lines = d.get("lines", [])
        if d.get("error"):
            obs.ax_text = f"(AX 不可用: {d['error']})"
        elif not lines:
            if not trusted:
                obs.ax_text = f"(辅助功能权限未开启：读不到 {obs.app_name or '前台应用'} 的 AX 元素；请仅依据截图或提示用户授权)"
            elif obs.no_window:
                obs.ax_text = f"(前台应用 {obs.app_name} 当前没有可读的窗口/元素)"
            else:
                ttl = f"「{obs.window_title}」" if obs.window_title else ""
                obs.ax_text = (f"(前台应用 {obs.app_name} {ttl}的界面没有可读的 AX 元素——可能是自绘/图片型弹窗或网页内容还没暴露 AX；"
                               f"不要反复 activate，请依据截图（必要时 look）按坐标操作：click x,y → type 等)")
        else:
            obs.ax_text = "\n".join(lines)
        if obs.app_name:
            obs.focused_text = await asyncio.to_thread(_ax_focused_text)
        # screenshot policy
        capture, reason = should_capture_screenshot(self.cfg.screenshot, obs.n_elements, force_image,
                                                    int(getattr(self.cfg, "image_min_elements", 8) or 8),
                                                    allow_image=allow_image,
                                                    self_drawn=bool(d.get("self_drawn")))
        obs.image_reason = reason
        if capture:
            shot, note, sw, sh = await asyncio.to_thread(self._screenshot)
            if shot:
                obs.screenshot, obs.shot_note, obs.shot_w, obs.shot_h = shot, note, sw, sh
                obs.shot_fp, obs.shot_fp_size = await asyncio.to_thread(make_shot_fingerprint, shot)
            else:
                obs.shot_note = note
                obs.image_reason = f"{reason}-failed:{note}"
        else:
            obs.shot_note = reason
        hs = hashlib.md5()
        hs.update(f"{obs.app_name}|{obs.window_title}|".encode("utf-8", "replace"))
        hs.update(obs.ax_text.encode("utf-8", "replace"))
        if obs.focused_text:
            hs.update(b"|focus:" + obs.focused_text.encode("utf-8", "replace"))
        if obs.desktop_sig:
            hs.update(b"|desk:" + obs.desktop_sig.encode())
        obs.ax_sig = hs.hexdigest()
        h = hashlib.md5()
        h.update(obs.ax_sig.encode())
        if obs.screenshot:
            h.update(b"|")
            h.update(hashlib.md5(obs.screenshot).digest())
        obs.sig = h.hexdigest()
        obs.t_ms = round((time.perf_counter() - t0) * 1000, 1)
        obs.shot_ms = round(obs.t_ms - obs.ax_ms, 1)
        self.recent_obs, self.recent_at = obs, time.perf_counter()
        return obs

    def invalidate(self) -> None:
        self.recent_obs = None

    def recent(self, max_age: float = 0.75) -> Observation | None:
        """A very recent observation (e.g. from the idle refresh loop) or None."""
        if self.recent_obs is not None and self.recent_obs.sig and (time.perf_counter() - self.recent_at) <= max_age:
            return self.recent_obs
        return None


def observation_text(obs: Observation, now_str: str, mode: str = "auto") -> str:
    """The text block shown to the planner for the current screen."""
    w = obs.shot_w or obs.screen_w
    h = obs.shot_h or obs.screen_h
    parts = [f"现在时间: {now_str}",
             f"前台应用: {obs.app_name} ({obs.app_bundle})  窗口: \"{obs.window_title}\""]
    if obs.window_id or obs.window_frame:
        frame = ",".join(f"{v:.0f}" for v in (obs.window_frame or ()))
        win_id = obs.window_id or "?"
        parts.append(f"当前前台窗口: win={win_id} frame=[{frame}]（全局坐标）")
    if obs.visible_areas:
        parts.append('可用桌面 [x,y,宽,高]（已扣除菜单栏和 Dock） ' + ' '.join(map(rect_text, obs.visible_areas)))
    for win, w in list(obs.windows.items())[:10]:
        if win != obs.window_id:
            title = f"「{clean_text(w['title'])[:90]}」" if w['pid'] == obs.pid else ''
            parts.append(f"可见窗口 win={win} {w['app']}{title} frame={rect_text(w['frame'])}")
    if len(obs.candidates) > 1:
        names = ", ".join(str(c.get("name")) for c in obs.candidates[:4])
        parts.append(f"(AX 候选应用: {names})")
    if obs.desktop_summary:
        parts.append(f"当前桌面可见窗口: {obs.desktop_summary}")
    parts.append(f"屏幕: {obs.screen_w}x{obs.screen_h} pt（左上角为原点，x 向右 y 向下）")
    if obs.pointer:
        parts.append(f"鼠标: ({obs.pointer[0]}, {obs.pointer[1]})")
    if obs.has_image:
        parts.append(f"截图: 已附上 {w}x{h} px（1 px = 1 pt；原因 {obs.image_reason or obs.shot_note}）")
    elif obs.image_reason in ("disabled", "off"):
        parts.append("截图: 无（截图已关闭）——只能依据下方 AX 元素树定位。")
    elif mode == "auto" or obs.image_reason == "ax_sufficient":
        parts.append("截图: 未附上（默认省时只用 AX 文本；需要看画面时调用 act op=look，下一步会附上截图）")
    else:
        parts.append("截图: 无（" + (obs.shot_note or "不可用") + "）——只能依据下方 AX 元素树定位；需要时调用 act op=look 或 wait。")
    if obs.focused_text:
        parts.append("当前焦点/选区: " + obs.focused_text)
    head = "AX 元素（编号 #N 仅本轮有效；控件在前、可见文本在后）:"
    parts.append(head + "\n" + obs.ax_text)
    if obs.truncated:
        parts.append(f"（元素较多：以上为可见元素中的 {obs.n_elements} 个 / 共约 {obs.ax_total} 个，控件已优先列出；需要时可操作可见控件或滚动/look 截图）")
    return "\n".join(parts)
