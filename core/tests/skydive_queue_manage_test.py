"""Deterministic coverage for task-queue management: ids/state, pause/resume, delete,
move (插队), edit, and the conductor/front plumbing for the livepilot delegate_task cmds."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.tasks import Result  # noqa: E402
from genie_core.skydive.action_queue import ActionQueue  # noqa: E402


async def until(pred, timeout=1.0):
    import time
    t0 = time.monotonic()
    while not pred():
        if time.monotonic() - t0 > timeout:
            raise AssertionError('timed out waiting for condition')
        await asyncio.sleep(0.005)


def make_run(log, name, result=None, wait=None):
    async def run():
        log.append(name)
        if wait is not None:
            await wait.wait()
        return result or Result('done')
    return run


async def queue_basics() -> None:
    q = ActionQueue(1)
    gate = asyncio.Event()
    log = []
    fa = q.put(make_run(log, 'a', wait=gate), 'o5', 'action', text='打开访达')
    fb = q.put(make_run(log, 'b'), 'o5', 'action', text='进入下载目录')
    await until(lambda: log == ['a'])
    state = q.state()
    assert [e['id'] for e in state] == [1, 2], state
    assert [e['text'] for e in state] == ['打开访达', '进入下载目录'], state
    assert state[0]['status'] == 'running' and state[1]['status'] == 'queued', state
    gate.set()
    await asyncio.gather(fa, fb)
    assert log == ['a', 'b'], log
    assert (await fa).status == 'done' and (await fb).status == 'done'


async def queue_pause_resume() -> None:
    q = ActionQueue(1)
    log = []
    gate = asyncio.Event()
    fa = q.put(make_run(log, 'a', wait=gate), 'o5', 'action', text='第一步')
    fb = q.put(make_run(log, 'b'), 'o5', 'action', text='第二步')
    await until(lambda: log == ['a'])
    state = q.pause()
    await asyncio.sleep(0.01)
    assert log == ['a'], f'pending entry ran while paused: {log}'
    assert not fa.done(), 'a paused entry must stay unresolved'
    state = q.state()
    assert [e['id'] for e in state] == [1, 2], state
    assert state[0]['status'] == 'paused' and state[1]['status'] == 'queued', state
    assert q.paused
    q.resume()
    await until(lambda: log == ['a', 'a'])
    gate.set()
    await until(lambda: len(log) == 3)
    assert log == ['a', 'a', 'b'], f'resume must re-run the interrupted entry first: {log}'
    assert (await fa).status == 'done' and (await fb).status == 'done'


async def queue_delete() -> None:
    q = ActionQueue(1)
    log = []
    gate = asyncio.Event()
    fa = q.put(make_run(log, 'a', wait=gate), 'o5', 'action', text='a')
    fb = q.put(make_run(log, 'b'), 'o5', 'action', text='b')
    fc = q.put(make_run(log, 'c'), 'o5', 'action', text='c')
    await until(lambda: log == ['a'])
    assert q.delete(2), 'delete queued entry'
    assert (await fb).status == 'cancelled', await fb
    assert not q.delete(999)
    assert q.delete(1), 'delete running entry'
    assert (await fa).status == 'cancelled', await fa
    assert (await fc).status == 'done', await fc
    assert log == ['a', 'c'], log
    assert not q.stopped


async def queue_move_and_edit() -> None:
    q = ActionQueue(1)
    log = []
    gate = asyncio.Event()
    fa = q.put(make_run(log, 'a', wait=gate), 'o5', 'action', text='a')
    fb = q.put(make_run(log, 'b'), 'o5', 'action', text='b')
    fc = q.put(make_run(log, 'c'), 'o5', 'action', text='c')
    await until(lambda: log == ['a'])
    assert q.move(3, 'front')
    assert [e['id'] for e in q.state()] == [1, 3, 2], q.state()

    def rebind(text):
        return make_run(log, 'edited:' + text)

    fd = q.put(make_run(log, 'd'), 'o5', 'action', text='旧目标', rebind=rebind)
    assert q.edit(4, '新目标')
    assert q.state()[-1]['text'] == '新目标'
    assert not q.edit(2, 'x'), 'entries without a rebind factory cannot be edited'
    gate.set()
    await asyncio.gather(fa, fb, fc, fd)
    assert log == ['a', 'c', 'b', 'edited:新目标'], log



async def queue_ask_blocks_and_resumes_same_entry() -> None:
    q = ActionQueue(1)
    log = []
    calls = 0
    async def run():
        nonlocal calls
        calls += 1
        log.append(calls)
        if calls == 1:
            return Result('need_input', say='请问要复制到剪贴板吗？')
        return Result('done', say='已继续')
    first = q.put(run, 'o5', 'action', text='保存图片', work=None)
    second = q.put(make_run(log, 'later'), 'o5', 'action', text='后续动作')
    await until(lambda: q.waiting_question)
    assert (await first).status == 'need_input'
    assert q.state()[0]['status'] == 'needs_confirmation'
    assert log == [1], log
    resumed = q.answer('可以，复制到剪贴板')
    assert resumed is not None
    assert (await resumed).status == 'done'
    await until(lambda: log == [1, 2, 'later'])
    assert (await second).status == 'done'
    q.stop()

async def queue_stop_clears() -> None:
    q = ActionQueue(1)
    gate = asyncio.Event()
    log = []
    fa = q.put(make_run(log, 'a', wait=gate), 'o5', 'action', text='a')
    fb = q.put(make_run(log, 'b'), 'o5', 'action', text='b')
    await until(lambda: log == ['a'])
    q.stop()
    assert (await fa).status == 'cancelled' and (await fb).status == 'cancelled'
    assert q.state() == []


async def conductor_queue_methods() -> None:
    from genie_core.conductor import Conductor
    from genie_core.skydive.voice import VoiceTurn

    class FakeFront:
        def __init__(self):
            self._voice_turn = None
            self.bridge = None

    front = FakeFront()
    conductor = Conductor(None, None, None, front)
    turn = VoiceTurn(front)
    front._voice_turn = turn
    gate = asyncio.Event()
    log = []
    fa = turn.queue.put(make_run(log, 'a', wait=gate), 'o5', 'action', text='a')
    fb = turn.queue.put(make_run(log, 'b'), 'o5', 'action', text='b')
    await until(lambda: log == ['a'])
    assert [e['text'] for e in conductor.queue_state()] == ['a', 'b']
    state = conductor.queue_pause()
    assert state[0]['status'] == 'paused', state
    conductor.queue_resume()
    await until(lambda: log == ['a', 'a'])
    gate.set()
    assert (await fa).status == 'done' and (await fb).status == 'done'
    await until(lambda: log == ['a', 'a', 'b'])
    assert log == ['a', 'a', 'b'], log
    turn.queue.stop()


async def front_queue_cmds() -> None:
    from genie_core.conductor import Conductor
    from genie_core.o5.front import O5Front
    from genie_core.skydive.voice import VoiceTurn

    sent = []

    class FakeClient:
        async def send_tool_result(self, call_id, content):
            sent.append((call_id, json.loads(content)))

    class FakeBridge:
        def __init__(self):
            self.handlers = {}

        def on(self, name, fn):
            self.handlers[name] = fn

        def fire(self, *a, **k):
            pass

    front = O5Front(None, FakeBridge())
    conductor = Conductor(None, FakeBridge(), None, front)
    front.conductor = conductor
    turn = VoiceTurn(front)
    front._voice_turn = turn
    front.client = FakeClient()
    gate = asyncio.Event()
    log = []
    f1 = turn.queue.put(make_run(log, 'one', wait=gate), 'o5', 'action', text='打开访达')
    f2 = turn.queue.put(make_run(log, 'two'), 'o5', 'action', text='找 PDF')
    await until(lambda: log == ['one'])
    def tool_call(call_id, args):
        return {'type': 'response.tool_call.done', 'tool_call_id': call_id,
                'call': {'name': 'delegate_task', 'arguments': json.dumps(args)}}

    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'):
        await front._handle(front.client, tool_call('c1', {'cmd': 'pause'}))
        assert sent[-1][1]['cmd'] == 'pause' and sent[-1][1]['ok'], sent[-1]
        assert sent[-1][1]['queue'][0]['status'] == 'paused', sent[-1][1]['queue']
        await front._handle(front.client, tool_call('c2', {'cmd': 'drop', 'id': 2}))
        assert sent[-1][1]['ok'] and [e['id'] for e in sent[-1][1]['queue']] == [1], sent[-1]
        await front._handle(front.client, tool_call('c3', {'cmd': 'resume'}))
        await until(lambda: log == ['one', 'one'])
        gate.set()
        assert (await f1).status == 'done', await f1
        assert (await f2).status == 'cancelled', await f2
    turn.queue.stop()


async def repeated_stop_cannot_wedge_queue() -> None:
    from genie_core.conductor import Conductor
    from genie_core.o5.front import O5Front
    from genie_core.skydive.voice import VoiceTurn

    sent = []

    class FakeClient:
        async def send_tool_result(self, call_id, content):
            sent.append((call_id, json.loads(content)))

    class FakeBridge:
        def on(self, name, fn):
            pass

        def fire(self, *a, **k):
            pass

    front = O5Front(None, FakeBridge())
    conductor = Conductor(None, FakeBridge(), None, front)
    from types import SimpleNamespace
    conductor.skydive = SimpleNamespace(livepilot_engine=object(), busy=False, browser=None, cancel=lambda: None)
    front.conductor = conductor
    turn = VoiceTurn(front)
    front._voice_turn = turn
    front.client = FakeClient()

    # The same lexical guard must act before O5 emits a misclassified tool call.
    repeated = VoiceTurn(front)
    front._voice_turn = repeated
    repeated_gate = asyncio.Event()
    repeated_log = []
    repeated_job = repeated.queue.put(make_run(repeated_log, 'running', wait=repeated_gate),
                                      'o5', 'action', text='旧任务')
    await until(lambda: repeated_log == ['running'])
    await repeated.transcript('停一下停一下', final=True)
    await until(repeated_job.done)
    assert repeated.cancelled and (await repeated_job).status == 'cancelled', \
        'repeated stop phrase must stop LivePilot'
    paused = VoiceTurn(front)
    front._voice_turn = paused
    await paused.transcript('先暂停', final=True)
    assert not paused.cancelled, '先暂停 belongs to queue.pause, not stop_lane'
    front._voice_turn = turn

    gate = asyncio.Event()
    log = []
    old = turn.queue.put(make_run(log, 'old', wait=gate), 'o5', 'action', text='把图放到右边')
    await until(lambda: log == ['old'])

    # ASR may concatenate a repeated stop phrase and O5 can mislabel it as pause.
    turn.transcribed = '停一下停一下'
    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'):
        await front._handle(front.client, {
            'type': 'response.tool_call.done', 'tool_call_id': 'stop-1',
            'call': {'name': 'delegate_task', 'arguments': json.dumps({'cmd': 'pause'})},
        })
    assert sent[-1][1]['cmd'] == 'stop', sent[-1]
    await until(old.done)
    assert (await old).status == 'cancelled'
    assert not turn.queue.paused and turn.queue.state() == []

    # A fresh command must get a fresh queue after the corrected stop.
    turn.begin(speech=True)
    fresh = turn._job(make_run(log, 'new'), 'o5', 'action', text='打开备忘录')
    assert (await asyncio.wait_for(fresh, 0.5)).status == 'done'
    assert log == ['old', 'new'], log
    turn.queue.stop()


async def main() -> None:
    await queue_basics()
    await queue_pause_resume()
    await queue_delete()
    await queue_move_and_edit()
    await queue_stop_clears()
    await queue_ask_blocks_and_resumes_same_entry()
    await conductor_queue_methods()
    await front_queue_cmds()
    await repeated_stop_cannot_wedge_queue()
    print('queue management checks passed')


if __name__ == '__main__':
    asyncio.run(main())
