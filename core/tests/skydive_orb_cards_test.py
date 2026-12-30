"""Orb requests use the real conductor, queue and planner; no user's cards or desktop."""
import asyncio
import os
from unittest.mock import patch

from skydive_work_memory_test import Session, Model
from genie_core.front import TextFront
from genie_core.skydive.voice import operation
from genie_core.skydive.livepilot_backend.cards import canvas_requested, close_all_requested, drawing_html, may_close_all
from genie_core.skydive.livepilot_backend.compat import Task
from genie_core.skydive.livepilot_backend.observe import Observation
from genie_core.skydive.livepilot_backend.planner import ACT_TOOL
from genie_core.skydive.work_memory import Dispatch, Request


async def until(predicate):
    async with asyncio.timeout(4):
        while not predicate():
            await asyncio.sleep(.005)
    await asyncio.sleep(.01)


async def typed_question(voice):
    s = Session()
    send = s.front.conductor.on_request
    model = s.engine.planner.llm = Model([[dict(op='ask', say='用哪个位置？', options=['左边', '右边'])],
                                         [dict(op='done', say='选了中间。')], [dict(op='done')]])
    if voice:
        await s.submit('first', '摆放图片')
    else:
        await send({'text': '摆放图片'})
    await until(lambda: s.turn.question_id)
    qid = s.turn.question_id
    assert s.turn.queue.waiting_question and not s.engine.busy
    await send({'text': '不点按钮，用中间的位置', 'question_id': qid + 'stale'})
    assert len(model.prompts) == 1
    await send({'text': '不点按钮，用中间的位置', 'question_id': qid})
    await until(lambda: s.turn.queue.worker is None)
    assert len(model.prompts) == 2 and '用户回答后台问题：不点按钮，用中间的位置' in model.prompts[1]
    assert '## 任务\n摆放图片' in model.prompts[1]
    assert not s.turn.question_id and not s.turn.queue.waiting_question
    assert ('ui.choices_clear', {'id': qid}) in s.bridge.out
    assert [d['text'] for m, d in s.bridge.out if m == 'ui.say'] == ['选了中间。']
    assert any(r.get('event') == 'task_answered' for r in s.records())
    await send({'text': '迟到的答案', 'question_id': qid})
    assert not s.turn.queue.worker
    await send({'text': '打开计算器'})
    await until(lambda: not s.turn.queue.worker)
    assert len(model.prompts) == 3
    states = [d for m, d in s.bridge.out if m == 'sys.task_state']
    assert [d['active'] for d in states] == [True, False] * 3
    assert all(states[i]['operation'] == states[i+1]['operation'] for i in range(0, 6, 2))
    assert states[0]['operation'] == states[2]['operation'] != states[4]['operation']
    await s.close()


async def cancellation_and_tail():
    for cancel in (True, False):
        s = Session()
        model = s.engine.planner.llm = Model([[dict(op='ask', say='哪一个？')], [dict(op='done')], [dict(op='done')]])
        await s.submit('first', '选择标签页')
        await s.submit('tail', '打开计算器')
        await until(lambda: s.turn.question_id)
        await s.front.conductor.on_request({'text': '取消任务' if cancel else '上面那张'})
        await until(lambda: not s.turn.queue.worker)
        assert not s.turn.question_id and len(model.prompts) == (1 if cancel else 3)
        assert (await s.turn.calls['tail']).status == ('cancelled' if cancel else 'done')
        await s.close()


async def text_only_and_controls():
    s = Session()
    conductor = s.front.conductor
    conductor.front = TextFront(s.bridge)
    send = conductor.on_request
    model = s.engine.planner.llm = Model([[dict(op='ask', say='用什么颜色？')], [dict(op='done', say='蓝色')],
                                         [dict(op='ask', say='选哪个？')], [dict(op='done')]])
    await send({'text': '取消任务'})
    await send({'text': '给标签上色'})
    lane_front = conductor._lane_front()
    turn = lane_front._turn()
    await until(lambda: turn.question_id)
    await send({'text': '改成蓝色', 'question_id': turn.question_id})
    await until(lambda: not turn.queue.worker)
    assert lane_front.client is None and ('ui.say', dict(text='蓝色', voice=False,
          operation=f'{turn.request.group}:1')) in s.bridge.out
    assert '用户回答后台问题：改成蓝色' in model.prompts[1]
    await send({'text': '选个文件'})
    await until(lambda: turn.question_id)
    await send({'text': '改成打开计算器', 'question_id': turn.question_id})
    await until(lambda: not turn.queue.worker)
    assert len(model.prompts) == 4 and '用户已替换目标' in model.prompts[-1]
    assert not any(m == 'voice.play' for m, _ in s.bridge.out)
    turn.stop()
    await s.close()


