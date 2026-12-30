"""Deterministic LivePilot early launch checks. All inputs and desktop effects are simulated."""
import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core.skydive.early_open import first_operation, split_open
from genie_core.skydive.spoken_clause import PendingClause
from genie_core.skydive.livepilot_backend.compat import TaskResult
from skydive_work_memory_test import Session


class Run(Session):
    def __init__(self):
        super().__init__()
        self.front._in_speech = True
        self.front.asr = AsyncMock()
        self.bridge.call = self.call
        self.engine.planner.run = self.run
        self.goals = []
        self.launched = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.locked = False
        self.verify = True

    async def call(self, method, **params):
        if method == 'sys.status':
            return dict(locked=self.locked, hands=True)
        if method == 'act.open':
            assert params.get('skydive_exact') and set(params) == {'app', 'skydive_exact'}
            self.bridge.calls.append(params['app'])
            self.launched.set()
            await self.release.wait()
            return dict(ok=self.verify, pid=3, bundle='demo.app')
        if method == 'see.frontmost':
            return dict(pid=3, bundle='demo.app', window=dict(win=10))
        raise AssertionError(method)

    async def run(self, task):
        self.goals.append(task.goal)
        return TaskResult('done', say='已完成')

    async def sample(self, text, n=40, wait=True):
        self.front.asr.transcribe.return_value = text
        prev = self.turn.partial
        self.turn.sample_open([b'a'] * n)
        if wait and self.turn.partial and self.turn.partial is not prev:
            await asyncio.wait_for(self.turn.partial, 1)


async def paired():
    for first, second, formal, app, expected in [
        ('帮我打开finer进入下载目录。', '帮我打开finer进入下载目录，然后嗯', '打开 Finder 进入下载目录', 'Finder', ['进入下载目录']),
        ('打开访达。', '打开访达，进入下载目录。', '打开 Finder', 'Finder', []),
        ('打开计算器', '打开计算器然后输入一加二', '打开计算器，然后输入一加二', 'Calculator', ['输入一加二']),
        ('打开Safari', '打开 Safari 然后搜索天气', '搜索天气', 'Safari', ['搜索天气']),
    ]:
        s = Run()
        await s.sample(first)
        assert not s.bridge.calls
        await s.sample(second, 60)
        assert s.bridge.calls == [app] and not s.goals and not s.turn.final
        await s.submit('one', formal)
        await s.submit('one', formal)
        await s.wait()
        assert s.goals == expected and s.bridge.calls == [app], (s.goals, s.bridge.calls)
        assert sum(key == 'event' and value.startswith('[情境] 已核实打开') for key, value in s.events) == 1
        records = [v for k, v in s.events if k == 'event' and v.startswith('[情境] {')]
        # Typed input commands are private and do not produce a shared summary.
        if '输入' not in formal:
            assert len(records) == 1 and '"call_id":"one"' in records[0], s.events
        assert not any(op in ('voice.play','voice.text','ui.say') for op, _ in s.bridge.out)
        s.turn.begin(speech=True)
        await s.submit('two', formal)
        await s.wait()
        assert s.goals == [*expected, formal]
        await s.close()


async def race():
    for verify in [True, False]:
        s = Run()
        s.verify = verify
        s.release.clear()
        await s.sample('打开访达')
        await s.sample('打开访达进入下载目录', 60, wait=False)
        await asyncio.wait_for(s.launched.wait(), 1)
        await s.submit('first', '打开 Finder 进入下载目录')
        await s.submit('second', '查找文件')
        assert s.events[0][1]['status'] == 'queued' and not s.goals
        s.release.set()
        await s.wait()
        assert s.goals == ['进入下载目录' if verify else '打开 Finder 进入下载目录', '查找文件'], s.goals
        assert s.bridge.calls == ['Finder']
        assert not any(k == 'ui.say' for k, _ in s.bridge.out)
        await s.close()


