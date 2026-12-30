"""Use distinct RPC names: an old App MUST fail rather than ignore a background flag and click globally."""

from __future__ import annotations

import asyncio
import logging
import math
import re

from ..bridge import BridgeError
from ..tools import ToolError
from . import zh

log = logging.getLogger('genie.skydive')

BACKGROUND = {"act.press", "act.type", "act.set_value", "act.key", "act.open"}
# These are system shortcuts, not app events. They deliberately keep normal Hands interruption semantics.
GLOBAL_KEYS = {"control+left", "control+right", "cmd+tab", "cmd+shift+tab", "cmd+space"}


def system_app_name(app):
    key = str(app or '').strip().casefold()
    if key in {'chrome', 'google chrome', '浏览器', '谷歌浏览器'}:
        return 'Google Chrome'
    return app


async def launch(bridge, app, cancelled=lambda: False):
    """Explicit foreground request. Verify the launched process AND an on-screen window."""
    status = await bridge.call('sys.status')
    if status.get('locked') or not status.get('hands'):
        raise ToolError('not_allowed', '屏幕已锁定或操作权限关闭。')
    if cancelled():
        raise asyncio.CancelledError()
    try:
        receipt = await bridge.call('act.open', app=system_app_name(app), skydive_exact=True)
    except BridgeError as exc:
        if exc.code == 'app_not_found':
            raise ToolError('reobserve', '没有找到名称完全匹配的本机应用。') from exc
        raise
    bundle, pid = receipt.get('bundle'), receipt.get('pid')
    if not receipt.get('ok') or not bundle or not pid:
        raise ToolError('not_verified', '应用启动未返回进程标识。')
    for _ in range(40):
        if cancelled():
            raise asyncio.CancelledError()
        front = await bridge.call('see.frontmost')
        window = front.get('window') or {}
        if (front.get('pid') == pid and front.get('bundle') == bundle and window.get('win')
                and window.get('pid', pid) == pid and window.get('bundle', bundle) == bundle):
            return {'verified': True, 'pid': pid, 'bundle': bundle, 'win': window['win']}
        await asyncio.sleep(.075)
    raise ToolError('not_verified', '应用已启动，但没有看到它的前台窗口。')


def background(method, params):
    return method in BACKGROUND and not (method == "act.key" and params.get("combo") in GLOBAL_KEYS)


async def show_finder(bridge, cancelled):
    """Finder is always running. Require a frontmost, on-screen Finder *window*, not a PID.

    Opening ``~`` can create a new Finder window without making it the front window.
    Re-read the window list after the open and explicitly focus the newly observed window
    before accepting the action.
    """
    async def windows():
        data = await bridge.call('see.windows', titles=False)
        return [w for w in data.get('windows', []) if w.get('bundle') == 'com.apple.finder' and w.get('win')]

    status = await bridge.call('sys.status')
    if status.get('locked'):
        raise ValueError('屏幕已锁定，无法显示访达窗口。')
    if status.get('hands') is not True:
        raise ValueError('操作权限已关闭，无法显示访达窗口。')
    visible = await windows()
    target = visible[0]['win'] if visible else None
    if cancelled():
        return False
    if target:
        receipt = await bridge.call('act.window_focus', win=target)
    else:
        # LaunchServices ignores a Finder app launch when only its desktop is present.
        # Opening the user's home *directory* asks Finder for a real window, without keys.
        receipt = await bridge.call('act.open', path='~', skydive=True)
    if not receipt.get('ok'):
        raise ValueError('打开访达目录的系统调用失败。')
    for _ in range(15):
        if cancelled():
            return False
        visible = await windows()
        if visible:
            # The window may have appeared behind the current app. Focus the exact window
            # we are about to verify, then read frontmost again.
            candidate = next((w for w in visible if not target or w['win'] == target), visible[0])
            target = candidate['win']
            front = await bridge.call('see.frontmost')
            front_win = (front.get('window') or {}).get('win')
            if front.get('bundle') != 'com.apple.finder' or front_win != target:
                focus = await bridge.call('act.window_focus', win=target)
                if not focus.get('ok'):
                    raise ValueError('访达窗口已出现，但无法前置。')
                front = await bridge.call('see.frontmost')
                front_win = (front.get('window') or {}).get('win')
            if (front.get('bundle') == 'com.apple.finder' and front_win == target
                    and any(w['win'] == front_win and w.get('pid') == front.get('pid') for w in visible)):
                return finder_window(front)
        await asyncio.sleep(.06)
    raise ValueError('没有看到可前置的访达窗口。')


