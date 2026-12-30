"""Replay live delegation against a synthetic display. No microphone, desktop or model calls."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core.conductor import Conductor
from genie_core.config import Config
from genie_core.o5.front import O5Front
from genie_core.skydive.lane import FastLane
from genie_core.skydive.livepilot_backend.compat import Task, TaskResult
from genie_core.skydive.livepilot_backend.observe import Observation
from genie_core.skydive.work_memory import Dispatch, Request, WorkMemory, KEEP, TTL, context_text, remember_step
from skydive_split_test import Desktop, Model, OPEN, TILE, TOO_TALL, GOAL

NAMES = ['Amber.pdf', 'Birch.pdf', 'Coral.pdf', 'Dune.pdf']
DATA = [f'{name} {i + 12} MB 2026-12-0{i+1}' for i, name in enumerate(NAMES)]
SUMMARY = '共 4 份。' + '；'.join(DATA)
GOALS = ['打开Finder', '进入Finder下载目录', '在下载目录查找PDF文件', '总结PDF文件的元数据信息', GOAL, '打开QQ音乐']


class Display(Desktop):
    def __init__(self):
        super().__init__()
        self.out = []

    def fire(self, method, **kw):
        self.out.append((method, kw))

    async def call(self, method, **params):
        if method == 'sys.senses':
            return {'speak': False}
        if method == 'ui.choices':
            self.fire(method, **params)
            return {}
        return await super().call(method, **params)


class Session:
    def __init__(self):
        bridge = self.bridge = Display()
        self.front = front = O5Front(None, bridge)
        front.conductor = Conductor(Config(), bridge, None, front)
        lane = front.conductor.skydive = FastLane(bridge, native=True, browser=None, planner=True, record_metrics=False)
        lane.enable_livepilot(Config())
        self.engine = lane.livepilot_engine
        self.engine.planner_cfg.screenshot = 'off'
        self.events = []
        front.client = AsyncMock()
        front.client.send_event.side_effect = lambda text: self.events.append(('event', text))

        async def send(call, payload):
            await asyncio.sleep(0)
            self.events.append((call, json.loads(payload)))

        front.client.send_tool_result.side_effect = send
        self.turn = front._turn()
        self.turn.begin(speech=True)

    async def submit(self, call, text='', cmd='new', **args):
        await self.front._handle(self.front.client, dict(type='response.tool_call.done', tool_call_id=call,
            call=dict(name='delegate_task', arguments=dict(cmd=cmd, task=text, **args))))

    async def wait(self):
        await asyncio.wait_for(asyncio.gather(*self.turn.calls.values()), 3)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    async def close(self):
        self.turn.stop()
        await self.engine.llm.close()

    def records(self):
        return [json.loads(v.split(' ', 1)[1]) for key, v in self.events if key == 'event' and v.startswith('[情境] ')]


async def queue_replay():
    s = Session()
    model = s.engine.planner.llm = Model([[dict(op='done')], [dict(op='done')],
        [dict(op='done', say='找到四个', findings=DATA)], [dict(op='done', say=SUMMARY)],
        *OPEN, [TILE, TOO_TALL], [dict(op='done')]])
    entered, release = asyncio.Event(), asyncio.Event()
    stream = model.stream_turn

    async def slow_first(*args, **kw):
        if not entered.is_set():
            entered.set()
            await release.wait()
        return await stream(*args, **kw)

    model.stream_turn = slow_first
    req = s.turn.request
    for i, text in enumerate(GOALS):
        await s.submit(str(i), text)
    await asyncio.wait_for(entered.wait(), 1)
    assert len(s.events) == 6 and all(v['status'] == 'queued' and v['silent'] for _, v in s.events), s.events
    full = '帮我打开访达，去下载找 PDF，看看有几个，逐项总结属性，再把其中两个放到左右两边，然后开音乐'
    s.turn.begin(speech=True)
    # A late transcription must complete the old group only.
    s.front.asr = AsyncMock()
    s.front.asr.transcribe.return_value = full
    s.front.conductor.add_dialog = lambda *_: None
    await s.front._transcribe(b'', s.turn, s.turn.epoch - 1, req)
    assert s.turn.request.original == '' and req.final
    release.set()
    await s.wait()
    assert len(model.prompts) == 8, (len(model.prompts), s.events)
    assert full in model.prompts[1] and GOALS[-1] in model.prompts[1]
    assert all(x in model.prompts[3] for x in DATA) and SUMMARY in model.prompts[4]
    assert '左右各占可用半屏' in model.prompts[-1]
    assert [m for m, _ in s.bridge.calls] == ['act.open', 'act.open', 'act.window_tile']
    records = s.records()
    assert [r['call_id'] for r in records] == list(map(str, range(6))), records
    assert all(r['silent'] and r['state'] == 'done' and r['group'] == req.group for r in records)
    assert records[2]['findings'] == DATA and records[4]['verified']
    subtitles = [d for k, d in s.bridge.out if k == 'ui.say']
    assert len(subtitles) <= 1
    assert all(d.get('voice') is False and d.get('operation', '').startswith(req.group + ':') for d in subtitles)
    state = [d for k, d in s.bridge.out if k == 'sys.task_state']
    assert len(state) == 12 and all(d['operation'].startswith(req.group + ':') for d in state)
    assert [d.get('outcome') for d in state] == [None, 'done'] * 6
    assert not any(m in ('voice.play', 'voice.text', 'ui.show') for m, _ in s.bridge.out)
    assert all(x in s.engine.memory.recap() for x in NAMES)
    await s.close()


async def amend_and_edit():
    s = Session()
    started, gate = asyncio.Event(), asyncio.Event()
    model = s.engine.planner.llm = Model([[dict(op='open', path='/old'), dict(op='done', say='过时')],
                                           [dict(op='done', say='新结果')], [dict(op='done')]])
    stream = model.stream_turn

    async def delayed(*args, **kw):
        started.set()
        await gate.wait()
        return await stream(*args, **kw)

    model.stream_turn = delayed
    await s.submit('one', '总结这些项目')
    await asyncio.wait_for(started.wait(), 1)
    await s.submit('two', '打开日历')
    await s.submit('three', '打开计算器')
    await s.submit('add', '按日期排序', 'also')
    await s.submit('add', '按日期排序', 'also')
    await s.submit('edit', '打开音乐', 'edit', id=2)
    await s.submit('drop', cmd='drop', id=3)
    assert s.engine.current.hints == ['按日期排序'] and len(s.turn.queue.pending) == 1
    gate.set()
    await s.wait()
    assert not s.bridge.calls and '按日期排序' in model.prompts[1]
    assert '打开音乐' in model.prompts[1] and '打开日历' not in model.prompts[1]
    assert '目标已修改' in model.prompts[2] and '打开计算器' not in model.prompts[2]
    assert [r['goal'] for r in s.records()] == ['总结这些项目', '打开音乐']
    assert [d['text'] for m, d in s.bridge.out if m == 'ui.say'] == ['新结果']
    await s.close()


async def replacement_and_failure():
    s = Session()
    started = asyncio.Event()
    seen = []

    async def run(task):
        seen.append(task.goal)
        if len(seen) == 1:
            started.set()
            await asyncio.Event().wait()
        if len(seen) == 2:
            assert '替换' in task.work.correction
            return TaskResult('failed', detail='未核实目标位置')
        return TaskResult('done')

    s.engine.planner.run = run
    await s.submit('old', '打开日历')
    await asyncio.wait_for(started.wait(), 1)
    await s.submit('tail', '点击日历')
    await s.submit('replace', '打开计算器', 'replace')
    await s.wait()
    assert s.turn.calls['tail'].result().status == 'cancelled'
    assert s.records()[0]['reason'] == '未核实目标位置'
    s.turn.begin(speech=True)
    await s.submit('next', '打开音乐')
    await s.wait()
    assert seen == ['打开日历', '打开计算器', '打开音乐'], seen
    assert [r['state'] for r in s.records()] == ['failed', 'done']
    await s.close()


async def reconnect_and_pause():
    s = Session()
    started = asyncio.Event()

    async def run(task):
        started.set()
        await asyncio.Event().wait()

    s.engine.planner.run = run
    await s.submit('pause', cmd='pause')
    await s.submit('first', '打开访达')
    await s.submit('second', '打开音乐')
    assert s.turn.queue.paused and not started.is_set()
    await s.submit('resume', cmd='resume')
    await asyncio.wait_for(started.wait(), 1)
    s.front.client = AsyncMock()
    s.turn.queue.stop(disconnected=True)
    await s.wait()
    assert not s.records() and not s.front.client.send_event.called
    assert 'interrupted' in s.engine.memory.recap() and '打开音乐' in s.engine.memory.recap()
    assert not s.turn.queue.state()
    await s.close()


async def interrupt_running():
    for command in ('pause', 'drop'):
        s = Session()
        started = asyncio.Event()
        seen = []

        async def run(task):
            seen.append(task.goal)
            if len(seen) == 1:
                started.set()
                await asyncio.Event().wait()
            return TaskResult('done')

        s.engine.planner.run = run
        await s.submit('first', '打开日历')
        await asyncio.wait_for(started.wait(), 1)
        await s.submit('second', '打开音乐')
        if command == 'pause':
            s.front.conductor.queue_pause()
            s.front.conductor.queue_resume()
        else:
            assert s.front.conductor.queue_delete(1)
        await s.wait()
        assert seen == ['打开日历'] * (2 if command == 'pause' else 1) + ['打开音乐'], seen
        assert s.records()[-1]['goal'] == '打开音乐' and not s.turn.queue.stopped
        await s.close()


async def confirmation_and_recap():
    s = Session()
    s.engine.planner.llm = Model([[dict(op='ask', say='请选择目标')], [dict(op='done')]])
    await s.submit('first', '打开目标窗口')
    await s.wait()
    assert s.turn.queue.waiting_question and (await s.turn.calls['first']).status == 'need_input'
    await asyncio.sleep(.01)
    assert [d['prompt'] for k, d in s.bridge.out if k == 'ui.choices'] == ['请选择目标']
    assert not s.bridge.calls
    assert any(k == 'event' and '[待确认]' in v and '请选择目标' in v for k, v in s.events)
    with patch('genie_core.o5.front.journal') as journal, patch.object(s.bridge, 'call', AsyncMock(return_value={})):
        journal.return_value.recap.return_value = '已有对话'
        result = await s.front._catch_up()
        assert '已有对话' in result and '请选择目标' in result and 'task_need_input' in result
    await s.submit('next', '打开音乐', 'replace')
    await s.wait()
    assert not s.turn.queue.waiting_question and not s.turn.question_id
    assert s.records()[-1]['goal'] == '打开音乐' and s.records()[-1]['state'] == 'done'
    await s.close()


async def deferred_report():
    s = Session()
    s.turn.request.update('查找目录中是否有文件，逐项总结展示属性，再打开其中一个', True)
    s.engine.planner.llm = Model([[dict(op='done', say='找到四项')],
                                  [dict(op='done', say='\n'.join(DATA))], [dict(op='done')]])
    await s.submit('lookup', '查找目录中是否有 PDF 文件')
    await s.submit('report', '获取对应文件的元数据')
    await s.submit('end', '打开其中一个')
    await s.wait()
    assert len(s.records()) == 3
    cards = [d for k, d in s.bridge.out if k == 'ui.card']
    assert len(cards) == 1 and cards[0]['card']['transient']
    assert [b['text'] for b in cards[0]['card']['blocks']] == DATA
    s.turn.begin(speech=True)
    assert ('ui.card_close', {'id': cards[0]['id']}) in s.bridge.out
    assert not s.turn.request.pending_report and not s.turn.report_id
    await s.close()


def recovery_and_limits(path, planner):
    m = WorkMemory(path)
    t = Task('one', '查找项目', work=Dispatch(Request('完整原话只在内存中')))
    m.start(t)
    remember_step(t, dict(plan=['查看下一页'], findings=DATA), dict(ok=True, op='scroll'))
    m.checkpoint(t)
    restored = WorkMemory(path)
    assert '查看下一页' in restored.recap() and 'interrupted' in restored.recap()
    assert all(x not in restored.recap() for x in NAMES)
    remember_step(t, {}, dict(ok=False, op='click', error='不可点击'))
    trace = [v for i in range(1, 31) for v in (f'- ({i}) 动作{i}', '  ↳ 界面变化: 已刷新')]
    text = planner.build_messages(t, Observation(), trace, False)[0]['content'][-1]['text']
    assert all(x in text for x in ['查看下一页', '不可点击', '动作7', '动作30', *DATA])
    assert '- (6)' not in text
    m.finish(t, 'done', SUMMARY)
    assert path.stat().st_mode & 0o777 == 0o600 and '完整原话' not in path.read_text()
    m = WorkMemory(path)
    for i, goal in enumerate(['总结PDF文件的元数据信息', '展示刚才的结果', '打开其中第二个']):
        t = Task(str(i), goal, work=Dispatch(Request(goal)))
        m.start(t)
        assert all(x in ''.join(context_text(t)) for x in NAMES)
        m.finish(t, 'done', '已处理')
    t = Task('new', '打开日历', work=Dispatch(Request()))
    m.start(t)
    assert not t.context and 'interrupted' in WorkMemory(path).recap()
    m.finish(t, 'done')
    for item in ['输入私有文本', '粘贴私有文本', '显示密码私有文本']:
        t = Task(item, item, work=Dispatch(Request()))
        m.start(t)
        assert not m.finish(t, 'done', '私有文本')
    t = Task('read', '查看数据', work=Dispatch(Request()))
    m.start(t)
    remember_step(t, {'command': '不可持久化'}, dict(ok=True, op='shell', feedback='私有文本'))
    m.finish(t, 'done', '私有文本')
    assert '私有文本' not in path.read_text()
    with patch('genie_core.skydive.work_memory.time.time', return_value=time.time() + TTL + 1):
        assert not WorkMemory(path).recap()
    for i in range(KEEP + 2):
        t = Task(str(i), '查看刚才的项目', work=Dispatch(Request()))
        m.start(t)
        m.finish(t, 'done', '字' * 5000)
    assert len(m.rows) == KEEP and len(''.join(context_text(t))) < 9000
    m.configure(path, False)
    assert not path.exists() and not m.recap()
    path.write_text('[null,{},42,{"at":123}]')
    assert not WorkMemory(path).recap()


async def main():
    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'), \
            patch('genie_core.settings.cua_mode', return_value='explore'), \
            patch('genie_core.settings.get', return_value=False), \
            patch('genie_core.tools.shell._execute', side_effect=AssertionError('no shell')) as shell:
        await queue_replay()
        await amend_and_edit()
        await replacement_and_failure()
        await reconnect_and_pause()
        await interrupt_running()
        await confirmation_and_recap()
        await deferred_report()
        s = Session()
        with tempfile.TemporaryDirectory() as tmp:
            recovery_and_limits(Path(tmp) / 'recent.json', s.engine.planner)
        await s.close()
        shell.assert_not_called()
    print('LivePilot work memory and queue replay checks passed')


if __name__ == '__main__':
    asyncio.run(main())
