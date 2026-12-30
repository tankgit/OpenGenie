"""Exercise the LivePilot planner against mutable card content, with no real desktop."""
import asyncio
import os
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from skydive_orb_cards_test import Session, Model, Task, Dispatch, Request, ACT_TOOL, until
from genie_core.skydive.work_memory import WorkMemory


class DesktopCards:
    def __init__(self, session):
        self.calls = []
        self.live = {}
        self.serial = 0
        self.old_app = False
        self.original = session.bridge.call
        session.bridge.call = self.call

    async def call(self, method, **kw):
        if not method.startswith('ui.card'):
            return await self.original(method, **kw)
        self.calls.append((method, kw))
        cid = kw.get('id')
        if method == 'ui.card':
            if not cid:
                self.serial += 1
                cid = f'c_{self.serial}'
            self.live[cid] = kw['card']['title'], '真实正文\n第二行'
            return dict(id=cid)
        if method == 'ui.cards':
            return dict(cards=[dict(id=k, title=v[0], tucked=True, other='PRIVATE') for k, v in self.live.items()])
        if method == 'ui.card_health':
            return dict(id=cid, shown=cid in self.live, health=dict(errors=[]))
        if method == 'ui.card_patch':
            self.live[cid] = self.live[cid][0], kw['ops'][0]['block']['text']
            return dict(id=cid)
        if method == 'ui.card_read':
            if self.old_app:
                raise RuntimeError('unsupported')
            if cid not in self.live:
                return dict(id=cid, shown=False)
            title, text = self.live[cid]
            return dict(id=cid, shown=True, title=title, state='tucked', kind='panel', store='PRIVATE',
                        preview='iVBORw0KGgoAAAAA', blocks=[dict(index=0, type='text', text=text, args='PRIVATE'),
                        dict(index=1, type='input', text='PRIVATE'), dict(index=2, type='canvas', html='PRIVATE'),
                        dict(index=3, type='text', text='密码 PRIVATE')])
        raise AssertionError(method)


CREATE = dict(op='card', card=dict(title='江月', blocks=[dict(type='text', text='原稿')]))
READ = dict(op='card_read', card_id='c_1')
LIST = dict(op='card_list')
STATUS = dict(op='card_status', card_id='c_1')
EDIT = dict(op='card_patch', card_id='c_1', ops=[dict(op='replace', at=0, block=dict(type='text', text='修改后的正文'))])
DONE = dict(op='done')


async def readback():
    s = Session()
    desk = DesktopCards(s)
    planner = s.engine.planner
    planner.metrics = Mock()
    model = planner.llm = Model([[CREATE, CREATE, DONE], [LIST, CREATE], [READ, EDIT], [EDIT, DONE],
                                 [dict(op='done', say='修改后的正文')]])
    with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, LIVEPILOT_DUMP_PROMPT=root):
        s.engine.memory = WorkMemory(Path(root) / 'test-memory.json')
        out = await s.engine.run('写一首诗放到桌面卡片上')
        assert out.status == 'done' and desk.serial == 1 and len(model.prompts) == 5
        assert '真实正文\\n第二行' in model.prompts[1] and '没有明显变化' not in model.prompts[1]
        assert '江月' in model.prompts[2] and '真实正文' not in model.prompts[2] and 'tucked' not in model.prompts[2]
        assert '真实正文' in model.prompts[3] and '修改后的正文' in model.prompts[4] and '真实正文' not in model.prompts[4]
        assert 'PRIVATE' not in str(model.prompts) and 'iVBOR' not in str(model.prompts)
        assert [m for m, k in desk.calls] == ['ui.card', 'ui.card_read', 'ui.cards', 'ui.card_read',
                                              'ui.card_health', 'ui.card_patch', 'ui.card_read']
        saved = str(planner.metrics.mock_calls) + ''.join(f.read_text() for f in Path(root).glob('*'))
        assert '江月' not in saved and '正文' not in saved
    await s.close()


