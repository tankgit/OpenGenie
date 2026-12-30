"""Bounded traversal of one pinned, scrollable AX list. Never enumerate the filesystem."""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field

from ..bridge import BridgeError
from ..tools import ToolError

log = logging.getLogger('genie.skydive')
_ROW = re.compile(
    r'^\[(el_\d+)\] (AXCell|AXTextField|AXStaticText|AXImage) '
    r'(?:"([^"\n]+)" ?)?(?:value="([^"\n]+)")?\s*'
    r'\((-?\d+),(-?\d+) (\d+)×(\d+)\)(?: focused)?$'
)


def visible_items(page, query, extension):
    """Only emit current, hit-testable element handles. Cells on one row share metadata."""
    x0, y0, width, height = page['viewport']
    items, cells = {}, {}
    for line in page['lines']:
        if not (m := _ROW.fullmatch(line)):
            continue
        el, role, label, value = m.groups()[:4]
        x, y, w, h = map(int, m.groups()[4:])
        if w <= 0 or h <= 0 or not (x0 <= x + w / 2 < x0 + width and y0 <= y + h / 2 < y0 + height):
            continue
        text = value or label
        if not text or len(text) >= 80 or not text.isprintable():
            continue
        if role == 'AXCell':
            cells.setdefault(y, []).append((x, text))
        if '/' in text or not (text.casefold().endswith('.' + query) if extension else query in text.casefold()):
            continue
        items.setdefault(text, (el, y, role))
    return {
        name: {'el': el, 'columns': [s for _, s in sorted(cells.get(y, [])) if s != name] if role == 'AXCell' else []}
        for name, (el, y, role) in items.items()
    }


def _number(n):
    return type(n) in (int, float) and math.isfinite(n)


@dataclass
class Traversal:
    """Start anywhere, rewind to the first page, then collect only consecutive pages."""

    page: dict = field(default_factory=dict)
    started: bool = False
    complete: bool = False
    truncated: bool = False
    pages: int = 0
    matches: dict = field(default_factory=dict)
    visible: dict = field(default_factory=dict)
    handles: dict = field(default_factory=dict)

    def summary(self):
        scope = '已覆盖列表首尾' if self.complete else '仅核实部分可见范围'
        rows = [f'{scope}，共看到 {len(self.matches)} 个不同的匹配名称。', '文件名及同一行的可见信息']
        for index, (name, columns) in enumerate(self.matches.items()):
            row = '  ·  '.join([name, *columns])
            if sum(map(len, rows)) + len(row) + len(rows) > 2940:
                rows.append(f'还有 {len(self.matches) - index} 条未列出。')
                break
            rows.append(row)
        return '\n'.join(rows)

    def accept(self, page, dy, query, extension):
        old = self.page
        top, travel, rect = page.get('after'), page.get('travel'), page.get('viewport')
        if (
            not _number(top)
            or not 0 <= top <= 1
            or not _number(travel)
            or travel < 0
            or not isinstance(rect, list)
            or len(rect) != 4
            or not all(map(_number, rect))
            or min(rect[2:]) <= 0
            or not isinstance(page.get('lines'), list)
            or not page.get('content')
            or page.get('view') not in ('ListView', 'IconView', 'ColumnView')
        ):
            raise ToolError('reobserve', '列表缺少有效的定位或可见范围，请重新观察。')
        if old:
            delta = page.get('content_dy')
            if (
                any(old.get(k) != page.get(k) for k in ('content', 'travel', 'viewport', 'view'))
                or page.get('before') != old['after']
                or (old['after'] - top) * dy <= 0
                or not _number(delta)
                or delta * dy <= 0
                or not 0.5 <= abs(delta) < rect[3]
                or abs((old['after'] - top) * travel - delta) > 2
            ):
                raise ToolError('reobserve', '列表或滚动位置变化，不能将不同页面拼成完整范围。')
        self.page = {k: page[k] for k in ('content', 'travel', 'viewport', 'view', 'after')}
        self.started |= travel <= 2 or top * travel < 0.5
        current = visible_items(page, query, extension)
        self.visible = {name: item['el'] for name, item in current.items()}
        self.handles.update({el: name for name, el in self.visible.items()})
        if self.started:
            self.pages += 1
            self.truncated |= bool(page.get('truncated')) or any(
                len(s) >= 80 for line in page['lines'] if (m := _ROW.fullmatch(line)) for s in m.groups()[2:4] if s
            )
            for name, item in current.items():
                if name not in self.matches or len(item['columns']) > len(self.matches[name]):
                    self.matches[name] = item['columns']
            self.complete = (travel <= 2 or (1 - top) * travel < 0.5) and not self.truncated
        return current

    def next_args(self):
        p = self.page
        if not p:
            return {'dy': 0, 'snapshot': True}
        return dict(
            dy=(-1 if self.started else 1) * p['viewport'][3] * 0.8,
            content=p['content'],
            travel=p['travel'],
            viewport=p['viewport'],
            position=p['after'],
        )


