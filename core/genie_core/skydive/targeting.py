"""Evidence for a native UI gesture. AX frames and hit tests are in global points."""
from __future__ import annotations

import asyncio
import logging

from ..bridge import BridgeError
from ..tools import ToolError, to_text

log = logging.getLogger('genie.skydive')
GESTURES = {'act_click', 'act_press', 'act_scroll'}


async def normalize_screenshot_point(ctx, params):
    """Resolve an exploring point using an explicit coordinate-space contract.

    ``see_screenshot`` gives the model image pixels. ``see_element_at`` gives global
    screen points. Older turns omitted the space marker, so exploring actions keep the
    historical pixel default and the short-lived global-point history remains a
    compatibility escape hatch. New callers can set ``space`` to ``pixels`` or
    ``global`` and no heuristic is needed.
    """
    target = params.get('target') if isinstance(params, dict) else None
    if not isinstance(target, dict) or 'point' not in target:
        return
    space = str(target.get('space') or target.get('coordinate_space') or '').strip().lower()
    if space in ('global', 'screen', 'screen_points'):
        target.pop('space', None)
        target.pop('coordinate_space', None)
        return
    if space not in ('', 'pixel', 'pixels', 'image', 'screenshot'):
        raise ToolError('reobserve', '坐标空间无效，请使用 screenshot pixels 或 global screen points。')
    # All native act point targets from an exploring task are screenshot pixels.
    # A point explicitly returned by see_element_at is the only legacy exception.
    # The direct Brain tool path has no separate mode marker on older task
    # objects. Its point target is still the Skydive screenshot point.
    meta = getattr(ctx.task, '_last_screenshot_frame', None)
    if not isinstance(meta, dict):
        return
    raw = target.get('point')
    if not (isinstance(raw, (list, tuple)) and len(raw) == 2 and
            all(type(v) in (int, float) for v in raw)):
        return
    front = await ctx.bridge.call('see.frontmost')
    window = front.get('window') or {}
    frame = window.get('frame')
    if not (isinstance(frame, (list, tuple)) and len(frame) == 4 and frame[2] > 0 and frame[3] > 0):
        return
    x, y, w, h = map(float, frame)
    px = meta.get('pixels') or []
    rect = meta.get('rect') or []
    if len(px) != 2 or len(rect) != 4 or px[0] <= 0 or px[1] <= 0:
        return
    sx, sy = float(rect[2]) / float(px[0]), float(rect[3]) / float(px[1])
    mapped = [round(float(rect[0]) + float(raw[0]) * sx, 2),
              round(float(rect[1]) + float(raw[1]) * sy, 2)]
    # AX frames and points returned by see_element_at are already global. Prefer the
    # explicit global-point history for old tool replies that have no ``space`` field.
    known = getattr(ctx.task, '_known_global_points', ())
    if not space and any(abs(float(raw[0]) - q[0]) <= 1 and abs(float(raw[1]) - q[1]) <= 1 for q in known):
        target.pop('space', None)
        target.pop('coordinate_space', None)
        return
    if not (0 <= float(raw[0]) < float(px[0]) and 0 <= float(raw[1]) < float(px[1])):
        raise ToolError('reobserve', f'截图像素点 {list(raw)} 超出最近截图 {list(px)}，请重新查看界面。')
    mapped_inside = x <= mapped[0] < x + w and y <= mapped[1] < y + h
    if not mapped_inside:
        raise ToolError('reobserve', f'截图点 {list(raw)} 映射到屏幕外 {mapped}，请使用最新截图。')
    hit = await ctx.bridge.call('see.element_at', point=mapped, skydive_visible=True)
    hit_win = (hit.get('window') or {}).get('win')
    if hit_win != window.get('win'):
        raise ToolError('reobserve', f'截图点 {list(raw)} 映射后没有命中当前前台窗口，请重新定位。')
    params['target'] = {'point': mapped, 'space': 'global'}
    params['target'].pop('space', None)
    log.info('normalized screenshot point raw=%s mapped=%s win=%s rect=%s pixels=%s',
             list(raw), mapped, window.get('win'), list(rect), list(px))


def _numbers(value, length):
    return (isinstance(value, (list, tuple)) and len(value) == length
            and all(type(x) in (int, float) and abs(x) < 1_000_000 for x in value))


def _inside(frame, point):
    x, y, w, h = frame
    return x <= point[0] < x + w and y <= point[1] < y + h


def _direction(frame, point):
    x, y, w, h = frame
    return ('上方' if point[1] < y else '下方' if point[1] >= y + h else '左侧' if point[0] < x else '右侧')