class Cards:
    def __init__(self, s):
        self.existing = {'cx.demo', 'c_1'}
        self.calls = []
        self.refuse = False
        self.errors = []
        self.original = s.bridge.call
        s.bridge.call = self.call

    async def call(self, method, **kw):
        self.calls.append((method, kw))
        if method == 'ui.cards':
            return dict(cards=[dict(id=i, title='示例', tucked=i.startswith('cx')) for i in self.existing])
        if method == 'ui.card':
            cid = kw.get('id') or 'c_art'
            self.existing.add(cid)
            return dict(id=cid)
        if method == 'ui.card_health':
            return dict(shown=kw['id'] in self.existing, health={'errors': self.errors.pop(0) if self.errors else []})
        if method == 'ui.card_close':
            if not self.refuse:
                if 'id' in kw:
                    self.existing.discard(kw['id'])
                else:
                    assert kw == {'keep': []}
                    self.existing.clear()
            return {}  # previous App build: a transport success isn't evidence
        return await self.original(method, **kw)


async def close_cards():
    for goal in ('关掉所有卡片', '移除所有卡片', '把卡片都关了', '关闭所有的 Genie 卡片。', '请把所有卡片都关掉',
                 'close all cards', '关闭桌面所有卡片', '把所有桌面卡片关掉', '帮我把桌面上的卡片全都关了',
                 '将屏幕上所有的卡片关闭', '请把 Genie 的桌面卡片都关掉吧', '桌面卡片全部关闭', '全部关掉桌面卡片'):
        assert close_all_requested(goal), goal
        assert may_close_all(Task('ok', goal, work=Dispatch(Request(goal, final=True))))
    for goal in ('别关掉所有卡片', '怎么关闭所有卡片', '关掉所有卡片，保留日历', '关闭所有窗口', '关闭这个网页上的所有卡片',
                 '把这些卡片都关了', '输入，关掉所有卡片', '关掉所有卡片，等等算了', '桌面卡片别都关了',
                 '把桌面卡片都关了，除了时钟', '把桌面上的那两张卡片都关掉', '把桌面卡片关了',
                 '把当前网页的卡片都关了', '关闭所有桌面卡片吗？', '把所有桌面卡片的通知关了'):
        assert not close_all_requested(goal), goal
        assert not may_close_all(Task('wrong', '关掉所有卡片', work=Dispatch(Request(goal, final=True))))
    t = Task('early', '关掉所有卡片', work=Dispatch(Request('关掉所有卡片')))
    assert not may_close_all(t)
    t.work.request.update('关掉所有卡片，除了日历', True)
    assert not may_close_all(t)
    t.hints.append('用户回答后台问题：全部关闭')
    assert may_close_all(t)
    t.hints.extend(['用户回答后台问题：只关一张', '重试'])
    assert not may_close_all(t)
    for refuse in (False, True):
        s = Session()
        c = Cards(s)
        c.refuse = refuse
        model = s.engine.planner.llm = Model([])
        await s.front.conductor.on_request({'text': '关掉所有卡片'})
        await until(lambda: s.turn.question_id if refuse else not s.turn.queue.worker)
        assert not model.prompts and not s.bridge.calls
        assert [m for m, _ in c.calls if m.startswith('ui.card')] == ['ui.cards', 'ui.card_close', 'ui.cards']
        assert not any(m.startswith('see.') for m, _ in c.calls)
        assert bool(c.existing) == refuse
        assert s.turn.queue.waiting_question == refuse
        if refuse:
            c.refuse = False
            await s.front.conductor.on_request({'text': '重试'})
            await until(lambda: not s.turn.queue.worker)
            assert not c.existing
        await s.close()
    s = Session()
    c = Cards(s)
    t = Task('single', '只关闭日历卡片')
    ex = s.engine.executor.execute
    for a in ({'op': 'card_close', 'card_id': '*'}, {'op': 'card_close', 'card_id': 'bogus'},
              {'op': 'cards_close_all'}, {'op': 'card_close'}):
        assert not (await ex(a, task=t))['ok']
    assert not any(m == 'ui.card_close' for m, _ in c.calls)
    listing = (await ex({'op': 'card_list'}, task=t))['observation']['cards']
    assert listing == [dict(id='c_1', title='示例'), dict(id='cx.demo', title='示例')]
    assert (await ex({'op': 'card_close', 'card_id': 'c_1'}, task=t))['verified']
    assert c.existing == {'cx.demo'}
    await s.close()


