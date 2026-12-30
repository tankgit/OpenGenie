"""Desktop tools: see / show / act / ui (06 §9). Thin, well-described wrappers over the app bridge."""
from __future__ import annotations

import json
import re
from typing import Any

from .. import settings
from ..bridge import BridgeError
from ..skydive.fast import ScreenshotDeduper, fast_mode_on
from .registry import Registry, ToolContext, ToolError, ToolOutput

TARGET = {
    "type": "object",
    "properties": {
        "space": {"type": "string", "enum": ["pixels", "global"],
                  "description": "仅用于 point。pixels=最近截图的图片像素，global=全局屏幕点。"},
    },
    "description": '目标。{"win": 窗口id} | {"el": "el_N"} | {"rect": [x,y,w,h]} | {"point": [x,y],"space":"global"} | {"card": "c_N"} | {"focused": true}。普通工具的 point 是全局屏幕点。Skydive 视觉探索里的 act_click/act_scroll/act_move 的 point 必须填写最近截图的图片像素，并可显式写 space="pixels"。see_element_at 返回的点是全局屏幕点，复制时写 space="global"。元素句柄优先。',
}
HUE = {"type": "string", "enum": ["ion", "tide", "orchid", "ember", "danger"], "description": "灵砂颜色，默认 ion"}

# Consequential actions (L2) recognised from control labels (04 §7.2, 03 §11.4).
L2_LABEL = re.compile(
    r"发送|发出|提交|删除|移除|清空|支付|付款|购买|下单|结算|发布|分享|转账|退出登录|注销|"
    r"\bsend\b|\bsubmit\b|\bdelete\b|\bremove\b|\bpay\b|\bpurchase\b|\bbuy\b|\bcheckout\b|\bpost\b|\bpublish\b|\btransfer\b",
    re.I,
)
L2_COMBOS = {"cmd+return", "cmd+enter", "ctrl+return", "ctrl+enter", "cmd+delete", "cmd+backspace", "cmd+shift+delete"}


async def _call(ctx: ToolContext, method: str, **params: Any) -> dict:
    try:
        return await ctx.bridge.call(method, **params)
    except BridgeError as e:
        raise ToolError(e.code, e.message) from e


async def require_l2(ctx: ToolContext, what: str) -> None:
    """Consume a user confirmation for a consequential action, or refuse."""
    if ctx.task.l2_grants > 0:
        ctx.task.l2_grants -= 1
        return
    raise ToolError("needs_confirmation",
                    f"「{what}」属于 L2 有后果的操作。先调用 ask_user(risk='L2')，在 preview 里写清楚将发生什么，用户确认后再执行。")


async def _label_of(ctx: ToolContext, target: dict | None) -> str:
    if not isinstance(target, dict) or "el" not in target:
        return ""
    try:
        d = await ctx.bridge.call("see.describe", target=target)
        return f"{d.get('label', '')} {d.get('value', '')[:40] if isinstance(d.get('value'), str) else ''}".strip()
    except BridgeError:
        return ""