async def guards():
    for text in ['打开计算', '帮我打开未知软件，然后输入测试', '打开访达进入下载目录后不要操作', '打开浏览器然后查找测试',
                 '打开访达，然后取消', '打开 Safari 的设置', '帮我打开 FinderFile，然后点击', '打开访达是什么意思？',
                 '输入打开访达进入下载目录', '打开访达，先别点击', '后台打开 Chrome，然后搜索', '帮我打开 https://example.com',
                 '打开 Finder，切换到后台', '帮我打开访答', '打开访达然后搜索，改成计算器', '打开 Google 网页，然后搜索',
                 '打开访达之后的文件', '打开 Safari 之后会怎样', '打开预览看看.pdf', '打开计算器应用指南',
                 '打开 Finder，然后停一下', '打开计算器，然后算了', '打开日历，然后改为备忘录', '打开访达，然后，嗯……']:
        assert not split_open(text)[0], text
    for state in ['new_turn', 'paused', 'stop', 'final', 'locked', 'confirm', 'disabled', 'changed', 'o5_first', 'short']:
        s = Run()
        await s.sample('打开访达')
        if state == 'new_turn': s.turn.begin(speech=True)
        if state == 'paused': s.turn.queue.pause()
        if state == 'stop': s.turn.stop()
        if state == 'final': s.front._in_speech = False
        if state == 'locked': s.locked = True
        if state == 'o5_first': await s.submit('main', '打开访达')
        text = {'changed': '打开计算器然后输入', 'short': '打开访达。'}.get(state, '打开访达进入下载目录')
        with patch.dict(os.environ, SKYDIVE_LIVEPILOT_EARLY_OPEN='0' if state == 'disabled' else '1'), \
                patch('genie_core.settings.get', side_effect=lambda key: key == 'behavior.act_directly' or
                      (key == 'behavior.confirm_all' and state == 'confirm')):
            await s.sample(text, 60)
        await s.wait()
        assert not s.bridge.calls, state
        assert s.goals == (['打开访达'] if state == 'o5_first' else []), state
        await s.close()


async def transitions():
    for text, app, tail in [
        ('帮我打开计算器，然后算一下20乘3减8加2等于多少。', 'Calculator', '算一下20乘3减8加2等于多少'),
        ('打开计算器然后再打开日历', 'Calculator', '打开日历'),
        ('打开访达然后，嗯，额，进入下载目录', 'Finder', '进入下载目录'),
        ('打开 Finder 应用', 'Finder', ''),
        ('打开日历，接着再把这个窗口挪到右边', 'Calendar', '把这个窗口挪到右边'),
        ('打开 Safari，接下来看看网页标题', 'Safari', '看看网页标题'),
    ]:
        assert split_open(text) == (app, tail), (text, split_open(text))
    s = Run()
    await s.sample('帮我打开计算器。', 35)
    assert not s.turn.partial
    await s.sample('帮我打开计算器。', 36)
    await s.sample('帮我打开计算器，然后，嗯……', 48)
    assert s.turn._open_candidate == 'Calculator' and not s.bridge.calls
    await s.sample('帮我打开计算器，然后算。', 60)
    assert s.bridge.calls == ['Calculator'] and not s.goals
    await s.submit('open', '打开计算器应用')
    await s.submit('open', '打开计算器应用')
    await s.wait()
    assert s.bridge.calls == ['Calculator'] and not s.goals
    await s.close()

    # Formal O5 and a single ASR result must agree on the exact app and the
    # ASR must already contain the beginning of a second action.
    for formal, verify, direct in [('打开日历', True, True), ('打开日历', False, True),
                                   ('打开计算器', True, False), ('打开日历然后点击今天', True, False)]:
        s = Run()
        s.verify = verify
        await s.sample('帮我打开日历，然后把。')
        assert not s.bridge.calls
        await s.submit('first', formal)
        await s.wait()
        assert s.turn.request.delegated
        assert s.bridge.calls == (['Calendar'] if direct else [])
        assert s.goals == ([] if direct else [formal])
        result = s.turn.calls['first'].result()
        if not verify:
            assert result.status == 'failed' and getattr(result, 'queue_policy', '') != 'skip'
        await s.close()


