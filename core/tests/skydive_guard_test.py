"""No network or App. Exercise ordering, preemption, evidence, and browser isolation."""

import asyncio
import base64
import json
import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core.brain import Brain
from genie_core.conductor import Conductor
from genie_core.config import Config
from genie_core.o5.front import O5Front
from genie_core.skydive import FastLane, findings, gate, native, zh
from genie_core.skydive._freefall.commands import parse_line
from genie_core.skydive.voice import spoken_result
from genie_core.tasks import Result, Task
from genie_core.tools import ToolContext, build_registry
from skydive_eval import FakeLLM
from skydive_mvp_test import FakeBridge
from skydive_voice_test import Bridge, Client, Slow, TestConductor


class Guard(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.b = Bridge()
        self.f = O5Front(None, self.b)
        self.c = TestConductor(Config(), self.b, None, self.f)
        self.f.conductor = self.c
        self.c.skydive = FastLane(self.b, record_metrics=False)
        self.f.client = Client()
        self.turn = self.f._turn()
        self.turn.begin()

    async def test_partial_open_aliases_and_local_notes_are_immediate(self):
        from genie_core.skydive import native

        self.assertEqual(zh.early_commands('帮我打开finnder', final=False), [zh.FINDER])
        self.assertEqual(zh.early_commands('帮我打开finer', final=False), [zh.FINDER])
        self.assertEqual(zh.early_commands('打开crome浏览器', final=False), [zh.CHROME])
        self.assertEqual(zh.early_commands('帮我打开备忘录', final=False), [zh.NOTES])
        self.assertEqual(zh.early_commands('打开本机备忘录', final=False), [zh.NOTES])

        self.c.skydive.native = True
        with patch.object(native, 'notes', new=AsyncMock(return_value=Result('done'))) as notes:
            await self.turn.transcript('帮我打开备忘录', False)
            self.assertIsNotNone(self.turn.pending_action)
            self.assertEqual((await self.turn.pending_action).status, 'done')
            notes.assert_awaited_once_with(self.c, None)

    async def test_partial_repeat_pair_and_revision(self):
        for s in [
            "往下滚动，然后",
            "往下滚动，然后往下滚动，",
            "往下滚动，然后往下滚动，",
            "往上滚动，然后往下滚动，",
        ]:
            await self.turn.transcript(s, False)
        await self.turn.claim("将页面往下滚动", "o5", "a")
        await self.turn.claim("向下滚动", "o5", "b")
        await self.turn.claim("向下滚动", "o5", "b")
        self.assertEqual(len(self.b.acts()), 2)

    async def test_casual_speech_not_a_script(self):
        self.assertEqual(zh.early_commands('嗯，帮我把网页往下滚一点吧。呃，我看一下啊，还是往上滚一点。然后呢，帮我打开一个新标签页。', final=True),
                         ['scroll down a bit', 'scroll up a bit', 'new tab'])
        self.assertEqual(zh.early_commands('向下滚动向下滚动向上滚动', final=False), ['scroll down'] * 2)
        self.assertEqual(zh.early_commands('那个，帮我把访达窗口移到屏幕左半边吧。嗯，然后打开一下文件夹', final=False),
                         ['帮我把访达窗口移到屏幕左半边吧'])
        for t in ('如果把访达窗口移到左半边', '不要把访达窗口移到左半边', '把访达窗口移到左半边然后打开文件夹'):
            self.assertIsNone(zh.window_layout(t))

    async def test_window_readback_includes_size_and_identity(self):
        class Desktop(FakeBridge):
            async def call(self, method, **p):
                if method == 'see.frontmost':
                    return dict(app='Finder', bundle=bundle, pid=12, window=dict(win=9, frame=[100, 40, 900, 400]))
                if method == 'act.window_frame':
                    self.calls.append((method, p))
                    return dict(ok=True, verified=True)
                if method == 'see.window':
                    return dict(pid=12, win=9, frame=[8, 8, width, 884])
                return await super().call(method, **p)

        for bundle, width, expected in [('com.apple.finder',708,'done'), ('com.apple.finder',900,'failed'),
                                         ('com.apple.Safari',708,'failed')]:
            b = Desktop()
            b.status['hands'] = True
            lane = FastLane(b, native=True, browser=SimpleNamespace(current='other'), record_metrics=False)
            out = await lane.try_text('嗯，帮我把当前访达窗口移到屏幕左半边。', loose=True)
            self.assertEqual(out.status, expected)
            self.assertEqual(len(b.acts()), int(bundle=='com.apple.finder'))
            self.assertEqual(out.meta['tier'], 'instant')

    async def test_delegate_first_and_new_utterance(self):
        await self.turn.claim("向下滚动", "o5", "one")
        await self.turn.transcript("向下滚动", True)
        await self.f._transcript_event({"text": "向下滚动，"})
        await self.turn.claim("向下滚动", "o5", "two")
        self.assertEqual(len(self.b.acts()), 2)

    async def test_late_unit_cannot_replay_or_mute_next_command(self):
        self.f.client.send_tool_result = AsyncMock()
        for i, cmd in enumerate(('向下滚动', '向下滚动', '向上滚动')):
            self.turn.sent(i, self.turn.epoch)
            await self.turn.transcript(cmd, True)
            await asyncio.gather(*(item.result for item in self.turn.claims))
            self.turn.begin()
            await self.f._handle(self.f.client, {'type': 'response.unit.started', 'unit_index': i})
            await self.f._handle(self.f.client, {'type': 'response.spoken.delta', '_audio': b'old'})
            await self.f._handle(self.f.client, {'type': 'response.tool_call.done', 'unit_index': i,
                                 'name': 'delegate_task', 'tool_call_id': str(i), 'args': {'task': cmd}})
            self.assertFalse(self.turn.silent or self.turn.held)
            self.assertIn('cancelled', self.f.client.send_tool_result.await_args.args[1])
        self.assertEqual(len(self.b.acts()), 3)
        self.turn.sent(3, self.turn.epoch)
        self.assertFalse(self.turn.stale({'unit_index': 3}))

    async def test_compound_delegate(self):
        s = "往下滚动一点，然后往上滚一点，再打开一个新标签页"
        await self.turn.transcript(s, False)
        await self.turn.claim(s, "o5", "sequence")
        self.assertEqual([m for m, p in self.b.acts()], ["act.scroll", "act.scroll", "act.key"])

    async def test_native_handoff_never_waits_for_an_unfinished_or_stale_transcript(self):
        self.b.app = 'Notes'
        self.c.skydive = FastLane(self.b, native=True, record_metrics=False)
        self.f._in_speech = True
        self.f.recent_utterance = AsyncMock(return_value='上一轮的口令')
        await self.turn.claim('在备忘录里点击右侧蓝色按钮', 'o5', 'native')
        task, = self.c.tasks.values()
        self.assertTrue(task.native_cua)
        self.assertIsNone(task.utterance)
        await self.c.delegate('这个按钮写的是什么')
        self.f.recent_utterance.assert_not_awaited()
        await self.c.delegate('讲个笑话')
        self.f.recent_utterance.assert_awaited_once()

    async def test_first_effect_joins_vad_and_receipt_once_in_either_order(self):
        from genie_core.skydive import metrics
        with patch('genie_core.settings.get', side_effect={'front.vad_db':-38, 'front.end_silence':.2}.get), \
                self.assertLogs('genie.skydive', level='INFO') as records:
            self.f._segment(bytes(5), [-20] * 5)
            clock = self.turn.timing
            await self.turn.transcript('向下滚动，然后', False)
            await self.turn.pending_action
            self.assertIsNone(clock.end)
            self.assertEqual((clock.source, clock.route), ('asr', 'instant'))
            # The final fragment arrives 1s after the effect, including 4 silent frames.
            with patch('genie_core.o5.front.time') as tick:
                tick.monotonic.return_value = clock.effect + 1
                self.f._segment(bytes(5), [-20, -70, -70, -70, -70])
            self.assertAlmostEqual(clock.end - clock.effect, .8)
            await self.turn.claim('向下滚动', 'o5', 'paired')
            await self.turn.claim('向上滚动', 'o5', 'more')
            self.f._segment(bytes(6), [-20, -20, -70, -70, -70, -70])
            later = self.turn.timing
            self.assertIsNone(later.effect)
            await self.turn.claim('向下滚动', 'o5', 'new')
            self.assertGreaterEqual(later.effect - later.end, .19)
            self.assertEqual(later.source, 'o5')
            self.assertIsNone(metrics.voice_timing.get())
        effects = [s for s in records.output if 'first_effect epoch=' in s]
        self.assertEqual(len(effects), 2)
        self.assertIn('speech_end_to_verified_ms=-800.0', effects[0])
        self.assertNotIn('speech_end_to_verified_ms=-', effects[1])
        self.assertNotIn('滚动', str(effects))

    async def test_first_effect_excludes_reads_misses_and_non_voice_jobs(self):
        _, shown = await self.open_owned_chrome()
        self.turn.begin(speech=True)
        clock = self.turn.timing
        shown.call.return_value = {'text':'测试页'}
        await self.turn.claim('读一下当前网页内容', 'o5', 'read')
        shown.call.return_value = {'verified':False}
        await self.turn.claim('向下滚动', 'o5', 'failed')
        shown.call.return_value = {'verified':True}
        await self.c.voice_action('向下滚动', typed=True)
        self.assertIsNone(clock.effect)
        self.turn.begin(speech=True)
        await self.turn.claim('向下滚动', 'o5', 'good')
        self.assertEqual(self.turn.timing.route, 'browser')
        self.assertIsNone(clock.effect)

    async def test_no_guessing(self):
        for s in [
            "往下滚动",
            "如何向下滚动，",
            "提醒我明天打开文档，",
            "别往下滚动，",
            "如果往下滚动，",
            "点击按钮，",
            "输入往下滚动，",
            "按下回车，",
            "“往下滚动”，",
            "向下滚动吗？",
        ]:
            self.assertEqual(zh.early_commands(s, final=False), [], s)
        with patch("genie_core.settings.get", return_value=True):
            await self.turn.transcript("向下滚动，", False)
            self.assertFalse(self.turn.claims)
            self.assertIsNone(await self.c.voice_action("向下滚动"))
        self.assertEqual(self.b.acts(), [])

    async def test_partial_operation_intent_flushes_before_atomic_match(self):
        """An underspecified action must suppress O5 speech during partial ASR."""
        self.assertEqual(zh.early_commands('点一下这个按钮', final=False), [])
        await self.turn.transcript('点一下这个按钮', False)
        self.assertTrue(self.turn.silent)
        self.assertIn('voice.flush', [method for method, _ in self.b.fired])

    async def test_partial_visual_question_keeps_answer_path(self):
        await self.turn.transcript('屏幕上这个按钮写的是什么', False)
        self.assertFalse(self.turn.silent)
        self.assertFalse(any(method == 'voice.flush' for method, _ in self.b.fired))

    async def test_confirmation_kept(self):
        t = Task("q", "问题")
        t.begin_question()
        self.c.tasks[t.id] = t
        await self.turn.transcript("往下滚动，", False)
        self.assertFalse(self.turn.claims)
        self.assertEqual((await self.c.delegate("向下滚动")).status, "need_input")
        self.assertTrue(t.waiting_answer)
        t.answer(False)

    async def test_interruption(self):
        lane = self.c.skydive = FastLane(self.b, planner=True, llm=Slow(), record_metrics=False)
        old = asyncio.create_task(self.c.delegate("点击黄色按钮"))
        await asyncio.sleep(0.025)
        await self.turn.transcript("停一下，", False)
        self.assertEqual((await old).status, "cancelled")
        self.assertFalse(lane.busy or lane.background)
        self.assertFalse(self.b.acts())

    async def test_same_utterance_is_ordered_and_new_turn_keeps_queue(self):
        started, release = asyncio.Event(), asyncio.Event()
        async def slow_job(task):
            task.status = 'running'
            started.set()
            try:
                await release.wait()
                task.result = Result('done')
            except asyncio.CancelledError:
                task.result = Result('cancelled')
            task.status = task.result.status
        self.c._run = slow_job
        _, shown = await self.open_owned_chrome()
        first = self.turn.claim('在 Google 搜索新闻', 'o5', 'first')
        await asyncio.wait_for(started.wait(), 1)
        second = self.turn.claim('向下滚动', 'o5', 'second')
        await asyncio.sleep(0)
        self.assertFalse(first.done() or second.done())
        shown.call.assert_not_called()
        release.set()
        self.assertEqual([r.status for r in await asyncio.gather(first, second)], ['done','done'])
        self.assertEqual(shown.call.await_count, 1)
        started.clear()
        release.clear()
        self.turn.begin()
        old = self.turn.claim('在 Google 搜索新闻', 'o5', 'old')
        await asyncio.wait_for(started.wait(), 1)
        stale = self.turn.claim('向下滚动', 'o5', 'stale')
        self.turn.begin()
        new = self.turn.claim('向上滚动', 'o5', 'new')
        await asyncio.sleep(.02)
        self.assertFalse(old.done() or stale.done() or new.done())
        release.set()
        jobs = await asyncio.wait_for(asyncio.gather(old, stale, new), 1)
        self.assertEqual([r.status for r in jobs], ['done','done','done'])
        self.assertEqual([call.kwargs['dy'] > 0 for call in shown.call.await_args_list], [True, True, False])

    async def test_stop_skips_same_turn_queue(self):
        self.c.skydive = FastLane(self.b, planner=True, llm=Slow(), record_metrics=False)
        old = self.turn.claim('点击黄色按钮', 'o5', 'first')
        queued = self.turn.claim('往下滚动', 'o5', 'second')
        await asyncio.sleep(.025)
        stop = self.turn.claim('停一下', 'o5', 'stop')
        results = await asyncio.wait_for(asyncio.gather(old, queued, stop), .4)
        self.assertTrue(all(r.status=='cancelled' for r in results))
        self.assertFalse(self.b.acts())

    async def test_cancel_queued(self):
        async with self.c._voice_lane_lock:
            receipts = [await self.c.delegate(s) for s in ("向下滚动", "向上滚动")]
            self.assertEqual([r.status for r in receipts], ['queued', 'queued'])
            jobs = list(self.c._queued_voice_actions)
            self.assertEqual(len(jobs), 2)
            self.c.stop_lane()  # before either job has its first timeslice
        self.assertTrue(all(r.status == "cancelled" for r in await asyncio.gather(*jobs)))
        self.assertFalse(self.b.acts())

    async def test_replaced_direct_action_does_not_run_after_lock_release(self):
        async with self.c._voice_lane_lock:
            self.assertEqual((await self.c.delegate('向下滚动')).status, 'queued')
            job, = self.c._queued_voice_actions
            await asyncio.sleep(0)  # the coroutine is already waiting for the lock
            self.c.replace_voice_lane()
        self.assertEqual((await job).status, 'cancelled')
        self.assertFalse(self.b.acts())
        self.assertEqual((await self.c.delegate('向上滚动')).status, 'done')
        self.assertEqual(len(self.b.acts()), 1)

    async def test_background_and_esc(self):
        lane = self.c.skydive
        lane.background = True
        lane._active_gen = lane._gen = 1
        await self.c.on_interrupted({"reason": "user"})
        self.assertTrue(lane.busy)
        await self.c.on_interrupted({"reason": "cancel"})
        self.assertFalse(lane.busy)

    async def test_ordinary_chat_and_held_audio(self):
        f = self.f
        event = {"type": "response.spoken.delta", "steps": [], "_audio": b"123"}
        await f._handle(f.client, event)
        self.assertFalse(self.b.fired)
        await self.turn.transcript("今天星期几", True)
        self.assertTrue(any(m == "voice.play" and p.get("approved") for m, p in self.b.fired))
        self.turn.begin()
        await f._handle(f.client, event)
        await self.turn.transcript("点击此处", True)
        await f._handle(f.client, event)
        self.assertEqual(sum(m == "voice.play" for m, p in self.b.fired), 1)

    def test_front_visual_policy_is_session_local(self):
        from genie_core.o5.client import DELEGATE_TOOL, front_tools, task_prompt

        original = DELEGATE_TOOL['function']['description']
        for v in ('', '0', 'false', 'off', '1,planner', 'off'):
            with patch.dict(os.environ, GENIE_SKYDIVE=v):
                fn = front_tools()[0]['function']
                self.assertEqual(fn['name'], 'delegate_task')
                self.assertEqual(fn['parameters'], DELEGATE_TOOL['function']['parameters'])
                if v == '1,planner':
                    self.assertIn('直接回答', fn['description'])
                    self.assertIn('直接说答案', task_prompt())
                    self.assertNotIn('- 看清屏幕上具体的文字、数字、代码、表格', task_prompt())
                else:
                    self.assertEqual(fn['description'], original)
        self.assertEqual(DELEGATE_TOOL['function']['description'], original)

    async def test_question_does_not_use_background_tab_or_lock(self):
        self.c.skydive.browser = SimpleNamespace(current='owned')
        event = {'type': 'response.spoken.delta', '_audio': b'x', 'steps': [{'kind': 'text', 'text': '蓝色'}]}
        questions = ['这网页的标题是什么？', '这个网页上有几个蓝色的圆？', '现在页面上那个按钮写着什么',
                     '帮我看看屏幕上的输入框是什么颜色', '这个页面的按钮上写的是什么？',
                     '嗯，帮我看一下，屏幕中间最大那两个字写的是什么呀？']
        commands = ['在这个网页上点一下蓝色的按钮', '向下滚动', '打开这个页面，再告诉我标题是什么？',
                    '帮我在这个网页查一下蓝色项目，项目编号是多少？', '点击按钮，告诉我写的是什么？', '打开 Finder']
        for text in questions + commands:
            self.turn.begin()
            self.b.fired.clear()
            if text in questions:
                async with self.c._voice_lane_lock:
                    self.assertIsNone(await asyncio.wait_for(self.c.voice_action(text), .2))
                self.assertFalse(self.c.skydive.browser_task(text))
                await self.turn.transcript('屏幕上的输入' if '输入框' in text else '这个网页', False)
                await self.f._handle(self.f.client, event)
                self.assertFalse(any(m == 'voice.play' for m, _ in self.b.fired))
            with patch('genie_core.settings.get', return_value=True):  # no speculative actions
                await self.turn.transcript(text, True)
            await self.f._handle(self.f.client, event)
            self.assertEqual(any(m == 'voice.play' for m, _ in self.b.fired), text in questions, text)
        self.assertFalse(self.b.acts())
        self.assertTrue(self.c.skydive.browser_task('读一下当前网页内容'))
        self.assertTrue(self.c.skydive.browser_task('后台网页的标题是什么'))

    async def test_omitted_finder_folder_is_paired_before_explore(self):
        b = self.finder_bridge()
        await self.turn.transcript('帮我打开finder进入', False)
        await self.turn.pending_open
        explore = AsyncMock(return_value=Result('done'))
        self.c.explore = explore
        request = '打开下载目录，统计PDF数量并总结元信息，在桌面打开其中两个PDF'
        with patch('genie_core.settings.cua_mode', return_value='explore'):
            result = await self.turn.claim(request, 'o5', 'omitted-folder')
        self.assertEqual(result.status, 'done')
        explore.assert_awaited_once()
        self.assertEqual(explore.await_args.args[0], request)
        self.assertEqual(explore.await_args.kwargs['prior'].completed_setup, '进入下载目录')
        self.assertEqual([m for m, _ in b.acts()], ['act.open', 'act.skydive.key'])

    async def test_exploration_stops_after_unverified_action(self):
        from genie_core.tools import Registry, Tool, ToolError

        class FailingLLM:
            def __init__(self):
                self.calls = 0

            async def turn(self, system, messages, tools, on_tool_use):
                self.calls += 1
                data = {'type': 'tool_use', 'name': 'act_click', 'id': str(self.calls), 'input': {}}
                block = SimpleNamespace(**data, model_dump=lambda **_: data)
                on_tool_use(block)
                return SimpleNamespace(content=[block])

        async def fail(ctx, args):
            raise ToolError('not_verified', '目标窗口已变化。')

        registry = Registry()
        registry.add(Tool('act_click', 'click', {'type': 'object', 'properties': {}}, fail, kind='act'))
        llm = FailingLLM()
        brain = Brain(llm, registry, '', max_steps=30)
        task = Task('explore-fail', '点击目标', origin='o5')
        task.exploring = True
        task.skydive_action = True
        task.native_cua = True
        task.extras = set()
        task.receipts = set()
        task.finder_context = False
        task.finder_only = False
        task.browser_only = False
        with patch.dict(os.environ, {'SKYDIVE_EXPLORE_MAX_STEPS': '12'}):
            result = await brain.run(task, self.c, [])
        self.assertEqual(result.status, 'failed')
        self.assertIn('避免重复执行', result.say)
        self.assertEqual(llm.calls, 1)

    async def test_exploration_has_a_voice_step_budget(self):
        from genie_core.tools import Registry, Tool

        class ReadLLM:
            def __init__(self):
                self.calls = 0

            async def turn(self, system, messages, tools, on_tool_use):
                self.calls += 1
                data = {'type': 'tool_use', 'name': 'see_frontmost', 'id': str(self.calls), 'input': {}}
                block = SimpleNamespace(**data, model_dump=lambda **_: data)
                on_tool_use(block)
                return SimpleNamespace(content=[block])

        async def read(ctx, args):
            return {'app': 'Finder'}

        registry = Registry()
        registry.add(Tool('see_frontmost', 'read', {'type': 'object', 'properties': {}}, read, kind='see'))
        llm = ReadLLM()
        brain = Brain(llm, registry, '', max_steps=30)
        task = Task('explore-budget', '查看界面', origin='o5')
        task.exploring = True
        task.skydive_action = True
        task.native_cua = True
        task.extras = set()
        task.receipts = set()
        task.finder_context = False
        task.finder_only = False
        task.browser_only = False
        with patch.dict(os.environ, {'SKYDIVE_EXPLORE_MAX_STEPS': '12'}):
            result = await brain.run(task, self.c, [])
        self.assertEqual(result.status, 'failed')
        self.assertEqual(llm.calls, 12)

    async def test_visual_delegate_cannot_act(self):
        t = self.c.submit('屏幕上的按钮是什么颜色？', [], origin='o5')
        await t.runner
        self.assertTrue(t.screen_read_only)
        brain = Brain(None, build_registry(), '')
        ctx = ToolContext(bridge=self.b, task=t, conductor=self.c)
        for name in ('act_press', 'browser', 'act_click'):
            r = await brain._execute(ctx, SimpleNamespace(id='1', name=name, input={}), None)
            self.assertTrue(r['is_error'])
        self.assertFalse(self.b.acts())

    async def test_omni_frame_alignment_after_connect(self):
        c = self.f.client
        c.backlog, c.unit_sec, c.cfg = 0, 1, SimpleNamespace(mode='omni')
        c.send_unit = AsyncMock(side_effect=range(10))
        fragment = base64.b64encode(bytes(16000))
        for phase in (0, 1, 2, 3, None):
            for j in range(4):
                await self.f._on_unit({'audio': fragment, 'fragment': True, 'levels': [-70]*5,
                                       'frame': str(phase) if phase == j else None})
        self.assertEqual([a.args[1] for a in c.send_unit.await_args_list], ['0', '1', '2', '3'])
        self.assertEqual(self.f.stats['missing_frame'], 1)
        c.cfg.mode = 'audio'
        for _ in range(4):
            await self.f._on_unit({'audio': fragment, 'fragment': True, 'levels': [-70]*5})
        self.assertEqual(c.send_unit.await_count, 5)
        self.assertIsNone(c.send_unit.await_args.args[1])

    async def test_backpressure_keeps_speech_and_first_tail(self):
        c = self.f.client
        c.backlog, c.unit_sec = 2, 1
        c.send_unit = AsyncMock(side_effect=range(20))
        fragment = base64.b64encode(bytes(16000))
        async def unit(index, db=None):
            for j in range(4):
                await self.f._on_unit({'audio': fragment, 'fragment': True,
                                       'levels': [db if j == 0 and db else -70] * 5,
                                       'frame': str(index) if j == 3 else None})
        with patch('genie_core.settings.get', side_effect={'front.vad_db': -38, 'front.max_backlog': 6,
                                                         'front.end_silence': .7}.get):
            await unit(0)
            await unit(1, -41)  # soft first fragment, well below speech VAD
            await unit(2)
            await unit(3)
            await unit(4, -22)
            await unit(5)
            await unit(6)
            c.backlog = 1
            await unit(7)
            self.assertEqual([a.args[1] for a in c.send_unit.await_args_list], ['1', '2', '4', '5', '7'])
            self.assertEqual(self.f.stats['quiet_skipped'], 3)
            self.assertEqual(self.f.stats['dropped'], 0)
            self.assertEqual(self.turn.audio, b'')
            c.backlog = 2
            self.c.skydive = None
            await self.f._on_unit({'audio': fragment, 'levels': [-70]*5, 'frame': 'off'})
            self.assertEqual(c.send_unit.await_args.args[1], 'off')

    async def test_o5_backend_error_is_not_silent_or_spoken(self):
        from genie_core.o5.client import O5Config, O5Error

        f = self.f
        f.cfg = O5Config('', '')
        f.bridge.connected = asyncio.Event()
        f.bridge.connected.set()
        f._read_ears = AsyncMock()
        f._session = AsyncMock(side_effect=O5Error('CUDA error: no kernel image is available for execution on the device'))
        f._wait_restart = AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await f.run()
        self.assertEqual(f.state, 'error')
        self.assertIn('前台 O5 服务端 GPU', f.detail)
        self.assertIn(('ui.status', {'text': f.detail, 'source': 'voice.connection'}), self.b.fired)
        self.assertFalse(any(m == 'voice.play' for m, _ in self.b.fired))

    async def test_known_protocol_error_is_not_a_network_error(self):
        import anthropic
        import httpx
        error = anthropic.APIError('该模型未声明支持 Anthropic Messages（/v1/messages）协议调用',
                                   httpx.Request('POST', 'https://example.invalid'), body=None)
        brain = Brain(SimpleNamespace(turn=AsyncMock(side_effect=error)), build_registry(), '')
        r = await brain.run(Task('1', '测试'), self.c, [])
        self.assertIn('不支持当前接口', r.say)
        self.c.skydive = None
        r = await brain.run(Task('2', '测试'), self.c, [])
        self.assertEqual(r.say, '大脑暂时连不上，稍后再试。')

    async def test_result_audio_is_bound_to_evidence(self):
        self.turn.expect("未能确认操作生效。")

        async def emit(text, full=None):
            await self.f._handle(
                self.f.client,
                {"type": "response.spoken.delta", "steps": [{"kind": "text", "text": text}], "_audio": b"x"},
            )
            await self.f._handle(
                self.f.client, {"type": "response.spoken.end", "reason": "turn_eos", "full_text": full or text}
            )

        await emit("我去看看。")
        await emit("未能确认操作生效。", "我帮你，未能确认操作生效。")
        self.assertFalse(any(m == "voice.play" for m, p in self.b.fired))
        await emit("未能确认操作生效")
        await emit("好了。")
        self.assertEqual(sum(m == "voice.play" for m, p in self.b.fired), 1)
        self.assertTrue(self.turn.silent)
        self.assertTrue(any(m == "ui.say" and p["text"] == "未能确认操作生效。" for m, p in self.b.fired))

    async def test_readback_digits_and_quotes_only(self):
        self.turn.expect('“蓝色项目”的编号是 7362。')
        for text in ('好的，蓝色项目的编号是七三六二', '蓝色项目的编号是七三二六', '蓝色项目的编号是七三六二'):
            await self.f._handle(self.f.client, {'type': 'response.spoken.delta', '_audio': text.encode(),
                                                 'steps': [{'kind': 'text', 'text': text}]})
            await self.f._handle(self.f.client, {'type': 'response.spoken.end', 'reason': 'turn_eos', 'full_text': text})
        self.assertEqual([base64.b64decode(p['audio']).decode() for m,p in self.b.fired if m == 'voice.play'],
                         ['蓝色项目的编号是七三六二'])
        self.assertTrue(zh.wants_report('查看详情，返回项目编号'))
        self.turn.expect('1.5')
        await self.turn.result_audio({'type': 'response.spoken.delta', '_audio': b'x',
                                      'steps': [{'kind': 'text', 'text': '15'}]})
        await self.turn.result_audio({'type': 'response.spoken.end', 'reason': 'turn_eos', 'full_text': '15'})
        self.assertEqual(sum(m == 'voice.play' for m, _ in self.b.fired), 1)

    async def test_no_wrong_window_after_background_open(self):
        lane = self.c.skydive = FastLane(self.b, native=True, record_metrics=False)
        ctx = ToolContext(bridge=self.b, task=Task("test", "打开备忘录"), conductor=self.c)
        registry = build_registry()
        from genie_core.tools import ToolError

        with patch.object(lane, "checked_native", return_value={"verified": True, "pid": 123}) as call:
            await registry.get("act_open").handler(ctx, {"app": "Notes"})
            with self.assertRaises(ToolError):
                await registry.get("act_type").handler(ctx, {"text": "不要发到前台"})
            call.assert_awaited_once()

    async def test_shortcut_l2_survives_fallback(self):
        ctx = ToolContext(bridge=self.b, task=Task("test", "关闭窗口"), conductor=self.c)
        from genie_core.tools import ToolError

        key = build_registry().get("act_key")
        for combo in ("cmd+w", "command+q", "shift+cmd+w", "cmd+shift+d", "ctrl+m"):
            with self.assertRaises(ToolError) as e:
                await key.handler(ctx, {"combo": combo})
            self.assertEqual(e.exception.code, "needs_confirmation")
        self.assertFalse(self.b.acts())

    async def test_partial_stop_does_not_cancel_connector(self):
        t = Task("other", "outside", origin="connector", status="running")
        t.runner = asyncio.create_task(asyncio.sleep(2))
        self.c.tasks[t.id] = t
        try:
            async with self.c._voice_lane_lock:
                await self.turn.transcript("停一下，", False)
                await asyncio.sleep(0)
                self.assertTrue(self.turn.cancelled)
                self.assertFalse(t.runner.done())
        finally:
            t.runner.cancel()
            await asyncio.gather(t.runner, return_exceptions=True)

    async def test_paused_action_is_replaceable(self):
        task = Task('paused', '点击', origin='o5', status='paused')
        task.runner = asyncio.create_task(asyncio.sleep(10))
        task.skydive_action = True
        self.c.tasks[task.id] = task
        try:
            self.c.replace_voice_lane()
            await self.c.delegate('向下滚动')
            await asyncio.sleep(0)
            self.assertTrue(task.runner.cancelled())
        finally:
            task.runner.cancel()
            await asyncio.gather(task.runner, return_exceptions=True)

    async def test_native_fallback_no_shell_no_preask(self):
        self.finder_bridge()
        task = self.c.submit('在访达窗口点击发送', [], origin='o5')
        await task.runner
        self.assertTrue(task.native_cua)
        brain = Brain(None, build_registry(), '')
        ctx = ToolContext(self.c.bridge, task, self.c)
        with patch('genie_core.settings.get', side_effect=lambda key: key=='behavior.act_directly'):
            for name in ('ask_user', 'shell', 'browser', 'act_untrusted_plugin'):
                result = await brain._execute(ctx, SimpleNamespace(id='1', name=name, input={}), None)
                self.assertTrue(result['is_error'])
            self.assertFalse(task.waiting_answer)
            result = await brain._execute(ctx, SimpleNamespace(id='2', name='act_key', input={'combo':'cmd+delete'}), None)
            self.assertIn('needs_confirmation', result['content'])
            self.assertTrue(task.confirmation_pending)
            self.assertEqual(task.l2_grants, 0)

    async def test_only_expected_speech(self):
        self.assertEqual(spoken_result("点击确定", Result("done", "好了")), "")
        self.assertEqual(spoken_result("点击确定", Result("failed", "没点中")), "没点中")
        self.assertEqual(spoken_result("读取这个网页", Result("done", "内容")), "内容")
        self.assertEqual(spoken_result("点一下", Result("need_input", "哪个？")), "哪个？")

    async def test_report_needs_actual_value(self):
        for answer, expected in [("接下来我会查看文字", "failed"), ("CLICK 1", "done")]:
            b = FakeBridge(ax_lines=['[el_155] AXButton "CLICK 0" (200,200 80×40)'])
            llm = FakeLLM(['press #1\ndone "旧值"\n'], [f'done "{answer}"\n'])
            lane = FastLane(b, llm=llm, planner=True, record_metrics=False)
            out = await lane.try_text("点击按钮，然后告诉我上面写的是什么？", loose=True)
            self.assertEqual(out.status, expected)
            self.assertEqual(len(b.acts()), 1)
            if expected == "done":
                self.assertEqual(out.say, "CLICK 1")

    async def test_no_confirmation_or_screen_bypass(self):
        from genie_core.skydive.browser import register
        from genie_core.tools import ToolError

        registry = build_registry()
        lane = self.c.skydive = FastLane(self.b, browser=SimpleNamespace(current="t"), record_metrics=False)
        register(registry, lane)
        task = Task("local", "点击发送", origin="o5")
        ctx = ToolContext(bridge=self.b, task=task, conductor=self.c)
        with patch("genie_core.settings.get", return_value=True):
            with self.assertRaises(ToolError) as error:
                await registry.get("browser").handler(
                    ctx, {"action": "click", "selector": "#send", "confirmed": True}
                )
            self.assertEqual(error.exception.code, "needs_confirmation")
        self.assertEqual(self.b.calls, [])

    async def test_native_rpc_and_no_global_fallback(self):
        class Old:
            def __init__(self):
                self.calls = []

            async def call(self, m, **p):
                self.calls.append(m)
                raise ValueError("old app")

        b = Old()
        for method in ("press", "type", "key", "open", "set_value"):
            with self.assertRaises(ValueError):
                await native.dispatch(b, "act." + method, {"target": {"el": "el_1"}})
        self.assertTrue(all(m.startswith("act.skydive.") for m in b.calls))
        self.assertEqual(
            gate.check(
                parse_line('type #1 "x"', elements={1: {"role": "AXTextField", "name": "删除"}}),
                target_name="删除",
            ).action,
            "confirm",
        )

    async def test_browser_only(self):
        browser = SimpleNamespace(current="t", cancel=lambda: None)
        lane = self.c.skydive = FastLane(self.b, browser=browser, record_metrics=False)
        for cmd in [
            "后台浏览器点击按钮",
            "click the next button",
            "输入 abc",
            "按下 cmd+l",
            "打开 https://example.com 然后点击登录",
        ]:
            self.assertTrue(lane.browser_task(cmd), cmd)
            self.assertFalse((await lane.try_text(cmd)).handled, cmd)
        self.assertIsNone(lane._web_route("打开 Safari"))
        self.assertEqual(lane._web_route("打开新标签页"), ("tab", {"tab": "new"}))
        self.assertFalse(lane.browser_task("打开系统设置"))
        self.assertFalse(lane.browser_task("现在几点了"))
        self.assertFalse(lane.browser_task("我有一点累"))
        self.assertFalse(self.b.calls)
        t = self.c.submit("点击按钮", [], origin="o5")
        await t.runner
        self.assertTrue(t.browser_only)
        brain = Brain(None, build_registry(), "")
        ctx = ToolContext(bridge=self.b, task=t, conductor=self.c)
        r = await brain._execute(ctx, SimpleNamespace(id="1", name="act_click", input={}), None)
        self.assertTrue(r["is_error"])
        self.assertFalse(self.b.acts())

    async def test_empty_browser_never_hits_safari(self):
        browser = SimpleNamespace(current=None, cancel=lambda: None)
        lane = FastLane(self.b, native=True, browser=browser, record_metrics=False)
        self.assertEqual((await lane.try_text("向下滚动")).status, "failed")
        self.assertFalse(self.b.acts())
        for cmd in ["打开百度搜天气", "去百度搜天气", "帮我上网搜索天气", "在浏览器点搜索"]:
            self.assertTrue(lane.browser_task(cmd), cmd)

    async def test_missing_visible_browser_keeps_native_actions_on_desktop_route(self):
        browser = SimpleNamespace(current='headless-tab', display=None, cancel=lambda: None)
        lane = self.c.skydive = FastLane(self.b, native=True, browser=browser, record_metrics=False)
        lane._use_display = True
        lane.select_native()

        for cmd in ('在飞书中点击日历', '关闭当前窗口', '在 Finder 中进入图片目录'):
            with self.subTest(cmd=cmd):
                self.assertFalse(lane.browser_task(cmd))
                self.assertIsNone(lane._web_route(cmd))
        self.assertIsNone(lane._web_route('打开 Chrome'))
        self.assertFalse(self.b.acts())

    async def test_visible_browser_uses_native_desktop_route(self):
        browser = SimpleNamespace(current='backend-tab', display=SimpleNamespace(current='visible-tab'), cancel=lambda: None)
        lane = self.c.skydive = FastLane(self.b, native=True, browser=browser, foreground_cua=True, record_metrics=False)
        lane._use_display = True
        self.assertFalse(lane.browser_task('在 Chrome 里点击按钮'))
        self.assertFalse(lane.browser_task('在 Safari 里向下滚动'))
        self.assertTrue(lane.browser_task('在后台打开 Google 网页'))

    async def test_no_evidence(self):
        class Blank(FakeBridge):
            async def call(self, method, **p):
                if method == "see.screenshot":
                    return None
                return await super().call(method, **p)

        b = Blank()
        l = FastLane(b, native=True, record_metrics=False)
        self.assertEqual((await l.try_text("点击这里")).status, "failed")
        self.assertFalse(b.acts())

    async def test_target_not_clock(self):
        b = FakeBridge(ax_lines=['[el_1] AXButton "操作" (10,10 80×40)'])
        llm = FakeLLM(['press #1\ntype "wrong"\ndone "OK"\n'], ['done "OK"\n'])
        l = FastLane(b, llm=llm, planner=True, record_metrics=False)
        out = await l.try_text("点击按钮")
        self.assertNotEqual(out.status, "done")
        self.assertEqual(len(b.acts()), 1)

    async def test_native_cursor_movement_is_not_a_click_effect(self):
        class ShotBridge(FakeBridge):
            async def call(self, method, **p):
                r = await super().call(method, **p)
                if method == 'see.screenshot' and p.get('skydive_hide_cursor') and hidden:
                    r['cursor_hidden'] = True
                return r
        for hidden, shots in [(False, [b'old', b'pointer moved']), (True, [b'unchanged'])]:
            b = ShotBridge(app='Finder', shots=shots)
            lane = FastLane(b, native=True, record_metrics=False)
            look = await lane._look()
            r = await lane.run_lines(['click 10 10'], frame=look['fr'], before=look)
            self.assertEqual(r.status, 'failed')
            self.assertEqual(len(b.acts()), 1)

    async def test_relocate(self):
        b = FakeBridge(shots=[b"unchanged"], ax_lines=['[el_155] AXButton "CLICK 0" (200,200 80×40)'])
        llm = FakeLLM(['click 10 10\ndone ""\n'], ['press #1\ndone ""\n'])
        l = FastLane(b, llm=llm, planner=True, record_metrics=False)
        out = await l.try_text("点击按钮")
        self.assertEqual(out.status, "done")
        self.assertEqual([s.verified for s in out.steps if s.call], [False, True])

    async def test_brain_preempt_leaves_other_tasks(self):
        jobs = []
        for origin in ("o5", "connector"):
            t = Task(origin, "点击按钮", origin=origin, status="running")
            t.skydive_action = True
            t.runner = asyncio.create_task(asyncio.sleep(5))
            jobs.append(t.runner)
            self.c.tasks[t.id] = t
        try:
            await self.c.delegate("向下滚动")
            self.assertFalse(any(job.done() for job in jobs))  # a new command is not a replacement
            self.c.replace_voice_lane()
            await asyncio.sleep(0)
            self.assertTrue(jobs[0].cancelled())
            self.assertFalse(jobs[1].cancelled())
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    def finder_bridge(self, *, existing=False, works=True):
        class FinderBridge(Bridge):
            finder = {'win': 42, 'bundle': 'com.apple.finder', 'pid': 138}
            showing = False

            async def call(me, method, **params):
                if method == 'see.windows':
                    return {'windows': [me.finder] if existing or me.showing else []}
                if method == 'see.frontmost' and me.showing:
                    return {**me.finder, 'window': me.finder}
                if method in ('act.open', 'act.window_focus'):
                    me.showing = works
                if method == 'act.skydive.key' and params['combo'] == 'cmd+option+l':
                    me.finder = {**me.finder, 'title': getattr(me, 'destination', 'Downloads')}
                if method == 'see.ax_tree':
                    me.tree_target = params.get('target')
                    return {'lines': getattr(me, 'lines', ['[el_7] AXStaticText "蓝色项目" (110,110 80×25)'])}
                if method == 'ui.card':
                    me.cards[params['id']] = params['card']
                    return {'id': params['id']}
                if method == 'ui.card_health':
                    me.frames += 1
                    return dict(shown=True, state='shown', size={'w':300,'h':400},
                                title=me.cards[params['id']].get('title'), snapshot=str(me.frames))
                return await super().call(method, **params)
        b = FinderBridge()
        b.cards, b.frames = {}, 0
        b.status['hands'] = True
        self.c.bridge = self.f.bridge = b
        self.c.skydive = FastLane(b, native=True, browser=SimpleNamespace(current='t'), record_metrics=False)
        return b

    async def test_finder_visible_not_pid(self):
        b = self.finder_bridge(works=False)
        with patch('genie_core.skydive.native.asyncio.sleep', new=AsyncMock()):
            out = await self.c.delegate('打开 Finder')
        self.assertEqual(out.status, 'failed')
        self.assertIn('访达', out.say)
        self.assertEqual(b.acts(), [('act.open', {'path': '~', 'skydive': True})])
        self.assertIn('未能核验', str(b.fired))

    async def test_polite_finder_pair_and_confirmation(self):
        for existing in [False, True]:
            b = self.finder_bridge(existing=existing)
            self.turn.begin()
            await self.turn.transcript('你可以帮我打开 Finder 吗？', True)
            result = await self.turn.claim('打开 Finder', 'o5', f'open-{existing}')
            self.assertEqual((result.status, result.say), ('done', ''))
            self.assertEqual(len(b.acts()), 1)
            self.assertEqual(b.acts()[0][0], 'act.window_focus' if existing else 'act.open')
            self.assertFalse(any(m == 'voice.play' for m, _ in b.fired))
            self.assertIn('显示访达窗口', str(b.fired))
            self.assertEqual(sum(m == 'ui.card' for m, _ in b.fired), 1)
        self.turn.begin()
        with patch('genie_core.settings.get', return_value=True):
            await self.turn.transcript('帮我打开 Finder', True)
        self.assertFalse(self.turn.claims)
        self.assertEqual(len(b.acts()), 1)

    async def test_background_finder_never_focus(self):
        b = self.finder_bridge(existing=True)
        await self.turn.transcript('帮我在后台打开访达，', False)
        result = await self.turn.claim('打开 Finder', 'o5', 'bg1')
        self.assertEqual(result.status, 'done')
        self.assertEqual(b.acts(), [('act.skydive.open', {'app': 'com.apple.finder'})])

    async def test_early_open_clauses(self):
        self.assertEqual(zh.early_commands('嗯，帮我打开chrome浏览器，然后帮我打开google网页搜索一下蓝色', final=False),
                         [zh.CHROME, zh.GOOGLE])
        self.assertEqual(zh.early_commands('哎，帮我打开访达嗯，帮我找资料？', final=False), [zh.FINDER])
        self.assertEqual(zh.early_commands('帮我打开finder进入', final=False), [zh.FINDER])
        self.assertEqual(zh.early_commands('帮我打开finder进入下载目录然后', final=False), [zh.FINDER, '进入下载目录'])
        self.assertEqual(zh.early_commands('帮我打开访达', final=False), [zh.FINDER])
        self.assertEqual(zh.early_commands('打开 Google 网页', final=False), [zh.GOOGLE])
        self.assertEqual(zh.early_commands('打开访达进入下载目录备份', final=False), [zh.FINDER])
        self.assertEqual(zh.early_commands('打开访达进入下载', final=False), [zh.FINDER])
        for s in ['不要打开Finder进入下载目录', '如果打开访达进入下载目录', '请帮我输入打开访达进入下载目录', '“打开finder进入下载目录”']:
            self.assertFalse(zh.early_commands(s, final=False))
        for t in ['如何打开访达，', '打开访达吗？', '别打开访达，', '明天帮我打开访达，',
                  '帮我打开访达的目录，', '“打开访达”，', '如果打开访达，', '输入打开访达，', '打开访达，可以吗？',
                  '打开浏览器，']:
            self.assertFalse(zh.early_commands(t, final=False), t)
        for t in ['可以帮我打开funder吗？', '可以帮我打开finer吗？', '可以帮我打开feer吗？']:
            self.assertTrue(zh.is_operation(t))
            self.assertFalse(zh.early_commands(t, final=True))

    async def test_late_combined_delegate_after_partial_and_omitted_google(self):
        b = self.finder_bridge()
        browser = self.c.skydive.browser
        browser.call = AsyncMock(return_value={'verified': True})
        browser.show_window = AsyncMock(side_effect=AssertionError('no window during web task'))
        self.c.channel_task = AsyncMock(side_effect=[Result('done'), Result('failed', say='未找到目标。')])
        await self.turn.transcript('帮我在后台打开 Chrome 浏览器，然后帮我打开 Google 网页搜索一下蓝色', False)
        await self.turn.pending_open
        for claim in self.turn.claims:
            claim.at -= 25
        task = '在后台打开 Chrome 浏览器，搜索蓝色项目；再打开 Finder 的 Pictures 目录，找一张图片'
        result = await self.turn.claim(task, 'o5', 'late')
        self.assertEqual(result.status, 'failed')
        self.assertEqual([a.args[0] for a in browser.call.await_args_list], ['tab', 'open'])
        calls = self.c.channel_task.await_args_list
        self.assertEqual([a.args[:2] for a in calls], [('搜索蓝色项目', 'web'), ('打开 Finder 的 Pictures 目录，找一张图片', 'finder')])
        self.assertEqual(b.acts(), [])
        self.assertNotIn('蓝色项目', str(b.fired))
        self.assertEqual(len({p['id'] for m, p in b.fired if m == 'ui.card'}), 2)

    async def test_visible_chrome_is_native_cua_app(self):
        b = self.finder_bridge()
        self.c.skydive.foreground_cua = True
        self.c.skydive.foreground_cua = True
        original = b.call
        async def call(method, **params):
            if method == 'act.open' and params.get('app') == 'Google Chrome':
                b.calls.append((method, params))
                return {'ok': True, 'pid': 99, 'bundle': 'com.google.Chrome'}
            if method == 'see.frontmost':
                return {'app': 'Google Chrome', 'bundle': 'com.google.Chrome', 'pid': 99,
                        'window': {'win': 77, 'pid': 99, 'bundle': 'com.google.Chrome', 'frame': [0,0,1200,800]}}
            return await original(method, **params)
        b.call = call
        result = await self.turn.claim('打开 Chrome 浏览器', 'o5', 'open')
        self.assertEqual(result.status, 'done')
        self.assertTrue(any(m == 'act.open' and p.get('app') == 'Google Chrome' for m,p in b.calls))

    async def test_backend_chrome_is_not_a_visible_tab(self):
        self.finder_bridge()
        self.c.skydive.native = False
        browser = self.c.skydive.browser
        browser.call = AsyncMock(return_value={'verified': True})
        browser.show_window = AsyncMock(return_value={'verified': True})
        self.assertEqual((await self.c.delegate('在后台打开 Chrome 浏览器')).status, 'done')
        browser.call.assert_awaited_once_with('tab', tab='new')

    async def test_visible_compound_partial_opens_once_then_calls_model(self):
        self.finder_bridge()
        bg = self.c.skydive.browser
        bg.display = SimpleNamespace(current='tab', call=AsyncMock(return_value={'verified':True}))
        bg.call = AsyncMock()
        bg.show_window = AsyncMock(return_value={'verified': True})
        text = '打开 Chrome，然后打开 Google 网页，搜索后台管理'
        await self.turn.transcript(text, False)
        await self.turn.pending_open
        bg.show_window.assert_awaited_once()
        bg.display.call.assert_awaited_once_with('open', url='https://www.google.com/')
        self.assertFalse(self.c.tasks)
        await self.turn.claim(text, 'o5', 'compound')
        task, = self.c.tasks.values()
        self.assertEqual(task.text, '搜索后台管理')
        self.assertTrue(task.browser_only and task.web_visible and task.web_search)
        self.assertIs(task.web_target, bg.display)
        bg.call.assert_not_called()
        self.assertEqual((bg.show_window.await_count, bg.display.call.await_count), (1,1))

    async def test_chrome_compound_scroll_and_tab_before_final(self):
        bg, shown = await self.open_owned_chrome()
        bg.show_window.reset_mock()
        text = '打开 Chrome，然后向下滚动，然后下一个标签页，'
        await self.turn.transcript(text, False)
        await self.turn.pending_action
        self.assertFalse(self.turn.final)
        self.assertEqual([a.args[0] for a in shown.call.await_args_list], ['scroll','tab'])
        await self.turn.transcript(text, True)
        res = await self.turn.claim(text, 'o5', 'multi')
        self.assertEqual(res.status,'done')
        self.assertEqual((bg.show_window.await_count, shown.call.await_count), (1,2))
        self.assertFalse(self.c.tasks)
        bg.call.assert_not_called()
        self.assertEqual(zh.early_commands('打开 Chrome，然后向下滚动三屏，', final=False), [zh.CHROME])
        self.assertEqual(zh.early_commands('打开 Chrome，然后输入向下滚动，', final=False), [zh.CHROME])

    async def test_cumulative_delegates_reuse_dispatched_prefix(self):
        for timing in ('no-asr', 'early-asr', 'late-asr'):
            with self.subTest(timing=timing):
                self.turn.begin()
                b = self.finder_bridge()
                text = '打开 Finder 进入下载目录，查找项目'
                if timing == 'early-asr':
                    await self.turn.transcript('打开 Finder 进入', False)
                await self.turn.claim('打开访达', 'o5', 'first-' + timing)
                if timing == 'late-asr':
                    await self.turn.transcript(text, True)
                result = await self.turn.claim(text, 'o5', 'finder-' + timing)
                self.assertEqual(result.status, 'done')
                self.assertEqual([m for m, _ in b.acts()], ['act.open', 'act.skydive.key'])
                self.assertEqual(list(self.c.tasks.values())[-1].finder_window, (138, 42, 'Downloads'))

                self.turn.begin()
                bg, shown = await self.open_owned_chrome()
                bg.show_window.reset_mock()
                text = '打开 Chrome，然后向下滚动，然后下一个标签页，'
                if timing == 'early-asr':
                    await self.turn.transcript('打开 Chrome，然后向下滚动，然后', False)
                first = self.turn.claim('打开 Chrome', 'o5', 'chrome-' + timing)
                second = self.turn.claim('向下滚动', 'o5', 'scroll-' + timing)
                if timing == 'late-asr':
                    await self.turn.transcript(text, True)
                last = self.turn.claim(text, 'o5', 'combined-' + timing)
                self.assertEqual([r.status for r in await asyncio.gather(first, second, last)], ['done'] * 3)
                bg.show_window.assert_awaited_once()
                self.assertEqual([a.args[0] for a in shown.call.await_args_list], ['scroll', 'tab'])
                bg.call.assert_not_called()

    async def test_repeated_navigation_preserves_count_and_failed_prefix_stops_tail(self):
        bg, shown = await self.open_owned_chrome()
        await self.turn.claim('向下滚动', 'o5', 'one')
        text = '向下滚动，再向下滚动，然后向上滚动'
        await self.turn.claim(text, 'o5', 'all')
        await self.turn.transcript(text, True)
        await self.turn.pending_action
        self.assertEqual([a.kwargs['dy'] > 0 for a in shown.call.await_args_list], [True, True, False])
        self.turn.begin()
        shown.call.reset_mock()
        shown.call.return_value = {'verified':False}
        await self.turn.claim('向下滚动', 'o5', 'miss')
        self.assertEqual((await self.turn.claim(text, 'o5', 'do-not-replay')).status, 'failed')
        shown.call.assert_awaited_once()
        bg.call.assert_not_called()

    async def test_partial_suffix_survives_early_whole_delegate(self):
        """A whole-goal delegate must not suppress a later sealed search/save suffix."""
        await self.open_owned_chrome()

        async def web(*args, **kwargs):
            data = findings.capture.get()
            data.headings = ('新闻标题',)
            data.at = time.monotonic()
            return Result('done')

        self.c.channel_task = AsyncMock(side_effect=web)
        save = AsyncMock(return_value=Result('done'))
        with patch('genie_core.skydive.native.notes', save), \
             patch('genie_core.settings.get', side_effect=lambda key: key == 'behavior.act_directly'):
            self.turn.delegated_tail = True
            self.turn.transcribed = '嗯，帮我打开 Chrome，然后打开 Google，搜一下今天的新闻，最后存到本地备忘录'
            await self.turn.transcript(self.turn.transcribed, False)
            result = await self.turn.pending_action

        self.assertEqual(result.status, 'done')
        self.assertEqual([call.args[:2] for call in self.c.channel_task.await_args_list],
                         [('在 Google 搜索今天的新闻', 'web')])
        save.assert_awaited_once()

    async def test_live_chrome_followup_partial_then_whole_delegate(self):
        bg, shown = await self.open_owned_chrome()
        text = '嗯，帮我在 Chrome 里，往下滚一点，然后切回上一个标签页，再返回上一页，然后刷新当前页面，'
        await self.turn.transcript(text, False)
        await self.turn.pending_action
        self.assertFalse(self.turn.final)
        self.assertEqual([a.args[0] for a in shown.call.await_args_list], ['scroll', 'tab', 'back', 'reload'])
        await self.turn.transcript(text, True)
        result = await self.turn.claim(text, 'o5', 'whole')
        self.assertEqual(result.status, 'done')
        self.assertEqual(shown.call.await_count, 4)
        self.assertFalse(self.c.tasks)
        bg.call.assert_not_called()

    async def test_no_speculative_chrome_misrouting(self):
        bg, shown = await self.open_owned_chrome()
        for text in ('在 Chrome 里刷新当前页面', '如果在 Chrome 里返回上一页，', '帮我输入在 Chrome 里向下滚动，',
                     '在 Chrome 里返回上一页吗？', '在 Chrome 里向下滚动三屏，', '在 Chrome 里点击第一项，',
                     '在 Chrome 里不要往下滚动，', '在 Chrome 里往下滚动的意思是什么？'):
            self.turn.begin()
            await self.turn.transcript(text, False)
            self.assertIsNone(self.turn.pending_action, text)
        self.c.skydive._use_display = False
        await self.turn.transcript('在 Chrome 里，往下滚动，然后返回上一页，', False)
        self.assertIsNone(self.turn.pending_action)
        bg.call.assert_not_called()
        shown.call.assert_not_called()

    async def open_owned_chrome(self):
        self.finder_bridge()
        background = self.c.skydive.browser
        background.call = AsyncMock(return_value={'verified': True})
        background.display = SimpleNamespace(current='visible-tab', call=AsyncMock(return_value={'verified': True}))
        background.show_window = AsyncMock(return_value={'verified': True})
        r = await self.c.delegate('打开 Chrome 浏览器')
        self.assertEqual(r.status, 'done')
        return background, background.display

    def wire_web_brain(self, turn):
        from genie_core.skydive.browser import register
        registry = build_registry()
        register(registry, self.c.skydive)
        self.c.brain = Brain(SimpleNamespace(turn=turn), registry, '', max_steps=6)
        self.c.cfg = SimpleNamespace(has_llm=True)
        self.c._run = Conductor._run.__get__(self.c)
        self.c._finish = AsyncMock()

    @staticmethod
    def block(i, **args):
        data = dict(type='tool_use', name='finish' if 'status' in args else 'browser', id=str(i), input=args)
        return SimpleNamespace(**data, model_dump=lambda **_: data)

    async def replay_search(self, scenario='normal'):
        """Recorded words + real routing, Brain and tool handlers; simulated model and Chrome."""
        bg, shown = await self.open_owned_chrome()
        home = {'url':'https://www.google.com/', 'text':'首页', 'controls':[
            {'selector':'#field7', 'role':'combobox', 'label':'搜索词'},
            {'selector':'#find3', 'role':'submit', 'label':'搜索'}]}
        typed = {**home, 'controls': [home['controls'][0], {'selector':'#suggest', 'role':'option', 'label':'联想'},
                                         {**home['controls'][1], 'selector':'#newButton'}]}
        result = {'url':'https://www.google.com/results', 'controls':[], 'text':'今天的新闻 · 结果一', 'headings':['结果一']}
        if scenario == 'challenge':
            result['challenge'] = True
        if scenario == 'unchanged':
            result['text'] = home['text']
        if scenario == 'unrelated':
            result['text'] = '这是另一个页面'
        if scenario == 'no_results':
            result['headings'] = []
        page = home
        calls = []
        async def cdp(action, **params):
            nonlocal page
            calls.append((action, params))
            if action == 'read':
                return page
            if action == 'type':
                page = typed
            if action == 'click':
                page = result
            return {'verified': True, 'via': 'navigation' if action == 'click' else 'dom'}
        shown.call.side_effect = cdp
        rounds = []
        async def model(system, messages, tools, on_tool_use):
            i = len(rounds)
            content = messages[-1]['content'][0]
            rounds.append((tools,content))
            if i == 0:
                obs = json.loads(messages[0]['content'][-1]['text'].split('：',1)[1])
                ref = next(c['ref'] for c in obs['controls'] if c['role']=='combobox')
                b = self.block(i, action='type', ref=ref, text='今天的新闻')
            elif i == 1 and scenario != 'type_only':
                obs = json.loads(content['content'])['page']
                ref = next(c['ref'] for c in obs['controls'] if c['role']=='submit')
                b = self.block(i, action='click', ref=ref)
            else:
                b = self.block(i, status='done', say='好了。')
            on_tool_use(b)
            if scenario == 'premature' and i == 1:
                finish = self.block('early', status='done', say='好了。')
                on_tool_use(finish)
                return SimpleNamespace(content=[b, finish])
            return SimpleNamespace(content=[b])
        self.wire_web_brain(model)
        await self.turn.transcript('进到google搜一下今天的新闻。', False)
        await self.turn.pending_open
        self.assertTrue(self.turn.silent)
        self.assertEqual(calls, [('open', {'url':'https://www.google.com/'})])  # no partial payload
        await self.turn.transcript('进到google搜一下今天的新闻。', True)
        with patch('genie_core.settings.get', side_effect=lambda k: k == 'behavior.act_directly'):
            r = await self.turn.claim('在 Google 搜索今天的新闻', 'o5', 'search')
        bg.call.assert_not_called()
        for tools, _ in rounds:
            self.assertNotIn('ask_user', [t['name'] for t in tools])
            tool = next(t for t in tools if t['name']=='browser')
            self.assertNotIn('search', tool['input_schema']['properties']['action']['enum'])
        self.assertFalse(any(m=='voice.play' for m,_ in self.f.bridge.fired))
        self.assertFalse(self.f.bridge.acts())
        return r, calls, rounds

    async def test_actual_search_transcript_and_delegate(self):
        r, calls, rounds = await self.replay_search()
        self.assertEqual((r.status, r.say), ('done', ''))
        self.assertEqual([a for a,p in calls], ['open','read','type','read','click','read'])
        self.assertEqual(calls[2][1]['selector'], '#field7')
        self.assertEqual(calls[4][1]['selector'], '#newButton')
        self.assertEqual(len(rounds), 3)
        self.assertIn('今天的新闻 · 结果一', rounds[-1][1]['content'])
        self.assertIn('可见 Chrome · 点击控件', str(self.f.bridge.fired))
        self.assertNotIn('今天的新闻', str(self.f.bridge.fired))

    async def test_search_input_is_not_completion(self):
        r, calls, _ = await self.replay_search('type_only')
        self.assertEqual(r.status, 'failed')
        self.assertNotIn('click', [a for a,_ in calls])

    async def test_search_unchanged_page_is_not_completion(self):
        r, _, _ = await self.replay_search('unchanged')
        self.assertEqual(r.status, 'failed')

    async def test_result_without_matching_query_is_not_completion(self):
        r, _, _ = await self.replay_search('unrelated')
        self.assertEqual(r.status, 'failed')

    async def test_result_without_result_structure_is_not_completion(self):
        r, _, _ = await self.replay_search('no_results')
        self.assertEqual(r.status, 'failed')

    async def test_same_turn_finish_requires_review(self):
        r, calls, rounds = await self.replay_search('premature')
        self.assertEqual((r.status, len(rounds)), ('done', 3))
        self.assertIn('结果一', rounds[-1][1]['content'])
        self.assertEqual(sum(a == 'click' for a, _ in calls), 1)

    async def test_chrome_navigation_followups_with_or_without_previous_background(self):
        bg, shown = await self.open_owned_chrome()
        for page in (None, 'old-tab'):
            bg.current = page
            for cmd, action in [('在 Chrome 往下滚动', 'scroll'), ('打开 Google 网页', 'open'),
                                ('打开新标签页', 'tab'), ('返回上一页', 'back'), ('前进', 'forward'), ('刷新页面', 'reload')]:
                self.assertEqual((await self.c.delegate(cmd)).status, 'done', cmd)
                self.assertEqual(shown.call.await_args.args[0], action, cmd)
        self.assertEqual(shown.call.await_count, 12)
        bg.call.assert_not_called()
        self.assertEqual((await self.c.delegate('在后台打开 Google 网页')).status, 'done')
        bg.call.assert_awaited_once_with('open', url='https://www.google.com/')
        self.assertIs(self.c.skydive.web_target('在 Google 搜索后台管理'), shown)

    async def test_browser_task_pins_profile_and_tab(self):
        from genie_core.skydive.browser import register
        bg, shown = await self.open_owned_chrome()
        registry = build_registry()
        register(registry, self.c.skydive)
        task = self.c.submit('在 Chrome 中点击第一个链接', [], origin='o5')
        await task.runner
        self.assertTrue(task.browser_only and task.web_visible)
        self.assertEqual((await self.c.delegate(zh.BACKGROUND_CHROME)).status, 'done')
        self.assertIs(self.c.skydive.web_target(), bg)
        ctx = ToolContext(self.c.bridge, task, self.c)
        tool = registry.get('browser').handler
        shown.call.side_effect = [{'url':'https://example.com/', 'controls':[
            {'selector':'#first', 'role':'a', 'label':'第一条'}]}, {'verified':True}, {'url':'https://example.com/detail'}]
        await tool(ctx, {'action': 'read'})
        await tool(ctx, {'action': 'click', 'ref': 1, 'selector': '#fake', 'target': 'background', 'confirmed': True})
        self.assertEqual(shown.call.await_count, 3)
        self.assertEqual(shown.call.await_args_list[1].kwargs, dict(selector='#first', expected_tab='visible-tab',
                         expected_control=('https://example.com/', 'a', '第一条')))
        shown.call.assert_awaited_with('read', expected_tab='visible-tab')
        bg.call.assert_awaited_once_with('tab', tab='new')

    async def test_closed_visible_window_never_falls_back(self):
        from genie_core.skydive.browser import Browser
        bg, _ = await self.open_owned_chrome()
        bg.display = Browser(visible=True)
        bg.display._start = AsyncMock(side_effect=AssertionError('do not start a browser'))
        r = await self.c.delegate('刷新页面')
        self.assertEqual(r.status, 'failed')
        self.assertIn('已关闭', r.say)
        bg.call.assert_not_called()
        bg.display._start.assert_not_called()

    async def test_user_switched_tabs_between_read_and_click(self):
        from genie_core.skydive.browser import Browser, BrowserError
        b = Browser(visible=True)
        b.proc = SimpleNamespace(returncode=None)
        b.tabs = ['old', 'new']
        b.current, b.session = 'old', 's1'
        async def cdp(method, **params):
            if method == 'Target.getTargets':
                return {'targetInfos': [{'type':'page','targetId':t} for t in b.tabs]}
            if method == 'Target.detachFromTarget':
                return {}
            if method == 'Target.attachToTarget':
                return {'sessionId':'s2'}
            if method == 'Target.getTargetInfo':
                return {'targetInfo':{'targetId':'new','attached':True}}
            raise AssertionError(method)
        b._rpc = cdp
        b._eval = AsyncMock(side_effect=['hidden', 'visible'])
        with self.assertRaisesRegex(BrowserError, '标签页已改变'):
            await b.call('click', selector='#one', expected_tab='old')
        self.assertEqual(b.current, 'new')

    async def test_direct_browser_does_not_preask_or_autogrant(self):
        from genie_core.skydive.browser import NeedsConfirmation, register
        from genie_core.brain.agent import _direct_cua_task
        _, shown = await self.open_owned_chrome()
        registry = build_registry()
        register(registry, self.c.skydive)
        task = self.c.submit('点击网页付款按钮', [], origin='o5')
        await task.runner
        ctx = ToolContext(self.c.bridge, task, self.c)
        brain = Brain(None, registry, '')
        ask = SimpleNamespace(id='ask', name='ask_user', input={'risk': 'L2', 'question': '允许搜索吗？'})
        click = SimpleNamespace(id='act', name='browser', input={'action':'click', 'ref':1, 'confirmed':True})
        shown.call.side_effect = [{'url':'https://example.com/', 'controls':[
            {'selector':'#pay', 'role':'submit', 'label':'付款'}]}, NeedsConfirmation('payment')]
        with patch('genie_core.settings.get', side_effect=lambda key: key=='behavior.act_directly'):
            await registry.get('browser').handler(ctx, {'action':'read'})
            self.assertTrue(_direct_cua_task(task))
            self.assertTrue((await brain._execute(ctx, ask, None))['is_error'])
            self.assertFalse(task.waiting_answer)
            self.assertEqual(task.l2_grants, 0)
            self.assertIn('needs_confirmation', (await brain._execute(ctx, click, None))['content'])
            self.assertTrue(task.confirmation_pending)
            self.assertFalse(_direct_cua_task(task))
            shown.call.assert_awaited_with('click', selector='#pay', expected_tab='visible-tab',
                                           expected_control=('https://example.com/', 'submit', '付款'))
            self.assertFalse(task.acts_confirmed)

    async def test_search_guard_and_no_partial_payloads(self):
        for text in ('如果在 Google 搜索照片', '不要在 Google 搜索照片', '搜索框写的是什么？',
                     '可以在 Google 搜索天气吗？', '输入“在 Google 搜索猫”'):
            self.assertFalse(zh.web_search(text), text)
        for text in ('在 Google 搜索示例', '用 Google 搜索照片然后点第一条', 'Google 搜索资料，告诉我标题',
                     '嗯，帮我用谷歌查找示例', '在百度搜一下今天的天气'):
            self.assertTrue(zh.web_search(text), text)
            self.assertEqual(zh.early_commands(text, final=False), [])
        self.assertFalse(zh.early_commands('打开访达，别执行', final=True))
        self.assertTrue(zh.non_command('可以帮我打开funder吗？'))

    async def test_search_evidence_and_site_challenge(self):
        r, calls, rounds = await self.replay_search('challenge')
        self.assertEqual(r.status, 'failed')
        self.assertIn('人机验证', r.say)
        self.assertIn('网站要求人机验证', str(self.c.bridge.fired))
        self.assertEqual(len(rounds), 2)
        self.assertEqual(sum(a=='click' for a,_ in calls), 1)

    async def test_no_search_shortcut(self):
        from genie_core.skydive.browser import Browser, BrowserError, entry_url, register
        from genie_core.tools import ToolError
        url = 'https://www.google.com/search?q=blue+project'
        self.assertTrue(entry_url('https://www.google.com/', '在 Google 搜索新闻'))
        self.assertTrue(entry_url(url, '打开 ' + url))
        self.assertFalse(entry_url(url, '打开 ' + url + '2'))
        b = Browser()
        b._start = AsyncMock()
        with self.assertRaises(BrowserError):
            await b.call('search', text='示例')
        b._start.assert_not_called()
        bg, shown = await self.open_owned_chrome()
        registry = build_registry()
        register(registry, self.c.skydive)
        task = self.c.submit('在 Google 搜索新闻', [], origin='o5')
        await task.runner
        ctx = ToolContext(self.c.bridge, task, self.c)
        for target in [url, 'https://example.com/api/search?q=test', 'https://example.com/result']:
            with self.assertRaises(ToolError):
                await registry.get('browser').handler(ctx, {'action':'open', 'url':target})
        shown.call.assert_not_called()
        bg.call.assert_not_called()

    async def test_search_click_vs_consequential_submit(self):
        from genie_core.skydive.browser import Browser, NeedsConfirmation
        b = Browser()
        b._start = AsyncMock()
        b._rpc = AsyncMock()
        hit = dict(x=10, y=20, state=['https://example.com/'], hit=True, submit=True, search=True, label='搜索')
        for change in ({'search':False}, {'label':'搜索并付款'}):
            b._eval = AsyncMock(return_value={**hit, **change})
            with self.assertRaises(NeedsConfirmation):
                await b.call('click', selector='#search')
        b._rpc.assert_not_called()
        b._eval = AsyncMock(side_effect=[hit, hit, 'https://example.com/search?q=test'])
        self.assertTrue((await b.call('click', selector='#search'))['verified'])
        self.assertEqual([call.kwargs['type'] for call in b._rpc.await_args_list], ['mousePressed', 'mouseReleased'])

    async def test_enter_only_for_verified_focused_search(self):
        from genie_core.skydive.browser import Browser, StaleControl, SiteChallenge
        b = Browser()
        b._start = AsyncMock()
        b._rpc = AsyncMock()
        hit = dict(state=['https://example.com/', '', '测试'], hit=True, submit=False, search=False, enterLabel='搜索')
        for change in ({'enterLabel':''}, {'enterLabel':'搜索并支付'}, {'state':['https://example.com/', '', '变更']}):
            b._eval = AsyncMock(return_value={**hit, **change})
            with self.assertRaises(StaleControl):
                await b.call('enter', selector='#field', typed_value='测试')
        b._rpc.assert_not_called()
        b._eval = AsyncMock(side_effect=[hit, hit, 'https://example.com/sorry/index'])
        with self.assertRaises(SiteChallenge):
            await b.call('enter', selector='#field', typed_value='测试')
        self.assertEqual([a.kwargs['type'] for a in b._rpc.await_args_list], ['keyDown','keyUp'])

    async def test_stale_control_can_reobserve_but_uncertain_click_stops(self):
        from genie_core.skydive.browser import BrowserError, StaleControl, register
        _, shown = await self.open_owned_chrome()
        registry = build_registry()
        register(registry, self.c.skydive)
        task = self.c.submit('点击网页第一条链接', [], origin='o5')
        await task.runner
        brain = Brain(None, registry, '')
        ctx = ToolContext(self.c.bridge, task, self.c)
        page = {'url':'https://example.com/', 'controls':[{'selector':'#item','role':'a','label':'详情'}]}
        shown.call.side_effect = [page, StaleControl('目标被遮挡'), page, BrowserError('点击后状态不明')]
        async def run(**args):
            task.web_review_pending = False
            return await brain._execute(ctx, self.block('op', **args), None)
        await run(action='read')
        self.assertIn('reobserve', (await run(action='click', ref=1))['content'])
        self.assertFalse(task.action_failed)
        read = await run(action='read')
        self.assertEqual(task.web_retry_pending, 'click')
        ref = json.loads(read['content'])['controls'][0]['ref']
        self.assertNotEqual(ref, 1)
        self.assertIn('browser_failed', (await run(action='click', ref=ref))['content'])
        self.assertTrue(task.action_failed)
        self.assertIn('not_verified', (await run(action='click', ref=ref))['content'])
        self.assertEqual(shown.call.await_count, 4)

    async def test_scroll_dispatches_wheel_then_observes(self):
        from genie_core.skydive.browser import Browser
        b = Browser()
        b._start = AsyncMock()
        b._rpc = AsyncMock()
        b._eval = AsyncMock(side_effect=[0, [300,200], 0, 360])
        self.assertEqual(await b.call('scroll', dy=360), {'verified':True, 'y':360})
        b._rpc.assert_awaited_once_with('Input.dispatchMouseEvent', type='mouseWheel', x=300, y=200, deltaX=0, deltaY=360)

    async def test_failed_prefix_stops_queued_open_and_tail(self):
        self.finder_bridge()
        browser = self.c.skydive.browser
        browser.call = AsyncMock(return_value={'verified': False})
        self.c.channel_task = AsyncMock()
        t = '在后台打开 Chrome 浏览器，然后打开 Google 网页，搜索测试'
        await self.turn.transcript(t, False)
        self.assertEqual((await self.turn.claim(t, 'o5', 'nope')).status, 'failed')
        # Google is an independent owned-browser action. A visible Chrome launch
        # can fail while the headless Google navigation still proceeds, but the
        # search tail must remain blocked by the failed browser prefix.
        self.assertEqual(browser.call.await_count, 2)
        self.assertEqual([call.args[0] for call in browser.call.await_args_list], ['tab', 'open'])
        self.c.channel_task.assert_not_called()

    async def test_finder_tool_isolation_and_readback(self):
        b = self.finder_bridge()
        b.showing = True
        registry = build_registry()
        native.register_finder(registry, self.c.skydive)
        task = Task('t', '查找蓝色项目', origin='o5')
        ctx = ToolContext(bridge=b, task=task, conductor=self.c)
        brain = Brain(None, registry, '')
        block = SimpleNamespace(id='q', name='finder_lookup', input={'name':'蓝色项目'})
        self.assertTrue((await brain._execute(ctx, block, None))['is_error'])
        task.finder_only = True
        result = await brain._execute(ctx, block, None)
        self.assertIn('蓝色项目', result['content'])
        self.assertTrue(task.finder_verified)
        task.finder_review_pending = False  # next model round
        block.input = {'name':'另一个项目'}
        self.assertTrue((await brain._execute(ctx, block, None))['is_error'])
        self.assertFalse(task.finder_verified)
        block.name = 'shell'
        self.assertTrue((await brain._execute(ctx, block, None))['is_error'])

    def test_finder_optional_tools_follow_user_request(self):
        from genie_core.skydive.explore import finder_optional_tools

        plain = SimpleNamespace(text='查找下载目录里的 PDF，统计数量并展示摘要')
        self.assertEqual(finder_optional_tools(plain), set())
        visual = SimpleNamespace(text='查找 PDF，看看缩略图并截一张屏幕截图')
        self.assertIn('see_screenshot', finder_optional_tools(visual))
        keyboard = SimpleNamespace(text='在 Finder 里按回车打开选中的文件')
        self.assertIn('act_key', finder_optional_tools(keyboard))

    async def test_background_web_open_uses_owned_browser_fast_lane(self):
        browser = SimpleNamespace(current='tab-1', display=None,
                                  call=AsyncMock(return_value={'tab': 2, 'verified': True}),
                                  cancel=lambda: None)
        self.b.status.update(hands=True, locked=False)
        self.c.skydive = FastLane(self.b, native=True, browser=browser, record_metrics=False)
        result = await self.c.delegate('在后台打开 Chrome')
        self.assertEqual(result.status, 'done')
        browser.call.assert_awaited_once_with('tab', tab='new')
        self.assertFalse(self.b.acts())
        self.assertFalse(any(method == 'ui.say' for method, _ in self.b.fired))

    async def test_compound_finder_while_speaking(self):
        b = self.finder_bridge()
        b.lines = ['[el_7] AXImage "合同.PDF" (110,110 80×25)',
                   '[el_8] AXStaticText value="合同.PDF" (110,135 80×25)',
                   '[el_9] AXTextField value="第二份.pdf" (210,240 80×25)',
                   '[el_10] AXTextField "PDF 简介.txt" (210,340 80×25)',
                   '[el_11] AXImage "未下载.pdf.part" (210,410 80×25)']
        turns = []
        program = [('finder_lookup', {'name':'PDF','extension':True}), ('finder_present', {'kind':'summary'}),
                   ('finder_present', {'kind':'fireworks'}), ('finish', {'status':'done','say':'好了。'})]
        async def model(system, messages, tools, on_tool_use):
            i = len(turns)
            turns.append(([t['name'] for t in tools], messages[-1]['content'][0]))
            name, args = program[i]
            block = self.block(i, **args)
            block.name = name
            on_tool_use(block)
            return SimpleNamespace(content=[block])
        self.wire_web_brain(model)
        native.register_finder(self.c.brain.registry, self.c.skydive)
        self.c.skydive.browser.call = AsyncMock(side_effect=AssertionError('wrong window'))
        text = '帮我打开finder进入下载目录，然后呃找一下有没有PDF文件，然后看看有几个帮我把对应的信息给我总结展示一下，然后在桌面放个烟花。'
        self.assertFalse(zh.wants_report(text))
        self.assertTrue(zh.wants_report(text+'告诉我有几个'))
        with patch('genie_core.settings.get', side_effect=lambda key: key=='behavior.act_directly'):
            await self.turn.transcript('帮我打开finder进入', False)
            await self.turn.pending_open
            self.assertEqual([m for m,_ in b.acts()], ['act.open'])
            await self.turn.transcript(text.split('有没有')[0], False)
            await self.turn.pending_open
            self.assertFalse(self.turn.final or turns)
            self.assertEqual(b.acts()[-1], ('act.skydive.key', {'pid':138, 'win':42, 'combo':'cmd+option+l'}))
            await self.turn.transcript(text, False)
            await self.turn.transcript(text, True)
            result = await self.turn.claim('打开 Finder 进入下载目录，查找 PDF 文件并统计数量，在桌面放烟花', 'o5', 'finder')
        self.assertEqual((result.status, result.say), ('done', ''), turns)
        self.assertEqual(len(b.acts()), 2)
        self.assertEqual(b.tree_target, {'win':42})
        self.assertEqual(json.loads(turns[1][1]['content'])['visible_count'], 2)
        self.assertEqual(len(b.cards), 2)
        self.assertEqual(b.frames, 3)
        self.assertNotIn('合同', str(list(b.cards.values())[-1]))
        self.assertNotIn('PDF 简介', str(b.cards))
        for tools, _ in turns:
            self.assertFalse(set(tools) & {'ask_user','browser','shell','see_screenshot','act_key'})
        self.assertFalse(any(m=='voice.play' for m,_ in b.fired))
        self.c.skydive.browser.call.assert_not_called()

    async def test_finder_direct_or_late_delegate_pins_window(self):
        for late in [False, True]:
            b = self.finder_bridge()
            self.turn.begin()
            request = '打开 Finder 进入下载目录，查找项目'
            if late:
                await self.turn.transcript('打开Finder进入', False)
                await self.turn.pending_open
                r = await self.turn.claim(request, 'o5', 'late-nav')
            else:
                r = await self.c.delegate(request)
            self.assertEqual(r.status, 'done')
            task = list(self.c.tasks.values())[-1]
            self.assertTrue(task.finder_only)
            self.assertEqual(task.finder_window, (138,42,'Downloads'))
            self.assertEqual([m for m,_ in b.acts()], ['act.open', 'act.skydive.key'])

    async def test_finder_stop_on_switched_window_or_wrong_title(self):
        for switch in (True, False):
            self.turn.begin()
            b = self.finder_bridge()
            await self.turn.transcript('打开Finder进入', False)
            await self.turn.pending_open
            if switch:
                b.finder = {**b.finder, 'win':43}
            b.destination = '不相关'
            with patch('genie_core.skydive.native.asyncio.sleep', new=AsyncMock()):
                r = await self.turn.claim('打开 Finder 进入下载目录，查找项目', 'o5', str(switch))
            self.assertEqual(r.status, 'failed')
            self.assertEqual(len(b.acts()), 1 if switch else 2)
            self.assertFalse(self.c.tasks)

    async def test_finder_gesture_only_hits_pinned_window(self):
        for hit, success in [(42, True), (53, False)]:
            b = self.finder_bridge()
            b.finder = {**b.finder, 'app':'Finder', 'frame':[200,200,600,400]}
            original = b.call
            async def simulate(method, **params):
                if method == 'see.element_at':
                    return {'pid':138, 'window':{'win':hit}}
                if method == 'act.finder_scroll':
                    b.calls.append((method, params))
                    return dict(ok=True, verified=True, view='ListView', pid=138, win=42,
                                before=0, after=0.2, content_dy=-160)
                return await original(method, **params)
            b.call = simulate
            self.c.skydive.browser.call = AsyncMock()
            r = await self.c.delegate('打开 Finder，然后往下滚动')
            self.assertEqual(r.status, 'done' if success else 'failed')
            self.assertEqual(len(b.acts()), 2 if success else 1)
            self.c.skydive.browser.call.assert_not_called()
            if success:
                self.assertEqual(b.acts()[-1][0], 'act.finder_scroll')
                self.assertEqual(b.acts()[-1][1]['win'], 42)
                self.assertNotIn('target', b.acts()[-1][1])
                self.assertIn({'win':42}, [p['target'] for m,p in b.calls if m=='see.screenshot'])

    async def test_finder_omitted_app_name_is_not_another_site(self):
        b = self.finder_bridge()
        await self.turn.transcript('帮我打开Finder进入下载目录找一下项目', False)
        await self.turn.pending_open
        await self.turn.claim('打开 Finder', 'o5', 'a')
        await self.turn.claim('进入下载目录', 'o5', 'b')
        await self.turn.claim('找一下项目', 'o5', 'c')
        self.assertEqual(len(b.acts()), 2)
        task, = self.c.tasks.values()
        self.assertTrue(task.finder_only)
        self.assertEqual(task.finder_window, (138,42,'Downloads'))

    async def test_finder_no_claiming_unseen_totals_or_unrendered_cards(self):
        b = self.finder_bridge()
        b.showing = True
        async def model(system, messages, tools, on_tool_use):
            block = self.block(1, status='done', say='整个目录有99个。')
            if len(messages) == 1:
                block = self.block(0, name='项目')
                block.name = 'finder_lookup'
            on_tool_use(block)
            return SimpleNamespace(content=[block])
        self.wire_web_brain(model)
        native.register_finder(self.c.brain.registry, self.c.skydive)
        r = await self.c.channel_task('查找项目有几个', 'finder', 'count', opened=True)
        self.assertEqual((r.status,r.say), ('done', '当前窗口可见 1 个匹配名称，未核实整个目录。'))
        r = await self.c.channel_task('查找项目并展示结果', 'finder', 'display', opened=True)
        self.assertEqual(r.status, 'failed')
        b.finder = {**b.finder, 'title':'另一个目录'}
        r = await self.c.channel_task('查找项目', 'finder', 'moved', opened=True, finder_window=(138,42,'下载'))
        self.assertEqual(r.status, 'failed')

    async def test_first_line_before_eos(self):
        async def chunks():
            yield "scroll 100 100 0 360\n"
            self.assertEqual(len(self.b.acts()), 1)
            yield 'done ""\n'

        l = self.c.skydive
        self.assertEqual((await l.handle_stream(chunks(), frame=await l.frame())).status, "done")


if __name__ == "__main__":
    unittest.main()