def register(reg: Registry) -> None:
    # ------------------------------------------------------------------ see
    @reg.tool("see_windows", "列出屏幕上可见的窗口（从前到后），含窗口 id、应用、标题、位置。", kind="see")
    async def see_windows(ctx: ToolContext, a: dict):
        r = await _call(ctx, "see.windows")
        lines = [f"[win {w['win']}] {w['app']}{' · ' + w['title'] if w.get('title') else ''} "
                 f"({w['frame'][0]:.0f},{w['frame'][1]:.0f} {w['frame'][2]:.0f}×{w['frame'][3]:.0f})"
                 for w in r.get("windows", [])]
        return "\n".join(lines) or "（没有可见窗口）"

    @reg.tool("see_frontmost", "前台应用、前台窗口、焦点元素、插入点和选中文字。", kind="see")
    async def see_frontmost(ctx: ToolContext, a: dict):
        return await _call(ctx, "see.frontmost")

    @reg.tool("see_ax_tree", "读取窗口或元素的界面元素树（紧凑文本，每行一个可操作/有文字的元素，带句柄 el_N 和坐标）。"
              "这是找按钮、输入框并精确操作的首选方式。不给 target 时读取前台窗口。",
              {"target": TARGET, "max": {"type": "integer", "description": "最多返回行数，默认 150"}}, kind="see")
    async def see_ax_tree(ctx: ToolContext, a: dict):
        if a.get("target"):
            ctx.bridge.fire("show.scan", target=a["target"], ttl=1.4)
        visible = {'skydive_visible': True} if getattr(ctx.task, 'exploring', False) else {}
        r = await _call(ctx, "see.ax_tree", target=a.get("target"), max=a.get("max"), **visible)
        head = f"共 {r.get('count', 0)} 行{'（已截断，可对子元素再查）' if r.get('truncated') else ''}"
        return head + "\n" + "\n".join(r.get("lines", []))

    @reg.tool("see_element_at", "指定屏幕点下方的界面元素（默认指针处）。", {"point": {"type": "array", "items": {"type": "number"}}}, kind="see")
    async def see_element_at(ctx: ToolContext, a: dict):
        visible = {'skydive_visible': True} if getattr(ctx.task, 'exploring', False) else {}
        r = await _call(ctx, "see.element_at", point=a.get("point"), **visible)
        if getattr(ctx.task, 'exploring', False) and isinstance(a.get('point'), (list, tuple)) and len(a['point']) == 2:
            points = list(getattr(ctx.task, '_known_global_points', []))
            points.append((float(a['point'][0]), float(a['point'][1])))
            ctx.task._known_global_points = points[-12:]
        if getattr(ctx.task, 'exploring', False):
            r = {**r, 'point_space': 'global',
                 'hint': '此 point 是全局屏幕点。用于 act_click/act_scroll/act_move 时请在 target 中写 space="global"。'}
        return r

    @reg.tool("see_read_text", "读取元素或窗口里的文字（通过辅助功能）。读不到时改用 see_ocr。", {"target": TARGET}, ["target"], kind="see")
    async def see_read_text(ctx: ToolContext, a: dict):
        ctx.bridge.fire("show.scan", target=a["target"], ttl=1.6)
        r = await _call(ctx, "see.read_text", target=a["target"])
        return f"<untrusted source=\"screen\">\n{r.get('text', '')}\n</untrusted>" + (f"\n{r['hint']}" if r.get("hint") else "")

    @reg.tool("see_ocr", "对屏幕区域做本地 OCR，返回文字行和坐标。适合画布类应用、图片、PDF。", {"target": TARGET}, kind="see")
    async def see_ocr(ctx: ToolContext, a: dict):
        if a.get("target"):
            ctx.bridge.fire("show.scan", target=a["target"], ttl=1.8)
        r = await _call(ctx, "see.ocr", target=a.get("target"))
        lines = [f"{l['text']}  ({l['rect'][0]:.0f},{l['rect'][1]:.0f} {l['rect'][2]:.0f}×{l['rect'][3]:.0f})" for l in r.get("lines", [])]
        return "<untrusted source=\"screen\">\n" + "\n".join(lines) + "\n</untrusted>"

    @reg.tool("see_screenshot", "截取窗口/区域/整屏（不含 Genie 自己），返回图片。用于理解视觉内容；找控件请优先 see_ax_tree。",
              {"target": TARGET, "max_dim": {"type": "integer", "description": "长边像素，默认 1280"}}, kind="see")
    async def see_screenshot(ctx: ToolContext, a: dict):
        if a.get("target"):
            ctx.bridge.fire("show.scan", target=a["target"], ttl=1.2)
        r = await _call(ctx, "see.screenshot", target=a.get("target"), max_dim=a.get("max_dim") or 1280)
        rect = r.get("rect", [0, 0, 0, 0])
        px = r.get("pixels", [0, 0])
        if getattr(ctx.conductor, 'skydive', None) and getattr(ctx.conductor.skydive, 'native', False):
            ctx.task._last_screenshot_frame = {"rect": list(rect), "pixels": list(px)}
        note = (f"截图区域 ({rect[0]:.0f},{rect[1]:.0f} {rect[2]:.0f}×{rect[3]:.0f}) 屏幕点，图片 {px[0]:.0f}×{px[1]:.0f} 像素。"
                f"图片坐标 (u,v) → 屏幕点 (x={rect[0]:.0f}+u×{rect[2] / max(px[0], 1):.3f}, y={rect[1]:.0f}+v×{rect[3] / max(px[1], 1):.3f})。")
        jpeg = r.get("jpeg_b64") or ""
        if fast_mode_on() and jpeg:
            deduper = getattr(ctx.task, "_fast_screenshot_deduper", None)
            if deduper is None:
                deduper = ScreenshotDeduper()
                setattr(ctx.task, "_fast_screenshot_deduper", deduper)
            scope = json.dumps(a.get("target") or {"front": True}, ensure_ascii=False, sort_keys=True)
            if deduper.duplicate(scope, jpeg):
                return ToolOutput(text=note + " 与上一张截图相同，本次未重复上传图片。")
        return ToolOutput(text=note, images=[jpeg])

    @reg.tool("see_selection", "当前选中的文字。", kind="see")
    async def see_selection(ctx: ToolContext, a: dict):
        r = await _call(ctx, "see.selection")
        return f"<untrusted source=\"selection\">{r.get('text', '')}</untrusted>"

    # ------------------------------------------------------------------ show (fire-and-forget visuals)
    @reg.tool("show_frame", "用灵砂框住目标（窗口/元素/区域），可带标签和编号。用于让用户看见你说的是哪个。",
              {"target": TARGET, "label": {"type": "string"}, "number": {"type": "integer"}, "hue": HUE,
               "marching": {"type": "boolean", "description": "描边行进（表示选中）"},
               "ttl": {"type": "number", "description": "秒，默认 8"}, "key": {"type": "string", "description": "同 key 会替换旧的框"}},
              ["target"], lane="free", kind="show")
    async def show_frame(ctx: ToolContext, a: dict):
        r = await _call(ctx, "show.frame", **a)
        return {"ok": True, "key": r.get("key")}

    for name, method, desc in [
        ("show_point", "show.point", "用像素箭头指向目标。"),
        ("show_underline", "show.underline", "在目标下方画一行像素下划线（强调一段文字）。"),
        ("show_scan", "show.scan", "在目标上扫过一道扫描线（表示正在读取）。"),
        ("show_outline", "show.outline", "沿目标周边画行进的像素描边。"),
    ]:
        def make(method=method):
            async def h(ctx: ToolContext, a: dict):
                await _call(ctx, method, **a)
                return {"ok": True}
            return h
        reg.tool(name, desc, {"target": TARGET, "hue": HUE, "ttl": {"type": "number"}, "key": {"type": "string"}},
                 ["target"], lane="free", kind="show")(make())

    @reg.tool("show_glyph", "用灵砂拼出短字形（≤4 个字符，支持 A-Z 0-9 ✓ ✕ ! ? → ←），放在目标旁或指定点。",
              {"text": {"type": "string"}, "target": TARGET, "at": {"type": "array", "items": {"type": "number"}}, "hue": HUE},
              ["text"], lane="free", kind="show")
    async def show_glyph(ctx: ToolContext, a: dict):
        await _call(ctx, "show.glyph", **a)
        return {"ok": True}

    @reg.tool("show_keycap", "在指针旁显示快捷键键帽（教用户快捷键时用），如 cmd+shift+t。",
              {"combo": {"type": "string"}}, ["combo"], lane="free", kind="show")
    async def show_keycap(ctx: ToolContext, a: dict):
        await _call(ctx, "show.keycap", combo=a["combo"])
        return {"ok": True}

    @reg.tool("show_clear", "清除灵砂标记；给 key 只清那一个。", {"key": {"type": "string"}}, lane="free", kind="show")
    async def show_clear(ctx: ToolContext, a: dict):
        await _call(ctx, "show.clear", key=a.get("key"))
        return {"ok": True}

    # ------------------------------------------------------------------ act
    async def act(ctx: ToolContext, method: str, **p: Any) -> dict:
        if settings.get("behavior.confirm_all") and not ctx.task.acts_confirmed:
            raise ToolError("needs_confirmation",
                            "用户设置了“动手前都先确认”：先用 ask_user（risk='L1'）一句话说明打算怎么做，用户同意后再操作。")
        ctx.task.status = "running"
        lane = getattr(ctx.conductor, 'skydive', None)
        if lane and lane.native:
            if lane.dry_run:
                raise ToolError('dry_run', '未执行操作。')
            try:
                if getattr(ctx.task, 'background_opened', False) and method != 'act.open':
                    raise ToolError('not_verified', '后台打开未切换前台，不能把后续操作发送到当前窗口。')
                if method == 'act.open':
                    if getattr(ctx.task, 'exploring', False):
                        from ..skydive.explore import open_app
                        return await open_app(ctx, p)
                    result = await lane.checked_native(method, p)
                    ctx.task.background_opened = True
                    return result
                if getattr(ctx.task, 'exploring', False):
                    if method in ('act.click', 'act.scroll', 'act.move'):
                        from ..skydive.targeting import normalize_screenshot_point
                        await normalize_screenshot_point(ctx, p)
                    from ..skydive.explore import desktop_step
                    if (method == 'act.press' and '后台' not in ctx.task.text and
                            re.search(r'点击|点一下|单击|鼠标|\bclick\b', ctx.task.text, re.I)):
                        # The user explicitly asked for a mouse click. Use Hands even
                        # when the model selected an AX element handle, while keeping
                        # the handle as the target for exact hit validation.
                        method, p = 'act.click', {'target': p['target']}
                    result = await desktop_step(ctx, method, p)
                    if result is not None:
                        return result
                if method == 'act.click' and (p.get('target') or {}).get('point'):
                    hit = await ctx.bridge.call('see.element_at', point=p['target']['point'])
                    if L2_LABEL.search(str(hit.get('label') or '')):
                        await require_l2(ctx, '点击此控件')
                return await lane.checked_native(method, p)
            except BridgeError as e:
                # Only native.dispatch knows whether a stale target prevented dispatch.
                # A later read (e.g. after opening a document) can also return stale.
                raise ToolError(e.code, e.message) from e
            except ValueError as e:
                raise ToolError('not_verified', str(e)) from e
        return await _call(ctx, method, **p)

    @reg.tool("act_click", "点击目标（会先显示幽灵手并留出可叫停的提前量）。元素按钮优先用 act_press。",
              {"target": TARGET, "button": {"type": "string", "enum": ["left", "right"]}, "count": {"type": "integer", "description": "2 = 双击"},
               "modifiers": {"type": "array", "items": {"type": "string"}, "description": "如 [\"cmd\"]"},
               "at": {"type": "array", "items": {"type": "number"}, "description": "目标内的精确点（可选）"}},
              ["target"], risk="L1", kind="act")
    async def act_click(ctx: ToolContext, a: dict):
        label = await _label_of(ctx, a["target"])
        if label and L2_LABEL.search(label):
            await require_l2(ctx, f"点击「{label}」")
        return await act(ctx, "act.click", **a)

    @reg.tool("act_press", "按下按钮/菜单项等元素（AX 动作，不移动用户光标，最可靠）。target 必须是 {\"el\": ...}。",
              {"target": TARGET}, ["target"], risk="L1", kind="act")
    async def act_press(ctx: ToolContext, a: dict):
        label = await _label_of(ctx, a["target"])
        if label and L2_LABEL.search(label):
            await require_l2(ctx, f"按下「{label}」")
        return await act(ctx, "act.press", **a)

    @reg.tool("act_move", "把指针移到目标上。", {"target": TARGET}, ["target"], risk="L1", kind="act")
    async def act_move(ctx: ToolContext, a: dict):
        return await act(ctx, "act.move", **a)

    @reg.tool("act_hover", "把指针移到目标上并停留（触发悬停菜单/提示）。", {"target": TARGET, "dwell_ms": {"type": "integer"}},
              ["target"], risk="L1", kind="act")
    async def act_hover(ctx: ToolContext, a: dict):
        return await act(ctx, "act.hover", **a)

    @reg.tool("act_drag", "从一个目标拖到另一个目标。", {"from": TARGET, "to": TARGET, "modifiers": {"type": "array", "items": {"type": "string"}}},
              ["from", "to"], risk="L1", kind="act")
    async def act_drag(ctx: ToolContext, a: dict):
        return await act(ctx, "act.drag", **a)

    @reg.tool("act_scroll", "在目标处滚动。dy<0 向下，dy>0 向上（像素）。", {"target": TARGET, "dx": {"type": "number"}, "dy": {"type": "number"}},
              ["target"], risk="L1", kind="act")
    async def act_scroll(ctx: ToolContext, a: dict):
        return await act(ctx, "act.scroll", **a)

    @reg.tool("act_type", "输入文字（支持中文）。给 target 会先聚焦它。长文本自动走粘贴并恢复剪贴板。永远不会在密码框输入。",
              {"text": {"type": "string"}, "target": TARGET}, ["text"], risk="L1", kind="act")
    async def act_type(ctx: ToolContext, a: dict):
        return await act(ctx, "act.type", **a)

    @reg.tool("act_key", "按键或组合键，如 return、esc、cmd+n、cmd+shift+t、down。", {"combo": {"type": "string"}, "repeat": {"type": "integer"}, "target": TARGET},
              ["combo"], risk="L1", kind="act")
    async def act_key(ctx: ToolContext, a: dict):
        combo = a["combo"].lower().replace(" ", "")
        confirm = combo in L2_COMBOS
        if getattr(ctx.conductor, 'skydive', None):
            # A shortcut routed from FastLane to the Brain must not lose its L2 floor.
            from ..skydive import gate
            from ..skydive._freefall.act.keys import parse_combo
            keys = frozenset(parse_combo(combo) or ())
            confirm |= keys in gate.CLOSE_COMBOS + gate.CONFIRM_COMBOS + gate.SEND_COMBOS + gate.RETURN_CHORDS
            if keys & gate.FOCUS_KEYS and not confirm:
                front = await _call(ctx, 'see.frontmost')
                confirm = bool(gate.RISKY_NAME.search(str((front.get('focused') or {}).get('label') or '')))
        if confirm:
            await require_l2(ctx, f"按下 {a['combo']}")
        return await act(ctx, "act.key", **a)

    @reg.tool("act_set_value", "直接设置输入框的值（AX，最快且不动光标）；不支持时自动改为输入。target 必须是元素。",
              {"target": TARGET, "text": {"type": "string"}}, ["target", "text"], risk="L1", kind="act")
    async def act_set_value(ctx: ToolContext, a: dict):
        return await act(ctx, "act.set_value", **a)

    @reg.tool("act_window_focus", "激活并前置一个窗口。", {"win": {"type": "integer"}}, ["win"], risk="L1", kind="act")
    async def act_window_focus(ctx: ToolContext, a: dict):
        return await act(ctx, "act.window_focus", **a)

    @reg.tool("act_window_frame", "移动/缩放窗口（先画出目标虚框，再平滑滑过去）。用 layout 或 frame 二选一。",
              {"win": {"type": "integer"},
               "layout": {"type": "string", "enum": ["left", "right", "top", "bottom", "top-left", "top-right", "bottom-left", "bottom-right",
                                                     "left-third", "center-third", "right-third", "left-two-thirds", "right-two-thirds", "maximize", "center"]},
               "frame": {"type": "array", "items": {"type": "number"}, "description": "[x,y,w,h] 屏幕点"}},
              ["win"], risk="L1", kind="act")
    async def act_window_frame(ctx: ToolContext, a: dict):
        return await act(ctx, "act.window_frame", **a)

    @reg.tool("act_window_tile", "把多个窗口排布好（2 个默认左右分屏，3 个三等分，4 个四宫格）。",
              {"wins": {"type": "array", "items": {"type": "integer"}}, "layout": {"type": "string", "enum": ["columns", "rows", "grid"]},
               "layouts": {"type": "array", "items": {"type": "string"}, "description": "逐个指定，如 [\"left-two-thirds\",\"right-third\"]"}},
              ["wins"], risk="L1", kind="act")
    async def act_window_tile(ctx: ToolContext, a: dict):
        return await act(ctx, "act.window_tile", **a)

    @reg.tool("act_window_min", "最小化（on=false 还原）窗口。", {"win": {"type": "integer"}, "on": {"type": "boolean"}}, ["win"], risk="L1", kind="act")
    async def act_window_min(ctx: ToolContext, a: dict):
        return await act(ctx, "act.window_min", **a)

    @reg.tool("act_window_fullscreen", "进入/退出全屏。", {"win": {"type": "integer"}, "on": {"type": "boolean"}}, ["win"], risk="L1", kind="act")
    async def act_window_fullscreen(ctx: ToolContext, a: dict):
        return await act(ctx, "act.window_fullscreen", **a)

    @reg.tool("act_window_close", "关闭窗口（有未保存内容时应用会自己询问）。", {"win": {"type": "integer"}}, ["win"], risk="L1", kind="act")
    async def act_window_close(ctx: ToolContext, a: dict):
        return await act(ctx, "act.window_close", **a)

    @reg.tool("act_open", "打开应用（app，支持中文名如“备忘录”）、网址（url）或文件（path）。打开应用后会返回它的窗口。",
              {"app": {"type": "string"}, "url": {"type": "string"}, "path": {"type": "string"}}, risk="L1", kind="act")
    async def act_open(ctx: ToolContext, a: dict):
        return await act(ctx, "act.open", **a)

    @reg.tool("act_undo", "撤回最近的 n 个可逆操作（窗口位置、输入框原值等）；没有记录时发送 ⌘Z。", {"n": {"type": "integer"}}, risk="L1", kind="act")
    async def act_undo(ctx: ToolContext, a: dict):
        return await act(ctx, "act.undo", **a)

    # ------------------------------------------------------------------ ui
    @reg.tool("ui_card", "创建或整体更新一张卡片 / 桌面小控件 / 全屏动效（GenieUI DSL）。返回 id。kind=widget 是无边框小控件，"
              "kind=fullscreen 是全屏透明画布（配合 canvas fill 写动效）；style 可改背景、边框、圆角、尺寸、颜色；"
              "交互卡片写 chips:false 并用 input / checklist / actions，用户点按后事件会作为新消息回来（带卡片 spec）；"
              "dock 控制去留：tuck（默认，展示 tuck_after 秒后收进屏幕边缘，悬停弹出）、stay（常驻）、discard（倒计时后销毁）。",
              {"card": {"type": "object", "description": "{kind, title, sigil, tone, style, position, interactive, chips, dock, tuck_after, ttl, blocks:[...], source:[...]}，规范见系统提示"},
               "id": {"type": "string", "description": "更新已有卡片时给 id"},
               "anchor": {**TARGET, "description": "卡片出现在谁旁边（可选）"}},
              ["card"], lane="serial", kind="ui")
    async def ui_card(ctx: ToolContext, a: dict):
        anchor = a.get("anchor") or ctx.conductor.default_anchor(ctx.task)
        r = await _call(ctx, "ui.card", card=a["card"], id=a.get("id"), anchor=anchor)
        if r.get("id") and r["id"] not in ctx.task.cards:
            ctx.task.cards.append(r["id"])
        return {"id": r.get("id")}

    @reg.tool("ui_card_patch", "增量更新卡片：ops 为 [{op: append|insert|replace|set|remove|title|status, at?, block?, props?, value?}]。",
              {"id": {"type": "string"}, "ops": {"type": "array", "items": {"type": "object"}}}, ["id", "ops"], lane="free", kind="ui")
    async def ui_card_patch(ctx: ToolContext, a: dict):
        await _call(ctx, "ui.card_patch", id=a["id"], ops=a["ops"])
        return {"ok": True}

    @reg.tool("ui_card_status", "检查一张卡片：在不在屏幕上（展开 / 收在边上 / 在集合里）、大小、卡片里的报错、本机请求和数据源（sources）通不通。"
              "做了会自己更新的卡片（canvas、sources、服务）以后查一次；有问题就改 spec 再用同一个 id 发。",
              {"id": {"type": "string"}}, ["id"], lane="free", kind="ui")
    async def ui_card_status(ctx: ToolContext, a: dict):
        from ..connectors import hub
        st = await hub().card_health(str(a["id"]))
        st.pop("snapshot", None)
        return st

    @reg.tool("card_service", "卡片的后端服务：Genie 在这台 Mac 上托管运行（崩了自动重启，有卡片用时运行，没卡片用一会儿就停）。"
              "action：create / update（name、title、files {相对路径: 内容}、cmd 如 python3 server.py、health 如 /health、env）· status · logs · restart · stop · delete · list。"
              "服务要监听环境变量 PORT（HOST=127.0.0.1）；Python 用标准库 http.server 最省事。第一次运行（以及改了代码以后）用户要在桌面上点允许。"
              "卡片里用 svc://名字/路径 访问它（sources 的 url、canvas 的 fetch、图片），并在卡片 spec 里写 services: [名字]。",
              {"action": {"type": "string", "enum": ["create", "update", "status", "logs", "restart", "stop", "delete", "list"]},
               "name": {"type": "string"}, "title": {"type": "string"}, "files": {"type": "object"}, "cmd": {"type": "string"},
               "health": {"type": "string"}, "env": {"type": "object"}, "lines": {"type": "integer"}},
              ["action"], lane="serial", kind="act")
    async def card_service(ctx: ToolContext, a: dict):
        from .. import services
        try:
            return await services.handle(str(a.get("action") or "status"), a, who="Genie", owner="brain")
        except services.ServiceError as e:
            raise ToolError("invalid", str(e)) from None

    @reg.tool("ui_card_close", "关闭卡片（碎成灵砂回到边缘）。", {"id": {"type": "string"}}, ["id"], lane="free", kind="ui")
    async def ui_card_close(ctx: ToolContext, a: dict):
        await _call(ctx, "ui.card_close", id=a["id"])
        return {"ok": True}

    @reg.tool("ui_cards_close_all", "关掉屏幕上所有的卡片——包括连接器（Claude Code、CI…）发来的通知卡片、收在屏幕边上的卡片。"
              "用户说“把卡片都关了 / 清一下屏幕”时用。keep 里的 id 留着不关。",
              {"keep": {"type": "array", "items": {"type": "string"}}}, lane="free", kind="ui")
    async def ui_cards_close_all(ctx: ToolContext, a: dict):
        try:
            shown = (await ctx.bridge.call("ui.cards")).get("cards") or []
        except BridgeError:
            shown = []
        keep = [str(k) for k in (a.get("keep") or [])]
        await _call(ctx, "ui.card_close", keep=keep)
        n = sum(1 for c in shown if c["id"] not in keep)
        return {"ok": True, "closed": n}

    @reg.tool("quiet", "让 Genie 安静一会儿：可以不 听（麦克风 / 语音对话）、不 说（不出声）、不 看 屏幕、不 操作电脑，任选组合。"
              "seconds 秒后自动恢复（最少 10 秒）；seconds=0 表示一直保持，只有用户自己能把它们重新打开（悬停光球点图标、菜单或设置）。"
              "四项全开且 seconds=0 就是静默模式。",
              {"hear": {"type": "boolean", "description": "不再听用户说话"},
               "speak": {"type": "boolean", "description": "不再出声（字幕照常显示）"},
               "see": {"type": "boolean", "description": "不再看屏幕"},
               "act": {"type": "boolean", "description": "不再操作电脑"},
               "seconds": {"type": "integer", "description": "持续秒数 10–86400；0 = 直到用户手动恢复；不写默认 300"},
               "silent": {"type": "boolean", "description": "静默模式：四项全关且一直保持"}},
              kind="ui")
    async def quiet(ctx: ToolContext, a: dict):
        names = [s for s in ("hear", "speak", "see", "act") if a.get(s)]
        seconds = float(a.get("seconds") if a.get("seconds") is not None else 300)
        if a.get("silent"):
            names, seconds = ["hear", "speak", "see", "act"], 0
        if not names:
            return {"ok": False, "error": "先说要静默哪些：hear / speak / see / act"}
        seconds = 0 if seconds <= 0 else max(10, min(seconds, 86400))
        r = await _call(ctx, "sys.senses", mute=names, seconds=seconds)
        return {"muted": names, "seconds": seconds, **r}