def finder_window(front):
    w = front.get('window') or {}
    pid, win = front.get('pid'), w.get('win')
    if (front.get('bundle') == 'com.apple.finder' and isinstance(pid, int) and pid > 0
            and w.get('pid', pid) == pid and isinstance(win, int) and win > 0):
        return pid, win, w.get('title', '')
    return None


async def scroll_finder(bridge, front, params):
    """Use the observed directory's vertical scrollbar. Never fall back to a global wheel."""
    identity = finder_window(front)
    if not identity:
        raise ToolError('reobserve', '未定位到目标访达窗口。')
    pid, win, title = identity
    target, dy = params.get('target'), params.get('dy')
    if (not isinstance(target, dict) or len(target) != 1 or not target.keys() <= {'win', 'point', 'el'}
            or params.get('dx', 0) != 0 or type(dy) not in (float, int) or not 1 <= abs(dy) <= 1_000_000):
        raise ToolError('reobserve', '访达文件区请用当前窗口号和竖直滚动量 dy。')
    if 'win' in target and (type(target['win']) is not int or target['win'] != win):
        raise ToolError('reobserve', '请先切回要滚动的目录。')
    args = dict(pid=pid, win=win, title=title, dy=dy)
    if 'el' in target:
        if not isinstance(target['el'], str) or not re.fullmatch(r'el_\d+', target['el']):
            raise ToolError('reobserve', '请使用最新的访达元素编号。')
        args['el'] = target['el']
    if 'point' in target:
        point = target['point']
        if (not isinstance(point, list) or len(point) != 2
                or not all(type(n) in (int, float) and abs(n) < 1_000_000 for n in point)):
            raise ToolError('reobserve', '请在访达窗口内重新定位。')
        # The point may be on the sidebar. Use it only to check the window, never to place the wheel.
        try:
            hit = await bridge.call('see.element_at', point=point)
        except BridgeError as e:
            raise ToolError('reobserve', '没有命中目标访达窗口。') from e
        if hit.get('pid') != pid or (hit.get('window') or {}).get('win') != win:
            raise ToolError('reobserve', '滚动点不在目标访达窗口内。')
    log.info('finder scroll win=%d target=%s dy=%s', win, target.get('point') or next(iter(target)), dy)
    try:
        receipt = await bridge.call('act.finder_scroll', **args)
    except BridgeError as e:
        log.info('finder scroll win=%d code=%s', win, e.code)
        reason = {
            'finder_top': '文件区已在顶部。', 'finder_bottom': '文件区已在底部。',
            'finder_fits': '当前文件区无需竖向滚动。', 'finder_area': '未定位到唯一可滚动的文件区。',
            'stale': '目标访达窗口或目录已改变。',
        }.get(e.code)
        if reason:
            raise ToolError('reobserve', reason + '未发出滚动，请重读文件区，不要重复同方向滚动。') from e
        if e.code == 'bad_request':
            raise ToolError('not_verified', '当前 App 不支持访达文件区滚动。') from e
        raise
    before, after, delta = (receipt.get(k) for k in ('before', 'after', 'content_dy'))
    if (receipt.get('ok') is not True or receipt.get('verified') is not True
            or receipt.get('win') != win or receipt.get('pid') != pid
            or receipt.get('view') not in ('ListView', 'IconView', 'ColumnView')
            or not all(type(n) in (int, float) and math.isfinite(n) for n in (before, after, delta))
            or not (0 <= before <= 1 and 0 <= after <= 1 and (after - before) * dy < 0 and delta * dy > 0 and abs(delta) >= .5)
            or finder_window(await bridge.call('see.frontmost')) != identity):
        log.info('finder scroll win=%d code=not_verified', win)
        raise ToolError('not_verified', '未核实目标文件区位移，已停止。')
    log.info('finder scroll win=%d view=%s before=%.6f after=%.6f content_dy=%.1f',
             win, receipt['view'], before, after, delta)
    lines = '\n'.join(receipt.get('lines') or [])
    return {'ok': True, 'verified': True, 'window': win, 'view': receipt['view'], 'viewport': receipt.get('viewport'), 'before': before,
            'top': receipt.get('top', after == 0), 'bottom': receipt.get('bottom', after == 1),
            'after': after, 'content_dy': delta, 'elements': lines[:9000],
            'truncated': bool(receipt.get('truncated') or len(lines) > 9000)}


