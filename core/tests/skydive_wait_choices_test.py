"""LivePilot: observe between waits; resume the original queue entry on a chip."""
import asyncio
import os
from unittest.mock import AsyncMock, patch

from skydive_work_memory_test import Session, Model
from genie_core.skydive.livepilot_backend.actions import wait_for_ui, ActionError
from genie_core.skydive.livepilot_backend.planner import ACT_TOOL
from genie_core.skydive.livepilot_backend.compat import Task
from genie_core.skydive.work_memory import question_options


async def backoff():
    s = Session()
    wait = {'op': 'wait', 'ms': 1}  # stale schema cannot override the schedule
    done = {'op': 'done'}
    turns = [[wait, wait, {'op': 'open', 'app': 'Music'}, done], [wait], [wait],
             [{'op': 'open', 'path': '/example/new.txt'}], [wait], [done]]
    model = s.engine.planner.llm = Model(turns)
    with patch('genie_core.skydive.livepilot_backend.bridge_io.wait_for_ui', new_callable=AsyncMock) as nap:
        task = Task('wait1', '等待网页加载后检查结果')
        result = await s.engine.planner.run(task)
        assert result.status == 'done' and len(model.prompts) == 6
        assert [call.args[0] for call in nap.await_args_list] == [2, 4, 8, 2]
        assert '共 14 秒' in model.prompts[3] and '共 2 秒' in model.prompts[5]
        assert [op for op, _ in s.bridge.calls] == ['act.open']
        assert '上一步动作前' in model.prompts[1]
        nap.reset_mock()
        s.engine.planner.llm = Model([[wait]] * 5)
        result = await s.engine.planner.run(Task('wait2', '等页面加载'))
        assert [call.args[0] for call in nap.await_args_list] == [2, 4, 8, 16]
        assert result.status == 'ask' and '30 秒' in result.say and result.options == ('继续等待', '换一种方法')

        # A late transport error must not cause a retry on the pre-open frame.
        # The second observation must be taken *after* the wait, not during it.
        nap.reset_mock()
        model = s.engine.planner.llm = Model([[dict(op='open', path='/example/report.txt'), wait, done], [done]])
        stream = model.stream_turn

        async def partial_stream(*args, **kwargs):
            result = await stream(*args, **kwargs)
            if len(model.prompts) == 1:
                result.error = 'stream ended early'
            return result

        async def loaded(seconds, cancel):
            assert seconds == 2
            s.bridge.windows[s.bridge.front]['title'] = 'AfterWait.txt'

        model.stream_turn = partial_stream
        nap.side_effect = loaded
        result = await s.engine.planner.run(Task('wait3', '打开文件，再检查加载结果'))
        assert result.status == 'done' and len(model.prompts) == 2 and nap.await_count == 1
        assert 'AfterWait.txt' in model.prompts[1] and 'AfterWait.txt' not in model.prompts[0]
        assert len(s.bridge.calls) == 2
    await s.close()


async def buttons():
    s = Session()
    choices = [' 左边 ', '右边', '取消任务', '右边', {'cancel': True}, '', '密码', '长' * 41]
    ask = dict(op='ask', say='窗口放哪边？', options=choices)
    model = s.engine.planner.llm = Model([[ask], [dict(op='done')], [dict(op='done')]])
    await s.submit('request', '移动窗口')
    await s.submit('tail', '打开日历')
    async with asyncio.timeout(2):
        while not s.turn.question_id:
            await asyncio.sleep(.01)
    qid = s.turn.question_id
    items = next(p['items'] for name, p in s.bridge.out if name == 'ui.choices')
    assert items == [{'label': '左边', 'answer_index': 0}, {'label': '右边', 'answer_index': 1},
                     {'label': '取消任务', 'cancel': True}]
    assert not s.turn.calls['tail'].done()
    action = s.front.conductor.on_ui_action
    for old, index in [(qid + 'old', 0), (qid, -1), (qid, 2), (qid, True), (qid, '1')]:
        await action({'card': old, 'action': {'answer_index': index}})
        assert s.turn.queue.waiting_question
    await action({'card': qid, 'action': {**items[1], 'label': '不可信输入'}})
    await action({'card': qid, 'action': items[0]})
    await s.wait()
    assert len(model.prompts) == 3 and '用户回答后台问题：右边' in model.prompts[1]
    assert '不可信输入' not in model.prompts[1] and '用户回答后台问题：左边' not in model.prompts[1]
    assert not s.turn.question_id and not s.turn.queue.waiting_question
    assert [r['choice'] for r in s.records() if r['event'] == 'task_answered'] == [2]
    assert ('ui.choices_clear', {'id': qid}) in s.bridge.out
    await s.close()


