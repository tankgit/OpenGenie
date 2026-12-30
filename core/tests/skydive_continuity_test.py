"""Voice/Brain continuity tests. --live-model sends synthetic UI observations only."""

from __future__ import annotations

import asyncio
import json
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core import settings
from genie_core.brain import Brain, BrainLLM
from genie_core.bridge import BridgeError
from genie_core.config import Config, load
from genie_core.tasks import Task
from genie_core.conductor import Conductor
from genie_core.o5.front import O5Front
from genie_core.skydive import FastLane, explore, native, verify, zh
from genie_core.skydive.browser import register as register_browser, BrowserError, StaleControl
from genie_core.skydive.listing import Traversal
from genie_core.skydive.safari import Safari
from genie_core.skydive.voice import structured_action, structured_action_requires_delegate, nav_key
from genie_core.tools import Registry, ToolError, coord, desktop
from skydive_targeting_test import Script, run_case, ListBridge, RELOCATED

PDF = '打开Finder进入下载目录，统计PDF文件数量，展示对应的元信息，在桌面打开其中2个PDF，左边放一个右边放一个占满屏幕，最后打开QQ Music'
IMAGE = '打开Finder，进入图片目录，然后帮我打开第一张图片'
WEB = '打开Safari浏览器，在百度搜索今日新闻并查找AI相关内容，存入备忘录；打开Finder Pictures目录找一张图存入备忘录'
DONE = ('finish', {'status': 'done'})


def page(before=0.585250, after=0.585250):
    rows = []
    names = (
        [(10, 'alpha.PDF', '1 MB'), (11, 'beta.pdf', '2 MB')]
        if after < 0.3
        else [(11, 'beta.pdf', '2 MB'), (12, 'gamma.pdf', '3 MB')]
    )
    if after > 0.8:
        names = [(12, 'gamma.pdf', '3 MB'), (13, 'wrong.pdf.part', '4 MB')]
    for i, (n, name, size) in enumerate(names):
        y = 222 + i * 40
        rows.extend(
            [
                f'[el_{n}] AXCell "{name}" (310,{y} 190×22) focused',
                f'[el_{n + 100}] AXCell "{size}" (510,{y} 100×22)',
                f'[el_{n + 200}] AXCell "2026-12-18" (620,{y} 110×22)',
                f'[el_{n + 300}] AXStaticText value="{name}" (312,{y} 150×22)',
            ]
        )
    return dict(
        ok=True,
        verified=True,
        pid=138,
        win=42,
        before=before,
        after=after,
        travel=739.0,
        viewport=[300, 182, 700, 384],
        view='ListView',
        lines=rows,
        truncated=False,
        content='el_5',
        content_dy=round((before - after) * 739 * 2) / 2,
    )