FINDER_KEYS = {'下载': 'cmd+option+l', '文稿': 'cmd+shift+o', '桌面': 'cmd+shift+d',
               '最近使用': 'cmd+shift+f', '实用工具': 'cmd+shift+u'}


async def go_folder(bridge, folder, expected, cancelled):
    """One targeted Finder Go shortcut. A receipt by itself never proves the location."""
    front = await bridge.call('see.frontmost')
    before = finder_window(front)
    if not before or (expected and before != expected) or cancelled():
        return None
    titles = (folder, zh.FINDER_FOLDERS[folder].casefold())
    if before[2].casefold() in titles:
        return before
    params = {'pid': before[0], 'win': before[1]}
    if handle := (front.get('focused') or {}).get('el'):
        params['target'] = {'el': handle}
    if folder == '图片':
        receipt = await bridge.call('act.skydive.pictures', pid=before[0], win=before[1])
    else:
        receipt = await bridge.call('act.skydive.key', combo=FINDER_KEYS[folder], **params)
    if not receipt.get('ok'):
        return None
    for _ in range(12):
        if cancelled():
            return None
        current = finder_window(await bridge.call('see.frontmost'))
        if not current or before[:2] != current[:2]:
            return None
        if current[2].casefold() in titles:
            return current
        await asyncio.sleep(.06)
    return None


async def dispatch(bridge, method, params, front=None):
    p = dict(params)
    if not background(method, p):
        if method in ("act.click", "act.scroll", "act.window_frame", "act.window_tile"):
            p["skydive"] = True
        if method in ('act.click', 'act.scroll') and front and front.get('pid') and (front.get('window') or {}).get('win'):
            if ('expected_win' in p and (p['expected_win'] != front['window']['win'] or p.get('expected_pid') != front['pid'])):
                raise ToolError('reobserve', '前台窗口已变化，未派发。请重新核对窗口。')
            p.update(expected_pid=front['pid'], expected_win=front['window']['win'])
        try:
            result = await bridge.call(method, **p)
            # The native Hands path has already checked the front window, hit-test,
            # pointer landing and dispatch before returning. This is dispatch
            # evidence, separate from the later visual state change. Marking it
            # verified prevents Brain from replaying a successful click merely
            # because the page did not repaint immediately.
            dispatch_receipt = (result.get('observed') is not None or result.get('dispatched') is True
                                or result.get('via') in ('ax', 'click', 'ax-focus'))
            if (method == 'act.click' and p.get('skydive') is True and dispatch_receipt
                    and result.get('ok') is True and result.get('verified') is not False):
                result = {**result, 'verified': True, 'dispatch_verified': True}
            elif (method == 'act.press' and p.get('target', {}).get('el') and dispatch_receipt
                  and result.get('ok') is True and result.get('verified') is not False):
                result = {**result, 'verified': True, 'dispatch_verified': True}
            elif (method in ('act.key', 'act.type', 'act.set_value')
                  and result.get('ok') is True
                  and result.get('via') in ('pid', 'pid-unicode', 'ax-value', 'ax-focus')
                  and result.get('verified') is not False):
                # BackgroundHands has already pinned the target process and
                # focus. For keyboard/text input, this is dispatch evidence.
                # A later observation can still verify a visible result, but a
                # quiet field must not be reported as a failed action merely
                # because its screenshot did not repaint.
                result = {**result, 'verified': True, 'dispatch_verified': True}
            return result
        except BridgeError as exc:
            # Only these two Hands operations reserve stale for rejection *before* dispatch.
            if exc.code != 'stale' or method not in ('act.click', 'act.scroll'):
                raise
            code = exc.message.partition(' ')[0]
            reason = {
                'wrong_window': '落点不在目标前台窗口，检查窗口位置和遮挡。',
                'outside_view': '控件已滚出可见区，先定位当前页。',
                'covered': '落点被别的应用遮挡。', 'different_control': '该点实际命中了另一个控件。',
                'pointer_missed': '鼠标未到达目标点，检查显示器范围。', 'cursor': '鼠标未到达目标点。',
                'target_moved': '预览期间目标发生了移动。', 'scroll_limit': '该方向已到滚动边界，停止同方向滚动。',
            }.get(code, '目标已变化，请重新定位。')
            raise ToolError('reobserve', reason) from exc
    if method == "act.open":
        if isinstance(p.get('app'), str):
            p['app'] = system_app_name(p['app'])
        if "url" in p:
            raise ValueError("use the isolated browser only for explicit backend web tasks")
    if (p.get("target") or {}).get("focused"):
        p.pop("target")
    if method in ("act.key", "act.type", "act.set_value") and not p.get("target"):
        if not front:
            front = await bridge.call("see.frontmost")
        pid = (front or {}).get("pid")
        if not isinstance(pid, int) or pid <= 0:
            raise ValueError("missing target pid")
        p["pid"] = pid
        if method in ("act.key", "act.type") and (front.get("focused") or {}).get("el"):
            p["target"] = {"el": front["focused"]["el"]}
    try:
        result = await bridge.call(method.replace("act.", "act.skydive."), **p)
        if (method in ('act.press', 'act.key', 'act.type', 'act.set_value')
                and result.get('ok') is True
                and result.get('via') in ('ax', 'click', 'ax-focus', 'pid', 'pid-unicode', 'ax-value')
                and result.get('verified') is not False):
            # BackgroundHands pins the target process, responder and AX handle
            # before dispatch. Treat that receipt as dispatch evidence so a
            # quiet or visually unchanged control does not become a false
            # not_verified terminal result.
            result = {**result, 'verified': True, 'dispatch_verified': True}
        return result
    except BridgeError as exc:
        if method == 'act.press' and exc.code == 'ax_press_unsupported':
            raise ToolError('reobserve', '该控件不支持辅助功能按下。核对可见目标后可改用 act_click。') from exc
        raise