async def spoken_choice_and_report():
    s = Session()
    ask = dict(op='ask', say='要汇总哪一边？', options=['左侧', '右侧'])
    model = s.engine.planner.llm = Model([[ask], [dict(op='done', say='共 3 项。')]])
    await s.submit('first', '请总结展示文件数量')
    await s.wait()
    assert s.turn.question_options == ('左侧', '右侧')
    s.turn.begin(speech=True)
    await s.submit('reply', '第二个。')
    await s.wait()
    assert len(model.prompts) == 2 and '用户回答后台问题：右侧' in model.prompts[1]
    assert [d['text'] for k, d in s.bridge.out if k == 'ui.say'] == ['共 3 项。']
    assert not s.turn.queue.waiting_question and not s.turn.question_options
    s.turn.begin(speech=True)
    assert s.turn.resumed_request is None
    await s.close()


async def wait_limit_and_cancel():
    s = Session()
    wait = [dict(op='wait')]
    model = s.engine.planner.llm = Model([wait] * 5 + [wait, [dict(op='ask', say='怎么继续？')]])
    action = s.front.conductor.on_ui_action
    with patch('genie_core.skydive.livepilot_backend.bridge_io.wait_for_ui', new_callable=AsyncMock) as nap:
        await s.submit('first', '等待下载')
        await s.submit('tail', '打开下载目录')
        async with asyncio.timeout(3):
            while not s.turn.question_id:
                await asyncio.sleep(.01)
            first = s.turn.question_id
            await action({'card': first, 'action': {'answer_index': 0}})
            while not s.turn.question_id:
                await asyncio.sleep(.01)
        assert [call.args[0] for call in nap.await_args_list] == [2, 4, 8, 16, 2]
        assert '用户回答后台问题：继续等待' in model.prompts[5] and '已等了 30 秒' in model.prompts[5]
        await action({'card': first, 'action': {'cancel': True}})
        assert s.turn.queue.waiting_question and not s.turn.question_options
        await action({'card': s.turn.question_id, 'action': {'cancel': True}})
        await s.wait()
        assert (await s.turn.calls['tail']).status == 'cancelled' and not s.bridge.calls
        assert not s.turn.question_id and not s.turn.queue.waiting_question
    await s.close()


async def main():
    schema = ACT_TOOL['input_schema']
    assert 'options' not in schema['required'] and schema['properties']['options']['maxItems'] == 4
    assert 'ms' not in schema['properties']
    assert question_options(['A', 'B', 'C', 'D', 'E']) == ('A', 'B', 'C', 'D')
    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'), \
            patch('genie_core.settings.cua_mode', return_value='explore'), \
            patch('genie_core.settings.get', return_value=False):
        await backoff()
        await buttons()
        await spoken_choice_and_report()
        await wait_limit_and_cancel()
    event = asyncio.Event()
    job = asyncio.create_task(wait_for_ui(16, event))
    await asyncio.sleep(.01)
    event.set()
    try:
        await asyncio.wait_for(job, .3)
    except ActionError:
        pass
    else:
        raise AssertionError('cancelled wait counted as successful')
    print('backoff, fresh observations, wait limit, cancel and choice replay passed')


if __name__ == '__main__':
    asyncio.run(main())