async def retry_loop():
    s = Session()
    desk = DesktopCards(s)
    model = s.engine.planner.llm = Model([[CREATE], [LIST], [STATUS], [CREATE], [LIST], [STATUS], [CREATE]] * 4)
    result = await s.engine.planner.run(Task('loop', '把这张图的文字内容改编成一首诗'))
    assert result.status == 'ask' and desk.serial == 1 and len(model.prompts) <= 7
    assert '未重复创建' in model.prompts[4] and '真实正文' in model.prompts[4]
    assert sum(m == 'ui.card' for m, _ in desk.calls) == 1
    # Even after a WebView failure or a stale App, writes are not retried blindly.
    desk.old_app = True
    s.engine.planner.llm = Model([[CREATE], [CREATE], [DONE]])
    result = await s.engine.planner.run(Task('old', '创作另一首诗'))
    assert result.status == 'ask' and desk.serial == 2
    await s.close()


async def boundaries():
    s = Session()
    desk = DesktopCards(s)
    run = s.engine.executor.execute
    task = Task('pair', '帮我分别做两张卡片')
    for title in ['第一张', '第二张', '又重试一次']:
        assert (await run(dict(op='card', card={'title': title}), task=task))['ok']
    assert [c[0] for c in desk.live.values()] == ['第一张', '第二张']
    task = Task('next', '再写一首诗做张卡片')
    assert (await run(CREATE, task=task))['card_id'] == 'c_3'
    desk.live.pop('c_3')
    assert not (await run(CREATE, task=task))['ok'] and desk.serial == 3
    for cid in ('', '*', 'all', 'c_3', 'unknown'):
        assert not (await run(dict(READ, card_id=cid), task=task))['ok']
    desk.live.update({f'extra_{i}': (str(i), 'PRIVATE') for i in range(40)})
    a = (await run(LIST, task=task))['observation']
    b = (await run(dict(LIST, offset=a['next_offset']), task=task))['observation']
    assert len(a['cards']) == 32 and 'next_offset' not in b
    assert {c['id'] for c in a['cards'] + b['cards'] if set(c) == {'id', 'title'}} == set(desk.live)
    s.engine.lane.dry_run = True
    assert not (await run(CREATE, task=task))['ok']
    result = await run(dict(READ, preview=True), task=task)
    assert result['ok'] and 'preview' not in result and 'preview' not in desk.calls[-1][1]
    s.engine.planner_cfg.screenshot = 'auto'
    result = await run(dict(READ, preview=True), task=task)
    assert result.get('preview') and desk.calls[-1][1]['preview'] is True
    await s.close()


async def followup():
    s = Session()
    desk = DesktopCards(s)
    model = s.engine.planner.llm = Model([[CREATE], [dict(op='ask', say='需要修改吗？')], [CREATE], [DONE]])
    await s.submit('a', '写一首诗做张卡片')
    await until(lambda: s.turn.question_id)
    await s.front.conductor.on_request({'text': '保留原文', 'question_id': s.turn.question_id})
    await until(lambda: not s.turn.queue.worker)
    assert desk.serial == 1 and 'c_1' in model.prompts[2] and '真实正文' in model.prompts[3]
    assert not s.turn.question_id
    req = Request('写一首诗并展示', final=True, card_ids=['c_1'])
    t = Task('b', '把这首诗放到桌面卡片里', work=Dispatch(req))
    assert (await s.engine.executor.execute(CREATE, task=t)).get('reused') and desk.serial == 1
    t = Task('c', '把这张图再改编成另一首歌，做成卡片', work=Dispatch(req))
    assert (await s.engine.executor.execute(CREATE, task=t))['ok'] and desk.serial == 2
    await s.close()


async def main():
    assert 'card_read' in ACT_TOOL['input_schema']['properties']['op']['enum']
    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'), \
            patch('genie_core.settings.cua_mode', return_value='explore'), \
            patch('genie_core.settings.get', return_value=False), \
            patch('genie_core.conductor.connectors.hub') as hub:
        hub.return_value.take_answer.return_value = False
        await readback()
        await retry_loop()
        await boundaries()
        await followup()
    print('Live card read, update, privacy, pagination, retry, resume and multi-card checks passed')


if __name__ == '__main__':
    asyncio.run(main())
