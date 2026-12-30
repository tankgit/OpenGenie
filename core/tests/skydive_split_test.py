"""Replay a planner attempting to enlarge a correctly tiled pair. No desktop access."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core.skydive.livepilot_backend.bridge_io import BridgeExecutor, BridgeObserver
from genie_core.skydive.livepilot_backend.compat import Task
from genie_core.skydive.livepilot_backend.layout import (half_size_followup, layout_only, pair_completes_task,
                                                       side_position_verified, split_pair)
from genie_core.skydive.work_memory import Dispatch, Request
from genie_core.skydive.livepilot_backend.llm import TurnResult
from genie_core.skydive.livepilot_backend.planner import Planner


AREA = [0, 33, 1512, 859]
GOAL = '在桌面打开两个PDF并左右分屏占满屏幕'
TILE = dict(op='window_tile', wins=[11, 12], layout='columns')
TOO_TALL = dict(op='window_frame', win=11, frame=[0, 33, 756, 915])
OPEN = [[dict(op='open', path='/example/a.pdf')], [dict(op='open', path='/example/b.pdf')]]


class Desktop:
    def __init__(self):
        self.windows = {}
        self.front = 0
        self.calls = []
        self.verified = True
        self.stale = False

    async def call(self, method, **params):
        if method.startswith('act.'):
            self.calls.append((method, params))
        if method == 'sys.status':
            return dict(locked=False, hands=True, ax=True, displays=[dict(frame=[0, 0, 1512, 982], visible=AREA)])
        if method == 'see.windows':
            return dict(windows=[dict(w) for w in self.windows.values()])
        if method == 'see.ax_elements':
            return dict(windows=[])
        if method == 'see.frontmost':
            return dict(app='Viewer', pid=8, window=dict(self.windows.get(self.front, {})))
        if method == 'act.open':
            if params.get('path'):
                self.front = 11 + len(self.windows)
                self.windows[self.front] = dict(win=self.front, pid=8, app='Viewer',
                                                title=Path(params['path']).name, frame=[90, 100, 600, 580])
            return dict(ok=True)
        if method == 'act.window_tile':
            assert params['expected_windows']['12'] == dict(pid=8, title='b.pdf')
            for i, frame in zip(params['wins'], [[8, 41, 744, 843], [760, 41, 744, 843]]):
                self.windows[i]['frame'] = frame
            if self.stale:
                self.windows[12]['title'] = 'other.pdf'
            return dict(ok=True, verified=self.verified, layouts={'11': 'left', '12': 'right'},
                        windows=list(self.windows.values()))
        if method == 'act.window_frame':
            if params.get('frame') == TOO_TALL['frame']:
                return dict(ok=True, verified=False, note='constrained')
            self.windows[params['win']]['frame'] = params['frame']
            return dict(ok=True, verified=True, frame=params['frame'])
        raise AssertionError(method)


class Model:
    def __init__(self, turns):
        self.turns = iter(turns)
        self.prompts = []

    async def stream_turn(self, system, tools, messages, on_block):
        self.prompts.append(messages[0]['content'][-1]['text'])
        actions = next(self.turns, [dict(op='ask', say='Unexpected model turn')])
        blocks = [dict(input=a, t_done=1, name='act') for a in actions]
        for b in blocks:
            on_block(b)
        return TurnResult(blocks=blocks)


async def replay(goal, actions, *, verified=True, stale=False):
    bridge = Desktop()
    bridge.verified, bridge.stale = verified, stale
    cfg = SimpleNamespace(max_turns=9, screenshot='off', idle_observe=False)
    observer = BridgeObserver(cfg, bridge)
    executor = BridgeExecutor(SimpleNamespace(bridge=bridge), observer=observer)
    model = Model(OPEN + actions)
    planner = Planner(model, observer, executor, Mock(), cfg=cfg,
                      system_path=Path(__file__).resolve().parents[2] / 'prompts/backend_system_livepilot.md')
    result = await planner.run(Task('replay', goal))
    assert 'win=11' in model.prompts[2] and 'win=12' in model.prompts[2]
    assert '[0,33,1512,859]' in model.prompts[2]
    return result, bridge.calls, model.prompts


async def single_window():
    goal = '把图片窗口大小缩小一半'
    request = Request('打开第一张图，然后把这个图片放到屏幕右侧，并且窗口大小缩小一半。', final=True)
    owner = Task('one', '把这个图片放到屏幕右侧', work=Dispatch(request))
    resize = Task('two', goal, work=Dispatch(request))
    assert layout_only(goal) and layout_only(owner.goal) and layout_only('Resize the current window')
    assert not layout_only('打开两个文件然后左右分屏') and not layout_only('编辑图片像素')
    bridge = Desktop()
    await bridge.call('act.open', path='/example/sample.png')
    cfg = SimpleNamespace(max_turns=3, screenshot='off', idle_observe=False)
    observer = BridgeObserver(cfg, bridge)
    executor = BridgeExecutor(SimpleNamespace(bridge=bridge), observer=observer)
    model = Model([[dict(op='window_frame', win=11, frame=[760, 41, 744, 843])], [dict(op='done')]])
    planner = Planner(model, observer, executor, Mock(), cfg=cfg,
                      system_path=Path(__file__).resolve().parents[2] / 'prompts/backend_system_livepilot.md')
    assert (await planner.run(owner)).status == 'done'
    assert (await planner.run(resize)).status == 'done' and resize.actions == 0
    assert len(bridge.calls) == 2 and len(model.prompts) == 2
    obs = await observer.observe()
    assert half_size_followup(resize, obs)
    obs.windows[11]['title'] = 'other.png'
    assert not half_size_followup(resize, obs)
    obs.windows[11]['title'] = 'sample.png'
    request.original = '窗口宽高各缩小一半'
    assert not half_size_followup(resize, obs)
    for op in ('axset', 'axpress', 'drag', 'menu', 'key', 'shell', 'click', 'type'):
        res = await executor.execute(dict(op=op), obs=obs, task=resize)
        assert res.get('layout_blocked') and not getattr(resize, 'ui_action_failed', False), res
    assert len(bridge.calls) == 2
    # An unverified native resize in a mixed task must stop the stream before
    # any adjustment to document content, even when followed by a fake done.
    planner.llm = Model([[TOO_TALL, dict(op='axset', id=1, value='480'), dict(op='done')]])
    result = await planner.run(Task('mixed', '打开图片然后调整窗口大小'))
    assert result.status == 'ask' and len(bridge.calls) == 3
    frame = [760, 41, 230, 408]
    assert side_position_verified(Task('pos', '把窗口放在右边'), 'right', frame, [AREA])
    assert not side_position_verified(Task('size', '窗口放在右边并占满'), 'right', frame, [AREA])
    assert not side_position_verified(Task('pos', '把窗口放在右边'), 'right', [400, 41, 230, 408], [AREA])


async def main():
    await single_window()
    result, calls, prompts = await replay(GOAL, [[TILE, TOO_TALL], [TOO_TALL]])
    assert result.status == 'done' and len(prompts) == 3, (result, calls)
    assert [op for op, _ in calls] == ['act.open', 'act.open', 'act.window_tile'], calls
    frames = [[dict(op='window_frame', win=12, frame=[756, 33, 756, 858])],
              [dict(op='window_frame', win=11, frame=[0, 33, 756, 858])]]
    result, calls, prompts = await replay(GOAL, frames + [[TOO_TALL]])
    assert result.status == 'done' and len(calls) == 4, (result, calls)
    for mode in ({'stale': True}, {'verified': False}):
        result, calls, prompts = await replay(GOAL, [[TILE]], **mode)
        assert result.status == 'ask', (mode, result)
    result, calls, prompts = await replay(GOAL + '，然后打开音乐',
                                          [[TILE], [TOO_TALL], [TILE], [dict(op='open', app='Music')], [dict(op='done')]])
    assert result.status == 'done' and len(calls) == 4 and calls[-1] == ('act.open', {'app': 'Music'}), calls
    assert '已回读左右窗口' in prompts[3] and 'left [8,41,744,843]' in prompts[3]
    for ids in ([11], [11, 11], [11, 13]):
        result, calls, prompts = await replay(GOAL, [[dict(TILE, wins=ids)]])
        assert result.status == 'ask' and len(calls) == 2, calls

    wins = {1: dict(pid=1, title='A.txt', frame=(-1504, 41, 744, 843)),
            2: dict(pid=1, title='B.txt', frame=(-752, 41, 744, 843))}
    areas = [[-1512, 33, 1512, 859], AREA]
    assert split_pair(wins, areas, [2, 1]) == (1, 2)
    assert not split_pair(wins, [AREA], [1, 2])
    assert pair_completes_task('打开两个TXT并左右平铺', (1, 2), wins, ['/A.txt', '/B.txt'])
    assert not pair_completes_task(GOAL, (1, 2), wins, ['/A.txt', '/B.txt'])
    assert not pair_completes_task('两个窗口左右平铺并总结内容', (1, 2), wins, [])
    for bad in ((-1504, 41, 744, 843), (-752, 41, 744, 700), (760, 41, 744, 843)):
        assert not split_pair({**wins, 2: dict(wins[2], frame=bad)}, areas, [1, 2])
    print('split verification, replay and compound task checks passed')


if __name__ == '__main__':
    asyncio.run(main())
