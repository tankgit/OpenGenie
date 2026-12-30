"""In-process queue replay. No App, credentials, network, or audio."""
import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import skydive_guard_test as guard
from genie_core.o5.client import DELEGATE_TOOL, front_tools
from genie_core.skydive import browser, findings, zh
from genie_core.tasks import Result, Task


class Queue(unittest.IsolatedAsyncioTestCase):
    setUp = guard.Guard.setUp
    finder_bridge = guard.Guard.finder_bridge
    open_owned_chrome = guard.Guard.open_owned_chrome
    def wire_web_brain(self, turn):
        guard.Guard.wire_web_brain(self, turn)
        from genie_core.skydive.explore import register as register_exploration
        register_exploration(self.c.brain.registry)

    @staticmethod
    def block(i, **args):
        name = args.pop('name', 'finish' if 'status' in args else 'browser')
        data = dict(type='tool_use', name=name, id=str(i), input=args)
        return SimpleNamespace(**data, model_dump=lambda **_: data)

    async def asyncSetUp(self):
        self.direct = patch('genie_core.settings.get', side_effect=lambda k: k == 'behavior.act_directly')
        self.direct.start()
        self.addCleanup(self.direct.stop)
        self.bg, self.shown = await self.open_owned_chrome()
        self.bg.show_window.reset_mock()
        self.client = self.f.client
        self.client.send_tool_result = AsyncMock()
        self.client.send_event = AsyncMock()

    async def code(self, text, ident):
        await self.f._delegate(self.client, ident, text, self.turn, self.turn.epoch)
        return json.loads(self.client.send_tool_result.await_args.args[1])

    def test_short_code_grammar(self):
        with patch.dict(os.environ, GENIE_SKYDIVE='off'):
            self.assertEqual(front_tools(), [DELEGATE_TOOL])
        with patch.dict(os.environ, GENIE_SKYDIVE='planner'):
            self.assertIn('@搜', front_tools()[0]['function']['description'])
            self.assertNotIn('@搜', DELEGATE_TOOL['function']['description'])
        for bad in ('@开 Chrome 然后点登录','@点 继续，打开邮件','@点 付款并点击确认','@搜 123456789','@搜 密码',
                    '@开 Terminal','@搜 x;ls','@点 发送\n确认','@运行 脚本','@点 登录然后删除','@点 登录并发送'):
            self.assertEqual(zh.atomic(bad), '', bad)
        self.assertEqual(zh.atomic('@开 Google'), zh.GOOGLE)
        self.assertIsNone(zh.atomic('查记忆：上次的主题'))

    async def test_ack_precedes_completion_and_no_idle_calls(self):
        start, release = asyncio.Event(), asyncio.Event()
        async def wait(*a, **kw):
            start.set()
            await release.wait()
            return Result('done')
        self.c.channel_task = AsyncMock(side_effect=wait)
        r = await asyncio.wait_for(self.code('@搜 今天的新闻','a'), .2)
        self.assertEqual(r, {'status':'queued','say':'','silent':True})
        await asyncio.wait_for(start.wait(), .2)
        await self.code('@搜 今天的新闻','a')
        await self.code('@下','b')
        self.shown.call.assert_not_called()
        release.set()
        self.assertEqual((await self.turn.pending_action).status, 'done')
        self.c.channel_task.assert_awaited_once()
        self.shown.call.assert_awaited_once()
        self.assertIsNone(self.turn.queue.worker)
        self.client.send_event.assert_not_awaited()

    async def test_plain_operation_delegate_ack_precedes_background_completion(self):
        start, release = asyncio.Event(), asyncio.Event()

        async def wait(*a, **kw):
            start.set()
            await release.wait()
            return Result('done')

        self.c.channel_task = AsyncMock(side_effect=wait)
        r = await asyncio.wait_for(self.code('搜索一下今天的新闻', 'plain'), .2)
        self.assertEqual(r, {'status': 'queued', 'say': '', 'silent': True})
        await asyncio.wait_for(start.wait(), .2)
        self.assertFalse(self.turn.calls['plain'].done())
        release.set()
        self.assertEqual((await asyncio.wait_for(self.turn.calls['plain'], .2)).status, 'done')
        self.assertIsNone(self.turn.queue.worker)
        self.client.send_event.assert_not_awaited()

    async def test_plain_operation_failure_is_announced_once(self):
        self.c.channel_task = AsyncMock(return_value=Result('failed', say='没有核实到搜索结果。'))
        r = await asyncio.wait_for(self.code('搜索一下今天的新闻', 'failure'), .2)
        self.assertEqual(r, {'status': 'queued', 'say': '', 'silent': True})
        self.assertEqual((await asyncio.wait_for(self.turn.calls['failure'], .2)).status, 'failed')
        await asyncio.sleep(.01)
        self.client.send_event.assert_awaited_once()
        self.assertIn('没有核实到搜索结果', str(self.client.send_event.await_args))

    async def test_speculative_failure_waits_for_late_compound_delegate(self):
        failed = asyncio.create_task(asyncio.sleep(0, result=Result('failed', say='网页操作未生效。')))
        self.turn.watch(failed, self.turn.epoch, speculative=True)
        await failed
        await asyncio.sleep(.08)
        self.client.send_event.assert_not_awaited()

        # A later O5 compound delegate owns the same sentence. The speculative
        # partial error must not leak to the user while that delegate verifies it.
        self.turn.o5_took_over = True
        await asyncio.sleep(.08)
        self.client.send_event.assert_not_awaited()

        # Without takeover, a final partial failure is still reported.
        self.turn.begin()
        self.turn.final = True
        failed = asyncio.create_task(asyncio.sleep(0, result=Result('failed', say='网页操作未生效。')))
        self.turn.watch(failed, self.turn.epoch, speculative=True)
        await failed
        await asyncio.sleep(.08)
        self.client.send_event.assert_awaited_once()

    async def test_unrelated_delegate_does_not_hide_speculative_failure(self):
        self.c.voice_action = AsyncMock(return_value=Result('failed', say='操作失败。'))
        with patch.dict(os.environ, {'SKYDIVE_SPECULATIVE_FAILURE_GRACE_MS': '500'}):
            old = self.turn.claim('打开 Finder', 'asr')
            await old
            # This is a later, unrelated O5 request. It must not take ownership
            # of the Finder speculative receipt or suppress its error.
            self.turn.claim('打开 Google', 'o5', 'later')
            await asyncio.sleep(.65)
        self.client.send_event.assert_awaited_once()
        self.assertIn('操作失败', str(self.client.send_event.await_args))

    async def test_matching_delegate_takes_over_only_its_speculative_failure(self):
        self.c.voice_action = AsyncMock(return_value=Result('failed', say='网页操作未生效。'))
        with patch.dict(os.environ, {'SKYDIVE_SPECULATIVE_FAILURE_GRACE_MS': '500'}):
            old = self.turn.claim('打开 Google', 'asr')
            await old
            # The O5 wording has extra context, but it contains the same
            # already-heard Google clause and should own that failure report.
            self.turn.claim('在 Chrome 打开 Google', 'o5', 'same')
            await asyncio.sleep(.65)
        self.client.send_event.assert_not_awaited()

    async def test_google_open_can_run_after_visible_chrome_launch_failed(self):
        self.c.voice_action = AsyncMock(side_effect=[
            Result('failed', say='没看到独立 Chrome 窗口。'),
            Result('done'),
        ])
        first = self.turn.claim('打开 Chrome', 'asr')
        second = self.turn.claim('打开 Google', 'asr')
        self.assertEqual((await first).status, 'failed')
        self.assertEqual((await second).status, 'done')
        self.assertEqual([call.args[0] for call in self.c.voice_action.await_args_list], ['打开 Chrome', '打开 Google'])

    async def test_short_code_ignores_quick_tool_and_rejects_invalid(self):
        with patch('genie_core.o5.front.quick.handle', side_effect=AssertionError):
            self.assertEqual((await self.code('@开 Chrome，打开 Finder','bad'))['status'], 'failed')
            self.assertFalse(self.turn.queue.worker)
            self.assertFalse(self.shown.call.called)

    async def test_confirmation_cannot_become_a_short_code(self):
        question = Task('wait', 'confirm')
        question.begin_question()
        self.c.tasks['wait'] = question
        self.assertEqual((await self.code('@下', 'question'))['status'], 'need_input')
        self.assertTrue(question.waiting_answer)
        question.answer(False)
        self.shown.call.assert_not_called()

    async def test_stop_cancels_pending_and_running(self):
        self.bg.cancel = lambda: None
        self.c.channel_task = AsyncMock(side_effect=lambda *a, **kw: None)
        async def wait(*a, **kw):
            await asyncio.sleep(20)
        self.c.channel_task.side_effect = wait
        await self.code('@搜 今天的新闻','s')
        await self.code('@下','other')
        await asyncio.sleep(.01)
        await self.turn.transcript('停一下，', False)
        jobs = [self.turn.calls[k] for k in ('s','other')]
        self.assertEqual([r.status for r in await asyncio.wait_for(asyncio.gather(*jobs), .2)], ['cancelled']*2)
        self.shown.call.assert_not_called()

    async def test_new_voice_turn_keeps_old_action_until_explicit_stop(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def old_action(*args, **kwargs):
            started.set()
            await release.wait()
            return Result('done')

        self.c.voice_action = AsyncMock(side_effect=old_action)
        old = self.turn.claim('打开 Finder', 'asr')
        await asyncio.wait_for(started.wait(), .2)
        self.turn.begin()
        self.c.voice_action = AsyncMock(return_value=Result('done'))
        new = self.turn.claim('向下滚动', 'asr')
        await asyncio.sleep(0)
        self.assertFalse(old.done())
        await self.turn.transcript('停一下', False)
        self.assertEqual((await asyncio.wait_for(old, .2)).status, 'cancelled')
        self.assertEqual((await asyncio.wait_for(new, .2)).status, 'cancelled')

    async def test_new_turn_does_not_cancel_running_cua_until_explicit_stop(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def old_action(*args, **kwargs):
            started.set()
            await release.wait()
            return Result('done')
        self.c.voice_action = AsyncMock(side_effect=old_action)
        old = self.turn.claim('打开 Finder', 'asr')
        await asyncio.wait_for(started.wait(), .2)
        self.turn.begin()
        # A new utterance alone must not cancel the running action. Explicit stop still does.
        await self.turn.transcript('你好', False)
        self.assertFalse(old.done())
        await self.turn.transcript('停一下', False)
        self.assertEqual((await asyncio.wait_for(old, .2)).status, 'cancelled')

    async def test_sealed_search_no_guess(self):
        text = '帮我打开 Chrome，然后帮我打开 Google 网页，搜索一下今天的新闻'
        for suffix in ('', '。', '，', '吗？然后', '，然后取消', '，然后不要搜', '如果可以然后'):
            self.assertFalse(zh.sealed_search(text+suffix))
        for x in ('搜索一下密码然后','输入今天的新闻然后','搜索一下验证码然后','搜索一下今天的新闻并打开邮件然后'):
            self.assertFalse(zh.sealed_search('打开Google网页'+x))
        self.c.channel_task = AsyncMock(return_value=Result('done'))
        for t in [text+'，然后', text.replace('今天', '昨天')+'，然后找']:
            await self.turn.transcript(t, False)
        await self.turn.pending_action
        self.c.channel_task.assert_not_awaited()
        with patch('genie_core.settings.get', return_value=True):
            await self.turn.transcript(t, False)
        self.c.channel_task.assert_not_awaited()

    async def test_last_save_boundary_seals_search_and_notes_request(self):
        text = '帮我打开 Chrome，然后打开 Google，搜索一下今天的新闻，最后存到本地备忘录'
        self.assertEqual(zh.sealed_search(text, visible=True), '今天的新闻')
        head, save = zh.notes_request(text)
        self.assertTrue(save)
        self.assertIn('搜索一下今天的新闻', head)

    def fake_desktop(self, verified=True):
        bridge = self.c.bridge
        original = bridge.call
        ops = []
        front = None
        async def call(method, **params):
            nonlocal front
            if method.startswith('act.'):
                ops.append((method,params))
            if method == 'act.open' and params.get('app') == 'com.apple.Notes':
                front = {'pid': 78, 'bundle':'com.apple.Notes', 'window':{'win':44}}
                return {'ok':True}
            if method == 'act.open' and params.get('path') == '~':
                front = None
            if method == 'act.skydive.pictures':
                bridge.finder['title'] = 'Pictures'
            if method == 'see.frontmost' and front:
                return front
            if method == 'act.skydive.new_note':
                return {'verified': verified, 'editor':'el_11'}
            return await original(method, **params)
        bridge.call = call
        return ops

    def web(self, sequence, *, headings=None, verify=False):
        actions = []
        rounds = []
        home = {'url':'https://www.google.com/', 'text':'首页', 'controls':[
            {'selector':'#q','role':'combobox','label':'搜索词'}, {'selector':'#s','role':'submit','label':'搜索'}]}
        results = {'url':'https://www.google.com/results', 'text':'今天的新闻 · AI 新闻一',
                   'headings': headings if headings is not None else ['AI 新闻一','其他新闻','大模型更新'], 'controls':[]}
        page = home
        async def cdp(action, **params):
            nonlocal page
            actions.append(action)
            if action == 'read':
                return page
            if action == 'click':
                page = results
                if verify:
                    raise browser.SiteChallenge('等待本人')
            return {'verified':True, 'via':'navigation' if action == 'click' else 'dom'}
        self.shown.call.side_effect = cdp
        self.shown.visible = True
        async def model(system, messages, tools, on_tool_use):
            i = len(rounds)
            rounds.append([t['name'] for t in tools])
            from genie_core import settings as genie_settings
            allowed = {'browser','report','finish','ask_user'}
            if genie_settings.cua_mode() == 'explore':
                allowed.add('save_headings')
            self.assertFalse(set(rounds[-1]) - allowed)
            if genie_settings.cua_mode() != 'explore':
                self.assertIn('queue', next(t for t in tools if t['name']=='finish')['input_schema']['properties'])
            b = self.block(i, **sequence[i])
            on_tool_use(b)
            return SimpleNamespace(content=[b])
        self.wire_web_brain(model)
        self.c.action_brain = self.c.brain
        self.c.brain = SimpleNamespace(run=AsyncMock(return_value=Result('done')))
        return actions, rounds

    @staticmethod
    def success():
        return [dict(action='type', ref=1, text='今天的新闻'), dict(action='click', ref=2), dict(status='done',say='好了')]

    async def test_partial_then_late_combined_and_local_notes_and_picture(self):
        ops = self.fake_desktop()
        actions, rounds = self.web(self.success())
        head = '帮我打开chrome浏览器，然后帮我打开google网页，搜索一下今天的新闻，然后'
        await self.turn.transcript(head, False)
        await self.turn.transcript(head+'找一找有没有跟AI相关的。然后', False)
        r = await self.turn.pending_action
        self.assertEqual(r.status, 'done', r)
        self.assertEqual(actions, ['open','read','type','read','click','read'])
        self.assertFalse(self.turn.final or ops)
        await self.turn.transcript(head+'找一找有没有跟AI相关的。然后可以把它存到电脑的备忘录APP里面吗？', True)
        combined = '打开 Chrome 浏览器，在 Google 搜索今天的 AI 相关新闻，并保存到电脑备忘录'
        r = await self.turn.claim(combined, 'o5', 'late')
        self.assertEqual(r.status, 'done', r)
        await self.code('@存 备忘录','save')
        await self.turn.pending_action
        self.assertEqual([x[0] for x in ops], ['act.open','act.skydive.new_note'])
        self.assertEqual(ops[0][1]['app'], 'com.apple.Notes')
        self.assertEqual(ops[1][1]['text'], '今天的新闻\nAI 新闻一\n大模型更新')
        r = await self.turn.claim('打开 Finder 的 Pictures 目录，找一张图片并保存到备忘录','o5','pic')
        self.assertEqual(r.status, 'done', r)
        self.assertEqual(ops[-1][0], 'act.attach_picture')
        self.assertEqual(ops[-1][1]['editor'], 'el_11')
        self.bg.show_window.assert_awaited_once()
        self.assertEqual(len(rounds), 3)
        self.assertNotIn('tab', actions)
        self.assertNotIn('大模型更新', str(self.c.bridge.fired))
        self.assertFalse(self.c.brain.run.called)
        self.assertFalse(self.turn.expected)

    async def test_explore_sealed_search_starts_before_final(self):
        actions, _ = self.web(self.success())
        head = '帮我打开chrome浏览器，然后帮我打开google网页，搜索一下今天的新闻，然后'
        with patch('genie_core.settings.cua_mode', return_value='explore'):
            await self.turn.transcript(head, False)
            await self.turn.transcript(head + '找一找有没有跟AI相关的。然后', False)
        result = await self.turn.pending_action
        self.assertEqual(result.status, 'done', result)
        self.assertEqual(actions, ['open', 'read', 'type', 'read', 'click', 'read'])

    async def test_explore_compound_search_uses_local_notes_not_a_browser_tab(self):
        ops = self.fake_desktop()
        sequence = [dict(action='type', ref=1, text='今天的新闻'), dict(action='click', ref=2),
                    dict(name='save_headings'), dict(status='done', say='')]
        actions, _ = self.web(sequence)
        text = '帮我打开 Chrome，然后打开 Google，搜索一下今天的新闻，并保存到本地备忘录'
        with patch('genie_core.settings.cua_mode', return_value='explore'):
            result = await self.turn.claim(text, 'o5', 'explore-notes')
        self.assertEqual(result.status, 'done', result)
        self.assertEqual([method for method, _ in ops], ['act.open', 'act.skydive.new_note'])
        self.assertEqual(ops[0][1]['app'], 'com.apple.Notes')
        self.assertNotIn('tab', actions)

    async def test_owned_browser_search_seals_at_explicit_save_boundary(self):
        actions, _ = self.web(self.success())
        with patch('genie_core.settings.cua_mode', return_value='explore'):
            await self.turn.transcript('搜索今天的新闻并保存到本地', False)
        result = await self.turn.pending_action
        self.assertEqual(result.status, 'done', result)
        self.assertEqual(actions, ['read', 'type', 'read', 'click', 'read'])

    async def test_partial_search_never_uses_unselected_or_native_browser(self):
        self.c.channel_task = AsyncMock(return_value=Result('done'))
        lane = self.c.skydive
        for native, display in [(True, True), (False, False)]:
            self.turn.begin()
            lane.foreground_cua, lane._use_display = native, display
            await self.turn.transcript('搜索今天的新闻并保存到本地', False)
            self.assertIsNone(self.turn.pending_action)
        self.c.channel_task.assert_not_awaited()
        self.bg.call.assert_not_awaited()
        self.shown.call.assert_not_awaited()

    async def test_partial_explicit_save_queues_after_sealed_search(self):
        ops = self.fake_desktop()
        actions, _ = self.web(self.success())
        head = '帮我打开chrome浏览器，然后帮我打开google网页，搜索一下今天的新闻，然后'
        with patch('genie_core.settings.cua_mode', return_value='explore'):
            await self.turn.transcript(head, False)
            await self.turn.transcript(head + '保存到备忘录', False)
        result = await self.turn.pending_action
        self.assertEqual(result.status, 'done', result)
        self.assertEqual(ops[-2][0], 'act.open')
        self.assertEqual(ops[-1][0], 'act.skydive.new_note')
        self.assertIn('今天的新闻', ops[-1][1]['text'])
        self.assertIn('open', actions)

    async def test_confirmation_does_not_open_local_notes(self):
        with patch('genie_core.settings.get', return_value=True):
            await self.code('@开 备忘录','c')
            await self.turn.pending_action
        self.assertFalse(self.c.bridge.acts())

    async def test_search_without_heading_or_mismatched_text_never_writes(self):
        for query in ('今天的新闻','昨天的新闻'):
            self.turn.begin()
            ops = self.fake_desktop()
            actions, _ = self.web(self.success() + [dict(status='failed', say='没有结果。',queue='skip')], headings=['体育新闻'])
            await self.code('@搜 '+query, 's'+query)
            await self.code('@筛 AI', 'f'+query)
            await self.code('@存 备忘录','n'+query)
            r = await self.turn.pending_action
            self.assertEqual(r.status,'failed')
            self.assertFalse(ops)

    async def test_failed_note_readback_announced_once(self):
        ops = self.fake_desktop(verified=False)
        self.web(self.success())
        await self.code('@搜 今天的新闻','s')
        await self.code('@存 备忘录','a')
        await self.code('@存 备忘录','b')
        r = await self.turn.pending_action
        await asyncio.sleep(.01)
        self.assertEqual(r.status, 'failed')
        self.assertEqual(len(ops),2)
        self.client.send_event.assert_awaited_once()
        self.assertNotIn('AI 新闻一', str(self.client.send_event.await_args))

    async def test_reflection_reobserves_before_following_gesture(self):
        calls, _ = self.web([dict(status='failed',say='被遮挡',queue='recover'), *self.success()])
        await self.code('@搜 今天的新闻','search')
        await self.code('@下','down')
        self.assertEqual((await self.turn.pending_action).status, 'done')
        self.assertEqual(calls, ['read','read','type','read','click','read','scroll'])
        self.client.send_event.assert_not_awaited()

    async def test_queue_model_skip_stop_and_bound(self):
        for policy in ('skip','stop','recover'):
            self.turn.begin()
            calls, rounds = self.web([dict(status='failed',say='没找到。',queue=policy)]*3)
            await self.code('@搜 今天的新闻',policy)
            await self.code('@下','down'+policy)
            r = await self.turn.pending_action
            self.assertEqual(r.status, {'skip':'done','stop':'cancelled','recover':'failed'}[policy])
            self.assertEqual(len(rounds), 3 if policy == 'recover' else 1)
            self.assertEqual('scroll' in calls, policy == 'skip')
            await asyncio.sleep(.01)
            self.client.send_event.assert_awaited_once()
            self.client.send_event.reset_mock()

    async def test_site_resume_without_replaying_click(self):
        calls, _ = self.web(self.success(), verify=True)
        await self.code('@搜 今天的新闻','s')
        self.assertEqual((await self.turn.pending_action).status, 'done')
        self.assertEqual(calls.count('click'),1)
        self.assertIn('请在 Chrome 完成人机验证', str(self.c.bridge.fired))

    async def test_timeout_cancel_changed_tab_are_read_only(self):
        self.shown.visible = True
        self.shown.call.side_effect = browser.SiteChallenge('blocked')
        with self.assertRaises(browser.SiteChallenge):
            await browser.wait_for_user(self.c.skydive, self.shown, self.shown.current, None, timeout=.02, interval=.005)
        t = asyncio.create_task(browser.wait_for_user(self.c.skydive, self.shown, self.shown.current, None))
        await asyncio.sleep(0)
        t.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t
        self.shown.call.side_effect = None
        with self.assertRaises(browser.BrowserError):
            await browser.wait_for_user(self.c.skydive, self.shown, 'changed', None, interval=.001)
        self.assertTrue(all(a.args==('read',) for a in self.shown.call.await_args_list))

    async def test_regular_brain_runs_concurrently(self):
        start = asyncio.Event()
        release = asyncio.Event()
        calls, _ = self.web(self.success())
        async def ordinary(*a):
            start.set()
            await release.wait()
            return Result('done')
        self.c.brain.run.side_effect = ordinary
        with patch('genie_core.conductor.context.build', new=AsyncMock(return_value=[])):
            t = self.c.submit('讲一个故事', [], origin='o5')
            await asyncio.wait_for(start.wait(), .3)
            await self.code('@搜 今天的新闻','s')
            self.assertEqual((await asyncio.wait_for(self.turn.pending_action,.4)).status,'done')
            self.assertFalse(t.runner.done())
            release.set()
            await t.runner
            self.assertEqual(calls.count('click'), 1)


    async def test_native_context_resets_and_reselects_chrome(self):
        ops = self.fake_desktop()
        r = await self.turn.claim('打开 Chrome，然后打开备忘录', 'o5', 'n')
        self.assertEqual(r.status, 'done')
        self.assertEqual(ops[0][1]['app'], 'com.apple.Notes')
        self.assertFalse(self.c.skydive.browser_task('向下滚动'))
        self.assertFalse(self.c.skydive.visible_chrome)
        self.assertFalse(self.c.skydive.browser_task('在备忘录里点击新建'))
        self.assertTrue(self.c.skydive.browser_task('在 Chrome 里向下滚动'))
        await self.code('@开 Chrome','c')
        await self.turn.pending_action
        self.assertTrue(self.c.skydive.visible_chrome)
        self.assertIs(self.c.skydive.web_target(), self.shown)
        self.bg.call.assert_not_called()

    async def test_second_turn_follow_up_and_new_command(self):
        ops = self.fake_desktop()
        calls, _ = self.web(self.success())
        await self.code('@搜 今天的新闻','a')
        await self.turn.pending_action
        self.turn.begin()
        r = await self.turn.claim('把结果保存到电脑的备忘录APP里','o5','b')
        self.assertEqual(r.status,'done')
        self.assertEqual([m for m,_ in ops],['act.open','act.skydive.new_note'])
        self.assertEqual(calls.count('click'),1)
        self.turn.begin()
        await self.code('@开 Chrome','new')
        await self.turn.pending_action
        self.assertIsNone(self.turn.follow_up)
        self.assertEqual((await self.turn.claim('保存到备忘录','o5','different')).status,'failed')
        self.assertEqual(len(ops),2)

    async def test_pending_search_and_explicit_follow_up(self):
        ops = self.fake_desktop()
        ready, release = asyncio.Event(), asyncio.Event()
        async def search(*args,**kw):
            ready.set()
            await release.wait()
            findings.capture.get().capture({'headings':['大模型新闻']},'今天的新闻')
            return Result('done')
        self.c.channel_task = search
        await self.code('@搜 今天的新闻','s')
        await asyncio.wait_for(ready.wait(),.2)
        self.turn.begin()
        await self.code('@存 备忘录','n')
        self.assertFalse(ops)
        release.set()
        self.assertEqual((await self.turn.pending_action).status,'done')
        self.assertEqual(ops[-1][1]['text'],'今天的新闻\n大模型新闻')

    async def test_failed_search_still_allows_independent_finder(self):
        ops = self.fake_desktop()
        self.c.channel_task = AsyncMock(return_value=Result('failed', say='未找到'))
        await self.code('@搜 今天的新闻','s')
        await self.code('@存 备忘录','n')
        await self.code('@开 Finder','f')
        self.assertEqual((await self.turn.pending_action).status, 'done')
        self.assertEqual(ops, [('act.open',{'path':'~','skydive':True})])
        self.assertEqual((await self.turn.calls['n']).status,'failed')

    async def test_short_command_stream_via_o5_handler(self):
        for i, code in enumerate(('@下','@下','@上')):
            await self.f._handle(self.client, {'type':'response.tool_call.done','name':'delegate_task',
                                 'tool_call_id':str(i),'args':{'task':code}})
        await asyncio.sleep(.03)
        self.assertEqual([a.kwargs['dy']>0 for a in self.shown.call.await_args_list],[True,True,False])
        self.assertTrue(self.turn.silent)
        self.assertEqual(self.client.send_tool_result.await_count,3)
        self.assertFalse(any(m=='voice.play' for m,_ in self.c.bridge.fired))

    async def test_partial_scope(self):
        token = findings.capture.set(findings.Findings('新闻', speculative=True))
        try:
            view = browser.WebView()
            params = dict(action='type', text='新闻', expected_control=('https://www.google.com/','search','搜索'))
            browser.check_early_search(view, params)
            for delta in [dict(action='tab'),dict(action='open'),dict(action='click'),dict(text='支付'),
                          dict(expected_control=('https://google.com.example.org/','search','搜索'))]:
                with self.assertRaises(browser.BrowserError):
                    browser.check_early_search(view,{**params,**delta})
        finally:
            findings.capture.reset(token)

    async def test_late_original_utterance_without_paraphrasing(self):
        ops = self.fake_desktop()
        calls, _ = self.web(self.success())
        text = ('帮我打开chrome浏览器，然后帮我打开google网页，搜索一下今天的新闻，然后找一找有没有跟AI相关的。'
                '然后嗯让我想想可以把它存到备忘录里面吗？然后打开finder pictures目录，找一张嗯随便找一找，找一个图，也放到备忘录里。')
        r = await self.turn.claim(text,'o5','full')
        self.assertEqual(r.status,'done',r)
        self.assertEqual(calls.count('click'),1)
        self.assertEqual([m for m,_ in ops],['act.open','act.skydive.new_note','act.open','act.skydive.pictures','act.attach_picture'])

    async def test_explicit_icloud_and_quoted_search(self):
        for text in ['在 Google 搜索备忘录','在网页打开 iCloud 备忘录','在 Google 搜索保存到备忘录',
                     '把这个保存到网页版备忘录','别保存到备忘录','如果保存到备忘录会怎么样','搜索“保存到备忘录”']:
            self.assertFalse(zh.notes_request(text)[1],text)
        for text in ['搜索一下','搜索框','搜索结果','搜一下','搜索栏','搜索按钮']:
            self.assertFalse(zh.search_query(text),text)

    async def test_chat_bypasses_locked_hands(self):
        self.c.action_brain = object()
        self.f.recent_utterance = AsyncMock(return_value='讲故事')
        async with self.c._voice_lane_lock:
            r = await asyncio.wait_for(self.turn.claim('讲故事','o5','a'),.2)
        self.assertEqual(r.status,'done')
        self.assertFalse(self.turn.queue.worker)

    async def test_false_success_repaired_before_next_action(self):
        calls, rounds = self.web([dict(status='done',say='好了'), *self.success()])
        await self.code('@搜 今天的新闻','s')
        await self.code('@下','d')
        self.assertEqual((await self.turn.pending_action).status,'done')
        self.assertEqual(calls, ['read','read','type','read','click','read','scroll'])
        self.assertEqual(len(rounds),4)

    async def test_delayed_headings_never_resubmit_during_repair(self):
        # Navigation committed. The heading appears after the text, while the model
        # tries to submit again. Keep the first receipt and re-read the same page.
        fill, click, done = self.success()
        calls, _ = self.web([fill, click, done, dict(fill, ref=3), dict(click, ref=4), dict(action='read'), done])
        self.c.action_brain.max_steps = 7
        real = self.shown.call.side_effect
        reads = 0

        async def slow_page(action, **params):
            nonlocal reads
            page = await real(action, **params)
            if action == 'read' and 'click' in calls:
                reads += 1
                if reads <= 2:
                    return dict(page, headings=[], controls=[
                        {'selector':'#q','role':'combobox','label':'搜索词'},
                        {'selector':'#s','role':'submit','label':'搜索'}])
            return page

        self.shown.call.side_effect = slow_page
        await self.code('@搜 今天的新闻','slow')
        r = await self.turn.pending_action
        self.assertEqual([a for a in calls if a != 'read'], ['type', 'click'])
        self.assertEqual(r.status, 'done', r)
        self.assertTrue(self.turn.search.selected())

    async def test_recorded_blue_project_boundaries(self):
        # Relative timestamps and cumulative ASR from the historical trace-mix recording.
        start = '嗯，帮我打开chrome浏览器，然后帮我打开google网页'
        times = []
        async def web(text, channel, *args, **kwargs):
            times.append((at, channel))
            findings.capture.get().capture({'headings': ['项目介绍']}, '蓝色项目')
            return Result('done')
        self.c.channel_task = web
        for at, tail in [(5340, '搜'), (6042, '搜索一下蓝色'), (6930, '搜索一下蓝色项目。然后'),
                         (7634, '搜索一下蓝色项目，然后找一找相关的'), (8434, '搜索一下蓝色项目，然后找一找相关的介绍。然后'),
                         (16468, '搜索一下蓝色项目，然后找一找相关的介绍。然后嗯我想看一下还有什么资料呢？然后打开finder，帮我找找蓝色项目的文件夹。')]:
            await self.turn.transcript(start+tail, at==16468)
            await self.turn.pending_action
        await self.turn.claim('打开 Chrome 浏览器，在 Google 搜索蓝色项目','o5','late')
        self.assertEqual(times, [(7634, 'web')])
        self.bg.show_window.assert_awaited_once()
        self.shown.call.assert_awaited_once()

    async def test_no_action_after_pending_confirmation_or_model_stop(self):
        from genie_core.skydive.action_queue import ActionQueue
        for status in ('need_input','failed'):
            queue = ActionQueue(9)
            initial = Result(status, say='需要确认')
            if status == 'failed':
                initial.queue_policy = 'stop'
            next_job = AsyncMock(return_value=Result('done'))
            first = queue.put(AsyncMock(return_value=initial), 'o5','first')
            second = queue.put(next_job, 'o5','open:finder', independent=True)
            self.assertIs(await first, initial)
            if status == 'need_input':
                # A question holds the tail for an answer, it does not finish it.
                self.assertTrue(queue.waiting_question)
                self.assertFalse(second.done())
                next_job.assert_not_called()
                queue.stop()
            self.assertEqual((await asyncio.wait_for(second, .5)).status, 'cancelled')
            next_job.assert_not_called()
            if status == 'failed':
                self.assertIn('停止后续操作', initial.say)

    async def test_skip_never_publishes_partially_captured_results(self):
        self.fake_desktop()
        self.web(self.success()[:2]+[dict(status='failed', say='未核实',queue='skip')])
        await self.code('@搜 今天的新闻','s')
        await self.code('@存 备忘录','n')
        self.assertEqual((await self.turn.pending_action).status, 'failed')
        self.assertFalse(self.turn.search.selected())
        self.assertFalse(self.c.bridge.acts())

    async def test_refine_query_once_when_first_page_has_no_ai(self):
        ops = self.fake_desktop()
        queries = []
        async def web(*args,**kw):
            data = findings.capture.get()
            queries.append(data.query)
            data.capture({'headings':['体育新闻'] if len(queries)==1 else ['AI 峰会']}, data.query)
            return Result('done')
        self.c.channel_task = web
        for index, code in enumerate(['@搜 今天的新闻', '@筛 AI', '@筛 AI', '@存 备忘录']):
            await self.code(code,str(index))
        self.assertEqual((await self.turn.pending_action).status,'done')
        self.assertEqual(queries, ['今天的新闻','今天的新闻 AI'])
        self.assertEqual(ops[-1][1]['text'], '今天的新闻\nAI 峰会')


if __name__ == '__main__':
    unittest.main()