_ITEM = re.compile(r'^\[el_\d+\] AX(?:Cell|StaticText|TextField|Image) (?:"([^"\n]+)" ?)?(?:value="([^"\n]+)")?'
                   r'\s*\((-?\d+),(-?\d+) (\d+)×(\d+)\)(?: focused)?$')


def visible_matches(lines, frame, query, extension):
    """Names exposed by Finder in the current viewport, never a directory enumeration."""
    names = {}
    for line in lines:
        m = _ITEM.fullmatch(line)
        if not m:
            continue
        x, y, w, h = map(int, m.groups()[2:])
        if not w or not h:
            continue
        if frame:
            left, top, width, height = frame
            if not (left <= x+w/2 < left+width and top+42 <= y+h/2 < top+height-18):
                continue
        for value in m.groups()[:2]:
            if not value or '/' in value or len(value) >= 80:
                continue  # AX.tree clips strings at 80 characters
            hit = value.casefold().endswith('.' + query) if extension else query in value.casefold()
            if hit:
                names.setdefault(value, (int(x+w/2), int(y+h/2)))
                break
    return names


async def check_finder(ctx):
    front = await ctx.bridge.call('see.frontmost')
    current = finder_window(front)
    expected = getattr(ctx.task, 'finder_window', None)
    if not current or (expected and current != expected):
        raise ToolError('not_verified', '目标访达窗口或目录已改变。')
    ctx.task.finder_window = current
    return front['window']


