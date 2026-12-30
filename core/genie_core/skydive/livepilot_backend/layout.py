"""Evidence for a pair of windows on one macOS visible desktop, in global points."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

# Only an entire layout request may terminate without another model round. In
# particular, do not consume a trailing command or a request for a written report.
_PAIR = re.compile(
    r'(?:请你?|帮我|给我|麻烦你|把|将|在桌面上?)*'
    r'(?P<open>打开)?(?:这|当前的?|其中的?)?(?:两|二|2)(?:个|扇|份|张)?'
    r'(?P<kind>窗口|文档|文件|图片|[a-z][a-z0-9]{0,11})(?:窗口)?[，,]?(?:并且?|然后|再|让它们)?'
    r'(?:左右(?:分屏|平铺|并排|排列|各半)|(?:从)?左边放一个[，,]?右边放一个|一左一右(?:平铺|摆放)?)'
    r'(?:[，,]?(?:各自?|分别)?(?:占满|铺满|填满)(?:整个)?(?:屏幕|桌面))?[。！!]?', re.I)


def pair_goal(goal: str):
    return _PAIR.fullmatch(re.sub(r'\s+', '', goal))


def wants_columns(goal: str) -> bool:
    return bool(re.search(r'左右(?:分屏|平铺|并排|排列|各半)|一左一右|左边放一个[，,]?右边放一个',
                          re.sub(r'\s+', '', goal)))


def rect_text(frame) -> str:
    return '[' + ','.join(f'{v:g}' for v in frame) + ']'


def split_pair(windows: dict, visible_areas: list, ids) -> tuple[int, int] | None:
    """Require two different windows filling opposite halves on the same display."""
    if len(ids) != 2 or len(set(ids)) != 2 or not all(i in windows for i in ids):
        return None
    left, right = sorted(ids, key=lambda i: windows[i]['frame'][0])
    lx, ly, lw, lh = windows[left]['frame']
    rx, ry, rw, rh = windows[right]['frame']
    # Hands.layoutRect insets the work area by 8pt and leaves an 8pt gutter.
    # Compare edges, not the painted page content or the full display height.
    if not -2 <= rx - (lx + lw) <= 16:
        return None
    for x, y, w, h in visible_areas:
        mid = x + w / 2
        errors = (lx - x, ly - y, lx + lw - mid, ly + lh - y - h,
                  rx - mid, ry - y, rx + rw - x - w, ry + rh - y - h)
        if max(map(abs, errors)) <= 16:
            return left, right
    return None


def proved_pair(after, receipts: dict) -> tuple[int, int] | None:
    """Receipts describe candidate targets. Verify against the fresh window list."""
    current = {}
    for win, identity in receipts.items():
        w = after.windows.get(win)
        if w and (w['pid'], w['title']) == identity:
            current[win] = w
    if after.window_id not in current or current[after.window_id]['pid'] != after.pid:
        return None
    return split_pair(current, after.visible_areas, list(current))


def redundant_layout(action: dict, obs, targets: dict) -> bool:
    """Keep a verified split stable across later clauses while both targets still match."""
    if len(targets) != 2 or not (pair := proved_pair(obs, targets)):
        return False
    if action.get('op') == 'window_tile':
        return (action.get('layout') or 'columns') == 'columns' and action.get('wins') == list(pair)
    win = action.get('win', obs.window_id)
    if action.get('op') != 'window_frame' or win not in pair:
        return False
    side = 'left' if pair[0] == win else 'right'
    if action.get('layout'):
        return action['layout'] in (side, side + '-half')
    frame = action.get('frame')
    if not isinstance(frame, (tuple, list)) or len(frame) != 4 or not all(type(n) in (int, float) for n in frame):
        return False
    x, y, w, h = obs.windows[win]['frame']
    # Ignore attempts to stretch a half-window into the Dock or menu bar.
    return (abs(frame[0] - x) <= 16 and abs(frame[2] - w) <= 16 and
            frame[1] <= y + 16 and frame[1] + frame[3] >= y + h - 16)


def pair_completes_task(goal: str, pair, windows: dict, opened_paths: list[str]) -> bool:
    match = pair_goal(goal)
    if not match or not pair:
        return False
    kind = match['kind'].casefold()
    if not match['open']:
        return kind == '窗口'
    # A successful open dispatch alone does not identify the new document. Both
    # distinct names must be present in the windows that were actually arranged.
    def key(s):
        return unicodedata.normalize('NFC', s).casefold()

    paths = {Path(p) for p in opened_paths}
    if len(paths) != 2 or len({key(p.name) for p in paths}) != 2:
        return False
    if kind.isascii() and not all(key(p.suffix) == '.' + kind for p in paths):
        return False
    titles = {key(windows[i]['title']) for i in pair}
    return len(titles) == 2 and (titles == {key(p.name) for p in paths} or titles == {key(p.stem) for p in paths})


# A window resize is not permission to edit the document inside it. Keep this
# independent of app, file type and the planner's proposed fallback action.
_OTHER_WORK = re.compile(
    r'(?<!已)打开|进入|查找|搜索|点击|输入|编辑|保存|导出|下载|复制|粘贴|截图|总结|展示|朗读|播放|关闭|切换|像素|分辨率|裁剪|画布|'
    r'\b(?:open|edit|save|export|click|type|crop|search|close|copy|paste|summari[zs]e)\b', re.I)
_SIDE = re.compile(r'(?:放|移|拖|挪|靠|摆|贴)(?:动)?(?:到|在|至|向)?(?:屏幕|桌面)?(?:的)?([左右])(?:边|侧|半边|半屏|方)')
_HALF = re.compile(r'(?:缩小|缩到|调到|调成|改成|变成|占)(?:为|到|至|成)?(?:屏幕的?)?(?:一半|半屏|50%|二分之一)')


def layout_only(goal: str) -> bool:
    if _OTHER_WORK.search(goal):
        return False
    compact = re.sub(r'\s+', '', goal)
    return bool(wants_columns(compact) or _SIDE.search(compact) or (
        re.search(r'窗口|视窗|\bwindow[s]?\b', goal, re.I) and
        re.search(r'大小|宽|高|缩小|放大|移动|挪|拖|调整|平铺|分屏|半屏|居中|最大化|左右|resize|move|tile|snap', goal, re.I)))


def half_size_followup(task, obs) -> bool:
    """A late size clause may refer to a half already set by this same utterance."""
    work = task.work
    if not work or task.hints or work.correction or not work.request.final or not layout_only(task.goal):
        return False
    original = re.sub(r'\s+', '', work.request.original)
    goal = re.sub(r'\s+', '', task.goal)
    if (not _HALF.search(goal) or re.search(r'再缩|进一步|宽|高|各自|分别|原来|原始|当前的|基础上', original + goal)
            or len(_SIDE.findall(original)) != 1):
        return False
    clause = _SIDE.search(original)
    tail = original[clause.end():]
    # No intervening object or action (e.g. “右边，再把另一个窗口缩小一半”).
    if not re.match(r'[，,、]*(?:并且?|然后|同时)?(?:把|将)?(?:这个|该|它的?)?窗口(?:的?大小)?' + _HALF.pattern, tail):
        return False
    side = clause[1]
    if any(s != side for s in _SIDE.findall(goal)):
        return False
    win = obs.windows.get(obs.window_id)
    if not win or not win['title'] or work.request.last_layout != (obs.window_id, win['pid'], win['title']):
        return False
    if win['pid'] != obs.pid:
        return False
    x, y, w, h = win['frame']
    for ax, ay, aw, ah in obs.visible_areas:
        left = ax if side == '左' else ax + aw / 2
        if max(abs(x-left), abs(x+w-left-aw/2), abs(y-ay), abs(y+h-ay-ah)) <= 16:
            return True
    return False


def side_position_verified(task, side, frame, visible_areas) -> bool:
    """A non-resizable window can satisfy a move, never an explicit size request."""
    if side not in ('left', 'right') or not frame or not task:
        return False
    hints = getattr(task, 'hints', [])
    instruction = hints[-1] if hints else task.goal
    request = getattr(getattr(task, 'work', None), 'request', None)
    if re.search(r'半|满|大小|宽|高|尺寸|缩|放大|分屏|平铺|%|half|fill|resize|tile',
                 task.goal + instruction + getattr(request, 'original', ''), re.I):
        return False
    direction = '左' if side == 'left' else '右'
    if _SIDE.findall(instruction) != [direction] or ('右' if direction == '左' else '左') in instruction:
        return False
    x, y, w, h = frame
    for ax, ay, aw, ah in visible_areas:
        start = ax if side == 'left' else ax + aw / 2
        if start <= x < x+w <= start + aw / 2 and ay <= y < y+h <= ay + ah:
            return True
    return False