async def close_card_replays():
    # Literal orb input vs. O5 paraphrase of the same final utterance. Both
    # must perform exactly one native bulk close, without the model or desktop.
    for text, delegated in (('把桌面卡片都关了', None), ('关闭所有桌面卡片', None),
                            ('关闭桌面上的所有卡片', None), ('把所有桌面卡片都关掉', None),
                            ('把桌面卡片都关了', '关掉所有桌面卡片'), ('关掉所有卡片', '把桌面卡片都关了')):
        s = Session()
        c = Cards(s)
        c.existing = {f'c_{i}' for i in range(25)}
        model = s.engine.planner.llm = Model([])
        if delegated:
            s.turn.request.update(text, True)
            await s.submit('bulk', delegated)
        else:
            await s.front.conductor.on_request({'text': text})
        await until(lambda: s.turn.question_id or not s.turn.queue.worker)
        assert not s.turn.question_id and not c.existing and not model.prompts, text
        assert [m for m, _ in c.calls if m.startswith('ui.card')] == ['ui.cards', 'ui.card_close', 'ui.cards']
        assert not any(m.startswith(('see.', 'act.')) for m, _ in c.calls)
        assert [kw['active'] for name, kw in s.bridge.out if name == 'sys.task_state'] == [True, False]
        if not delegated:
            assert any(m == 'ui.say' and '25 张' in kw['text'] for m, kw in s.bridge.out)
        await s.close()

    listing = [dict(op='card_list')]
    status = [dict(op='card_status', card_id='c_1')]
    # The recorded loop alternated successful reads with denied bulk requests.
    # A rejected bulk call must also suppress a guessed single close in its batch.
    for steps, turns in (([listing, [dict(op='cards_close_all'), dict(op='card_close', card_id='c_1')]], 2),
                         ([listing, [dict(op='card_close', card_id='*')], listing, status], 4),
                         ([listing, status], 5)):
        s = Session()
        c = Cards(s)
        model = s.engine.planner.llm = Model(steps * 6)
        await s.front.conductor.on_request({'text': '把这些卡片都关掉'})
        await until(lambda: s.turn.question_id)
        assert len(model.prompts) == turns and c.existing == {'cx.demo', 'c_1'}
        assert not any(m == 'ui.card_close' for m, _ in c.calls)
        await s.close()


async def scope_and_questions():
    s = Session()
    c = Cards(s)
    model = s.engine.planner.llm = Model([[dict(op='ask', say='这个标签用哪种颜色？')], [dict(op='done')]])
    send = s.front.conductor.on_request
    await send({'text': '修改标签颜色'})
    await until(lambda: s.turn.question_id)
    qid = s.turn.question_id
    with patch('genie_core.conductor.connectors.hub') as hub:
        await send({'text': '把桌面卡片都关了', 'question_id': qid})
        assert not c.existing and s.turn.question_id == qid and len(model.prompts) == 1
        await send({'text': '改成红色', 'question_id': qid})
        hub.return_value.take_answer.assert_not_called()
    await until(lambda: not s.turn.queue.worker)
    assert len(model.prompts) == 2 and '用户回答后台问题：改成红色' in model.prompts[-1]
    await s.close()

    s = Session()
    c = Cards(s)
    model = s.engine.planner.llm = Model([])
    assert all(operation(s.engine.lane, g) for g in ('临摹这张图', '帮我画个猫', '关掉所有卡片'))
    with patch.dict(os.environ, SKYDIVE_LIVEPILOT_FALLBACK_MS='500'):
        await s.turn.transcript('关掉所有卡片', final=True)
        await until(lambda: not c.existing and not s.turn.queue.worker)
    assert not model.prompts and len([m for m, _ in c.calls if m == 'ui.card_close']) == 1
    await s.close()

    s = Session()
    c = Cards(s)
    model = s.engine.planner.llm = Model([])
    await s.submit('early', '关掉所有卡片')
    await asyncio.sleep(.06)
    assert not any(m == 'ui.card_close' for m, _ in c.calls)
    s.turn.request.update('关掉所有卡片，保留日历', True)
    await until(lambda: s.turn.question_id)
    assert len(c.existing) == 2 and not model.prompts
    await s.front.conductor.on_request({'text': '只关第一张', 'question_id': s.turn.question_id})
    await until(lambda: s.turn.question_id)
    assert not any(m == 'ui.card_close' for m, _ in c.calls)
    await s.front.conductor.on_request({'text': '取消任务'})
    await until(lambda: not s.turn.queue.worker)
    await s.close()

    s = Session()
    c = Cards(s)
    model = s.engine.planner.llm = Model([[dict(op='card_list'), dict(op='card_close', card_id='cx.demo')],
                                           [dict(op='card_close', card_id='c_1'), dict(op='done')]])
    with patch.object(s.engine.metrics, 'emit') as emit:
        await s.front.conductor.on_request({'text': '关掉第一张卡片'})
        await until(lambda: not s.turn.queue.worker)
    assert c.existing == {'cx.demo'} and 'cx.demo' in model.prompts[-1]
    assert not any('示例' in str(call) for call in emit.call_args_list)
    await s.close()