async def first_reminder():
    for quoted in ['输入点击左边，然后按回车', '不要点击确认，然后打开 Safari', '点击确认，然后改成取消',
                   '把这句话翻译成英文然后告诉我', '举例，点击确认，然后点击下一步', '点击这里，然后再，嗯……']:
        assert not first_operation(quoted)[1], quoted
    s = Run()
    head = '帮我把当前窗口移到屏幕的右半边'
    await s.sample(head + '。')
    await s.sample(head + '，然后，嗯……', 55)
    assert not s.events
    await s.sample(head + '，然后往下。', 70)
    await s.turn._reminder
    assert len(s.events) == 1 and s.events[0][0] == 'event' and head not in s.events[0][1]
    assert not s.turn.request.delegated and not s.bridge.calls and not s.goals
    await s.sample(head + '，然后往下滚动。', 90)
    assert s.front.asr.transcribe.await_count == 3
    await s.submit('real', head)
    await s.wait()
    assert s.goals == [head]
    await s.close()

    # A callback from a previous input session cannot send a reminder or launch anything.
    s = Run()
    started = asyncio.Event()
    async def late(audio):
        started.set()
        await asyncio.Event().wait()
    s.front.asr.transcribe.side_effect = late
    await s.sample('打开访达', wait=False)
    await asyncio.wait_for(started.wait(), .5)
    job = s.turn.partial
    s.turn.begin(speech=True)
    await asyncio.gather(job, return_exceptions=True)
    assert job.cancelled() and not s.events and not s.bridge.calls
    await s.close()

    for text, quiet in [(head + '，然后往下滚动一页', True), ('你好呀', False)]:
        s = Run()
        s.turn.held.append(dict(type='response.spoken.delta', steps=[dict(kind='text', text='你好')]))
        await s.turn.transcript(text, final=True)
        assert s.turn.silent == quiet and not s.turn.held
        assert bool([op for op, _ in s.bridge.out if op == 'voice.text']) != quiet
        await s.close()


async def soft_breaks():
    s = Run()
    f, turn = s.front, s.turn
    epoch = turn.epoch
    f.asr = None
    def count():
        return sum(k == 'event' and v.startswith('[情境] 用户还在说话') for k, v in s.events)
    def frames(quiet=4):
        f._segment(b'a' * (quiet + 1), [-60.] * quiet + [-10.])
    frames()
    assert not turn._reminder
    f._utt = [b'a'] * 40
    await s.submit('a', '打开日历')
    await s.wait()
    frames()
    assert not turn._reminder
    f._utt += [b'a'] * 65
    frames(3)
    assert not turn._reminder
    frames()
    await turn._reminder
    assert count() == 1 and f._in_speech and turn.epoch == epoch and not turn.final
    assert s.goals == ['打开日历'] and not s.bridge.calls
    f._utt += [b'a'] * 70
    frames()
    await s.submit('b', '把窗口放在左边')  # a real dispatch beats the scheduled reminder
    await s.wait()
    assert count() == 1
    for _ in range(3):
        f._utt += [b'a'] * 70
        frames()
        await asyncio.sleep(0)
    assert count() == 2 and s.goals == ['打开日历', '把窗口放在左边']
    assert not any(op in ('voice.play', 'voice.text') for op, _ in s.bridge.out)
    await s.close()

    for state in ('begin', 'stop', 'pause', 'replace', 'disconnect', 'ask', 'ears', 'confirm', 'disabled'):
        s = Run()
        s.front._utt = [b'a'] * 40
        await s.submit('first', '打开访达')
        await s.wait()
        with patch.dict(os.environ, SKYDIVE_FRONT_STANDALONE='0' if state == 'disabled' else '1'), \
                patch('genie_core.settings.get', side_effect=lambda k: k == 'behavior.act_directly' or
                      (state == 'confirm' and k == 'behavior.confirm_all')):
            s.turn.remind_dispatch(112, 4)
            if state == 'begin': s.turn.begin(speech=True)
            if state == 'stop': s.turn.stop()
            if state == 'pause': s.turn.queue.pause()
            if state == 'replace': s.turn.replace()
            if state == 'disconnect': s.front.client = None
            if state == 'ask': s.front._app_ask = True
            if state == 'ears': s.front.ears = False
            await asyncio.sleep(0)
            assert not count(), state
        await s.close()


