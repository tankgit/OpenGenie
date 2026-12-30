"""Bridge-backed observation and action execution for the LivePilot planner.

The core process (launched by launchd) does not own the macOS TCC permissions — Accessibility and
Screen Recording are granted to OpenGenie.app. Direct pyobjc AX/CGEvent calls from the core therefore
return empty trees (`trusted: false`, `elements: 0`, no screenshot) and the planner is blind.
This module routes every observation (`see.frontmost`, `see.ax_elements`, `see.windows`,
`see.screenshot`, `sys.status`) and every action (`act.click`, `act.key`, `act.type`, `act.press`, …)
through the App's bridge, which has the permissions and already owns the ghost-hand / keycap visuals.

The formatting logic (candidate selection, line naming, screenshot policy, state signatures) is the
same as the direct backend in ``observe.py`` and is reused from there; only the raw AX walk and the
input synthesis move to the App.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import math
import re
import time

from .actions import (
    CLOSE_COMBOS,
    ActionError,
    OPS,
    WAIT_SECONDS,
    wait_for_ui,
    _code_editor_app,
    _norm_menu_title,
    _num,
    _parse_combo,
    close_repeat_gate,
    close_shortcut_gate,
    combo_parts,
)
from .cards import CARD_READS, canvas_requested, drawing_html, drawing_tools, may_close_all, needs_reference, previous_delivery
from .layout import layout_only, rect_text, side_position_verified, wants_columns
from .ops_group import active_group
from ..work_memory import clean
from .observe import (
    INTERACTIVE,
    SELECT_ROLES,
    SKIP_ROLES,
    TEXT_ROLES,
    Element,
    Observation,
    _ax_name_and_line,
    _clip,
    _focused_text_from_info,
    _identifier_label,
    clean_text,
    is_self_drawn,
    make_shot_fingerprint,
    select_ax_candidates,
    selection_summary,
    should_capture_screenshot,
    space_owner_summary,
)

# Error codes the App's Hands layer returns → planner-readable reasons.
_SHELL_EXPLICIT_RE = re.compile(r"终端|命令行|shell|terminal|zsh|bash|跑命令|运行命令|用命令", re.I)
_UI_DATA_TASK_RE = re.compile(
    r"查找|搜索|找一下|统计|数一下|数量|几个|多少|查看|读取|阅读|总结|元数据|文件信息|"
    r"文件|目录|文件夹|列表|表格|网页|页面|按钮|控件|窗口|分屏|平铺|并排|点击|打开|选中|"
    r"pdf|docx|xlsx|pptx|png|jpg|metadata|list|count|find|search|read|summarize", re.I)

_IMAGE_SAVE_GOAL_RE = re.compile(
    r"保存|复制|粘贴|备忘录|save|copy|paste|notes|image|picture|photo|图片|图像|照片|封面|插图", re.I)
_EXPLICIT_FULL_CAPTURE_RE = re.compile(r"整屏|全屏|整个屏幕|全整个画面|full\s*screen|entire\s+screen", re.I)


def shell_needs_ui_first(goal: str, obs) -> bool:
    """Keep shell as a fallback when the current UI is readable and the task asks to inspect it."""
    text = str(goal or "")
    if _SHELL_EXPLICIT_RE.search(text) or obs is None:
        return False
    readable = bool(getattr(obs, "has_image", False)) or (
        bool(getattr(obs, "trusted", False)) and int(getattr(obs, "n_elements", 0) or 0) >= 3)
    return readable and bool(_UI_DATA_TASK_RE.search(text))


_BRIDGE_ERROR_TEXT = {
    "cancelled": "用户已取消（Esc）",
    "interrupted": "用户接管了鼠标/键盘，已暂停",
    "halted": "操作已暂停（用户接管了鼠标/键盘）",
    "no_permission": "辅助功能权限未开启，无法操作界面",
    "disabled": "用户关闭了 Genie 的操作权限",
    "stale": "目标已失效或不在屏幕上（界面可能已变化），请重新观察",
    "no_ax_window": "窗口无法通过辅助功能控制",
    "app_not_found": "找不到这个应用",
    "refused": "被拒绝（例如密码输入框）",
}


def bridge_error_text(exc: Exception) -> str:
    code = str(getattr(exc, "code", "") or "")
    msg = str(getattr(exc, "message", "") or "")
    base = _BRIDGE_ERROR_TEXT.get(code)
    if base:
        return base + (f"（{msg}）" if msg and code not in ("cancelled", "interrupted", "halted") else "")
    if code:
        return f"{code}: {msg}" if msg else code
    return f"{type(exc).__name__}: {exc}"


def _row_label_node(node: dict) -> str:
    """Best-effort label for a selectable AXRow/AXCell from its serialized children."""
    for ch in (node.get("kids") or [])[:10]:
        role = ch.get("role") or ""
        if role not in ("AXTextField", "AXStaticText", "AXImage"):
            continue
        for k in ("value", "title", "desc"):
            v = ch.get(k)
            if isinstance(v, str) and clean_text(v):
                return clean_text(v)[:80]
    return ""


def _disclosure_label(parents: list[dict]) -> str:
    """Finder list/outline rows: the triangle sits inside a row whose text names the folder being expanded."""
    for par in reversed(parents[-4:]):
        pr = par.get("role") or ""
        lbl = _row_label_node(par) if pr in ("AXRow", "AXCell", "AXGroup", "AXOutline") else ""
        if not lbl and pr in ("AXRow", "AXCell"):
            lbl = clean_text(str(par.get("title") or ""))
        if lbl:
            return lbl[:60] + " 展开/收起"
        if pr in ("AXRow", "AXCell"):
            break
    return ""


def _frame_of(v) -> tuple[float, float, float, float] | None:
    if isinstance(v, (list, tuple)) and len(v) == 4:
        try:
            return (float(v[0]), float(v[1]), float(v[2]), float(v[3]))
        except Exception:
            return None
    return None


def _window_rect(v):
    r = _frame_of(v)
    return r if r and all(map(math.isfinite, r)) and min(r[2:]) > 0 else None


def ax_dump_from_bridge(dump: dict, max_elements: int = 160) -> dict:
    """Turn the App's serialized AX dump (`see.ax_elements`) into the same shape as ``observe.ax_dump``:
    compact `#N` lines, the Element map (with the App's `el_N` handle as ``el``), and stats."""
    t0 = time.perf_counter()
    out: dict = {"lines": [], "elements": {}, "window_title": str(dump.get("window_title") or ""),
                 "window_frame": None, "texts": [],
                 "visited": 0, "total": 0, "truncated": False, "offscreen": 0, "interactive_n": 0,
                 "aux_windows": []}
    windows = dump.get("windows") or []
    if dump.get("error"):
        out["error"] = str(dump["error"])
    if dump.get("no_window"):
        out["win_err"] = -1
    cands: list[dict] = []
    visited = 0
    wframe = None
    for w in windows:
        if not isinstance(w, dict):
            continue
        root_frame = _frame_of(w.get("frame"))
        prefix = str(w.get("prefix") or "")
        is_aux = bool(w.get("aux"))
        secondary = bool(w.get("secondary"))
        if not prefix and not is_aux and not secondary:
            wframe = root_frame
        if is_aux:
            out["aux_windows"].append({"title": w.get("title") or "", "label": w.get("title") or "", "frame": root_frame})
        for root_node in (w.get("nodes") or []):
            if not isinstance(root_node, dict):
                continue
            stack: list[tuple[dict, int, list[dict]]] = [(root_node, 0, [])]
            while stack:
                node, depth, parents = stack.pop()
                visited += 1
                role = node.get("role") or ""
                if not isinstance(role, str):
                    role = ""
                kids = node.get("kids") or []
                if depth < 18 and isinstance(kids, list) and kids:
                    for ch in reversed(kids[:80]):
                        if isinstance(ch, dict):
                            stack.append((ch, depth + 1, parents + [node]))
                if role in SKIP_ROLES or not role or role in ("AXWindow", "AXSheet", "AXDialog"):
                    continue
                title = node.get("title") if isinstance(node.get("title"), str) else ""
                desc = node.get("desc") if isinstance(node.get("desc"), str) else ""
                value = node.get("value")
                if not isinstance(value, (str, int, float, bool)):
                    value = None
                ph = node.get("ph") if isinstance(node.get("ph"), str) else ""
                ident = node.get("ident") if isinstance(node.get("ident"), str) else ""
                if role in ("AXSlider", "AXPopUpButton", "AXComboBox", "AXIncrementor") and not (clean_text(title) or clean_text(desc)):
                    lbl = _identifier_label(ident)
                    if lbl:
                        title = lbl
                frame = _frame_of(node.get("frame"))
                if role in ("AXRow", "AXCell") and not (clean_text(title) or clean_text(desc) or (isinstance(value, str) and clean_text(value))):
                    lbl = _row_label_node(node)
                    if lbl:
                        title = lbl
                if role == "AXDisclosureTriangle" and not (clean_text(title) or clean_text(desc)):
                    lbl = _disclosure_label(parents)
                    if lbl:
                        title = lbl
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
                c = {"node": node.get("el"), "role": role, "kind": kind, "title": title, "desc": desc, "value": value,
                     "ph": ph, "frame": frame, "focused": node.get("focused"), "enabled": node.get("enabled"),
                     "selected": node.get("selected"), "ident": ident, "aux": is_aux, "prefix": prefix,
                     "win_frame": root_frame, "secondary": secondary and not is_aux}
                if role == "AXSlider":
                    vmin, vmax = node.get("vmin"), node.get("vmax")
                    if isinstance(vmin, (int, float)) and not isinstance(vmin, bool):
                        c["vmin"] = float(vmin)
                    if isinstance(vmax, (int, float)) and not isinstance(vmax, bool):
                        c["vmax"] = float(vmax)
                cands.append(c)
    menu_cands: list[dict] = []
    for m in (dump.get("menus") or []):
        if not isinstance(m, dict):
            continue
        menu_cands.append({"node": m.get("el"), "role": m.get("role") or "AXMenuItem", "kind": "menu",
                           "title": m.get("title") or "", "desc": m.get("desc") or "", "value": m.get("value"),
                           "ph": "", "frame": _frame_of(m.get("frame")), "focused": m.get("focused"),
                           "enabled": m.get("enabled"), "menu_path": m.get("menu_path") or []})
    if menu_cands:
        menu_keys = {(c.get("title"), c.get("frame")) for c in menu_cands}
        cands = [c for c in cands if not (c.get("role") in ("AXMenuItem", "AXMenuBarItem")
                                           and (c.get("title"), c.get("frame")) in menu_keys)]
        cands = menu_cands + cands
    chosen, stats = select_ax_candidates(cands, max_elements, wframe)
    out["self_drawn"] = is_self_drawn(chosen, stats.get("interactive", 0), wframe)
    out["window_frame"] = wframe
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


def _focused_info_from_front(front: dict) -> dict:
    """Map `see.frontmost`'s focused-element describe to the dict `_focused_text_from_info` expects."""
    info = front.get("focused") if isinstance(front, dict) else None
    if not isinstance(info, dict) or not info:
        return {}
    rng = info.get("range")
    return {"role": info.get("role") or "", "subrole": info.get("subrole") or "",
            "value": info.get("value") if isinstance(info.get("value"), str) else None,
            "selected_text": info.get("selected_text") or "",
            "range": tuple(rng) if isinstance(rng, (list, tuple)) and len(rng) == 2 else None,
            "title": info.get("title") or info.get("label") or "",
            "desc": info.get("desc") or "",
            "value_len": info.get("value_len")}


class BridgeObserver:
    """Observation via the App bridge — same interface and Observation shape as ``observe.Observer``."""

    def __init__(self, cfg, bridge, overlay=None):
        self.cfg = cfg
        self.bridge = bridge
        self.overlay = overlay
        self.screen_w, self.screen_h = 1512, 982
        self.shot_reason = ""
        self.recent_obs: Observation | None = None
        self.recent_at: float = 0.0

    async def _status(self) -> dict:
        try:
            st = await self.bridge.call("sys.status", ops_group=True)
        except Exception:
            return {}
        displays = st.get("displays") or []
        if displays:
            try:
                fr = displays[0].get("frame") or []
                if len(fr) == 4 and float(fr[2]) > 0 and float(fr[3]) > 0:
                    self.screen_w, self.screen_h = int(round(float(fr[2]))), int(round(float(fr[3])))
            except Exception:
                pass
        return st

    async def _front(self) -> dict:
        try:
            return await self.bridge.call("see.frontmost", skydive=True)
        except Exception:
            return {}

    async def _ax(self) -> dict:
        try:
            return await self.bridge.call("see.ax_elements", max_nodes=700, max_depth=18)
        except Exception as exc:
            return {"error": bridge_error_text(exc)}

    async def _windows(self) -> list:
        try:
            wl = await self.bridge.call("see.windows", titles=True)
            wins = wl.get("windows") or []
            return wins if isinstance(wins, list) else []
        except Exception:
            return []

    def _hide_overlay(self, on: bool) -> None:
        # The App's Capture always excludes Genie's own windows; nothing to hide.
        return None

    async def _screenshot(self, screen_ok: bool) -> tuple[bytes | None, str, int, int]:
        if not screen_ok:
            self.shot_reason = "no-screen-recording-permission"
            return None, self.shot_reason, 0, 0
        try:
            r = await self.bridge.call(
                "see.screenshot", target={"rect": [0, 0, self.screen_w, self.screen_h]},
                max_dim=max(self.screen_w, self.screen_h), skydive_hide_cursor=True)
            b64 = r.get("jpeg_b64") or ""
            if not b64:
                return None, "empty capture", 0, 0
            shot = base64.b64decode(b64)
            px = r.get("pixels") or [0, 0]
            return shot, "bridge", int(px[0]), int(px[1])
        except Exception as exc:
            return None, f"capture error: {bridge_error_text(exc)}", 0, 0

    async def observe(self, force_image: bool = False, allow_image: bool = True) -> Observation:
        t0 = time.perf_counter()
        status, front, dump, wins = await asyncio.gather(
            self._status(), self._front(), self._ax(), self._windows(), return_exceptions=True)
        if not isinstance(status, dict):
            status = {}
        if not isinstance(front, dict):
            front = {}
        if not isinstance(dump, dict):
            dump = {"error": bridge_error_text(dump) if isinstance(dump, Exception) else "bad dump"}
        if not isinstance(wins, list):
            wins = []
        t_ax = time.perf_counter()
        pointer = status.get("pointer")
        pointer = ((round(float(pointer[0]), 1), round(float(pointer[1]), 1))
                   if isinstance(pointer, (list, tuple)) and len(pointer) >= 2 else None)
        app_name = str(dump.get("app") or front.get("app") or "")
        app_bundle = str(dump.get("bundle") or front.get("bundle") or "")
        pid = int(dump.get("pid") or front.get("pid") or 0)
        win = front.get("window") if isinstance(front.get("window"), dict) else {}
        window_title = str(dump.get("window_title") or win.get("title") or "")
        window_id = int(win.get("win") or 0)
        trusted = bool(status.get("ax", dump.get("ax", False)))
        d = ax_dump_from_bridge(dump, max_elements=int(getattr(self.cfg, "ax_max_elements", 160) or 160))
        window_frame = _frame_of(win.get("frame")) or d.get("window_frame")
        d["ms"] = round((t_ax - t0) * 1000, 1)
        obs = Observation(ax_ms=d.get("ms", 0.0), app_name=app_name, app_bundle=app_bundle, pid=pid,
                          window_title=window_title, window_id=window_id, window_frame=window_frame, pointer=pointer,
                          screen_w=self.screen_w, screen_h=self.screen_h, trusted=trusted,
                          candidates=[{"pid": pid, "name": app_name, "lines": len(d.get("lines", [])),
                                       "win": window_title, "win_err": d.get("win_err")}],
                          no_window=bool(d.get("win_err") is not None))
        obs.elements = d.get("elements", {})
        obs.group_input = status.get('group_input')
        obs.n_elements = len(obs.elements)
        obs.visible_areas = [r for display in status.get('displays') or []
                             if isinstance(display, dict) and (r := _window_rect(display.get('visible')))]
        for w in wins:
            if (isinstance(w, dict) and type(w.get('win')) is int and w['win'] > 0
                    and type(w.get('pid')) is int and w['pid'] > 0 and (r := _window_rect(w.get('frame')))):
                obs.windows[w['win']] = dict(pid=w['pid'], title=str(w.get('title') or ''),
                                             app=str(w.get('app') or ''), frame=r)
        try:
            dsig = tuple((int(w.get("pid") or 0), str(w.get("app") or ""), int(w.get("win") or 0),
                          str(w.get("title") or "")[:80], _window_rect(w.get('frame'))) for w in wins if isinstance(w, dict))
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
            obs.focused_text = _focused_text_from_info(_focused_info_from_front(front))
        capture, reason = should_capture_screenshot(self.cfg.screenshot, obs.n_elements, force_image,
                                                    int(getattr(self.cfg, "image_min_elements", 8) or 8),
                                                    allow_image=allow_image,
                                                    self_drawn=bool(d.get("self_drawn")))
        obs.image_reason = reason
        if capture:
            shot, note, sw, sh = await self._screenshot(bool(status.get("screen", True)))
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
        if obs.window_id or obs.window_frame:
            hs.update(f"|window:{obs.window_id}:{obs.window_frame}".encode("utf-8", "replace"))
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
        if self.recent_obs is not None and self.recent_obs.sig and (time.perf_counter() - self.recent_at) <= max_age:
            return self.recent_obs
        return None


class BridgeExecutor:
    """Executes planner actions through the App bridge (`act.*`), keeping shell/wait/look/done/ask local."""

    def __init__(self, engine, overlay=None, observer=None):
        self.engine = engine
        self.bridge = engine.bridge
        self.overlay = overlay
        self.observer = observer
        self._front_meta: tuple[str, str] = ("", "")
        # pid of an app we opened/activated ourselves: queued follow-up steps in the same turn (type,
        # key, click) are allowed to act on it even though the observation still shows the old app.
        self._opened_pid: int = 0

    # ------------------------------------------------------------------ helpers
    def overlay_action(self, d: dict) -> None:
        if self.overlay is not None:
            try:
                self.overlay.action(**d)
            except Exception:
                pass

    @property
    def screen_w(self) -> float:
        return float(getattr(self.observer, "screen_w", 1512) or 1512)

    @property
    def screen_h(self) -> float:
        return float(getattr(self.observer, "screen_h", 982) or 982)

    def _resolve_point(self, a: dict, obs) -> tuple[float, float]:
        if a.get("x") is not None or a.get("y") is not None:
            return _num(a, "x", 0, self.screen_w), _num(a, "y", 0, self.screen_h)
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

    async def _call(self, method: str, **params) -> dict:
        group = active_group.get()
        if group and method.startswith('act.'):
            task, hints, obs = group
            if task.cancel_event.is_set() or tuple(task.hints) != hints:
                raise ActionError('已取消或收到新要求')
            params.update(expected_pid=obs.pid, expected_win=obs.window_id, group_input=obs.group_input)
            if method in ('act.click', 'act.scroll'):
                params['skydive'] = True
        try:
            result = await self.bridge.call(method, **params)
        except Exception as exc:
            if group and getattr(exc, 'code', '') in ('cancelled', 'interrupted', 'halted'):
                group[0].cancel_event.set()
            raise ActionError(bridge_error_text(exc))
        if group and method.startswith('act.') and (not isinstance(result, dict) or result.get('ok') is not True
                                                    or result.get('verified') is False):
            raise ActionError('应用未确认这一步成功，请重新观察')
        return result

    async def _focused_info(self) -> dict:
        try:
            front = await self.bridge.call("see.frontmost", skydive=True)
        except Exception:
            return {}
        return _focused_info_from_front(front if isinstance(front, dict) else {})

    async def _front(self) -> dict:
        try:
            r = await self.bridge.call("see.frontmost", skydive=True)
            return r if isinstance(r, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _visual_target(raw, obs) -> dict | None:
        """Convert the planner's generic visual target into the App Target shape."""
        if raw is None:
            return None
        if isinstance(raw, (int, float)) and obs is not None:
            el = obs.elements.get(int(raw))
            if el is not None and el.el:
                return {"el": el.el}
            raise ActionError(f"视觉目标 AX 元素 #{int(raw)} 不在当前观察里")
        if not isinstance(raw, dict):
            raise ActionError("视觉目标必须是 {id/el/win/rect/point} 对象")
        if raw.get("id") is not None:
            try:
                eid = int(raw["id"])
            except (TypeError, ValueError):
                raise ActionError("视觉目标 id 必须是当前观察里的 AX 编号")
            el = obs.elements.get(eid) if obs is not None else None
            if el is None or not el.el:
                raise ActionError(f"视觉目标 AX 元素 #{eid} 不在当前观察里")
            return {"el": el.el}
        for key in ("el", "win", "rect", "point", "card", "focused", "caret", "pointer"):
            if key in raw:
                return {key: raw[key]}
        raise ActionError("视觉目标缺少 id、el、win、rect 或 point")

    async def _execute_card(self, a: dict, task, obs=None) -> dict:
        spec = a.get("card")
        if not isinstance(spec, dict) or not spec:
            raise ActionError("card 需要 GenieUI 卡片对象")
        spec = dict(spec)
        blocks = spec.get('blocks')
        canvas = [b for b in blocks if isinstance(b, dict) and b.get('type') == 'canvas'] if isinstance(blocks, list) else []
        drawing = task is not None and canvas_requested(task)
        if drawing and needs_reference(task) and not getattr(obs, 'has_image', False):
            raise ActionError('未收到可用的参考截图，请 ask 用户展示图片或描述画面。')
        if drawing and not canvas:
            raise ActionError('临摹/绘画要提交 card.blocks 中的 canvas，html 内写实际图形，不能仅描述。')
        for block in canvas:
            html = block.get('html')
            if not isinstance(html, str) or not html.strip():
                raise ActionError('canvas.html 需要完整、自包含的 HTML 字符串')
            if drawing and not drawing_html(html):
                raise ActionError('画布需要完整、自包含的 SVG 图形或 Canvas 2D 绘制代码，不能引用图片或外部资源。')
        if drawing and spec.get('kind') != 'fullscreen':
            spec.setdefault('dock', 'stay')
        if str(spec.get("kind") or "").lower() == "fullscreen" and not any(
                key in spec for key in ("ttl", "transient", "dock")):
            # A model-created fullscreen effect must not become a permanent overlay.
            spec["ttl"] = 8
            spec["dock"] = "discard"
            spec["transient"] = True
        card_id = a.get("card_id")
        transient = bool(spec.get('transient')) or str(spec.get('dock') or '').lower() == 'discard'
        if task and not card_id and not drawing and not transient and spec.get('kind') != 'fullscreen':
            if prior := previous_delivery(task):
                # A retry is an observation, never an implicit overwrite or a second create.
                return await self._read_card(prior, duplicate=True)
        if card_id in ('*', 'all'):
            raise ActionError('新卡片不填 card_id，更新时只用真实 id。')
        if card_id:
            await self._card_status(str(card_id))
        params = {"card": spec}
        if card_id:
            params["id"] = str(card_id)
        if a.get("anchor") is not None:
            params["anchor"] = self._visual_target(a["anchor"], obs)
        result = await self._call("ui.card", **params)
        cid = str(result.get("id") or "")
        if not cid or (card_id and cid != str(card_id)):
            raise ActionError("GenieUI 没有返回卡片 id")
        if task is not None:
            if drawing:
                task.drawing_card_id = cid
                if task.work:
                    task.work.drawing_card_id = cid
            if cid not in task.cards:
                task.cards.append(cid)
            task.card_transient[cid] = transient
            if task.work and not transient:
                ids = task.work.request.card_ids
                if cid not in ids:
                    ids.append(cid)
        if canvas:
            # Genie windows are excluded from desktop observations. Use the
            # actual renderer's receipt, not a screenshot or a guessed id.
            for _ in range(6):
                await asyncio.sleep(.25)
                receipt = await self._card_status(cid)
                health = receipt.get('health') or {}
                if health and (health.get('errors') or not health.get('pendingCanvas')):
                    break
            self._check_canvas(receipt, cid)
        if not drawing and not transient and spec.get('kind') != 'fullscreen':
            return await self._read_card(cid, op='card')
        return {"ok": True, "op": "card", "label": f"card {cid}", "card_id": cid, 'canvas': bool(canvas),
                "feedback": f"已展示 GenieUI 卡片 id={cid}" + ('，画布未报告错误' if canvas else ''), "ms": 0.0}

    async def _card_status(self, cid):
        if not cid or cid in ('*', 'all'):
            raise ActionError('需要真实 card_id，先用 card_list 查找，不要猜编号。')
        result = await self._call('ui.card_health', id=cid, snapshot=False)
        if result.get('shown') is not True:
            raise ActionError('没有这张 Genie 卡片，请重新 card_list 查找。')
        return result

    @staticmethod
    def _check_canvas(receipt, cid):
        health = receipt.get('health')
        if not isinstance(health, dict):
            raise ActionError(f'卡片 {cid} 还没有渲染回执，先 card_status 核对，不要新建。')
        if errors := health.get('errors'):
            msg = clean(str(errors[0].get('msg', '')), 80) if isinstance(errors[0], dict) else ''
            raise ActionError(f'画布 {cid} 渲染报错（数据）：{msg}。修复后用原 card_id 更新。')
        if health.get('pendingCanvas'):
            raise ActionError(f'画布 {cid} 还在载入，稍后用 card_status 检查，不要新建。')

    async def _card_list(self):
        result = await self._call('ui.cards')
        cards = result.get('cards')
        if not isinstance(cards, list) or not all(isinstance(c, dict) and c.get('id') for c in cards):
            raise ActionError('未能读取 Genie 卡片清单')
        return cards

    async def _read_card(self, cid, offset=0, *, op='card_read', duplicate=False, preview=False):
        if not cid or cid in ('*', 'all'):
            raise ActionError('card_read 需要单张卡片的真实 card_id，先用 card_list 查找。')
        params = dict(id=cid, offset=offset)
        if preview and getattr(getattr(self.observer, 'cfg', None), 'screenshot', 'off') in ('auto', 'always'):
            params['preview'] = True
        for attempt in range(21 if preview else 11):
            if attempt:
                await asyncio.sleep(.1)
            try:
                raw = await self._call('ui.card_read', **params)
            except ActionError:
                raw = None
            if not isinstance(raw, dict) or raw.get('id') != cid:
                raise ActionError(f'无法读取卡片 {cid}，检查 App 版本或权限。不要重复创建。')
            if raw.get('shown') is not True:
                raise ActionError(f'找不到卡片 {cid}，可能已关闭。用 card_list 重查，不要重复创建。')
            if not raw.get('pending') and not raw.get('pendingCanvas'):
                break
        else:
            raise ActionError(f'卡片 {cid} 还在载入，稍后 card_read 核对，不要重复创建。')
        if not isinstance(raw.get('blocks'), list):
            raise ActionError(f'卡片 {cid} 缺少内容回执，请重新 card_read。')
        # Only forward the live text projection. Never forward a raw bridge result or renderer spec.
        blocks, room = [], 3200
        for block in raw['blocks'][:32]:
            if not isinstance(block, dict) or type(block.get('index')) is not int:
                raise ActionError('卡片内容回执格式不正确。')
            kind = clean(block.get('type'), 32)
            text = block.get('text')
            text = text[:room] if kind not in ('input', 'canvas') and clean(text) else ''
            room -= len(text)
            item = dict(index=block['index'], type=kind, text=text)
            if kind == 'fold' and (member := clean(block.get('card_id'), 128)):
                item['card_id'] = member
            blocks.append(item)
        data = dict(id=cid, title=clean(raw.get('title'), 160), kind=clean(raw.get('kind'), 32),
                    state=clean(raw.get('state'), 24), blocks=blocks, offset=offset)
        if type(raw.get('next_offset')) is int and raw['next_offset'] > offset:
            data['next_offset'] = raw['next_offset']
        if raw.get('errors'):
            data['render_error'] = True
        result = dict(ok=True, op=op, card_id=cid, label=f'{op} {cid}', ms=0., observation=data,
                      feedback='已回读现有卡片，未重复创建。' if duplicate else '已回读当前卡片。')
        if duplicate:
            result['reused'] = True
        if preview:
            image = raw.get('preview') if params.get('preview') else None
            if isinstance(image, str) and image.startswith('iVBORw0KGgo') and len(image) <= 4_000_000:
                result['preview'] = image
            else:
                data['preview_unavailable'] = True
        if raw.get('errors') and (op != 'card_read' or duplicate):
            result.update(ok=False, error=f'卡片 {cid} 报告渲染错误，用原 id 修复。')
        return result

    async def _inspect_cards(self, op, a):
        offset = a.get('offset', 0)
        if type(offset) is not int or not 0 <= offset <= 2**31 - 1:
            raise ActionError('offset 应使用上次返回的 next_offset。')
        if op == 'card_list':
            cards = sorted(await self._card_list(), key=lambda c: c['id'])
            data = dict(total=len(cards), offset=offset,
                        cards=[{'id': c['id'], 'title': clean(c.get('title'), 96)} for c in cards[offset:offset+32]])
            if offset + 32 < len(cards):
                data['next_offset'] = offset + 32
            return dict(ok=True, op=op, label=op, ms=0., feedback=f'共 {len(cards)} 张', observation=data)
        cid = str(a.get('card_id') or '').strip()
        if op == 'card_read':
            return await self._read_card(cid, offset, preview=a.get('preview') is True)
        result = await self._card_status(cid)
        self._check_canvas(result, cid)
        return dict(ok=True, op=op, label=op, ms=0., card_id=cid,
                    feedback=f"卡片 {cid} 状态 {result.get('state')}，渲染未报告错误")

    async def _execute_card_patch(self, a: dict) -> dict:
        cid = str(a.get("card_id") or "").strip()
        ops = a.get("ops")
        if not cid or not isinstance(ops, list) or not ops:
            raise ActionError("card_patch 需要 card_id 和 ops 数组")
        await self._card_status(cid)
        result = await self._call("ui.card_patch", id=cid, ops=ops)
        if result.get('ok') is False or result.get('id', cid) != cid:
            raise ActionError('未能更新指定卡片，请重新读取清单。')
        return await self._read_card(cid, op='card_patch')

    async def _execute_card_close(self, a: dict, task) -> dict:
        cid = str(a.get("card_id") or "").strip()
        if str(a.get('op')).strip().lower() == 'cards_close_all':
            if cid or not may_close_all(task):
                raise ActionError('只有用户明确要求关闭全部 Genie 卡片时才能批量关闭。')
            status = await self._call('sys.status')
            if status.get('locked', True) or not status.get('hands'):
                raise ActionError('需要解锁屏幕并启用「做」才能关闭全部卡片。')
            before = await self._card_list()
            if task.cancel_event.is_set() or not may_close_all(task):
                raise ActionError('已取消或关闭范围已改变')
            result = await self._call('ui.card_close', keep=[])
            after = await self._card_list()
            if after or result.get('remaining') or result.get('ok') is False:
                raise ActionError('仍有卡片未关闭，不要重复批量关闭。')
            task.cards.clear()
            task.card_transient.clear()
            if task.work:
                task.work.request.card_ids.clear()
            count = result.get('closed', len(before))
            return dict(ok=True, verified=True, op='cards_close_all', label='关闭全部 Genie 卡片', ms=0.,
                        feedback=f'已关闭 {count} 张，回读剩余 0 张。')
        if not cid:
            raise ActionError("card_close 需要 card_id，不能关闭所有卡片")
        await self._card_status(cid)
        result = await self._call("ui.card_close", id=cid)
        check = await self._call('ui.card_health', id=cid, snapshot=False)
        if result.get('closed') == 0 or result.get('ok') is False or check.get('shown') is not False:
            raise ActionError('未能确认卡片关闭，请重新读取清单。')
        if task is not None:
            task.card_transient.pop(cid, None)
            if cid in task.cards:
                task.cards.remove(cid)
            if task.work and cid in task.work.request.card_ids:
                task.work.request.card_ids.remove(cid)
        return {"ok": True, "verified": True, "op": "card_close", "label": f"card_close {cid}", "card_id": cid, "ms": 0.0}

    async def _execute_effect(self, a: dict, obs) -> dict:
        effect = str(a.get("effect") or "").strip().lower()
        if effect not in {"emote", "frame", "point", "underline", "scan", "outline", "glyph", "keycap", "hand", "ripple", "clear"}:
            raise ActionError("effect 类型不支持")
        common = {k: a[k] for k in ("hue", "ttl", "key", "label", "number", "marching", "cell") if a.get(k) is not None}
        target = self._visual_target(a.get("target"), obs) if a.get("target") is not None else None
        if target is not None:
            common["target"] = target
        if a.get("at") is not None:
            common["at"] = a["at"]
        if effect == "emote":
            name = str(a.get("name") or "nod")
            await self._call("show.emote", name=name)
            return {"ok": True, "op": "effect", "label": f"effect emote {name}", "ms": 0.0}
        if effect == "clear":
            await self._call("show.clear", **({"key": a["key"]} if a.get("key") else {}))
            return {"ok": True, "op": "effect", "label": "effect clear", "ms": 0.0}
        if effect == "glyph":
            text = str(a.get("text") or "✓")[:4]
            await self._call("show.glyph", text=text, **common)
        elif effect == "keycap":
            combo = str(a.get("combo") or a.get("text") or "")
            if not combo:
                raise ActionError("effect keycap 需要 combo 或 text")
            await self._call("show.keycap", combo=combo, **{k: common[k] for k in ("at", "ttl") if k in common})
        elif effect == "hand":
            await self._call("show.hand", **common)
        elif effect == "ripple":
            await self._call("show.ripple", **{k: common[k] for k in ("at", "hue") if k in common})
        else:
            if target is None:
                raise ActionError(f"effect {effect} 需要 target")
            await self._call(f"show.{effect}", **common)
        return {"ok": True, "op": "effect", "label": f"effect {effect}", "feedback": "已展示视觉效果", "ms": 0.0}

    # ------------------------------------------------------------------ ops
    async def _open_through_app(self, a: dict, op: str) -> dict:
        t0 = time.perf_counter()
        app, url, path = a.get("app"), a.get("url"), a.get("path")
        params = {k: v for k, v in {"app": app, "url": url, "path": path}.items() if v is not None}
        if op == "activate" and app:
            params = {"app": app, "skydive_exact": True}
        if not params:
            return {"ok": False, "op": op, "label": op, "error": f"{op} 缺少目标。", "ms": 0.0}
        try:
            r = await self.bridge.call("act.open", **params)
        except Exception as exc:
            return {"ok": False, "op": op, "label": op, "error": bridge_error_text(exc),
                    "ms": round((time.perf_counter() - t0) * 1000, 1)}
        if r.get("ok") is False:
            return {"ok": False, "op": op, "label": op, "error": "应用或路径打开失败。",
                    "ms": round((time.perf_counter() - t0) * 1000, 1)}
        front = await self._front()
        wanted = str(app or "")
        current = str(front.get("app") or front.get("bundle") or "")
        verified = bool(front.get("pid") and front.get("window")) and (
            not wanted or wanted.casefold() in current.casefold() or current.casefold() in wanted.casefold())
        if verified:
            try:
                self._opened_pid = int(front.get("pid") or 0)
            except Exception:
                self._opened_pid = 0
        return {"ok": True, "op": op, "label": f"{op} {app or url or path}",
                "verified": verified, "dispatch_verified": True,
                "feedback": "已切到前台" if verified else "已发起打开，等待界面出现",
                "ms": round((time.perf_counter() - t0) * 1000, 1)}

    async def _menu(self, items: list[str]) -> str:
        for idx, label in enumerate(items):
            last = idx == len(items) - 1
            target = _norm_menu_title(label)
            item = None
            deadline = time.monotonic() + 1.3
            cands: list = []
            while True:
                try:
                    dump = await self.bridge.call("see.ax_elements")
                    cands = dump.get("menus") or []
                except Exception:
                    cands = []
                exact = [c for c in cands if _norm_menu_title(c.get("title")) == target]
                if not exact:
                    exact = [c for c in cands if target and (target in _norm_menu_title(c.get("title"))
                                                             or _norm_menu_title(c.get("title")) in target)]
                if exact:
                    item = exact[0]
                    break
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(0.08)
            if item is None:
                avail = [c.get("title") for c in cands][:12]
                raise ActionError(f"menu: 没找到菜单项 {label!r}（当前可见菜单项: {avail or '无'}）；"
                                  f"确认菜单已打开（可先 right_click），或改用 open app+path")
            if item.get("enabled") is False:
                raise ActionError(f"menu: 菜单项 {label!r} 当前是禁用状态，无法选择")
            if not item.get("el"):
                raise ActionError(f"menu: 菜单项 {label!r} 没有可操作的元素句柄")
            await self._call("act.press", target={"el": item["el"]}, show_menu=not last, lead_ms=30)
            await asyncio.sleep(0.12)
        return "menu " + " > ".join(items)

    async def execute(self, a: dict, obs=None, task=None) -> dict:
        t0 = time.perf_counter()
        op = str(a.get("op") or "").strip().lower()
        cancel: asyncio.Event | None = getattr(task, "cancel_event", None)
        goal = str(getattr(task, "goal", "") or "")
        label = op
        feedback = ""
        verified = None
        result_frame = None
        layout_ids = []
        try:
            if op not in OPS:
                raise ActionError(f"unknown op {op!r}; use one of {', '.join(OPS)}")
            if task and canvas_requested(task) and op not in drawing_tools(task):
                raise ActionError('请在 GenieUI card 的 canvas 中编写图形，不要改动原图或使用 shell。')
            if (op.startswith('card') and op not in CARD_READS
                    and getattr(getattr(self.engine, 'lane', None), 'dry_run', False)):
                raise ActionError('演练模式不更改卡片。')
            if layout_only(goal) and op not in {'window_frame', 'window_tile', 'window_fullscreen',
                                               'wait', 'look', 'ask', 'done'}:
                return dict(ok=False, op=op, label=op, ms=0., layout_blocked=True,
                            error='只允许调整窗口，不能操作文档内容。')
            if op in CARD_READS:
                return await self._inspect_cards(op, a)
            if op == "card":
                self.overlay_action(dict(op="card", label="展示卡片"))
                return await self._execute_card(a, task, obs)
            if op == "card_patch":
                self.overlay_action(dict(op="card", label="更新卡片"))
                return await self._execute_card_patch(a)
            if op in ('card_close', 'cards_close_all'):
                self.overlay_action(dict(op="card", label="关闭卡片"))
                return await self._execute_card_close(a, task)
            if op == "effect":
                self.overlay_action(dict(op="effect", label="展示视觉效果"))
                return await self._execute_effect(a, obs)
            if op not in ("done", "ask", "look", "card", "card_patch", "card_close", "effect"):
                group = active_group.get()
                try:
                    status = await self.bridge.call("sys.status", **({'ops_group': True} if group else {}))
                except Exception:
                    status = {}
                if group and (status.get('locked') is not False or status.get('hands') is not True
                              or getattr(getattr(self.engine, 'lane', None), 'dry_run', False)):
                    raise ActionError('无法确认已解锁且允许操作，停止组内动作')
                if status.get("locked"):
                    raise ActionError("屏幕已锁定。")
                if status.get("hands") is False:
                    raise ActionError("操作权限已关闭。")
                if group:
                    if obs.group_input is not None and status.get('group_input') != obs.group_input:
                        task.cancel_event.set()
                        raise ActionError('用户已接管键鼠，停止组内动作')
                    front = await self._front()
                    win = front.get('window') or {}
                    if (not obs.pid or not obs.window_id or front.get('pid') != obs.pid or win.get('win') != obs.window_id
                            or (obs.window_frame and _window_rect(win.get('frame')) != tuple(obs.window_frame))):
                        raise ActionError('前台应用或窗口已改变，请重新观察后继续')
                    focused = front.get('focused') or {}
                    if focused.get('subrole') == 'AXSecureTextField' or focused.get('role') in ('AXSheet', 'AXMenu', 'AXDialog'):
                        raise ActionError('焦点已进入安全输入框、菜单或弹窗，停止组内动作')
                elif op not in ("open", "activate", "wait", "screenshot") and obs is not None and getattr(obs, "pid", 0):
                    front = await self._front()
                    fpid = int(front.get("pid") or 0)
                    if fpid and fpid != int(obs.pid) and fpid != self._opened_pid:
                        raise ActionError("前台应用在操作前发生变化，已暂停并重新观察。")
            if op == "screenshot":
                scope = str(a.get("scope") or "screen").strip().lower()
                if scope not in {"element", "rect", "window", "screen"}:
                    raise ActionError("screenshot 的 scope 只能是 element、rect、window 或 screen")
                image_goal = bool(_IMAGE_SAVE_GOAL_RE.search(goal))
                if image_goal and scope == "screen" and not _EXPLICIT_FULL_CAPTURE_RE.search(goal):
                    raise ActionError("保存单张图片时禁止整屏截图。请先用 AXImage 的 element，或在图片边界清楚时用 rect；无法定位就 ask。")
                params = {"scope": scope, "copy": bool(a.get("copy", False)),
                          "max_dim": max(256, min(8000, int(a.get("max_dim") or 2400)))}
                if scope == "element":
                    eid = a.get("id")
                    try:
                        eid = int(eid)
                    except (TypeError, ValueError):
                        raise ActionError("screenshot element 需要当前观察里的 AX 元素编号 id")
                    el = obs.elements.get(eid) if obs is not None else None
                    if el is None or not el.el:
                        raise ActionError(f"AX 元素 #{eid} 不在当前观察里，无法按 element 截图")
                    if el.role != "AXImage":
                        raise ActionError(f"元素 #{eid} 的角色是 {el.role}，不是 AXImage。保存图片请引用 AXImage，或先 ask。")
                    params["target"] = {"el": el.el}
                    label = f"screenshot element #{eid}"
                elif scope == "rect":
                    rect = a.get("rect")
                    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
                        raise ActionError("screenshot rect 需要 [x,y,width,height]")
                    try:
                        vals = [float(v) for v in rect]
                    except (TypeError, ValueError):
                        raise ActionError("screenshot rect 必须是数字")
                    if vals[2] < 2 or vals[3] < 2:
                        raise ActionError("screenshot rect 的宽高必须至少为 2")
                    if image_goal and not _EXPLICIT_FULL_CAPTURE_RE.search(goal):
                        win_frame = getattr(obs, "window_frame", None) if obs is not None else None
                        if isinstance(win_frame, (list, tuple)) and len(win_frame) == 4:
                            win_area = max(1.0, float(win_frame[2]) * float(win_frame[3]))
                            if float(vals[2]) * float(vals[3]) >= win_area * 0.78:
                                raise ActionError("这个 rect 接近整个窗口，像是截了整页而不是单张图片。请改用 AXImage element、缩小到图片四边，或 ask。")
                    params["rect"] = vals
                    label = f"screenshot rect [{int(vals[0])},{int(vals[1])},{int(vals[2])},{int(vals[3])}]"
                elif scope == "window":
                    win = a.get("win")
                    if win is None and obs is not None:
                        front = await self._front()
                        window = front.get("window") if isinstance(front.get("window"), dict) else {}
                        win = window.get("win")
                    try:
                        win = int(win)
                    except (TypeError, ValueError):
                        raise ActionError("screenshot window 需要可见窗口号 win")
                    if win <= 0:
                        raise ActionError("screenshot window 需要正整数窗口号")
                    if obs is not None and getattr(obs, "windows", None) and win not in obs.windows:
                        raise ActionError("目标窗口不在当前可见窗口列表，请重新观察窗口号")
                    params["win"] = win
                    label = f"screenshot window {win}"
                else:
                    screen = a.get("screen")
                    if screen is not None:
                        try:
                            screen = int(screen)
                        except (TypeError, ValueError):
                            raise ActionError("screenshot screen 需要整数序号")
                        if screen < 0:
                            raise ActionError("screenshot screen 序号不能为负数")
                        params["screen"] = screen
                    label = "screenshot screen"
                self.overlay_action(dict(op="screenshot", label=label))
                result = await self._call("act.screenshot", **params)
                if result.get("ok") is False:
                    raise ActionError(str(result.get("error") or "截图失败"))
                scope_name = result.get("scope") or scope
                rect_out = result.get("rect") or []
                copied = bool(result.get("copied"))
                feedback = f"已截图 {scope_name}"
                if copied:
                    feedback += "，图像已复制到系统剪贴板"
                else:
                    feedback += "，未写入剪贴板"
                if rect_out:
                    feedback += f"，范围={rect_out}"
                return {"ok": True, "op": op, "label": label, "feedback": feedback,
                        "scope": scope_name, "rect": rect_out, "pixels": result.get("pixels"),
                        "copied": copied, "ms": round((time.perf_counter() - t0) * 1000, 1)}
            if op in ("window_frame", "window_tile", "window_min", "window_close", "window_fullscreen"):
                front = await self._front()
                win = a.get("win")
                if win is None:
                    w = front.get("window") if isinstance(front.get("window"), dict) else {}
                    win = w.get("win")
                if op == "window_tile":
                    wins = a.get("wins")
                    if (not isinstance(wins, list) or len(wins) < 2 or
                            not all(type(i) is int and i > 0 for i in wins) or len(set(wins)) != len(wins)):
                        raise ActionError("window_tile 需要至少两个不同的可见窗口号，请先确认已打开独立窗口。")
                    layout_ids = list(wins)
                    params = {"wins": layout_ids, "skydive": True}
                    if a.get("layout"):
                        params["layout"] = str(a["layout"])
                    label = f"window_tile {params.get('layout') or 'columns'}"
                else:
                    if win is None:
                        raise ActionError("找不到当前窗口")
                    params = {"win": int(win), "skydive": True}
                    if op == "window_frame":
                        layout_ids = [int(win)]
                        if a.get("layout"):
                            params["layout"] = str(a["layout"])
                        elif isinstance(a.get("frame"), (list, tuple)) and len(a["frame"]) == 4:
                            params["frame"] = list(a["frame"])
                        else:
                            raise ActionError("window_frame 需要 layout 或 frame")
                        label = f"window_frame {params.get('layout') or params.get('frame')}"
                    elif op == "window_min":
                        params["on"] = bool(a.get("on", True))
                        label = "window_min" if params["on"] else "window_restore"
                    elif op == "window_fullscreen":
                        params["on"] = bool(a.get("on", True))
                        label = "window_fullscreen" if params["on"] else "window_unfullscreen"
                    else:
                        label = "window_close"
                windows = getattr(obs, 'windows', {})
                if layout_ids and windows:
                    if any(i not in windows for i in layout_ids):
                        raise ActionError('目标窗口不在当前可见窗口列表，请重新核对窗口号。')
                    if all(windows[i]['title'] for i in layout_ids):
                        params['expected_windows'] = {str(i): {'pid': windows[i]['pid'], 'title': windows[i]['title']}
                                                      for i in layout_ids}
                self.overlay_action(dict(op=op, label=label))
                method = {"window_frame": "act.window_frame", "window_tile": "act.window_tile",
                          "window_min": "act.window_min", "window_close": "act.window_close",
                          "window_fullscreen": "act.window_fullscreen"}[op]
                result = await self._call(method, **params)
                verified = result.get("verified")
                result_frame = _window_rect(result.get("frame"))
                if (op == 'window_frame' and result.get('ok') and verified is False
                        and side_position_verified(task, params.get('layout'), result_frame,
                                                   getattr(obs, 'visible_areas', []))):
                    # AX's size check can fail even though a fixed-size window
                    # moved. Only accept a fresh readback of the same window.
                    actual = await self._call('see.windows', titles=True)
                    expected = params.get('expected_windows', {}).get(str(win))
                    if expected and any(w.get('win') == win and _window_rect(w.get('frame')) == result_frame
                                        and all(w.get(k) == v for k, v in expected.items())
                                        for w in actual.get('windows', [])):
                        verified = True
                        feedback = (f'窗口 win={win} 已核实位于指定一侧，实际 frame={rect_text(result_frame)}。'
                                    '应用限制尺寸，用户只要求移动，不再调整大小。')
                if result.get('ok') is False or verified is False or (layout_ids and verified is not True):
                    detail = result.get('note') or '窗口操作未核实生效'
                    if result_frame:
                        detail += f'，实际 frame={rect_text(result_frame)}。请按可用桌面范围判断，勿重复增大。'
                    if layout_ids:
                        return dict(ok=False, op=op, label=label, verified=False, frame=result_frame,
                                    ms=round((time.perf_counter() - t0) * 1000, 1),
                                    error=detail, layout_blocked=True)
                    raise ActionError(detail)
                if op == 'window_tile':
                    frames = {w.get('win'): _window_rect(w.get('frame')) for w in result.get('windows') or []
                              if isinstance(w, dict)}
                    layouts = result.get('layouts') or {}
                    if not all(frames.get(i) for i in layout_ids):
                        raise ActionError('缺少平铺目标窗口的回读位置，请重新观察。')
                    feedback = '系统已核实平铺 ' + ' '.join(
                        f"win={i} {layouts.get(str(i), '')} {rect_text(frames[i])}" for i in layout_ids)
                elif op == "window_frame" and result_frame and not feedback:
                    actual = ",".join(f"{v:.0f}" for v in result_frame)
                    target = str(params.get("layout") or params.get("frame") or "目标布局")
                    feedback = (f"窗口 win={win} 已调整到 {target}，实际 frame=[{actual}]，已核实生效。"
                                "继续执行任务的下一步，不要重复同一个 window_frame。")
                elif not feedback:
                    feedback = result.get("note") or ("窗口位置和大小已通过系统 API 设置" if op == "window_frame" else "系统窗口操作已完成")
            elif op in ("click", "double_click", "right_click"):
                x, y = self._resolve_point(a, obs)
                if op == "double_click":
                    count, button = 2, "left"
                    label = f"double_click ({int(x)},{int(y)})"
                elif op == "right_click":
                    count, button = 1, "right"
                    label = f"right_click ({int(x)},{int(y)})"
                else:
                    count = int(a.get("count") or 1)
                    count = max(1, min(3, count))
                    button = "right" if str(a.get("button") or "").lower() == "right" else "left"
                    label = f"click ({int(x)},{int(y)})" + (f" ×{count}" if count in (2, 3) else "") + (" right" if button == "right" else "")
                self.overlay_action(dict(op="click", x=x, y=y, label=label))
                target = {'point': [x, y]}
                if group and 'id' in a and obs.elements[a['id']].el:
                    target = {'el': obs.elements[a['id']].el}
                await self._call("act.click", target=target, count=count, button=button, lead_ms=30)
                if op in ("double_click", "click") and count in (2, 3):
                    await asyncio.sleep(0.06)
                    info = await self._focused_info()
                    if info.get("selected_text") or info.get("range"):
                        feedback = selection_summary(info)
                        label += f" → {feedback[:80]}"
            elif op == "move":
                x, y = _num(a, "x", 0, self.screen_w), _num(a, "y", 0, self.screen_h)
                label = f"move ({int(x)},{int(y)})"
                self.overlay_action(dict(op="move", label=label))
                await self._call("act.move", target={"point": [x, y]})
            elif op == "drag":
                x, y = _num(a, "x", 0, self.screen_w), _num(a, "y", 0, self.screen_h)
                x2, y2 = _num(a, "to_x", 0, self.screen_w), _num(a, "to_y", 0, self.screen_h)
                label = f"drag ({int(x)},{int(y)})→({int(x2)},{int(y2)})"
                self.overlay_action(dict(op="drag", **{"from": [x, y], "to": [x2, y2], "label": label}))
                await self._call("act.drag", **{"from": {"point": [x, y]}, "to": {"point": [x2, y2]}}, lead_ms=30)
            elif op == "type":
                text = str(a.get("text") or "")
                if not text:
                    raise ActionError("type needs text")
                label = f"type \"{text[:60]}\""
                self.overlay_action(dict(op="type", text=text[:60]))
                await self._call("act.type", text=text)
                if a.get("submit") is True or str(a.get("submit")).lower() == "true":
                    await self._call("act.key", combo="enter", repeat=1)
                    label += " + enter"
                await asyncio.sleep(0.05)
                info = await self._focused_info()
                feedback = selection_summary(info)
            elif op == "key":
                combo = str(a.get("combo") or "")
                try:
                    _parse_combo(combo)   # validate before overlay
                except Exception as exc:
                    raise ActionError(str(exc))
                gate = close_shortcut_gate(combo, goal)
                if gate:
                    raise ActionError(gate)
                if combo_parts(combo) in CLOSE_COMBOS and task is not None:
                    used = int(getattr(task, "close_shortcuts_used", 0))
                    gate2 = close_repeat_gate(combo, goal, used)
                    if gate2:
                        raise ActionError(gate2)
                label = f"key {combo}"
                self.overlay_action(dict(op="key", label=label))
                await self._call("act.key", combo=combo, repeat=int(a.get("repeat") or 1))
                if combo_parts(combo) in CLOSE_COMBOS and task is not None:
                    task.close_shortcuts_used = int(getattr(task, "close_shortcuts_used", 0)) + 1
                if combo_parts(combo) in (frozenset({"cmd", "c"}), frozenset({"cmd", "x"})):
                    feedback = "已发送复制/剪切快捷键（界面不会变化是正常的；下一步切到目标位置按 cmd+v 粘贴，不要重复按）"
                if combo_parts(combo) in (frozenset({"cmd", "v"}),):
                    await asyncio.sleep(0.08)
                    info = await self._focused_info()
                    if info.get("value") is not None or info.get("selected_text") or info.get("range"):
                        feedback = selection_summary(info)
            elif op == "select_all":
                label = "select_all (cmd+a)"
                self.overlay_action(dict(op="key", label=label))
                await self._call("act.key", combo="cmd+a")
                await asyncio.sleep(0.08)
                info = await self._focused_info()
                feedback = selection_summary(info)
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
                    front = await self._front()
                    app_name = str(front.get("app") or "")
                    bundle = str(front.get("bundle") or "")
                    if not _code_editor_app(app_name, bundle):
                        raise ActionError(f"select_line 带行号目前只支持 VS Code 类编辑器（当前前台：{app_name or '?'}）；"
                                          f"其他应用请用 key/type/click 定位")
                    self.overlay_action(dict(op="key", label=f"select_line {line_n}"))
                    await self._call("act.key", combo="ctrl+g")
                    await asyncio.sleep(0.12)
                    await self._call("act.type", text=str(line_n))
                    await asyncio.sleep(0.05)
                    await self._call("act.key", combo="enter")
                    await asyncio.sleep(0.14)
                    label = f"select_line {line_n}"
                else:
                    label = "select_line"
                self.overlay_action(dict(op="key", label=label))
                await self._call("act.key", combo="cmd+left")
                await asyncio.sleep(0.03)
                await self._call("act.key", combo="cmd+shift+right")
                await asyncio.sleep(0.08)
                info = await self._focused_info()
                feedback = selection_summary(info)
                label += f" → {feedback[:90]}"
            elif op == "select_text":
                text = str(a.get("text") or "")
                if not text:
                    raise ActionError("select_text needs text")
                self.overlay_action(dict(op="key", label=f'select_text "{text[:30]}"'))
                await self._call("act.key", combo="cmd+f")
                await asyncio.sleep(0.16)
                await self._call("act.key", combo="cmd+a")
                await asyncio.sleep(0.03)
                await self._call("act.type", text=text)
                await asyncio.sleep(0.16)
                await self._call("act.key", combo="enter")
                await asyncio.sleep(0.10)
                await self._call("act.key", combo="esc")
                await asyncio.sleep(0.10)
                label = f'select_text "{text[:40]}"'
                info = await self._focused_info()
                feedback = selection_summary(info)
                label += f" → {feedback[:90]}"
            elif op == "scroll":
                direction = str(a.get("direction") or "down").lower()
                amount = float(a.get("amount") or 400)
                amount = max(20.0, min(6000.0, amount))
                sign = {"down": -1, "up": 1, "right": -1, "left": 1}.get(direction)
                if sign is None:
                    raise ActionError("direction must be up/down/left/right")
                vertical = direction in ("up", "down")
                delta = sign * abs(amount)
                if a.get("x") is not None and a.get("y") is not None:
                    target = {"point": [_num(a, "x", 0, self.screen_w), _num(a, "y", 0, self.screen_h)]}
                else:
                    target = {"pointer": True}
                label = f"scroll {direction} {int(amount)}px"
                self.overlay_action(dict(op="scroll", label=label))
                await self._call("act.scroll", target=target,
                                 dx=(0 if vertical else delta), dy=(delta if vertical else 0))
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
                await self._menu(clean_items)
            elif op in ("open", "activate"):
                self.overlay_action(dict(op="open", label=f"{op} {a.get('app') or a.get('url') or a.get('path') or ''}"))
                res = await self._open_through_app(a, op)
                if not res.get("ok"):
                    raise ActionError(str(res.get("error") or f"{op} failed"))
                if op not in ("done", "ask", "look") and self.observer is not None:
                    self.observer.invalidate()
                if res.get("ok") and task is not None and op not in ("shell", "wait", "look", "done", "ask"):
                    # A successful UI action supersedes an earlier failed or blocked UI attempt.
                    # Without clearing this latch, one safety-gated cmd+w could authorize shell for
                    # the rest of a long task even after the interface path recovered.
                    try:
                        task.ui_action_failed = False
                    except Exception:
                        pass
                return res
            elif op == "shell":
                command = str(a.get("command") or "").strip()
                if not command:
                    raise ActionError("shell needs command")
                if wants_columns(goal) and not _SHELL_EXPLICIT_RE.search(goal) and getattr(obs, 'windows', None):
                    raise ActionError('分屏请使用可见窗口号和系统窗口 API，按可用桌面核验，勿改用 shell。')
                if (shell_needs_ui_first(goal, obs)
                        and not bool(getattr(task, "ui_action_failed", False))):
                    raise ActionError(
                        "当前界面可读，且任务是在界面中查找/统计/读取内容。请先用 AX、截图、搜索、菜单或键盘完成界面操作。"
                        "shell 只作为界面不可读、界面路径失败，或用户明确要求终端时的兜底。")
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
                output = str(out or "")
                match = re.match(r"\s*exit\s+(-?\d+)\b", output)
                if match and int(match.group(1)) != 0:
                    detail = " ".join(output.split())[:500]
                    raise ActionError(f"shell 执行失败（exit {match.group(1)}）：{detail}")
                feedback = " ".join(output.split())[:500]
            elif op in ("axpress", "axset", "axfocus"):
                eid = int(a.get("id") or 0)
                el = obs.elements.get(eid) if obs is not None else None
                if el is None:
                    raise ActionError(f"元素 #{eid} 不在本轮 AX 元素表里")
                if not el.el:
                    raise ActionError(f"元素 #{eid} 没有可操作的句柄（{el.role}），请改用坐标 click")
                if el.frame:
                    self.overlay_action(dict(op="box", rect=list(el.frame), label=f"{el.role} \"{el.title[:24]}\""))
                if op == "axpress":
                    label = f"axpress #{eid} {el.role} \"{el.title[:24]}\""
                    if el.role in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox") and el.frame:
                        cx = el.frame[0] + el.frame[2] / 2
                        cy = el.frame[1] + el.frame[3] / 2
                        await self._call("act.click", target={"point": [cx, cy]}, count=1, button="left", lead_ms=30)
                    else:
                        await self._call("act.press", target={"el": el.el}, lead_ms=30)
                elif op == "axfocus":
                    label = f"axfocus #{eid} {el.role} \"{el.title[:24]}\""
                    if not el.frame:
                        raise ActionError(f"元素 #{eid} 没有坐标框；可改用 click")
                    cx = el.frame[0] + el.frame[2] / 2
                    cy = el.frame[1] + el.frame[3] / 2
                    await self._call("act.click", target={"point": [cx, cy]}, count=1, button="left", lead_ms=30)
                else:
                    value = a.get("value")
                    if value is None:
                        value = ""
                    label = f"axset #{eid} = \"{str(value)[:30]}\""
                    r = await self._call("act.set_value", target={"el": el.el}, text=str(value), lead_ms=30)
                    if r.get("verified") is False:
                        feedback = f"值未确认变化（回读不一致）"
                        label += " → 值未确认"
                    elif r.get("value") is not None:
                        feedback = f"{el.title or el.role} 的值 → {r.get('value'):g}"
                        label += f" → 值 {r.get('value'):g}"
            elif op == "wait":
                seconds = WAIT_SECONDS[getattr(task, 'wait_streak', 0)]
                label = f'wait {seconds}s'
                self.overlay_action(dict(op=op, seconds=seconds))
                await wait_for_ui(seconds, cancel)
            elif op == "look":
                label = "look（看截图）"
            elif op in ("done", "ask"):
                label = op
            if op not in ("done", "ask", "look") and self.observer is not None and hasattr(self.observer, "invalidate"):
                self.observer.invalidate()
            ms = round((time.perf_counter() - t0) * 1000, 1)
            out = {"ok": True, "ms": ms, "label": label, "op": op}
            if feedback:
                out["feedback"] = feedback
            if out.get("ok") and task is not None and op not in ("shell", "wait", "look", "done", "ask"):
                # Clear a stale fallback latch after any successful UI dispatch.
                try:
                    task.ui_action_failed = False
                except Exception:
                    pass
            if verified is not None:
                out["verified"] = bool(verified)
            if result_frame is not None:
                out["frame"] = list(result_frame)
            if layout_ids:
                out['layout_ids'] = layout_ids
            return out
        except ActionError as e:
            if not active_group.get() and not op.startswith('card') and op not in ('shell', 'window_frame', 'window_tile', 'wait') and task is not None:
                try:
                    task.ui_action_failed = True
                except Exception:
                    pass
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"ok": False, "error": str(e), "ms": ms, "label": label, "op": op}
        except Exception as e:  # noqa: BLE001
            ms = round((time.perf_counter() - t0) * 1000, 1)
            return {"ok": False, "error": f"{type(e).__name__}: {e}", "ms": ms, "label": label, "op": op}