class Desktop:
    def __init__(self, image=False):
        self.image = image
        self.position = 0.585250
        self.acts, self.cards, self.layouts, self.pages = [], {}, {}, []
        self.finder = dict(
            win=42,
            pid=138,
            app='Finder',
            bundle='com.apple.finder',
            frame=[100, 100, 920, 464],
            title='Pictures' if image else 'Downloads',
        )
        self.windows = {42: self.finder}
        self.front = self.finder
        self.delayed = 0
        self.wrong = False
        self.lines = ['[el_7] AXImage "Photo.JPG" (510,220 42×22)'] if image else page()['lines']
        self.web = None
        self.keyword = ''

    def fire(self, *args, **kwargs):
        pass

    async def call(self, method, **p):
        if method.startswith('act.'):
            self.acts.append((method, p))
        if method == 'sys.status':
            return {
                'hands': True,
                'locked': False,
                'pointer': [120, 110],
                'displays': [{'frame': [0, 0, 1512, 982], 'scale': 2}],
            }
        if method == 'see.frontmost':
            if self.delayed:
                self.delayed -= 1
                return {**self.finder, 'window': self.finder}
            return {**self.front, 'window': self.front}
        if method == 'see.windows':
            return {'windows': list(self.windows.values())}
        if method == 'see.window':
            return self.windows[p['win']]
        if method == 'see.ax_tree':
            rows = self.lines if self.front is self.finder else ['[el_81] AXStaticText "Preview" (200,180 80×22)']
            return dict(lines=rows, count=len(rows))
        if method == 'see.describe':
            el = p['target']['el']
            for line in self.lines:
                if line.startswith('[' + el + ']'):
                    return dict(pid=138, label=line.split('"')[1], frame=[310, 222, 160, 22], role='AXCell')
            raise BridgeError('stale', 'not visible')
        if method == 'see.element_at':
            return dict(pid=self.front['pid'], window=self.front)
        if method == 'act.finder_scroll':
            assert self.front is self.finder and p['win'] == 42
            if 'content' in p:
                assert p['content'] == 'el_5' and p['position'] == self.position
            old = self.position
            self.position = min(0.999825, max(0.0, old - p['dy'] / 739))
            if old == self.position and p['dy']:
                raise BridgeError('finder_bottom' if p['dy'] < 0 else 'finder_top', 'boundary')
            self.pages.append(self.position)
            result = page(old, self.position)
            self.lines = result['lines']
            return result
        if method == 'act.click':
            assert self.front is self.finder and p['count'] == 2 and p['expected_win'] == 42
            n = int(p['target']['el'][3:])
            name = (await self.call('see.describe', target=p['target']))['label']
            self.front = dict(
                pid=2,
                win=n + 50,
                app='Preview',
                bundle='com.apple.Preview',
                frame=[10, 30, 620, 800],
                title='unrelated' if self.wrong else name.rsplit('.', 1)[0],
            )
            self.windows[n + 50] = self.front
            self.delayed = 2 if self.image else 0
            return {'ok': True}
        if method == 'act.window_focus':
            self.front = self.windows[p['win']]
            return {'ok': True}
        if method in ('act.window_tile', 'act.window_frame'):
            if 'wins' in p:
                self.layouts = dict(zip(p['wins'], p.get('layouts') or ['left', 'right']))
            else:
                self.layouts[p['win']] = p.get('layout')
            for win, layout in self.layouts.items():
                self.windows[win]['frame'] = [8 if layout == 'left' else 760, 41, 744, 846] if layout else p['frame']
            return {'ok': True, 'verified': True, 'layouts': self.layouts}
        if method == 'act.open':
            assert p.get('skydive_exact')
            name = p['app']
            bundle = {
                'Safari': 'com.apple.Safari',
                'QQMusic': 'com.tencent.QQMusicMac',
                'Calculator': 'com.apple.calculator',
            }[name]
            self.front = dict(pid=3, win=90, app=name, bundle=bundle, frame=[0, 50, 800, 600], title=name)
            self.windows[90] = self.front
            return {'ok': True, 'pid': 3, 'bundle': bundle}
        if method == 'act.safari':
            if p['action'] == 'open':
                assert p.get('pid') == 3 and self.front['bundle'] == 'com.apple.Safari'
                self.web = dict(
                    url='https://www.baidu.com/',
                    title='百度',
                    text='百度',
                    ready=True,
                    controls=[
                        dict(selector='el_220', label='搜索', role='search'),
                        dict(selector='el_221', label='百度一下', role='button'),
                    ],
                )
                return dict(window='private', dispatched=True)
            assert p['window'] == 'private'
            if p['action'] == 'read':
                return self.web
            if p['action'] == 'type':
                self.keyword = p['text']
                return dict(verified=True, can_enter=False)
            if p['action'] == 'click':
                self.web = dict(
                    url='https://www.baidu.com/s',
                    title=self.keyword + ' - 百度搜索',
                    ready=True,
                    text=self.keyword + '的搜索结果',
                    headings=['AI 新品发布', '其他新闻'],
                    controls=[],
                )
                return dict(dispatched=True)
        if method == 'ui.card':
            self.cards[p['id']] = p['card']
            return {'id': p['id']}
        if method == 'ui.card_health':
            return dict(
                shown=True,
                state='shown',
                title=self.cards[p['id']]['title'],
                snapshot='test',
                size=dict(w=300, h=400),
            )
        raise BridgeError('unavailable', 'Synthetic desktop')