async def unfinished_parameters():
    s = Run()
    for i, goal in enumerate(['打开应用', '打开文件', '在桌面打开文件', '在搜索框里面输入内容', '输入',
                              '在搜索框中输入关键词', '点击窗口', '点击按钮']):
        await s.submit(str(i), goal)
        assert s.events[-1][1]['status'] == 'incomplete' and not s.turn.request.delegated
    await s.submit('named', '打开这个文件')
    await s.submit('specific', '打开其中两个PDF')
    await s.submit('button', '点击窗口左侧的搜索按钮')
    await s.submit('quoted', '在搜索框里输入“内容”')
    await s.wait()
    assert s.goals == ['打开这个文件', '打开其中两个PDF', '点击窗口左侧的搜索按钮', '在搜索框里输入“内容”']
    await s.close()

    for short, full, goal in [
        ('算一下二十乘三减八', '计算20乘以3减8加2等于多少', '算一下20乘以3减8加2等于多少'),
        ('在桌面打开对应的文件', '在桌面打开其中两个 PDF 文件', '在桌面打开其中两个 PDF 文件'),
    ]:
        s = Run()
        await s.submit('early', short)
        await asyncio.sleep(0)
        assert not s.goals and s.events[0][1]['status'] == 'queued'
        await s.submit('later', full)
        assert s.turn.calls['early'] is s.turn.calls['later']
        assert s.events[1][1]['queue_id'] == s.events[0][1]['queue_id']
        assert s.events[1][1]['queue'][0]['text'] == goal
        await s.wait()
        assert s.goals == [goal] and len(s.records()) == 1, s.goals
        await s.close()

    s = Run()
    await s.submit('short', '在计算器中计算二十乘三减八')
    await asyncio.sleep(0)
    await s.turn.transcript('帮我打开计算器，然后算一下20乘3减8加2等于多少。', final=True)
    await s.wait()
    assert s.goals == ['在计算器中计算20乘3减8加2等于多少'], s.goals
    await s.close()
    for bad in ['计算20乘35减8', '计算20乘3加2，然后打开访达', '输入20乘3加2', '计算20乘3', '计算20减3加2']:
        assert not PendingClause('计算二十乘以三').extend(bad), bad
    assert not PendingClause('在桌面打开对应的文件').extend('在桌面打开其中两个PDF文件', from_asr=True)
    for control in ['next', 'begin', 'stop', 'replace']:
        s = Run()
        await s.submit('short', '算一下二十乘三')
        await asyncio.sleep(0)
        if control == 'begin': s.turn.begin(speech=True)
        if control == 'stop': s.turn.stop()
        if control == 'replace': s.turn.replace()
        if control != 'stop': await s.submit('next', '滚动一页')
        await asyncio.wait_for(s.wait(), .5)
        assert s.goals == ([] if control == 'stop' else ['滚动一页'] if control == 'replace' else
                           ['算一下二十乘三', '滚动一页']), (control, s.goals)
        await s.close()


async def main():
    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast', SKYDIVE_LIVEPILOT_EARLY_OPEN='1'), \
            patch('genie_core.settings.cua_mode', return_value='explore'), \
            patch('genie_core.settings.get', side_effect=lambda key: {'front.vad_db': -38, 'front.end_silence': .7,
                  'behavior.act_directly': True}.get(key, False)):
        await paired()
        await race()
        await guards()
        await transitions()
        await first_reminder()
        await soft_breaks()
        await unfinished_parameters()
    print('LivePilot early launch, guard, race, soft break and parameter checks passed')


if __name__ == '__main__':
    asyncio.run(main())
