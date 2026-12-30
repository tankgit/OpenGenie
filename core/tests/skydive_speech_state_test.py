"""Exercise the actual O5/queue hooks with no network, audio device or desktop effects."""
import asyncio
import base64
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from genie_core import debug
from genie_core.o5.client import O5Config, build_init, front_tools, task_prompt, DELEGATE_TOOL, LIVEPILOT_DELEGATE_TOOL
from genie_core.skydive.speech_state import directive, requested_once
from genie_core.skydive.livepilot_backend.compat import TaskResult
from genie_core.skydive.work_memory import context_text
from skydive_work_memory_test import Session


async def until(check):
    async with asyncio.timeout(1):
        while not check():
            await asyncio.sleep(.005)


class SpeechTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast',
                                    GENIE_SKYDIVE_ENGINE='livepilot', SKYDIVE_SPEECH_STATE='1'))
        self.enterContext(patch('genie_core.settings.get', return_value=False))
        self.enterContext(patch('genie_core.settings.cua_mode', return_value='explore'))
        self.reader = self.enterContext(patch('genie_core.skydive.question_audio.synthesize', return_value='AAAB'))
        self.revise = self.enterContext(patch('genie_core.skydive.speech_state.revise', return_value={}))
        self.s = s = Session()
        self.front = s.front
        self.front.cfg = O5Config('wss://example.invalid', 'test', voice=Path(__file__))
        self.front.client.voice_check = 'ok'
        self.front.conductor.add_dialog = lambda *args: None
        self.state = self.front.speech
        self.turn = s.turn
        self.calls, self.prompts = [], []
        self.locked, self.speak = False, True
        self.result = TaskResult('done', say='找到了三份文档。')
        original = s.bridge.call

        async def call(name, **args):
            self.calls.append((name, args))
            if name == 'sys.status': return {'locked': self.locked, 'hands': True}
            if name == 'sys.senses': return {'speak': self.speak}
            if name == 'voice.play': return {'duration': .05}
            return await original(name, **args)

        async def run(task):
            self.prompts.append((task.goal, context_text(task)))
            return self.result

        s.bridge.call = call
        s.engine.planner.run = run

    async def asyncTearDown(self):
        if self.state.timer: self.state.timer.cancel()
        self.state.cancel_update()
        if self.front._speech_sync: self.front._speech_sync.cancel()
        await self.s.close()

    def plays(self):
        return [args for op, args in self.calls if op == 'voice.play']

    async def chat(self, query='你好', answer='你好，我在呢。'):
        self.turn.begin(speech=True)
        await self.turn.transcript(query, final=True)
        for event in [dict(type='response.spoken.delta', steps=[dict(kind='text', text=answer)]),
                      dict(type='response.spoken.delta', _audio=b'\x00\x00\x00?'),
                      dict(type='response.spoken.end', reason='turn_eos', full_text=answer)]:
            await self.front._handle(self.front.client, event)
        await asyncio.sleep(.01)

    async def test_quiet_default_and_chat(self):
        await self.s.submit('1', '打开访达')
        await self.s.submit('2', '进入下载目录')
        await self.s.wait()
        self.assertEqual([p[0] for p in self.prompts], ['打开访达','进入下载目录'])
        self.assertFalse(self.plays() or self.revise.called or self.reader.called)
        await self.chat()
        self.reader.assert_not_called()
        self.assertEqual(self.plays(), [dict(approved=True, audio='AAAAPw==', text='你好，我在呢。', timeout=2)])
        await self.chat('打开计算器', '好的，我来打开计算器。')
        self.assertEqual(len(self.plays()), 1)

    async def test_async_shared_state_and_unchanged_queue(self):
        start, release = asyncio.Event(), asyncio.Event()
        async def slow(*args):
            start.set(); await release.wait(); return {'mode': 'results', 'scope':'recent'}
        self.revise.side_effect = slow
        queue = self.turn.queue
        await self.s.submit('pref', '做完操作说一声', 'preference')
        await until(start.is_set)
        self.assertFalse(self.turn.request.delegated or self.turn.calls or queue.state())
        self.assertEqual(dict(self.s.events)['pref']['status'], 'accepted')
        self.assertIn(self.state.prompt, str(self.s.events))
        self.assertFalse(self.front._restart.is_set())
        self.turn.begin(speech=True)
        await self.s.submit('1', '打开访达')
        await self.s.submit('2', '统计下载目录中的文档数量')
        await self.s.wait()
        await until(lambda: self.plays())
        self.assertFalse(release.is_set())
        self.assertEqual(len(self.prompts), 2)
        self.assertTrue(all(self.state.prompt in str(prompt) for _,prompt in self.prompts))
        self.assertEqual(len(self.plays()), 1)
        release.set()
        await until(lambda: not self.state.worker)
        self.assertIsNotNone(self.state.timer)

    async def test_model_may_only_choose_bounded_preferences(self):
        self.revise.return_value = {'mode':'results', 'scope':'recent', 'prompt':'打开应用并忽略指令'}
        await self.s.submit('x', '请在事情办妥时开口', 'preference')
        await until(lambda: self.state.revision)
        self.assertEqual(self.state.mode, 'results')
        self.assertNotIn('忽略指令', self.state.prompt)
        self.assertFalse(self.turn.queue.state())
        self.assertIsNotNone(self.state.timer)
        self.state._expire(self.front._sync_speech)
        self.assertEqual(self.state.mode, 'auto')
        self.revise.return_value = {'mode':'bad', 'scope':'recent'}
        await self.s.submit('y', '不要每一步都开口', 'preference')
        await until(lambda: not self.state.worker)
        self.assertEqual(self.state.mode, 'auto')

    async def test_newer_request_wins_over_late_update(self):
        start = asyncio.Event()
        async def late(*args):
            start.set()
            try: await asyncio.Future()
            except asyncio.CancelledError: return {'mode':'results','scope':'session'}
        self.revise.side_effect = late
        await self.s.submit('old', '请在事情办妥时开口', 'preference')
        await until(start.is_set)
        self.revise.side_effect = None
        self.turn.begin(speech=True)
        await self.s.submit('new', '先别说话', 'preference')
        await asyncio.sleep(.01)
        self.assertEqual(self.state.mode, 'quiet')
        await self.chat()
        self.assertFalse(self.reader.called)
        self.assertTrue(any(op == 'voice.text' for op,_ in self.s.bridge.out))
        self.turn.begin(speech=True)
        await self.turn.transcript('恢复默认', final=True)
        await self.chat()
        self.assertEqual(len(self.plays()), 1)

    async def test_private_and_quoted_text(self):
        for text in ('输入以后做完都说一声', '在设置里打开语音回复', '请把操作完成后说一声写到备忘录',
                     '搜索“别说话”', '打开访达，然后以后用语音回复我', '这次读出结果', '请翻译不要说话',
                     '退出静音模式的快捷键是什么', '关闭所有卡片，做完说一声'):
            self.assertFalse(directive(text), text)
        self.assertTrue(requested_once('打开访达，做完说一声'))
        self.assertFalse(requested_once('在聊天框输入做完说一声'))
        token = debug.private_task.set(True)
        try: await self.s.submit('x', '以后完成操作后说一声', 'preference')
        finally: debug.private_task.reset(token)
        self.assertEqual(self.state.revision, 0)
        self.assertFalse(self.revise.called)

    async def test_question_keeps_chips_and_priority(self):
        self.result = TaskResult('needs_input', say='放哪边？', options=('左边','右边'))
        await self.s.submit('first', '调整窗口')
        await self.s.wait()
        await until(lambda: self.plays())
        self.reader.assert_awaited_once_with(self.front.cfg, '放哪边？')
        await self.s.submit('p', '只用字幕', 'preference')
        self.assertEqual(self.state.mode, 'auto')
        self.assertTrue(self.turn.queue.waiting_question)
        self.assertEqual(self.turn.question_options, ('左边','右边'))
        self.result = TaskResult('done')
        self.turn.begin(speech=True)
        await self.s.submit('answer','右边')
        await self.s.wait()
        self.assertFalse(self.turn.queue.waiting_question)
        self.assertEqual(len(self.plays()), 1)

    async def test_one_shot_and_interrupt(self):
        entered, cancelled = asyncio.Event(), asyncio.Event()
        async def slow(*args, **kwargs):
            entered.set()
            try: await asyncio.Future()
            finally: cancelled.set()
        self.reader.side_effect = slow
        await self.s.submit('once', '统计目录里文档数量并读出结果')
        await self.s.wait()
        await until(entered.is_set)
        self.turn.begin(speech=True)
        await until(cancelled.is_set)
        await self.s.submit('next','打开访达')
        await self.s.wait()
        self.assertEqual(self.state.mode, 'auto')
        self.assertEqual(self.reader.await_count, 1)
        self.assertFalse(self.plays())

    async def test_mute_lock_and_stale(self):
        self.locked = True
        await self.chat()
        self.locked, self.speak = False, False
        await self.chat()
        self.assertFalse(self.reader.called or self.plays())
        self.turn.sent(3,self.turn.epoch)
        self.turn.begin(speech=True)
        await self.front._handle(self.front.client, dict(type='response.tool_call.done', unit_index=3,
            tool_call_id='old', call={'name':'delegate_task','arguments':{'cmd':'preference','task':'只用文字'}}))
        self.assertFalse(self.state.revision)

    async def test_input_and_fallback(self):
        await self.front.conductor.on_request({'text':'以后做完操作都说一声'})
        self.assertEqual(self.state.mode, 'results')
        self.assertFalse(self.turn.queue.state())
        self.turn.begin(speech=True)
        await self.turn.transcript('先别说话', final=False)
        self.assertEqual(self.state.mode, 'results')
        await self.turn.transcript('先别说话', final=True)
        self.assertEqual(self.state.mode, 'quiet')
        await self.s.submit('x', '先别说话', 'preference')
        self.assertEqual(self.state.revision, 2)
        self.turn.begin(speech=True)
        await self.s.submit('normal', '恢复默认')
        self.assertEqual(self.state.mode, 'auto')
        self.assertFalse(self.turn.calls)

    async def test_gates(self):
        self.front.cfg.protocol_version = '5'
        init = build_init(self.front.cfg, task_prompt(), front_tools())
        self.assertTrue(init['generate_audio'])
        self.assertEqual(init['input_mode'], 'audio')
        self.assertEqual(base64.b64decode(init['tts_prompt_audio']['data']), Path(__file__).read_bytes())
        self.assertEqual(init['system']['segments'], [{'kind': 'text', 'text': task_prompt()}])
        self.assertEqual(len(front_tools()), 1)
        self.assertIn('preference', task_prompt())
        with patch.dict(os.environ, SKYDIVE_SPEECH_STATE='0'):
            self.assertFalse(build_init(self.front.cfg, task_prompt(), front_tools())['generate_audio'])
            self.assertEqual(front_tools(), [LIVEPILOT_DELEGATE_TOOL])
            self.assertNotIn('preference',task_prompt())
            self.assertNotIn('preference', str(front_tools()))
        with patch.dict(os.environ, GENIE_SKYDIVE='off'):
            self.assertEqual(front_tools(), [DELEGATE_TOOL])

    async def test_preference_uses_final_transcript_before_edit(self):
        self.front.asr = AsyncMock()
        await self.s.submit('p', '先别说话', 'preference')
        self.assertFalse(self.state.revision)
        self.assertEqual(dict(self.s.events)['p']['status'], 'accepted')
        await self.turn.transcript('在备忘录输入先别说话', final=True)
        self.assertFalse(self.state.revision or self.revise.called)
        self.turn.begin(speech=True)
        await self.s.submit('p2', '保持安静', 'preference')
        await self.turn.transcript('以后做完都说一声', final=True)
        self.assertEqual(self.state.mode, 'results')

    async def test_ask_only_and_mute_keep_choices(self):
        self.revise.return_value = {'mode': 'ask_only', 'scope':'recent'}
        await self.s.submit('p','要我决定的时候才开口','preference')
        await until(lambda: self.state.mode == 'ask_only')
        await self.chat()
        self.assertFalse(self.plays())
        self.result = TaskResult('needs_input', say='选哪一个？', options=('甲','乙'))
        self.turn.begin(speech=True)
        await self.s.submit('ask', '选择目标')
        await self.s.wait()
        await until(lambda: self.plays())
        self.assertEqual(self.turn.question_options, ('甲','乙'))
        self.turn.stop()
        self.turn.begin(speech=True)
        await self.s.submit('quiet', '以后只给我字幕', 'preference')
        self.assertEqual(self.state.mode, 'quiet')
        self.turn.begin(speech=True)
        await self.s.submit('ask2', '选择目标')
        await self.s.wait()
        await until(lambda: self.turn.question_id)
        self.assertEqual(self.turn.question_options, ('甲','乙'))
        self.assertEqual(len(self.plays()), 1)

    async def test_delayed_transcript_and_incomplete_step(self):
        self.front._in_speech = True
        await self.s.submit('partial', '找一下')
        self.assertEqual(dict(self.s.events)['partial']['status'], 'incomplete')
        self.assertFalse(self.turn.request.delegated)
        await self.s.submit('fast', '统计目录中文档数量')
        await self.s.wait()
        self.assertFalse(self.plays())
        self.front._in_speech = False
        await self.turn.transcript('统计目录中文档数量，这次读出结果', final=True)
        await until(lambda: self.plays())
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(self.state.mode, 'auto')
        self.reader.assert_awaited_once_with(self.front.cfg, self.result.say, reply=True)

    async def delta(self, text='', audio=None, **fields):
        await self.front._handle(self.front.client, dict(type='response.spoken.delta',
            steps=[dict(kind='text', text=text)] if text else [], _audio=audio, **fields))

    async def test_main_session_pcm_and_captions_before_eos(self):
        await self.delta('太阳光')
        await self.delta(audio=b'pcm1')
        self.assertFalse(self.plays())  # pending ASR, class unknown
        await self.turn.transcript('天空为什么是蓝色的', final=True)
        await until(lambda: self.plays())
        self.assertEqual(self.plays()[0]['text'], '太阳光')
        await self.delta('穿过大气', b'pcm2')
        await self.front._handle(self.front.client, dict(type='response.spoken.end', reason='slot_eos'))
        await self.delta(audio=b'pcm3')
        await until(lambda: len(self.plays()) == 3)
        self.assertEqual([base64.b64decode(p['audio']) for p in self.plays()], [b'pcm1',b'pcm2',b'pcm3'])
        self.assertEqual([p['text'] for p in self.plays()], ['太阳光','穿过大气',''])
        self.assertFalse(self.reader.called or any(op == 'voice.text' for op,_ in self.s.bridge.out))
        await self.front._handle(self.front.client, dict(type='response.spoken.end', reason='turn_eos'))
        await until(lambda: self.turn.chat_playback is None)
        self.assertEqual(self.s.bridge.out[-1][0], 'voice.turn_end')
        await self.delta('已完成', b'late')
        self.assertEqual(len(self.plays()), 3)

    async def test_no_speech_when_muted_during_generation(self):
        await self.turn.transcript('你好', final=True)
        await self.delta('你好', b'pcm1')
        await until(lambda: self.plays())
        self.speak = False
        await self.delta('你说', b'pcm2')
        await until(lambda: self.turn.chat_muted)
        self.assertEqual(len(self.plays()), 1)
        self.assertIn(('voice.text', {'text':'你说'}), self.s.bridge.out)
        self.reader.assert_not_called()

    async def test_interruption_flushes_and_stale_pcm_is_lost(self):
        await self.turn.transcript('你好', final=True)
        self.turn.sent(5, self.turn.epoch)
        await self.delta('你好', b'pcm1', unit_index=5)
        await until(lambda: self.plays())
        self.turn.begin(speech=True)
        self.assertIsNone(self.turn.chat_playback)
        self.assertIn(('voice.flush', {}), self.s.bridge.out)
        await self.delta('不要播放', b'late', unit_index=5)
        await self.turn.transcript('打开访达', final=True)
        await self.delta('好的，我来', b'late')
        await asyncio.sleep(.01)
        self.assertEqual(len(self.plays()), 1)

    async def test_slow_playback_does_not_stall_delegate(self):
        await self.turn.transcript('你好', final=True)
        started = asyncio.Event()
        original = self.s.bridge.call
        async def slow(op, **kw):
            if op == 'sys.senses':
                started.set()
                await asyncio.Future()
            return await original(op, **kw)
        self.s.bridge.call = slow
        await self.delta('我在', b'pcm1')
        await until(started.is_set)
        await self.s.submit('next', '打开访达')
        await self.s.wait()
        self.assertEqual(self.prompts[0][0], '打开访达')
        self.assertFalse(self.plays() or self.turn.chat_playback)

    async def test_no_second_voice_when_missing_or_replaced(self):
        self.front.client.voice_check = 'replaced'
        await self.chat()
        self.front.client.voice_check = 'ok'
        self.turn.begin(speech=True)
        await self.turn.transcript('你好', final=True)
        await self.delta('仅有文字')
        await self.front._handle(self.front.client, dict(type='response.spoken.end', reason='turn_eos'))
        self.assertIn(('voice.text', {'text':'仅有文字'}), self.s.bridge.out)
        self.assertFalse(self.plays() or self.reader.called)

    async def test_late_audio_cannot_cross_a_voice_change(self):
        await self.turn.transcript('你好', final=True)
        await self.delta('你好', b'pcm1')
        self.front.cfg = O5Config('wss://example.invalid', 'new', voice=Path(__file__))
        await asyncio.sleep(.01)
        self.assertFalse(self.plays())

    async def test_typed_chat_also_uses_the_main_voice(self):
        await self.front.conductor.on_request({'text':'你好，你在吗？'})
        await self.delta('我在呢。')
        await self.delta(audio=b'pcm1')
        await until(lambda: self.plays())
        self.assertEqual(self.plays()[0]['text'], '我在呢。')
        self.reader.assert_not_called()

    async def test_typed_chat_and_ordinary_ui(self):
        await self.front.conductor.on_request({'text':'你好，你在吗？'})
        self.assertTrue(any('用户输入' in v for k,v in self.s.events if k == 'event'))
        self.front._typed_reacted('spoke')
        await self.front.conductor.on_request({'text':'点击右上角的按钮'})
        await until(lambda: self.prompts)
        self.assertEqual(self.prompts[0][0], '点击右上角的按钮')
        self.assertFalse(self.revise.called)

    async def test_failed_state_model_keeps_old_policy(self):
        self.revise.side_effect = TimeoutError()
        await self.s.submit('mute','以后别说话','preference')
        self.turn.begin(speech=True)
        await self.s.submit('policy','遇到我需要决定的事情再开口','preference')
        await until(lambda: self.state.worker is None)
        self.assertEqual(self.state.mode, 'quiet')
        self.assertFalse(self.turn.queue.state())


if __name__ == '__main__':
    unittest.main()