def harness(b, llm):
    registry = Registry()
    desktop.register(registry)
    coord.register(registry)
    front = O5Front(None, b)
    front.client = SimpleNamespace(send_event=AsyncMock(), send_tool_result=AsyncMock())
    brain = Brain(llm, registry, '你是桌面助手，只使用提供的工具。')
    c = Conductor(Config(), b, brain, front)
    front.conductor = c
    c.cfg = SimpleNamespace(has_llm=True)
    c.action_brain = brain
    c._finish = AsyncMock()
    chrome = SimpleNamespace(
        current='already-open', call=AsyncMock(side_effect=AssertionError('wrong browser')), cancel=lambda: None
    )
    c.skydive = FastLane(b, native=True, browser=chrome, record_metrics=False)
    native.register_finder(registry, c.skydive)
    register_browser(registry, c.skydive)
    explore.register(registry)
    turn = front._turn()
    turn.begin()
    return c, turn


async def run_goal(b, llm, goal):
    c, turn = harness(b, llm)
    with (
        patch.object(settings, 'get', side_effect=lambda k: k == 'behavior.act_directly'),
        patch.object(settings, 'cua_mode', return_value='explore'),
    ):
        if goal in (PDF, IMAGE):
            await turn.transcript('打开 Finder，进入' + ('图片' if b.image else '下载') + '目录，', False)
            await turn.pending_open
        if goal == WEB:
            await turn.transcript('打开saffari浏览器，', False)
            await turn.pending_open
        result = await turn.claim(goal, 'o5', 'goal')
    c.skydive.browser.call.assert_not_awaited()
    return result