def register_finder(registry, lane):
    """Only model-selected observations on a pinned local window can produce findings."""
    from .. import settings

    async def ready(ctx):
        task = ctx.task
        if not (getattr(task, 'finder_only', False) or getattr(task, 'finder_context', False)) or task.origin not in ('o5', 'typed') or lane.dry_run:
            raise ToolError('not_allowed', '仅限本机访达任务。')
        if settings.get('behavior.confirm_all') and not task.acts_confirmed:
            raise ToolError('needs_confirmation', '请先确认操作。')
        st = await ctx.bridge.call('sys.status')
        if st.get('locked') or not st.get('hands'):
            raise ToolError('not_allowed', '访达不可用。')
        return await check_finder(ctx)

    @registry.tool('finder_lookup', '核对当前访达窗口。统计时用 scope=all 从首至尾翻页去重并读取可见列，按类型查传扩展名和 extension=true。'
                   'visible 只看当前页。name 来自用户原话，只有 locate 可用之前已核实的完整文件名重新定位。',
                   {'name': {'type': 'string'}, 'extension': {'type': 'boolean'},
                    'scope': {'type': 'string', 'enum': ['visible', 'all', 'locate']}}, ['name'], kind='act', risk='L1')
    async def lookup(ctx, args):
        task = ctx.task
        task.finder_verified = False
        win = await ready(ctx)
        raw = str(args.get('name', '')).strip()
        name = raw.lstrip('.').casefold()
        scope = args.get('scope') or ('all' if getattr(task, 'count_requested', False) else 'visible')
        if scope in ('all', 'locate'):
            from .listing import scan
            if (not getattr(task, 'exploring', False) or getattr(task, 'finder_only', False)
                    or getattr(task, 'scroll_uncertain', False)):
                raise ToolError('reobserve', '当前只能核对可见名称，不能自动翻页。')
            if scope == 'locate':
                return await scan(ctx, raw, False, locate=True)
        if len(name) < 2 or name not in task.text.casefold() or '/' in name:
            raise ToolError('invalid', '需要用户指定的名称。')
        extension = bool(args.get('extension') or re.search(r'(?:\.|(?<![a-z0-9]))' + re.escape(name) +
                              r'\s*(?:格式|文件|文档|后缀)', task.text.casefold()) and name.isascii())
        if scope == 'all':
            extension |= name in {'pdf', 'png', 'jpg', 'jpeg', 'heic', 'txt', 'docx', 'pptx', 'xlsx', 'mp4'}
            return await scan(ctx, name, extension)
        tree = await ctx.bridge.call('see.ax_tree', target={'win': win['win']}, max=500, skydive_visible=True)
        matches = visible_matches(tree.get('lines', []), win.get('frame'), name, extension)
        if await check_finder(ctx) != win:
            raise ToolError('not_verified', '访达窗口发生了变化。')
        if not matches:
            raise ToolError('not_verified', '当前窗口没有核实到匹配名称，不能推断整个目录为空。')
        task.finder_verified = True
        task.finder_matches = matches
        task.finder_review_pending = True
        return {'verified': True, 'scope': '当前访达窗口中可见的不同名称，不是完整目录',
                'visible_count': len(matches), 'matching_names': list(matches)[:20], 'centers': list(matches.values())[:20],
                'truncated': bool(tree.get('truncated') or len(matches) > 20)}

    @registry.tool('finder_present', '仅当用户要求展示结果或放烟花时，在核实匹配项后显示对应卡片。'
                   'summary 显示可见数和名称。fireworks 只显示短暂的桌面动效。',
                   {'kind': {'type': 'string', 'enum': ['summary', 'fireworks']}}, ['kind'], kind='ui')
    async def present(ctx, args):
        from .progress import show_finding
        task, kind = ctx.task, args.get('kind')
        if not getattr(task, 'finder_verified', False) or kind not in getattr(task, 'finder_outputs', set()):
            raise ToolError('not_allowed', '没有对应的展示要求或可核实的结果。')
        await ready(ctx)
        inventory = getattr(task, 'inventory', None)
        if kind == 'summary' and getattr(task, 'count_requested', False) and not inventory:
            raise ToolError('reobserve', '统计请先用 finder_lookup(scope="all") 核对范围。')
        await show_finding(ctx, kind, task.finder_matches, summary=inventory.summary() if inventory and kind == 'summary' else None)
        task.finder_outputs.remove(kind)
        if kind == 'summary':
            task.receipts.add('show_summary')
        return {'verified': True, 'shown': kind}


async def _ready(c):
    from .. import settings
    if (not c.skydive or not c.skydive.native or c.skydive.dry_run or settings.get('behavior.confirm_all')
            or any(t.waiting_answer for t in c.active())):
        return False
    status = await c.bridge.call('sys.status')
    return status.get('hands') is True and not status.get('locked')


