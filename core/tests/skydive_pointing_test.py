"""Voice → O5 → queue → planner and read-only Brain, with an isolated desktop."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from genie_core import pointing
from genie_core.o5.client import task_prompt
from genie_core.skydive.livepilot_backend.compat import TaskResult
from genie_core.skydive.work_memory import context_text, WorkMemory
from genie_core.tasks import Result
from skydive_work_memory_test import Session

# Deliberately opposite to geometry, AX id, title and z-order.
A = dict(kind='window', label='预览 · 海星报告.pdf', rect=[900, 50, 700, 800], target={'win': 91},
         info=dict(win=91, app='预览', z=4))
B = dict(kind='element', label='标题', rect=[20, 45, 400, 40], target={'el': 'el_3'},
         info=dict(window=dict(win=8, app='文本编辑', title='松果计划'), role='AXStaticText',
                   selection='松果计划的正文', value='整份未选中的文稿'))
AUDIO = base64.b64encode(bytes(16000)).decode()


class PointingTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.enterContext(patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_ENGINE='livepilot',
                                     GENIE_SKYDIVE_MODE='peer_fast'))
        options = {'front.vad_db': -38, 'front.end_silence': .7, 'front.max_backlog': 6}
        self.enterContext(patch('genie_core.settings.get', side_effect=lambda key: options.get(key, False)))
        self.enterContext(patch('genie_core.settings.cua_mode', return_value='explore'))
        self.s = Session()
        self.f = self.s.front
        self.c = self.f.client
        self.c.backlog = 0
        self.c.unit_sec = 1
        self.c.cfg.mode = 'audio'
        self.seq, self.prompts = [], []
        self.index = 0
        self.f.conductor.skydive.prewarm_planner = AsyncMock()
        self.f.conductor.add_dialog = lambda *args: None
        self.f.conductor.skydive.planner = True
        self.s.engine.memory = WorkMemory()

        async def run(task):
            self.prompts.append('\n'.join(context_text(task)))
            return TaskResult('done')

        async def unit(pcm, frame):
            self.assertIsNone(frame)
            self.seq.append(('unit', len(pcm)))
            self.index += 1
            return self.index - 1

        self.c.send_unit.side_effect = unit
        self.c.send_event.side_effect = lambda x: self.seq.append(('event', x))
        self.s.engine.planner.run = run

    async def asyncTearDown(self):
        await self.s.close()

    async def feed(self, refs=(), *, db=-16, n=4, clear=False):
        for _ in range(n):
            await self.f._on_unit(dict(audio=AUDIO, fragment=True, levels=[db]*5,
                                       pointing=list(refs), pointing_clear=clear))

    async def delegate(self, unit, call, goal, cmd='new'):
        await self.f._handle(self.c, dict(type='response.tool_call.done', unit_index=unit, tool_call_id=call,
                              call=dict(name='delegate_task', arguments=dict(cmd=cmd, task=goal))))

    async def test_only_speech_and_context_arrives_before_audio(self):
        await self.feed([A], db=-70)
        self.assertEqual(self.seq, [('unit', 64000)])
        await self.feed([A], n=1)
        await self.feed(n=3)
        self.assertEqual([k for k, _ in self.seq], ['unit', 'event', 'unit'])
        self.assertIn(A['label'], self.seq[1][1])
        await self.feed([A])
        await self.feed(db=-70)
        self.assertEqual(self.c.send_event.await_count, 1)
        await self.feed()
        self.assertIn('当前无指认', self.seq[-2][1])
        self.assertEqual(self.c.send_unit.await_count, 5)
        self.assertIn('当前指认', task_prompt())

    async def test_shift_order_and_old_unit_while_queue_paused(self):
        self.s.turn.queue.pause()
        await self.feed([A, B])
        msg = self.seq[0][1]
        self.assertLess(msg.index(A['label']), msg.index('松果计划'))
        self.assertIn('松果计划的正文', msg)
        self.assertNotIn('整份未选中的文稿', msg)
        self.assertNotIn('el_3', msg)
        await self.feed([B])
        await self.delegate(0, 'first', '把第一个放右边')
        await self.delegate(1, 'second', '查看这个文件的名称')
        await self.feed(clear=True)
        self.assertIn('当前无指认', self.seq[-2][1])
        self.s.turn.queue.resume()
        await self.s.wait()
        self.assertEqual(len(self.prompts), 2)
        first, second = self.prompts
        self.assertLess(first.index('海星报告'), first.index('松果计划'))
        self.assertIn('"win":91', first)
        self.assertIn('"el":"el_3"', first)
        self.assertIn('"rect":[20,45,400,40]', first)
        self.assertNotIn('海星报告', second)
        self.assertIn('松果计划', second)
        self.assertIsNone(pointing.delegated.get())

    async def test_read_only_brain_never_reprobes_pointer(self):
        await self.feed([B, A])
        await self.feed([A])
        c = self.f.conductor
        c._typed = (10**12, [A], [1,2])
        seen = []
        async def run(task):
            seen.append(task.referents)
            task.result = Result('done')
        c._run = run
        await self.f._handle(self.c, {'type': 'response.unit.started', 'unit_index': 0})
        await self.s.submit('read', '这个窗口的标题是什么')
        async with asyncio.timeout(2):
            while not seen:
                await asyncio.sleep(.01)
        self.assertEqual([r['target'] for r in seen[0]], [B['target'], A['target']])
        await self.s.wait()

    async def test_typed_and_voice_share_order_without_bleed(self):
        await self.f.converse('比较这两个', [B, A])
        msg = self.seq[-1][1]
        self.assertTrue(msg.startswith('[用户输入]'))
        self.assertLess(msg.index('松果计划'), msg.index('海星报告'))
        await self.s.submit('typed', '比较指认的两个对象')
        await self.s.wait()
        self.assertIn('松果计划的正文', self.prompts[0])
        await self.feed()
        self.assertIn('当前无指认', self.seq[-2][1])
        await self.delegate(0, 'other', '打开访达')
        await self.s.wait()
        self.assertNotIn('用户指认', self.prompts[-1])

    async def test_failure_does_not_block_audio_or_make_subtitle(self):
        self.c.send_event.side_effect = RuntimeError('offline')
        await self.feed([A])
        self.assertEqual(self.seq, [('unit', 64000)])
        self.assertFalse(any(name == 'ui.say' for name, _ in self.s.bridge.out))
        self.c.send_event.side_effect = None
        await self.feed([A])
        self.assertEqual(self.c.send_event.await_count, 2)

    async def test_slow_context_write_cannot_reorder_mic_units(self):
        entered, resume = asyncio.Event(), asyncio.Event()
        async def send(content):
            entered.set()
            await resume.wait()
            self.seq.append(('event', content))
        self.c.send_event.side_effect = send
        first = asyncio.create_task(self.feed([A]))
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(self.feed([B]))
        await asyncio.sleep(.01)
        resume.set()
        await asyncio.gather(first, second)
        self.assertEqual([k for k, _ in self.seq], ['event', 'unit', 'event', 'unit'])
        self.assertEqual([v[0]['target'] for v in self.f._pointing.units.values()], [A['target'], B['target']])

    async def test_terse_lookup_shows_result_after_option_release(self):
        self.s.engine.planner.run = AsyncMock(return_value=TaskResult('done', say='松果计划.pdf'))
        await self.feed([A, B])
        await self.feed(db=-70, n=8)
        await self.delegate(2, 'lookup', '查看当前指认的第2个文件名称')
        await self.s.wait()
        self.assertIn('松果计划.pdf', [p.get('text') for k, p in self.s.bridge.out if k == 'ui.say'])
        self.assertFalse(any(k in ('voice.play', 'voice.text') for k, _ in self.s.bridge.out))

    async def test_cancel_without_speech_and_fresh_session(self):
        await self.feed([A, B])
        await self.feed(db=-70, clear=True)
        self.assertIn('当前无指认', self.seq[-2][1])
        self.assertFalse(self.f._pointing.for_event({'unit_index': 0}))
        await self.feed([A])
        syncs = self.c.send_event.await_count
        self.f._pointing = pointing.VoicePointing()
        await self.feed(db=-70)
        await self.feed([A])
        self.assertEqual(self.c.send_event.await_count, syncs + 1)

    async def test_classic_no_asr_and_short_speech(self):
        self.f.conductor.skydive = None
        await self.f._on_unit(dict(audio=base64.b64encode(bytes(64000)).decode(), levels=[-20]*4 + [-70]*16, pointing=[B]))
        self.assertIn('松果计划', self.seq[0][1])
        self.assertFalse(self.f._in_speech)
        self.assertFalse(self.f._utt)

    async def test_revised_target_reaches_queued_work(self):
        self.s.turn.queue.pause()
        await self.feed([A])
        await self.delegate(0, 'first', '查看这个文件的名称')
        await self.feed([B])
        await self.delegate(1, 'update', '按这个标题查', 'also')
        self.s.turn.queue.resume()
        await self.s.wait()
        self.assertIn('松果计划', self.prompts[0])
        self.assertNotIn('海星报告', self.prompts[0])

    async def test_secure_field_and_history(self):
        refs = pointing.snapshot([None, dict(B, label='hidden', info=dict(subrole='AXSecureTextField',
                                 selection='hidden', value='hidden')), dict(B, info=dict(value='unselected',
                                 role='AXTextField', selection='密码：hidden'))])
        self.assertNotIn('hidden', json.dumps(refs))
        self.assertNotIn('unselected', json.dumps(refs))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'history.json'
            self.s.engine.memory = WorkMemory(path)
            await self.feed([A])
            await self.delegate(0, 'one', '查看海星报告的内容')
            await self.s.wait()
            self.assertNotIn('海星报告', path.read_text())


if __name__ == '__main__':
    unittest.main()