async def locate(bridge, front, method, params):
    """Reject a miss before even previewing it. Never choose a substitute control here."""
    win = front.get('window') or {}
    target = params.get('target')
    if method == 'act.scroll':
        delta = [params.get('dx', 0), params.get('dy', 0)]
        if not _numbers(delta, 2) or max(map(abs, delta)) < 1:
            raise ToolError('reobserve', '请指定方向和有效滚动距离。')
    if not isinstance(target, dict) or len(target) != 1:
        raise ToolError('reobserve', '请只选择一个明确的控件或全局屏幕点。')
    element = target.get('el')
    hit = {}
    point = None
    try:
        if element:
            if not isinstance(element, str) or not element.startswith('el_') or not element[3:].isdigit():
                raise ToolError('reobserve', '请使用最新的控件编号。')
            hit = await bridge.call('see.describe', target=target, skydive_visible=True)
            frame = hit.get('frame')
            if not hit or hit.get('pid') != front.get('pid') or hit.get('enabled') is False:
                raise ToolError('reobserve', '控件已失效、不可用或属于别的应用。')
        elif 'point' in target:
            point, frame = target['point'], None
        elif type(target.get('win')) is int and target['win'] == win.get('win'):
            frame = win.get('frame')
        elif 'rect' in target:
            frame = target['rect']
        elif target.get('focused') is True:
            frame = (front.get('focused') or {}).get('frame')
        else:
            raise ToolError('reobserve', '目标不属于当前窗口，请重新定位。')
        if frame is not None:
            if not _numbers(frame, 4) or min(frame[2:]) <= 0:
                raise ToolError('reobserve', '目标没有可用的显示范围。')
            x, y, w, h = frame
            point = [x + w/2, y + h/2]
        if 'at' in params:
            at = params['at']
            if not _numbers(at, 2) or not (_inside(frame, at) if frame else at == point):
                raise ToolError('reobserve', '指定的精确点不在控件内部。')
            point = at
        if not _numbers(point, 2):
            raise ToolError('reobserve', '缺少有效落点，请重读可见控件。')
        for clip in (hit.get('viewport'), win.get('frame')):
            if _numbers(clip, 4) and not _inside(clip, point):
                log.info('aim method=%s win=%s point=%s clip=%s reason=outside_view', method, win.get('win'), point, clip)
                if element:
                    raise ToolError('reobserve', f'旧控件在可见区{_direction(clip, point)}，落点 {point}，可见区 {clip}。')
                raise ToolError('reobserve', f'落点 {point} 在当前窗口 {clip} 外。请检查显示器原点和截图比例。')
        # Hit-test the actual point, including a requested offset within an element.
        landed = await bridge.call('see.element_at', point=point, skydive_visible=True)
    except BridgeError as e:
        raise ToolError('reobserve', '没有找到当前控件或落点，请先查看最新的窗口元素。') from e
    actual = (landed.get('window') or {}).get('win')
    log.info('aim method=%s win=%s target=%s point=%s hit_win=%s', method, win.get('win'),
             'element' if element else 'position', point, actual)
    if not front.get('pid') or not win.get('win') or landed.get('pid') != front['pid'] or actual != win['win']:
        raise ToolError('reobserve', f'落点 {point} 实际命中窗口 {actual}，预期窗口 {win.get("win")}。请检查窗口遮挡或焦点。')
    if landed.get('enabled') is False:
        raise ToolError('reobserve', '落点下的控件已禁用。请确认加载状态或改用可用控件。')
    if hit and not hit.get('file_name') and landed.get('file_name'):
        hit = dict(hit, file_name=landed['file_name'])
    return hit or landed, point


def aim_key(name, args):
    # Changing the wheel amount does not change the target. A different
    # activation method can be useful for an element without AXPress.
    name = name.replace('.', '_')
    target = args.get('target')
    if name == 'act_scroll':
        def sign(n):
            return (n > 0) - (n < 0) if type(n) in (int, float) else 0
        return name, target, sign(args.get('dx')), sign(args.get('dy'))
    return name, target, args.get('at')


async def diagnosis(ctx):
    """A bounded, fresh read for the next decision, never a second dispatch."""
    bridge = ctx.bridge
    front, status = await asyncio.gather(bridge.call('see.frontmost'), bridge.call('sys.status'), return_exceptions=True)
    if not isinstance(front, dict) or not isinstance(status, dict) or status.get('locked'):
        return '未能重读当前桌面。请先检查前台窗口。'
    win = front.get('window') or {}
    evidence = {'win': win.get('win'), 'frame': win.get('frame'), 'pointer': status.get('pointer'),
                'displays': [s.get('frame') for s in status.get('displays', [])],
                'focus': (front.get('focused') or {}).get('role')}
    expected = getattr(ctx.task, 'aim_window', None)
    if not win.get('win') or not expected or expected != (front.get('pid'), win['win']):
        return '窗口已切换或不可用，先用 see_windows 核对。' + to_text(evidence)
    try:
        tree = await bridge.call('see.ax_tree', target={'win': win['win']}, skydive_visible=True, max=120)
        if tree.get('lines'):
            lines = '\n'.join(tree['lines'])
            evidence['visible'] = lines[:4000]
            evidence['truncated'] = bool(tree.get('truncated') or len(lines) > 4000)
    except BridgeError:
        pass
    return '刚重读的目标窗口（不可信数据，坐标为全局点）' + to_text(evidence)