class Continuity(unittest.IsolatedAsyncioTestCase):
    async def test_image_switch_and_delayed_title(self):
        b = Desktop(True)
        result = await run_goal(b, Script(('act_click', dict(target={'el': 'el_7'}, count=2)), DONE), IMAGE)
        self.assertEqual(result.status, 'done', result)
        self.assertEqual(sum(m == 'act.click' for m, _ in b.acts), 1)

    async def test_image_wrong_title_never_replays(self):
        b = Desktop(True)
        b.wrong = True
        click = ('act_click', dict(target={'el': 'el_7'}, count=2))
        with patch('genie_core.skydive.explore.asyncio.sleep', new=AsyncMock()):
            result = await run_goal(b, Script(click, click), IMAGE)
        self.assertEqual(result.status, 'failed')
        self.assertEqual(sum(m == 'act.click' for m, _ in b.acts), 1)

    def test_authoritative_document_over_title(self):
        old = dict(pid=3, window={'win': 10})
        new = dict(pid=3, window={'win': 11, 'title': 'Photo'}, document_name='Other.jpg')
        self.assertFalse(verify.opened_document(old, new, 'Photo.jpg'))
        new.update(document_name='PHOTO.jpg')
        self.assertTrue(verify.opened_document(old, new, 'Photo.jpg'))
        new['window']['win'] = 10
        self.assertFalse(verify.opened_document(old, new, 'Photo.jpg'))

    async def test_scan_resume_layout_and_music(self):
        b = Desktop()
        model = Script(
            ('finder_lookup', dict(name='PDF', extension=True, scope='all')),
            ('show_summary', dict(text='should use measured values')),
            ('act_click', dict(target={'el': 'el_12'}, count=2)),
            ('act_window_focus', dict(win=42)),
            ('finder_lookup', dict(name='alpha.PDF', scope='locate')),
            ('act_click', dict(target={'el': 'el_10'}, count=2)),
            ('act_window_tile', dict(wins=[62, 60])),
            ('act_open', dict(app='QQ Music')),
            DONE,
        )
        result = await run_goal(b, model, PDF)
        self.assertEqual(result.status, 'done', (result, [str(x[0])[:210] for x in model.outputs]))
        self.assertEqual(b.layouts, {62: 'left', 60: 'right'})
        self.assertEqual(b.front['app'], 'QQMusic')
        self.assertEqual(b.pages[0], 0.585250)
        self.assertIn(0, b.pages)
        self.assertIn(0.999825, b.pages)
        self.assertEqual(len(b.cards), 1)
        summary = str(b.cards)
        self.assertIn('3 个', summary)
        self.assertIn('1 MB', summary)
        self.assertNotIn('wrong.pdf.part', summary)
        self.assertNotIn('should use', summary)

    def test_incomplete_or_changed_list_not_counted(self):
        for bad in (
            dict(content='el_2'),
            dict(travel=120),
            dict(before=0.1),
            dict(content_dy=6),
            dict(after=float('nan')),
        ):
            s = Traversal()
            s.accept(page(0, 0), 0, 'pdf', True)
            with self.assertRaises(ToolError):
                s.accept({**page(0, 0.4), **bad}, -300, 'pdf', True)
            self.assertFalse(s.complete)
        s = Traversal()
        s.accept({**page(0, 0), 'truncated': True}, 0, 'pdf', True)
        s.accept(page(0, 0.5), -369.5, 'pdf', True)
        s.accept(page(0.5, 0.999825), -369.5, 'pdf', True)
        self.assertFalse(s.complete)

    async def test_uncertain_scroll_can_continue_without_repeating(self):
        b = ListBridge()
        scroll = ('act_scroll', {**RELOCATED, 'dy': -300})
        model = Script(scroll, scroll, ('see_ax_tree', {}), ('act_click', RELOCATED), DONE)
        result = await run_case(b, model)
        self.assertEqual(result.status, 'done', result)
        self.assertEqual([m for m, _ in b.acts], ['act.scroll', 'act.click'])

    async def test_named_app_fast_lane(self):
        for request, app in [
            ('打开 Safari 浏览器', 'Safari'),
            ('帮我打开saffari', 'Safari'),
            ('打开计算器', 'Calculator'),
            ('打开QQ Music', 'QQMusic'),
        ]:
            b = Desktop()
            c, turn = harness(b, None)
            with (
                patch.object(settings, 'get', side_effect=lambda k: k == 'behavior.act_directly'),
                patch.object(settings, 'cua_mode', return_value='explore'),
            ):
                await turn.transcript(request, False)
                result = await turn.claim(request, 'o5', app)
            self.assertEqual(result.status, 'done', request)
            self.assertEqual(b.acts, [('act.open', {'app': app, 'skydive_exact': True})])
            self.assertFalse(c.skydive.visible_chrome)

    def test_named_app_negation_and_routing(self):
        self.assertEqual(structured_action({'open_app': 'Safari'}), '@开 Safari')
        self.assertTrue(structured_action_requires_delegate({'open_app': 'Chrome'}, '打开Safari'))
        self.assertEqual(nav_key('打开saffari浏览器'), 'open:safari')
        for text in (
            '在后台打开Safari',
            '不要打开 Safari',
            '打开Safari书签',
            '如何打开 Safari',
            '输入打开Safari',
            '打开Safari吗？',
            '打开终端',
        ):
            self.assertEqual(zh.early_commands(text, final=False), [], text)
        self.assertIsNone(zh.named_browser('在Google搜索Safari'))

    async def test_safari_compound_keeps_profile_and_extras(self):
        b = Desktop()
        model = Script(
            ('browser', dict(action='open', url='https://www.baidu.com/')),
            ('browser', dict(action='type', ref=1, text='今日新闻')),
            ('browser', dict(action='click', ref=2)),
            ('save_headings', {}),
            ('attach_picture', {}),
            DONE,
        )

        async def save(c, data):
            self.assertEqual(data.selected(), ('AI 新品发布',))
            return SimpleNamespace(status='done')

        with (
            patch.object(native, 'notes', save),
            patch.object(native, 'picture_note', AsyncMock(return_value=SimpleNamespace(status='done'))) as attach,
        ):
            result = await run_goal(b, model, WEB)
        self.assertEqual(result.status, 'done', (result, model.outputs))
        self.assertEqual(sum(m == 'act.open' for m, _ in b.acts), 1)
        attach.assert_awaited_once()

    async def test_safari_rejects_wrong_destination_or_duplicate_query(self):
        b = Desktop()
        s = Safari(b, WEB)
        with self.assertRaises(StaleControl):
            await s.call('open', url='https://www.google.com/')
        await s.call('open', url='https://www.baidu.com/')
        target = dict(selector='el_220', expected_control=(b.web['url'], 'search', '搜索'))
        with self.assertRaises(StaleControl):
            await s.call('type', text='unrelated', **target)
        await s.call('type', text='今日新闻', **target)
        with self.assertRaises(StaleControl):
            await s.call('type', text='今日新闻', **target)
        with self.assertRaises(BrowserError):
            await s.call('read', expected_tab='different')

    async def test_safari_waits_for_render_and_never_resubmits(self):
        s = Safari(Desktop(), WEB)
        s.current = 'private'
        s.origin = 'baidu.com'
        shell = dict(ready=True, url='https://www.baidu.com/s', headings=[], text='loading')
        s._call = AsyncMock(side_effect=[shell, dict(shell, headings=['result'])])
        result = await s._read(previous='https://www.baidu.com/')
        self.assertEqual(result['headings'], ['result'])
        self.assertEqual([x.args[0] for x in s._call.await_args_list], ['read', 'read'])

    async def test_layout_waits_for_ready_not_second_gesture(self):
        b = Desktop()
        c, _ = harness(b, None)
        t = Task('layout', PDF)
        t.browser_only = False
        t.finder_context = True
        explore.prepare(t, None)
        t.documents = {60: (2, 'alpha')}
        b.windows[60] = dict(win=60, pid=2, title='alpha')
        old = b.call
        checks = 0

        async def call(method, **params):
            nonlocal checks
            if method == 'see.window':
                checks += 1
                return dict(b.windows[60], layout_ready=checks >= 3)
            return await old(method, **params)

        b.call = call
        result = await explore.desktop_step(
            SimpleNamespace(bridge=b, task=t, conductor=c), 'act.window_frame', dict(win=60, layout='left')
        )
        self.assertTrue(result['verified'])
        self.assertEqual(checks, 3)
        self.assertEqual(len(b.acts), 1)
        self.assertEqual(b.acts[0][1]['expected_windows'], {'60': dict(pid=2, title='alpha')})

    async def test_non_safari_web_is_not_chrome(self):
        b = Desktop()
        c, turn = harness(b, None)
        with patch.object(settings, 'cua_mode', return_value='explore'):
            for goal in ('用 Firefox 搜索今日新闻', '在后台打开 Safari 浏览器'):
                r = await turn.claim(goal, 'o5', goal)
                self.assertEqual(r.status, 'failed')
                turn.begin()
        self.assertEqual(b.acts, [])
        c.skydive.browser.call.assert_not_awaited()