async def scan(ctx, query, extension, *, locate=False, limit=32):
    from .native import finder_window

    task = ctx.task
    pid, win, title = task.finder_window
    previous = getattr(task, 'inventory', None)
    if locate and (not previous or query not in previous.matches):
        raise ToolError('invalid', '只能重新定位本次列表已观察到的完整名称。')
    state = Traversal()
    for _ in range(limit):
        params = state.next_args()
        try:
            page = await ctx.bridge.call('act.finder_scroll', pid=pid, win=win, title=title, **params)
        except BridgeError as exc:
            if exc.code in ('cancelled', 'interrupted', 'halted'):
                raise ToolError('cancelled', '用户接管，已停止翻页。') from exc
            if exc.code == 'not_verified':
                task.scroll_uncertain = True
                raise ToolError('reobserve', '翻页效果不确定，请只读核对当前页或换路径，不能重发滚动。') from exc
            raise ToolError('reobserve', '无法继续核对列表，先核对窗口和可见条目。') from exc
        if (
            page.get('ok') is not True
            or page.get('verified') is not True
            or page.get('pid') != pid
            or page.get('win') != win
            or finder_window(await ctx.bridge.call('see.frontmost')) != task.finder_window
        ):
            raise ToolError('reobserve', '未核实同一列表，已停止翻页。')
        try:
            current = state.accept(page, params['dy'], query.casefold(), extension)
        except ToolError:
            task.scroll_uncertain = True
            raise
        if locate:
            previous.visible = {name: el for name, el in state.visible.items() if name == query}
            previous.handles.update({el: name for name, el in previous.visible.items()})
        if locate and query in current:
            return {'verified': True, 'name': query, **current[query]}
        if state.started and (page['travel'] <= 2 or (1 - page['after']) * page['travel'] < 0.5):
            break
    if locate:
        raise ToolError('reobserve', '在可核对的范围内没能重新定位该条目，不要使用之前的编号。')
    task.inventory = state
    task.finder_matches = state.matches
    task.finder_verified = task.observed = task.finder_review_pending = True
    log.info('list scan win=%d pages=%d matches=%d complete=%s', win, state.pages, len(state.matches), state.complete)
    return dict(
        verified=True,
        complete=state.complete,
        pages=state.pages,
        count=len(state.matches),
        scope='从首至尾的可见匹配名称，可能有隐藏项目' if state.complete else '仅部分可见范围，不代表总数',
        matches=[
            dict(name=n, columns=state.matches[n], el=state.visible.get(n))
            for n in sorted(state.matches, key=lambda n: n not in state.visible)[:40]
        ],
        omitted=max(0, len(state.matches) - 40),
        hint='仅当前页有 el。缺少 el 时用 finder_lookup(scope="locate", name=完整名称) 定位后再双击。',
    )
