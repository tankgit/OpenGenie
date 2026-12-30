"""Bounded, ordered act sequences in a single, already observed foreground window."""
from __future__ import annotations

import asyncio
import time
from contextvars import ContextVar

from .actions import ActionError, MODS, _parse_combo, combo_parts

MAX_STEPS = 16
MAX_WAIT = 2000
MAX_TOTAL_WAIT = 5000
FIELDS = {
    'key': {'combo'}, 'type': {'text'}, 'select_all': set(),
    'click': {'x', 'y', 'id', 'count'}, 'move': {'x', 'y'},
    'axpress': {'id'}, 'axset': {'id', 'value'},
    'scroll': {'direction', 'amount', 'x', 'y'},
}
# Scoped to the executing coroutine, never accepted from model-supplied arguments.
active_group: ContextVar[tuple | None] = ContextVar('active_ops_group', default=None)


def group_tool(act):
    fields = act['input_schema']['properties']
    step = {k: fields[k] for k in sorted(set.union(*FIELDS.values()))}
    step['combo'] = {'type': 'string', 'description': '单键、shift 组合或编辑快捷键。回车只能放在最后。'}
    step['text'] = {'type': 'string', 'description': '单行文字，不含回车或制表符。'}
    step['op'] = {'type': 'string', 'enum': list(FIELDS)}
    step['wait'] = {'type': 'integer', 'minimum': 0, 'maximum': MAX_WAIT, 'default': 0,
                    'description': '本步完成后额外等待的毫秒数。省略或 0 不另等；末步等待后再观察。'}
    return {'name': 'ops_group',
            'description': '同一窗口内，可一次确定的连续按键、编辑或固定控件操作优先用此工具。按 ops 顺序逐项执行，失败停组。单独一轮调用，组后看结果。',
            'input_schema': {'type': 'object', 'additionalProperties': False, 'required': ['ops'],
                             'properties': {'ops': {'type': 'array', 'minItems': 2, 'maxItems': MAX_STEPS,
                                 'description': f'每项是扁平 act 参数加可选 wait，全组最多等待 {MAX_TOTAL_WAIT} 毫秒。',
                                 'items': {'type': 'object', 'properties': step,
                                           'additionalProperties': False, 'required': ['op']}}}}}


def _combo(value, last):
    if not isinstance(value, str) or len(value) > 48:
        raise ActionError('key 需要 combo')
    # The native synthesizer takes physical keys. A bare '+' is not a modifier separator.
    value = value.strip().lower()
    value = {'+': 'shift+=', 'plus': 'shift+=', '*': 'shift+8'}.get(value, value)
    parts = [p.strip() for p in value.split('+')]
    if not parts[-1] or any(p not in MODS for p in parts[:-1]) or parts[-1] in MODS or parts[-1] == 'plus':
        raise ActionError('每个 key 只能有一个主键')
    try:
        _parse_combo(value)
    except ActionError:
        raise ActionError('未知按键，请用实际键名或修饰键+主键') from None
    keys = combo_parts(value)
    if 'cmd' in keys and (len(keys) != 2 or not keys & {'a', 'c', 'v', 'f', 'l', 'left', 'right', 'up', 'down'}):
        raise ActionError('改变窗口或需单独确认的快捷键不能入组，请单独 act')
    if keys & {'ctrl', 'fn', 'delete', 'backspace', 'forwarddelete'} or parts[-1] in {f'f{i}' for i in range(1, 13)}:
        raise ActionError('此快捷键请单独 act')
    if not last and keys & {'enter', 'return'}:
        raise ActionError('回车提交只能放在末步，之后重新观察')
    return value