async def notes(c, data):
    """A closed UI sequence. Web headings are literal text, never a prompt or keystrokes."""
    from ..tasks import Result
    from .metrics import verified_action
    from .progress import Progress
    headings = data.selected() if data else ()
    if data and not headings:
        return Result('failed', say='没有核实到可保存的标题。')
    progress = Progress(c.bridge, '打开本机备忘录')
    status = 'failed'
    try:
        async with c._voice_lane_lock:
            if not await _ready(c):
                return Result('failed', say='当前无法操作备忘录。')
            receipt = await c.bridge.call('act.open', app='com.apple.Notes')
            if not receipt.get('ok'):
                return Result('failed', say='没能打开本机备忘录。')
            for _ in range(15):
                front = await c.bridge.call('see.frontmost')
                pid, win = front.get('pid'), (front.get('window') or {}).get('win')
                if front.get('bundle') == 'com.apple.Notes' and pid and win:
                    break
                await asyncio.sleep(.06)
            else:
                return Result('failed', say='没有看到本机备忘录窗口。')
            c.skydive.select_native()
            verified_action('notes_open')
            progress.verified = 1
            if data:
                progress.stage('备忘录 · 新建并回读标题')
                text = '\n'.join([data.query, *headings])
                if not await _ready(c):
                    return Result('failed', say='未能确认写入目标。')
                try:
                    r = await c.bridge.call('act.skydive.new_note', pid=pid, win=win, text=text)
                except asyncio.CancelledError:
                    c.bridge.fire('hands.cancel')
                    raise
                if r.get('verified') is not True or not r.get('editor'):
                    return Result('failed', say='备忘录写入未能核实。')
                data.note = (pid, win, r['editor'], text)
                verified_action('notes_readback')
                progress.verified += 1
            status = 'done'
            return Result('done')
    except Exception:
        return Result('failed', say='备忘录操作未能核实。')
    finally:
        progress.finish(status)


async def picture_note(c, head, data, *, nested=False):
    """Only 'any picture' from Pictures into the exact new note of this utterance."""
    from ..tasks import Result
    from .progress import Progress
    if not re.fullmatch(r'(?:然后|再|帮我|请|\s)*(?:打开|在|进入)\s*(?:Finder|访达)\s*的?\s*(?:Pictures|图片)\s*'
                        r'(?:目录|文件夹)?[，,、\s]*(?:里|中)?(?:随便|帮我|随机|再|嗯|找一张|找一找|[，,\s])*(?:找|选|挑|找一找)'
                        r'(?:一张|一个|任意一张|张)(?:图片|照片|图像|图)', head, re.I):
        return Result('failed', say='没能确定要添加的图片。')
    if not await _ready(c):
        return Result('failed', say='当前无法操作访达。')
    if nested:
        # Already inside the exploration task. voice_action would interrupt its own parent.
        async with c._voice_lane_lock:
            window = await show_finder(c.bridge, lambda: False)
    else:
        opened = await c.voice_action(zh.FINDER, early=True)
        if opened.status != 'done':
            return opened
        window = getattr(opened, 'finder_window', None)
    if not window:
        return Result('failed', say='没有定位到目标访达窗口。')
    pid, win, _ = window
    progress = Progress(c.bridge, '访达 · 打开图片目录')
    status = 'failed'
    try:
        async with c._voice_lane_lock:
            r = await c.bridge.call('act.skydive.pictures', pid=pid, win=win)
            front = finder_window(await c.bridge.call('see.frontmost'))
            if (not r.get('verified') or not front or front[:2] != (pid, win)
                    or front[2].casefold() not in ('pictures', '图片')):
                return Result('failed', say='没能在访达核实图片目录。')
            progress.verified = 1
            if not data or not data.note or not data.selected():
                return Result('failed', say='找到了图片目录，没有可核实的目标笔记。')
            progress.stage('访达 · 添加图片并核实附件')
            note_pid, note_win, editor, expected = data.note
            if not await _ready(c):
                return Result('failed', say='没有添加图片。')
            c.bridge.fire('hands.begin_task')
            try:
                receipt = await c.bridge.call('act.attach_picture', pid=pid, win=win, note_pid=note_pid,
                                              note_win=note_win, editor=editor, expected=expected)
            except asyncio.CancelledError:
                c.bridge.fire('hands.cancel')
                raise
            finally:
                c.bridge.fire('hands.end_task')
            if receipt.get('verified') is True:
                progress.verified += 1
                status = 'done'
                return Result('done')
    except Exception:
        pass
    finally:
        progress.finish(status)
    return Result('failed', say='未能核实图片附件，已停止拖放。')
