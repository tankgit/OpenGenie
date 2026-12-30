"""Replay actual delegated goals with scripted model and UI receipts, without a live desktop."""
import asyncio
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import skydive_guard_test as guard
from genie_core import settings
from genie_core.bridge import BridgeError
from genie_core.skydive import explore, native
from genie_core.tools import ToolContext, ToolError
from genie_core.tasks import Task, Result

PDF = '打开 Finder进入下载目录查找 PDF 文件并总结元信息，在桌面左右打开两个 PDF，打开 QQ Music'
WEB = '打开 Chrome 浏览器并打开 {} 网页，搜索今天的新闻并查找 AI 相关内容，存入备忘录，打开 Finder Pictures 目录找图也存备忘录'


class Modes(unittest.IsolatedAsyncioTestCase):
    setUp = guard.Guard.setUp
    finder_bridge = guard.Guard.finder_bridge
    open_owned_chrome = guard.Guard.open_owned_chrome
    wire_web_brain = guard.Guard.wire_web_brain

    async def asyncSetUp(self):
        self.mode = 'explore'
        for m in (patch.object(settings, 'cua_mode', side_effect=lambda:self.mode),
                  patch.object(settings, 'get', side_effect=lambda k: k == 'behavior.act_directly')):
            m.start()
            self.addCleanup(m.stop)
        self.client = self.f.client
        self.client.send_tool_result = AsyncMock()
        self.client.send_event = AsyncMock()
        self.steps = []
        self.rounds = []

    def wire(self):
        async def model(system, messages, tools, on_tool_use):
            self.rounds.append((set(t['name'] for t in tools), messages[-1]['content'][0],system))
            name, args = self.steps.pop(0)
            data = dict(type='tool_use', name=name, id=str(len(self.rounds)), input=args)
            b = SimpleNamespace(**data,model_dump=lambda **_: data)
            on_tool_use(b)
            return SimpleNamespace(content=[b])
        self.wire_web_brain(model)
        self.c.action_brain = self.c.brain
        self.c.brain.max_steps = 20
        explore.register(self.c.brain.registry)

    async def test_finder(self):
        b = self.finder_bridge()
        self.wire()
        old = b.call
        front = None
        async def bridge(method,**p):
            nonlocal front
            if method == 'act.finder_scroll':
                self.assertEqual(p, dict(pid=138, win=42, title='Downloads', dy=-400))
                b.lines = ['[el_8] AXStaticText "a.pdf" (210,220 60×25)', '[el_9] AXStaticText "b.pdf" (210,280 60×25)']
                return dict(ok=True, verified=True, pid=138, win=42, view='ListView', before=0,
                            after=0.2, content_dy=-300, lines=b.lines)
            if method == 'act.scroll':
                self.fail('Finder must not use a global wheel')
            if method == 'see.frontmost' and front:
                return front
            if method == 'see.describe':
                first = p['target']['el']=='el_8'
                return dict(value='a.pdf' if first else 'b.pdf',pid=138,frame=[210,220 if first else 280,60,25])
            if method == 'see.element_at':
                return dict(pid=138,window={'win':42})
            if method == 'act.click':
                a = p['target']['el']=='el_8'
                front = dict(pid=2,app='Preview',window=dict(win=8 if a else 9,title='a.pdf' if a else 'b.pdf'))
            if method == 'see.window':
                if p['win'] in (8, 9):
                    return dict(win=p['win'], pid=2, title='a.pdf' if p['win'] == 8 else 'b.pdf')
                return b.finder
            if method == 'act.window_focus':
                front = None
            if method == 'act.open' and p.get('app'):
                self.assertEqual(p, dict(app='QQMusic', skydive_exact=True))
                front = dict(pid=3, app='QQ音乐',bundle='com.tencent.QQMusicMac',window=dict(win=10,pid=3))
                return dict(ok=True,pid=3,bundle=front['bundle'])
            return await old(method,**p)
        b.call = bridge
        await self.turn.transcript('打开Finder，进入下载目录，查找PDF文件，统计几个，展示在卡片上',True)
        self.steps = [('act_scroll',{'target':{'win':42},'dy':-400}),('see_ax_tree',{}),
                      ('show_summary',{'text':'已看到两份 PDF'}),('act_click',{'target':{'el':'el_8'},'count':2}),
                      ('act_window_frame',{'win':8,'layout':'left'}),('act_window_focus',{'win':42}),
                      ('act_click',{'target':{'el':'el_9'},'count':2}),('act_window_frame',{'win':9,'layout':'right'}),
                      ('act_open',{'app':'QQ Music'}),('finish',{'status':'done','say':'好了'})]
        r = await self.turn.claim(PDF,'o5','pdf')
        self.assertEqual(r.status,'done', (r, [x[1] for x in self.rounds]))
        self.assertIn(PDF,self.rounds[0][1]['text'])
        self.assertNotIn('a.pdf',self.rounds[0][1]['text'])
        self.assertIn('a.pdf',self.rounds[1][1]['content'])
        self.assertNotIn('finder_lookup',self.rounds[0][0])
        self.assertNotIn('执行操作队首',self.rounds[0][2])
        self.assertEqual(r.say,'')
        self.assertFalse(self.steps)

    def finder_scroll_context(self):
        b = self.finder_bridge()
        b.showing = True
        b.finder = {**b.finder, 'title': 'Downloads', 'frame': [0, 0, 920, 464]}
        task = Task('t2', '在Finder中进入下载目录，统计PDF文件数量并总结元数据，最后在桌面打开其中两个PDF', origin='o5')
        task.finder_context, task.browser_only = True, False
        explore.prepare(task, (138, 42, 'Downloads'))
        return ToolContext(b, task, self.c)

    async def test_finder_sidebar_point_never_receives_a_wheel(self):
        ctx = self.finder_scroll_context()
        old = ctx.bridge.call
        async def call(method, **args):
            if method == 'see.element_at':
                return {'pid': 138, 'window': {'win': 42}, 'role': 'AXOutline', 'label': 'sidebar'}
            if method == 'act.finder_scroll':
                self.assertEqual(args, dict(pid=138, win=42, title='Downloads', dy=-400))
                return dict(ok=True, verified=True, pid=138, win=42, before=.2, after=.4,
                            view='IconView', content_dy=-301, lines=['file.pdf'])
            self.assertEqual(method, 'see.frontmost')
            return await old(method, **args)
        ctx.bridge.call = call
        with self.assertLogs('genie.skydive', level='INFO') as logs:
            result = await explore.desktop_step(ctx, 'act.scroll', {'target': {'point': [70, 210]}, 'dy': -400})
        self.assertTrue(result['verified'])
        self.assertEqual(result['elements'], 'file.pdf')
        self.assertIn('content_dy=-301', str(logs.output))
        self.assertNotIn('file.pdf', str(logs.output))

    async def test_finder_scroll_rejects_changed_window_before_dispatch(self):
        ctx = self.finder_scroll_context()
        for change in ({'win': 12}, {'title': 'Pictures'}, {'pid': 15}, {'bundle': 'com.apple.Preview'}):
            original = ctx.bridge.finder
            ctx.bridge.finder = {**original, **change}
            with self.assertRaises(ToolError) as error:
                await explore.desktop_step(ctx, 'act.scroll', {'target': {'win': 42}, 'dy': -400})
            self.assertEqual(error.exception.code, 'reobserve')
            ctx.bridge.finder = original
        self.assertFalse(ctx.bridge.acts())

    async def test_finder_scroll_needs_directional_evidence(self):
        for change in ({'after': .5}, {'after': .4}, {'content_dy': 0}, {'content_dy': 300},
                       {'verified': False}, {'win': 53}, {'pid': 9}, {'after': float('nan')}, {'view': 'Sidebar'}):
            with self.subTest(change=change):
                ctx = self.finder_scroll_context()
                front = await ctx.bridge.call('see.frontmost')
                result = dict(ok=True, verified=True, pid=138, win=42, view='ListView', before=.5, after=.7, content_dy=-300)
                ctx.bridge.call = AsyncMock(side_effect=[front, {**result, **change}, front])
                with self.assertRaises(ToolError) as error:
                    await explore.desktop_step(ctx, 'act.scroll', {'target': {'win': 42}, 'dy': -400})
                self.assertEqual(error.exception.code, 'not_verified')
                self.assertEqual([a.args[0] for a in ctx.bridge.call.await_args_list], ['see.frontmost', 'act.finder_scroll'])

    async def test_finder_scroll_boundary_and_old_app_never_fall_back(self):
        for code in ('finder_top', 'finder_bottom', 'finder_fits', 'finder_area', 'stale', 'bad_request'):
            ctx = self.finder_scroll_context()
            front = await ctx.bridge.call('see.frontmost')
            ctx.bridge.call = AsyncMock(side_effect=[front, BridgeError(code, 'no action')])
            with self.assertRaises(ToolError) as error:
                await explore.desktop_step(ctx, 'act.scroll', {'target': {'win': 42}, 'dy': -400})
            self.assertEqual(error.exception.code, 'not_verified' if code == 'bad_request' else 'reobserve')
            self.assertEqual(ctx.bridge.call.await_count, 2)

    async def test_finder_scroll_stale_after_dispatch_is_terminal(self):
        ctx = self.finder_scroll_context()
        front = await ctx.bridge.call('see.frontmost')
        changed = {**front, 'window': {**front['window'], 'title': 'Pictures'}}
        result = dict(ok=True, verified=True, pid=138, win=42, view='ListView', before=.5, after=.7, content_dy=-300)
        ctx.bridge.call = AsyncMock(side_effect=[front, result, changed])
        with self.assertRaises(ToolError) as error:
            await explore.desktop_step(ctx, 'act.scroll', {'target': {'win': 42}, 'dy': -400})
        self.assertEqual(error.exception.code, 'not_verified')
        self.assertEqual(ctx.bridge.call.await_count, 3)

    async def test_finder_scroll_refuses_points_in_another_window(self):
        ctx = self.finder_scroll_context()
        front = await ctx.bridge.call('see.frontmost')
        ctx.bridge.call = AsyncMock(side_effect=[front, {'pid': 138, 'window': {'win': 88}}])
        with self.assertRaises(ToolError) as error:
            await explore.desktop_step(ctx, 'act.scroll', {'target': {'point': [70, 210]}, 'dy': -400})
        self.assertEqual(error.exception.code, 'reobserve')
        self.assertEqual([a.args[0] for a in ctx.bridge.call.await_args_list], ['see.frontmost', 'see.element_at'])

    async def test_finder_two_pdfs_require_document_windows_before_layout(self):
        ctx = self.finder_scroll_context()
        ctx.task.observed = True
        self.assertIn('PDF', explore.missing(ctx.task))
        for method, args in [('act.window_frame', {'win': 42, 'layout': 'left'}),
                             ('act.window_tile', {'wins': [42, 9]})]:
            with self.assertRaises(ToolError) as error:
                await explore.desktop_step(ctx, method, args)
            self.assertEqual(error.exception.code, 'reobserve')
        self.assertFalse(ctx.bridge.acts())

    async def test_finder_layout_rechecks_pdf_identity(self):
        ctx = self.finder_scroll_context()
        ctx.task.documents = {8: (77, 'a.pdf')}
        front = await ctx.bridge.call('see.frontmost')
        for pid, title in ((99, 'a.pdf'), (77, 'b.pdf')):
            ctx.bridge.call = AsyncMock(side_effect=[front, dict(win=8, pid=pid, title=title)])
            with self.assertRaises(ToolError) as error:
                await explore.desktop_step(ctx, 'act.window_frame', {'win': 8, 'layout': 'left'})
            self.assertEqual(error.exception.code, 'reobserve')
            self.assertEqual(ctx.bridge.call.await_count, 2)

    async def test_web(self):
        bg, shown = await self.open_owned_chrome()
        self.wire()
        for engine in ('Bing','百度','Google'):
            with self.subTest(engine=engine):
                self.turn.begin()
                url = {'Bing':'https://www.bing.com/','百度':'https://www.baidu.com/','Google':'https://www.google.com/'}[engine]
                page = dict(url=url,text='首页',controls=[dict(selector='#a',role='combobox',label='搜'),dict(selector='#b',role='submit',label='搜索')])
                async def cdp(action,**p):
                    if action == 'read':
                        return page
                    if action == 'click':
                        page.update(text='今天的新闻 结果',headings=['AI 发展','其他新闻'])
                    return {'verified':True, 'via':'navigation' if action=='click' else 'dom'}
                shown.call.side_effect = cdp
                self.steps = [('browser',dict(action='type',ref=1,text='今天的新闻')),('browser',dict(action='click',ref=2)),
                              ('save_headings',{}),('attach_picture',{}),('finish',dict(status='done',say='好了'))]
                with patch.object(native,'notes',AsyncMock(return_value=Result('done'))) as save, patch.object(native,'picture_note',AsyncMock(return_value=Result('done'))) as attach:
                    r = await self.turn.claim(WEB.format(engine),'o5',engine)
                    self.assertEqual(r.status,'done',(r,self.rounds[-1][1]))
                    save.assert_awaited_once()
                    attach.assert_awaited_once()
                    self.assertNotIn('act_click',self.rounds[-1][0])
                    self.assertFalse(self.steps)

    async def send(self, msg, ident):
        await self.f._delegate(self.client,ident,msg,self.turn,self.turn.epoch)
        return json.loads(self.client.send_tool_result.await_args.args[1])

    async def test_front(self):
        self.mode='front'
        b=self.finder_bridge()
        self.wire()
        await self.turn.transcript('打开 Finder，然后进入下载目录',False)
        self.assertFalse(b.acts())
        self.assertEqual((await self.send('@开 Finder','1'))['status'],'done')
        self.assertIn('Downloads',(await self.send('@进入 下载','2'))['observation'])
        self.assertEqual((await self.send('@进入 下载','2'))['status'],'done')
        self.assertEqual((await self.send(PDF,'3'))['status'],'retry')
        self.assertEqual((await self.send('@shell ls','4'))['status'],'retry')
        self.assertFalse(self.rounds)
        self.assertEqual(len(b.acts()),2)
        self.assertTrue(self.turn.silent)

    async def test_no_fallback(self):
        self.mode='front'
        self.c.submit=AsyncMock()
        self.f.typed_timeout=.01
        await self.f._watch_typed(asyncio.get_running_loop().create_future(),'打开 Finder',[],None)
        self.c.submit.assert_not_called()

    def test_search_without_open(self):
        self.finder_bridge()
        self.assertTrue(explore.is_goal(self.c.skydive,'帮我找一下PDF'))
        self.assertFalse(explore.web_goal(self.c.skydive,'帮我找一下PDF'))
        self.assertFalse(explore.is_goal(self.c.skydive,'打开 Finder'))

    async def test_delegated_fragments_stay_in_their_app(self):
        from genie_core.skydive import zh
        await self.open_owned_chrome()
        lane = self.c.skydive
        for text in ['进入小红书主页', '操控鼠标点击登录页的按钮', '点击屏幕中的二维码', '关闭当前在线协议页面']:
            self.assertTrue(explore.is_goal(lane, text), text)
            self.assertTrue(explore.web_goal(lane, text), text)
        text = '总结 PDF 文件元信息，在桌面左右分屏打开两个 PDF，并打开 QQ Music，将结果展示在卡片上'
        self.assertTrue(explore.is_goal(lane, text))
        self.assertFalse(explore.web_goal(lane, text))
        self.assertEqual(zh.window_layout('将Finder窗口靠左对齐并占满左半屏'), ('left',True))
        self.assertEqual(zh.finder_folder('进入图片目录'), '图片')
        self.assertFalse(zh.finder_folder('进入图片目录然后打开文件'))

    async def test_compound_launch_selects_visible_profile(self):
        self.finder_bridge()
        bg = self.c.skydive.browser
        shown = bg.display = SimpleNamespace(current='owned', call=AsyncMock())
        bg.show_window = AsyncMock(return_value={'verified':True})
        bg.call = AsyncMock()
        self.wire()
        page = dict(url='https://example.com/', text='页面', controls=[])
        shown.call.side_effect = [page, {'verified':True}, page]
        self.steps = [('browser',dict(action='open',url='https://example.com/')), ('finish',dict(status='done'))]
        r = await self.turn.claim('打开 Chrome，然后访问示例网站首页','o5','whole')
        self.assertEqual(r.status, 'done', self.rounds)
        bg.show_window.assert_awaited_once()
        bg.call.assert_not_called()
        self.assertEqual(shown.call.await_count, 3)
        self.assertIs(self.c.skydive.web_target('请在后台打开 Chrome'), bg)

    async def test_spoken_page_scroll_is_one_wheel(self):
        bg, shown = await self.open_owned_chrome()
        self.c.explore = AsyncMock(return_value=Result('done'))
        for first in ('asr', 'o5'):
            self.turn.begin()
            shown.call.reset_mock()
            if first == 'asr':
                await self.turn.transcript('嗯，帮我把网页往下滚动一屏。', False)
            receipt = self.turn.claim('把网页往下滚动一屏', 'o5', first)
            await self.turn.transcript('嗯，帮我把网页往下滚动一屏。', True)
            self.assertEqual((await receipt).status, 'done')
            await self.turn.pending_action
            shown.call.assert_awaited_once_with('scroll', dy=680)
        bg.call.assert_not_called()
        self.c.explore.assert_not_awaited()

    async def test_finder_compound_does_not_block_layout(self):
        self.finder_bridge()
        self.c.explore = AsyncMock(return_value=Result('done'))
        receipt = Result('done')
        receipt.finder_window = (138,42,'Pictures')
        self.c.voice_action = AsyncMock(return_value=receipt)
        await self.turn.transcript('嗯，帮我打开访达进到图片文件夹，然后呢', False)
        folder = self.turn.claim('打开访达并进入图片文件夹', 'o5', 'folder')
        await self.turn.transcript('嗯，帮我打开访达进到图片文件夹，然后呢把这个窗口放到屏幕左半边。', True)
        self.assertEqual(self.turn.consumed, ['open:finder', 'finder:图片', 'window:left'])
        layout = self.turn.claim('把访达窗口放到屏幕左半边', 'o5', 'layout')
        await asyncio.gather(folder, layout)
        self.c.explore.assert_not_awaited()
        self.assertEqual(self.c.voice_action.await_count, 3)
        self.assertEqual(self.c.voice_action.await_args.kwargs['finder_window'], (138,42,'Pictures'))

    def test_navigation_does_not_consume_unparsed_tail(self):
        from genie_core.skydive import zh
        for text in ('打开访达并进入图片文件夹查找照片', '打开访达并进入图片文件夹然后把窗口放到左半边并打开文稿',
                     '把网页往下滚动一屏，然后搜索上海', '把网页往下滚动一屏，然后不要点'):
            self.assertEqual(zh.early_commands(text, final=True, complete=True), [], text)

    def test_input_mask(self):
        from genie_core.debug import log_text
        for text in ['输入测试文字', '一 二 三 四 五 六', '12 34 56', '验证码测试']:
            self.assertNotEqual(log_text(text, True), text)
            self.assertEqual(log_text(text, None), text)
        self.assertEqual(log_text('点击登录按钮', True), '点击登录按钮')

    async def test_close_finder_then_open_chrome(self):
        b = self.finder_bridge()
        b.showing = True
        bg = self.c.skydive.browser
        bg.display = SimpleNamespace(current='owned')
        bg.show_window = AsyncMock(return_value={'verified': True})
        original = b.call
        async def call(method, **p):
            if method == 'see.window':
                return b.finder
            if method == 'act.window_close':
                b.showing = False
            return await original(method, **p)
        b.call = call
        self.wire()
        self.steps = [('act_window_close',dict(win=42)), ('finish',dict(status='done'))]
        r = await self.turn.claim('关闭Finder窗口并打开Chrome浏览器','o5','switch')
        self.assertEqual(r.status,'done', self.rounds)
        self.assertNotIn('browser', self.rounds[0][0])
        self.assertFalse(b.showing)
        bg.show_window.assert_awaited_once()

    async def test_pictures_go_and_readback(self):
        b = self.finder_bridge()
        b.showing = True
        old = b.call
        async def call(method, **p):
            if method == 'act.skydive.pictures':
                b.finder = {**b.finder, 'title':'Pictures'}
            return await old(method, **p)
        b.call = call
        result = await self.turn.claim('进入图片目录','o5','pictures')
        self.assertEqual(result.status, 'done')
        self.assertEqual(result.finder_window, (138,42,'Pictures'))
        self.assertEqual(b.acts(), [('act.skydive.pictures', {'pid':138,'win':42})])

    async def test_card_close_only_observed_and_read_back(self):
        b = self.finder_bridge()
        cards = [dict(id='c_7',title='临摹',frame=[10,50,200,200]), dict(id='cx.external',title='通知')]
        old = b.call
        async def call(method, **p):
            if method == 'ui.cards':
                return {'cards':cards}
            if method == 'ui.card_close':
                self.assertEqual(p['id'], 'c_7')
                cards.pop(0)
                return {}
            return await old(method, **p)
        b.call = call
        self.wire()
        self.steps = [('close_card', {'id':'cx.external'}), ('close_card', {'id':'c_7'}), ('finish',dict(status='done'))]
        r = await self.turn.claim('关闭桌面左侧临摹的卡片窗口','o5','card')
        self.assertEqual(r.status,'done', self.rounds)
        self.assertEqual([c['id'] for c in cards], ['cx.external'])
        self.assertNotIn('act_window_close', self.rounds[0][0])
        self.assertFalse(b.acts())

    async def test_missing_card_parameter_does_not_crash(self):
        self.finder_bridge()
        self.wire()
        ctx = ToolContext(self.c.bridge, Task('anim','丰富卡片动效',origin='o5'), self.c)
        block = SimpleNamespace(name='ui_card', id='ui', input={'id':'c_7'})
        r = await self.c.brain._run_tool(ctx, block, None)
        self.assertTrue(r['is_error'])
        self.assertIn('card', r['content'])

    async def test_read_after_uncertain_effect_keeps_failure(self):
        from genie_core.skydive.browser import BrowserError
        bg, shown = await self.open_owned_chrome()
        self.wire()
        page = dict(url='https://example.com/', controls=[dict(selector='#box',role='checkbox',label='选项')])
        shown.call.side_effect = [page, BrowserError('未观察到目标状态变化'), page, {'jpeg_b64':'AA=='}]
        self.steps = [('browser', dict(action='click',ref=1)), ('browser',dict(action='read')),
                      ('browser',dict(action='screenshot')), ('browser',dict(action='click',ref=1)),
                      ('finish',dict(status='failed',say='未核实'))]
        r = await self.turn.claim('操控鼠标点击选项','o5','effect')
        self.assertEqual(r.status, 'failed')
        self.assertEqual([a.args[0] for a in shown.call.await_args_list], ['read','click','read','screenshot'])
        self.assertFalse(self.steps)
        bg.call.assert_not_called()

    async def test_native_explicit_mouse_uses_hands_not_axpress(self):
        b = self.finder_bridge()
        b.showing = True
        self.wire()
        t = Task('mouse','用鼠标点击选项', origin='o5')
        t.exploring, t.browser_only = True, False
        explore.prepare(t, None)
        old = b.call
        async def call(method, **p):
            if method == 'see.describe':
                return dict(pid=138, label='选项',frame=[110,110,80,25])
            if method == 'see.element_at':
                return dict(pid=138,window={'win':42})
            return await old(method, **p)
        b.call = call
        await self.c.brain.registry.get('act_press').handler(ToolContext(b,t,self.c), {'target':{'el':'el_7'}})
        self.assertEqual([name for name,_ in b.acts()], ['act.click'])
        self.assertEqual(b.acts()[0][1]['expected_win'], 42)

    async def test_visible_mouse_gate(self):
        from genie_core.skydive.browser import Browser, BrowserError
        url = 'https://example.com/'
        for scenario in ('click', 'type', 'scroll', 'covered', 'hover_changed', 'tab_switched', 'cancel'):
            with self.subTest(scenario=scenario):
                b = Browser(visible=True)
                b.proc = SimpleNamespace(pid=111, returncode=None)
                b._visible_tab = AsyncMock(return_value='t')
                b.current = 't'
                b._rpc = AsyncMock()
                aim = False
                committed = False
                async def bridge(method, **p):
                    nonlocal aim, committed
                    if method == 'see.frontmost':
                        return dict(pid=222 if scenario == 'covered' else 111, window=dict(win=42))
                    if method == 'act.web_aim':
                        self.assertEqual(p,dict(pid=111,win=42,size=[800,600],point=[400,300]))
                        aim = True
                        if scenario == 'cancel':
                            b.cancel()
                        return dict(aim='one')
                    self.assertEqual(method,'act.web_commit')
                    self.assertTrue(aim and not committed)
                    self.assertEqual(p.get('dy'), 360 if scenario == 'scroll' else None)
                    self.assertEqual(p['aim'],'one')
                    committed = True
                    return dict(dispatched=True)
                b.hands = SimpleNamespace(call=bridge)
                async def evaluate(expr):
                    if 'visualViewport.scale' in expr:
                        return [800,600,1,'visible',not (aim and scenario=='tab_switched'),url]
                    if expr == 'location.href':
                        return url
                    if expr == 'scrollY':
                        return 360 if committed else 0
                    if expr.startswith('[innerWidth/2'):
                        return [400,300]
                    if expr.startswith('document.activeElement===') or 'e.select()' in expr:
                        return committed
                    return dict(x=401 if aim and scenario=='hover_changed' else 400,y=300,
                                hit=True,submit=False,search=False,label='选项',editable=True,
                                state=[url, '', 'test' if committed else ''])
                b._eval = evaluate
                if scenario in ('click','type','scroll'):
                    r = await b.call(scenario, selector='#box', text='test',expected_tab='t')
                    self.assertTrue(r['verified'] and committed)
                else:
                    with self.assertRaises(BrowserError):
                        await b.call('click',selector='#box',expected_tab='t')
                    self.assertFalse(committed)
                self.assertEqual([a.args[0] for a in b._rpc.await_args_list], ['Input.insertText'] if scenario=='type' else [])

    async def test_no_finish_without_results(self):
        await self.open_owned_chrome()
        self.wire()
        task = Task('web', WEB.format('Bing'), origin='o5')
        task.exploring = task.browser_only = task.web_search = task.skydive_mutation = True
        explore.prepare(task, None)
        task.action_verified = True
        ctx = ToolContext(self.b, task, self.c)
        finish = guard.Guard.block(0,status='done',say='好了')
        reply = await self.c.brain._run_tool(ctx, finish, None)
        self.assertTrue(reply['is_error'])
        self.assertIsNone(task.result)
        task.receipts.update(task.extras)
        task.web_view = SimpleNamespace(result_seen=True)
        task.review = True
        self.assertTrue((await self.c.brain._run_tool(ctx, finish, None))['is_error'])
        self.assertIsNone(task.result)

    async def test_retry_after_empty_first_screen(self):
        self.finder_bridge()
        self.wire()
        self.steps = [('finish',dict(status='failed',say='首屏没有')), ('see_ax_tree',{}),
                      ('finish',dict(status='failed',say='没有核实到'))]
        await self.turn.transcript('打开 Finder，进入下载目录，找一下PDF',True)
        result = await self.turn.claim('找一下PDF','o5','search')
        self.assertEqual(result.status,'failed')
        self.assertFalse(self.steps)
        self.assertNotIn('shell',self.rounds[0][0])
        self.assertNotIn('ui_card',self.rounds[0][0])

    async def test_stale_front_and_explicit_stop(self):
        self.mode = 'front'
        b = self.finder_bridge()
        self.c.skydive.browser.cancel = lambda: None
        self.wire()
        await self.f._delegate(self.client, 'old', '@开 Finder', self.turn, self.turn.epoch - 1)
        self.assertFalse(b.acts())
        self.assertEqual((await self.send('取消', 'stop'))['status'], 'cancelled')
        self.assertEqual((await self.send('@开 Finder', 'new'))['status'], 'cancelled')
        self.assertFalse(b.acts())
        self.assertFalse(self.rounds)

    def test_mode_switch_isolated(self):
        script = """
import os
import tempfile
from unittest.mock import Mock, patch
from genie_core import settings, rpc
from genie_core.o5.client import front_tools, task_prompt
with tempfile.TemporaryDirectory() as d:
    store = settings.use_dir(d)
    assert 'front.cua_mode' in rpc.CORE_KEYS
    assert settings.cua_mode() == 'explore'
    server = rpc.SettingsRPC(Mock(), Mock(), front=Mock())
    server.push_status = Mock()
    for mode in ['off', 'explore']:
        changed = store.set({'front.cua_mode':mode})
        assert server._apply(changed, False) == 'core'
        store.reload()
        assert settings.cua_mode() == mode
        if mode == 'off':
            assert not front_tools() and '电脑操作已关闭' in task_prompt()
            with patch.dict(os.environ, SKYDIVE_CUA_MODE='queue'):
                assert settings.chat_only()
        else:
            assert front_tools()[0]['function']['name'] == 'delegate_task'
    for old in ['queue', 'front']:
        store.path.write_text('{"front.cua_mode":"' + old + '"}')
        store.reload()
        assert settings.cua_mode() == 'explore'
    try:
        store.set({'front.cua_mode':'bad'})
    except settings.Invalid:
        pass
    else:
        raise AssertionError('invalid mode accepted')
"""
        subprocess.run([sys.executable, '-c', script], check=True, env={**os.environ,
                       'GENIE_SKYDIVE':'1,planner', 'PYTHONPATH':str(Path(__file__).resolve().parents[1])})


if __name__=='__main__':
    unittest.main()