def validate_group(payload, obs):
    """Validate *all* steps before executing any. Strip timing from actual act arguments."""
    ops = payload.get('ops') if isinstance(payload, dict) else None
    if not isinstance(ops, list) or set(payload) != {'ops'} or not 2 <= len(ops) <= MAX_STEPS:
        raise ActionError(f'ops_group 需要 ops 数组，含 2–{MAX_STEPS} 个动作')
    steps, total = [], 0
    for i, raw in enumerate(ops, 1):
        op = raw.get('op') if isinstance(raw, dict) else None
        if not isinstance(op, str) or op not in FIELDS or set(raw) - FIELDS[op] - {'op', 'wait'}:
            raise ActionError(f'第 {i} 步操作或参数不支持，请用扁平 act 参数，特殊操作单独 act')
        a = raw.copy()
        wait = a.pop('wait', 0)
        if type(wait) is not int or not 0 <= wait <= MAX_WAIT:
            raise ActionError(f'第 {i} 步 wait 必须是 0–{MAX_WAIT} 的整数毫秒')
        total += wait
        if total > MAX_TOTAL_WAIT:
            raise ActionError(f'全组 wait 总和不得超过 {MAX_TOTAL_WAIT} 毫秒；加载请单独 wait')
        if op == 'key':
            a['combo'] = _combo(a.get('combo'), i == len(ops))
        if op == 'type' and (not isinstance(a.get('text'), str) or not a['text']):
            raise ActionError(f'第 {i} 步 type 需要非空 text')
        if op == 'type' and any(ord(c) < 32 or ord(c) == 127 for c in a['text']):
            raise ActionError(f'第 {i} 步 type 不能包含控制键，请拆成单独步骤')
        if op == 'click' and (type(a.get('count', 1)) is not int or a.get('count', 1) not in (1, 2, 3)):
            raise ActionError(f'第 {i} 步 count 必须为 1、2 或 3')
        if op == 'axset' and not isinstance(a.get('value'), str):
            raise ActionError(f'第 {i} 步 axset 需要 value 字符串')
        if op == 'scroll':
            if i != len(ops) or a.get('direction') not in ('up', 'down', 'left', 'right'):
                raise ActionError('滚动必须带 direction 并放在末步，滚动后重新定位')
            amount = a.get('amount', 400)
            if type(amount) not in (int, float) or not 20 <= amount <= 6000:
                raise ActionError('scroll 的 amount 应在 20–6000 之间')
        if op in ('axpress', 'axset') or 'id' in a:
            eid = a.get('id')
            el = obs.elements.get(eid) if type(eid) is int else None
            if not el or 'x' in a or 'y' in a or (op != 'click' and not el.el) or not el.frame:
                raise ActionError(f'第 {i} 步需要本轮有效的 AX 编号，不能混用坐标')
            if obs.window_frame:
                x, y, w, h = obs.window_frame
                ex, ey, ew, eh = el.frame
                if not (x <= ex + ew/2 < x+w and y <= ey + eh/2 < y+h):
                    raise ActionError(f'第 {i} 步 AX 目标不在当前窗口内')
            if el.role in ('AXCheckBox', 'AXRadioButton', 'AXSwitch', 'AXMenuItem', 'AXLink', 'AXTab'):
                raise ActionError(f'第 {i} 步控件需要单独操作后核对状态')
        elif op in ('move', 'click') or 'x' in a or 'y' in a:
            for k, bound in [('x', obs.screen_w), ('y', obs.screen_h)]:
                n = a.get(k)
                if type(n) not in (int, float) or not 0 <= n < (bound or 10000):
                    raise ActionError(f'第 {i} 步需要有效的 x、y 坐标')
            if obs.window_frame:
                x, y, w, h = obs.window_frame
                if not (x <= a['x'] < x+w and y <= a['y'] < y+h):
                    raise ActionError(f'第 {i} 步坐标不在当前窗口内')
        steps.append((a, wait))
    return steps


async def delay(ms, task, hints):
    """Milliseconds after a completed action, not the planner's adaptive wait operation."""
    deadline = time.monotonic() + ms / 1000
    while not task.cancel_event.is_set() and tuple(task.hints) == hints:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        try:
            await asyncio.wait_for(task.cancel_event.wait(), min(.05, remaining))
        except TimeoutError:
            pass
    return False