async def drawing():
    s = Session()
    c = Cards(s)
    async def reference(force_image=False):
        assert force_image
        return Observation(screenshot=b'jpeg-fixture', ax_text='AXImage #1', sig='example', ax_sig='example')

    s.engine.planner.observer.observe = reference
    for text in ('临摹一下这张图', '画一只猫', '你直接把这张图作为输入，coding复刻一个放到桌面卡片上',
                 '用SVG画一只鸟', '在画布里画个圆', '在桌面上画个笑脸'):
        assert canvas_requested(Task('draw', text))
    for text in ('在指定软件里画一幅画', '在原图上标注', '打开画图软件', '不要画图', '怎么画一棵树',
                 '关闭那张卡片画布', '把卡片上的画删掉', '卡片上的画是啥', '你能画画吗',
                 '用 Keynote 画一只猫', '关掉刚才那张画图卡片', '点击绘制按钮', '输入“画一只猫”', '画个猫保存为文件'):
        assert not canvas_requested(Task('not-draw', text)), text
    pic = dict(op='canvas', html="<svg viewBox='0 0 60 60'><circle cx='30' cy='30' r='20'/></svg>")
    assert drawing_html(pic['html']) and drawing_html('<svg><path fill="url(#g)"/></svg>')
    assert not drawing_html('<svg></svg>') and not drawing_html(pic['html'] + '<img src="external">')
    done = dict(op='done')
    model = s.engine.planner.llm = Model([[dict(op='ask', say='需要什么？')],
        [dict(op='shell', command='invalid'), done], [pic, done], [pic, pic, done]])
    c.errors = [[{'msg': 'failed'}], []]
    await s.submit('first', '临摹这个图')
    await until(lambda: s.turn.question_id)
    await s.front.conductor.on_request({'text': '用代码画到桌面卡片上'})
    await until(lambda: not s.turn.queue.worker)
    assert len(model.prompts) == 4 and not s.bridge.calls
    cards = [kw for m, kw in c.calls if m == 'ui.card']
    assert len(cards) == 2 and cards[1]['id'] == 'c_art' and 'id' not in cards[0]
    assert cards[0]['card']['blocks'][0]['type'] == 'canvas'
    assert '用户回答后台问题：用代码画到桌面卡片上' in model.prompts[1]
    assert s.records()[-1]['state'] == 'done' and not s.turn.question_id
    assert 'shell' in ACT_TOOL['input_schema']['properties']['op']['enum']
    await s.close()

    s = Session()
    c = Cards(s)
    model = s.engine.planner.llm = Model([[{}], [pic]])
    t = Task('art', '帮我画只猫', cards=['c_1'])
    result = await s.engine.planner.run(t)
    assert result.status == 'done' and len(model.prompts) == 2
    assert not any(m.startswith('see.') for m, _ in c.calls)
    assert [kw.get('id') for m, kw in c.calls if m == 'ui.card'] == [None]
    assert t.drawing_card_id == 'c_art'
    result = await s.engine.planner.run(Task('no-image', '临摹这张图'))
    assert result.status == 'ask' and '参考截图' in result.say and len(model.prompts) == 2
    await s.close()


async def main():
    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'), \
            patch('genie_core.settings.cua_mode', return_value='explore'), \
            patch('genie_core.settings.get', return_value=False), \
            patch('genie_core.conductor.connectors.hub') as hub:
        hub.return_value.take_answer.return_value = False
        await typed_question(True)
        await typed_question(False)
        await cancellation_and_tail()
        await text_only_and_controls()
        await scope_and_questions()
        await close_cards()
        await close_card_replays()
        await drawing()
    print('Orb typed replies, cancellation, card scope/readback and canvas recovery passed')


if __name__ == '__main__':
    asyncio.run(main())