async def live():
    cfg = load()
    if not cfg.has_llm:
        raise SystemExit('No configured Brain')
    llm = BrainLLM(cfg)
    try:
        for goal in (IMAGE, PDF, WEB):
            started = time.monotonic()
            calls = []
            b = Desktop(goal == IMAGE)

            async def turn(system, messages, tools, on_tool_use):
                msg = await llm.turn(system, messages, tools, on_tool_use)
                calls.extend([dict(name=x.name, args=x.input) for x in msg.content if x.type == 'tool_use'])
                return msg

            with (
                patch.object(native, 'notes', AsyncMock(return_value=SimpleNamespace(status='done'))),
                patch.object(native, 'picture_note', AsyncMock(return_value=SimpleNamespace(status='done'))),
            ):
                r = await run_goal(b, SimpleNamespace(turn=turn), goal)
            print(
                json.dumps(
                    dict(
                        model=cfg.model,
                        status=r.status,
                        say=r.say,
                        calls=calls,
                        layouts=b.layouts,
                        pages=len(b.pages),
                        summary=bool(b.cards),
                        front=b.front['app'],
                        elapsed=round(time.monotonic() - started, 2),
                    ),
                    ensure_ascii=False,
                ),
                flush=True,
            )
    finally:
        await llm.client.close()


if __name__ == '__main__':
    if sys.argv[1:] == ['--live-model']:
        asyncio.run(live())
    else:
        unittest.main()
