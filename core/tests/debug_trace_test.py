"""Offline checks for the opt-in debug stream. No live app, model or credentials."""
import asyncio
import base64
import json
import logging
import sys
import unittest
from array import array
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core import debug
from genie_core.brain import Brain, BrainLLM
from genie_core.bridge import Bridge
from genie_core.config import Config
from genie_core.debug import trace
from genie_core.skydive.action_queue import ActionQueue
from genie_core.tasks import Result


class Stream:
    def __init__(self, *events):
        self.events = events

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def __aiter__(self):
        for event in self.events:
            yield event

    @property
    def text_stream(self):
        return self.__aiter__()

    async def get_final_message(self):
        return NS(content=[e.content_block for e in self.events if e.type == 'content_block_stop'],
                  usage=NS(input_tokens=60, output_tokens=5), stop_reason='tool_use')


class TraceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        mock = patch('genie_core.settings.get', return_value='synthetic-test-key')
        mock.start()
        self.addCleanup(mock.stop)
        self.addCleanup(trace.reset)
        debug.turn.set('R1')
        debug.private_task.set(set())
        trace.key = 'test'
        trace.begin()

    async def test_subscription(self):
        trace.reset()
        trace.emit('front', 'disabled')
        self.assertFalse(trace.pending)
        hooks, queue = {}, asyncio.Queue()

        async def receive(method, **args):
            self.assertEqual(method, 'debug.batch')
            await queue.put(args)

        trace.attach(NS(on=hooks.__setitem__, call=receive), NS(state='live', client=NS(backlog=2)), Config(), None)
        for key in ('subscription1', 'subscription2'):
            await hooks['debug.control']({'key': key})
            packet = await asyncio.wait_for(queue.get(), 1)
            self.assertEqual(packet['key'], key)
            self.assertEqual(packet['stats']['backlog'], 2)
            self.assertEqual(packet['rows'][0]['lane'], 'system')
            trace.emit('front', 'stale')
            await hooks['_disconnected']({})
            self.assertFalse(trace.key or trace.worker or trace.pending)

    async def test_redaction(self):
        trace.emit('tool', 'request', {'data': [{'type': 'image', 'source': {'data': 'omit1'}},
                   {'type': 'thinking', 'thinking': 'omit2'}, {'type': 'tool_use', 'name': 'vault_save',
                   'input': {'value': 'omit3'}}], 'extra': {'Authorization': 'omit4', 'password': 'omit5'},
                   'response': 'Bearer omit6', 'env': {'HOME': 'omit7'}, 'url': 'https://example.org/?token=omit8'},
                   preview='x '*116+'synthetic-test-key')
        debug.private_task.get().add('vault')
        trace.emit('brain', 'request', 'omit9', preview='omit10')
        rendered = json.dumps(list(trace.pending))
        self.assertNotIn('omit', rendered)
        self.assertNotIn('synthe', rendered)

    async def test_debug_screenshot_media_is_preserved_separately_from_redacted_json(self):
        encoded = base64.b64encode(b'fake-jpeg-bytes').decode('ascii')
        trace.emit('tool', 'Core → App · see.screenshot · 返回',
                   {'jpeg_b64': encoded, 'rect': [1, 2, 300, 200], 'pixels': [300, 200]},
                   origin='bridge', module='bridge')
        row = trace.pending[-1]
        self.assertEqual(row['media']['type'], 'image')
        self.assertEqual(row['media']['mime'], 'image/jpeg')
        self.assertEqual(row['media']['b64'], encoded)
        self.assertEqual(row['media']['rect'], [1, 2, 300, 200])
        self.assertNotEqual(row['data']['jpeg_b64'], encoded)

    async def test_oversized_debug_screenshot_media_is_not_retained(self):
        encoded = base64.b64encode(b'x' * (2 * 1024 * 1024 + 1)).decode('ascii')
        trace.emit('tool', 'Core → App · see.screenshot · 返回', {'jpeg_b64': encoded})
        self.assertNotIn('media', trace.pending[-1])

    async def test_limits(self):
        for i in range(110):
            trace.emit('input', 'event', i)
        self.assertEqual(len(trace.pending), 96)
        self.assertEqual(trace.lost, 14)
        trace.emit('brain', 'request', ['长文本'*10000]*100)
        self.assertLess(len(str(trace.pending[-1])), 34000)
        self.assertIn('截断', str(trace.pending[-1]))

    async def test_front_and_playback(self):
        trace.mark('end')
        bridge = Bridge(Path('unused'))
        bridge._call = AsyncMock(return_value={'delay': 0.3})
        for _ in range(2):
            trace.o5({'type':'response.spoken.delta', '_audio':b'no-payload', 'steps':[{'kind':'text','text':'你好'}]}, None)
            await bridge.call('voice.play', audio='no-payload')
        self.assertEqual([r['title'] for r in trace.pending], ['首个输出片段', '首包送播', '输出片段'])
        self.assertLessEqual(trace.stats['first'], trace.stats['play'])
        self.assertNotIn('no-payload', str(trace.pending))
        debug.turn.set('R2')
        trace.begin()
        self.assertFalse(trace.stats)
        await bridge.call('voice.play', audio='no-payload')
        self.assertIsNone(trace.pending[-1]['ms'])

    async def test_delegate(self):
        trace.o5({'type':'response.tool_call.done', 'tool_call_id':'c1',
                  'call':{'name':'delegate_task','arguments':'{"task":"test"}'}}, None)
        debug.turn.set('R2')
        trace.returned('c1', '{"status":"failed"}')
        start, end = trace.pending
        self.assertEqual((start['ref'], end['ref'], end['group']), ('c1','c1','R1'))
        self.assertEqual(end['level'], 'error')
        self.assertIsNotNone(end['ms'])

    async def test_model(self):
        block = NS(type='tool_use', name='lookup', id='tool1', input={'q':'demo'})
        stream = Stream(NS(type='content_block_delta', delta=NS(thinking='omit')),
                        NS(type='content_block_start', content_block=block), NS(type='content_block_stop', content_block=block))
        llm = BrainLLM(Config())
        received = []
        with patch.object(BrainLLM, 'client', NS(messages=NS(stream=lambda **_:stream))):
            msg = await llm.turn('sys', [{'role':'user','content':'test'}], [{'name':'lookup'}], received.append)
            self.assertEqual(msg.content, received)
            self.assertEqual(len(trace.pending), 3)
            start, first, end = trace.pending
            self.assertEqual(start['ref'], first['ref'])
            self.assertEqual(end['ref'], first['ref'])
            self.assertEqual(first['preview'], '工具调用')
            self.assertEqual(start['data']['latest']['content'], 'test')
            self.assertEqual(end['data']['content'][0]['input']['q'], 'demo')
            self.assertEqual(end['data']['usage']['input_tokens'], 60)
            stream = Stream('abc', 'def')
            self.assertEqual(await llm.stream_text('sys', [], received.append), 'abcdef')
            self.assertEqual(received[1:], ['abc', 'def'])
            self.assertEqual(trace.pending[-1]['data']['text'], 'abcdef')
            self.assertNotIn('omit', str(trace.pending))

    async def test_module_logs_and_metric_dedupe(self):
        trace._install_logging()
        self.addCleanup(trace._uninstall_logging)
        logger = logging.getLogger('genie.o5front')
        old_level = logger.level
        logger.setLevel(logging.INFO)
        self.addCleanup(logger.setLevel, old_level)
        logger.warning('O5 warning token=super-secret-value')
        self.assertEqual(trace.pending[-1]['lane'], 'front')
        self.assertEqual(trace.pending[-1]['origin'], 'log')
        self.assertEqual(trace.pending[-1]['module'], 'genie.o5front')
        self.assertEqual(trace.pending[-1]['level'], 'warn')
        self.assertNotIn('super-secret-value', json.dumps(trace.pending[-1]))

        before = len(trace.pending)
        metrics_logger = logging.getLogger('genie.skydive.livepilot')
        metrics_logger.setLevel(logging.INFO)
        self.addCleanup(metrics_logger.setLevel, logging.NOTSET)
        metrics_logger.info('livepilot action {"op":"click"}')
        self.assertEqual(len(trace.pending), before)

    async def test_audio_capture_and_toggle(self):
        f32 = array('f', [0.4 if i % 2 else -0.4 for i in range(2400)]).tobytes()
        voiced = [-20.0] * 5
        quiet = [-70.0] * 5
        trace.audio_mic(f32, voiced, threshold=-38)
        for _ in range(3):
            trace.audio_mic(f32, quiet, threshold=-38)
        self.assertEqual(len(trace.pending_audio), 1)
        mic = trace.pending_audio[-1]
        self.assertEqual((mic['kind'], mic['lane'], mic['sampleRate']), ('mic', 'audio_mic', 16000))
        self.assertEqual(mic['encoding'], 'pcm_s16le')
        self.assertEqual(len(base64.b64decode(mic['pcm'])), mic['bytes'])
        self.assertEqual(len(mic['peaks']), debug.AUDIO_BUCKETS)
        self.assertTrue(any(v > 0 for v in mic['peaks']))

        trace.audio_o5(f32, '你好')
        trace.o5({'type': 'response.spoken.end', 'reason': 'turn_eos', 'full_text': '你好'}, None)
        self.assertEqual(trace.pending_audio[-1]['kind'], 'o5_output')
        self.assertEqual(trace.pending_audio[-1]['sampleRate'], 24000)
        self.assertEqual(trace.pending_audio[-1]['meta']['text'], '你好')

        bridge = Bridge(Path('unused'))
        bridge._call = AsyncMock(return_value={'delay': 0.1})
        b64 = base64.b64encode(f32).decode('ascii')
        await bridge.call('voice.play', audio=b64, text='hello')
        trace.flush_playback()
        self.assertEqual(trace.pending_audio[-1]['kind'], 'playback')
        self.assertEqual(trace.pending_audio[-1]['meta']['text'], 'hello')

        trace.audio_enabled = False
        count = len(trace.pending_audio)
        trace.audio_mic(f32, voiced, threshold=-38)
        for _ in range(3):
            trace.audio_mic(f32, quiet, threshold=-38)
        self.assertEqual(len(trace.pending_audio), count)
        trace.audio_enabled = True

        mount = {}
        async def receive(method, **args):
            return {}
        trace.attach(NS(on=lambda name, fn: mount.__setitem__(name, fn), call=receive),
                     NS(state='live', client=NS()), Config(), None)
        await mount['debug.control']({'key': 'audio-test', 'audio': False})
        await mount['debug.control']({'audio': True, 'audioOnly': True})
        self.assertEqual(trace.key, 'audio-test')
        self.assertTrue(trace.audio_enabled)
        await mount['_disconnected']({})
        self.assertFalse(trace.key or trace.pending_audio)

    async def test_audio_batch_delivery(self):
        trace.reset()
        hooks, queue = {}, asyncio.Queue()

        async def receive(method, **args):
            self.assertEqual(method, 'debug.batch')
            await queue.put(args)

        trace.attach(NS(on=hooks.__setitem__, call=receive),
                     NS(state='live', client=NS(backlog=0)), Config(), None)
        await hooks['debug.control']({'key': 'audio-batch', 'audio': True})
        await asyncio.wait_for(queue.get(), 1)
        f32 = array('f', [0.35 if i % 2 else -0.35 for i in range(2400)]).tobytes()
        trace.audio_mic(f32, [-20.0] * 5, threshold=-38)
        for _ in range(3):
            trace.audio_mic(f32, [-70.0] * 5, threshold=-38)
        packet = await asyncio.wait_for(queue.get(), 1)
        self.assertTrue(packet['audio'])
        self.assertEqual(packet['audio'][0]['kind'], 'mic')
        self.assertEqual(packet['audio'][0]['lane'], 'audio_mic')
        await hooks['_disconnected']({})

    async def test_queue_span_events(self):
        q = ActionQueue(1)

        async def job():
            await asyncio.sleep(.005)
            return Result('done')

        future = q.put(job, 'o5', 'cua')
        self.assertEqual((await future).status, 'done')
        events = [r for r in trace.pending if r['origin'] == 'queue']
        self.assertEqual([r['title'] for r in events], ['动作入队', '动作开始', '动作结束'])
        self.assertEqual(events[-1]['ref'], 'Q1')
        self.assertIsNotNone(events[-1]['ms'])

    async def test_ops_group_span_propagates_to_bridge_steps_only(self):
        from skydive_ops_group_test import Replay, group, DONE
        from genie_core.skydive.livepilot_backend.compat import Metrics
        replay = Replay([[group(*[dict(op='axpress', id=1) for _ in range(9)])], [DONE]])
        bridge = Bridge(Path('unused'))
        async def fake(method, timeout, **args):
            return await replay.call(method, **args)
        bridge._call = fake
        replay.planner.executor.bridge = bridge
        replay.planner.metrics = Metrics()
        debug.dispatch.set({'id':'D1', 'queue_id':2})
        with patch('genie_core.skydive.metrics.record'):
            self.assertEqual((await replay.run()).status, 'done')
        rows = list(trace.pending)
        start, end = [r for r in rows if r['title'].startswith('ops_group · ')]
        metric, = [r for r in rows if r['title'] == '后台动作' and r['data']['op'] == 'ops_group']
        self.assertEqual(start['ref'], end['ref'])
        self.assertEqual(start['ref'], metric['data']['batch_id'])
        self.assertEqual(len(end['data']['steps']), 9)
        for suffix in ('调用','返回'):
            presses = [r['link'] for r in rows if r['title'] == 'act.press · ' + suffix]
            self.assertEqual(presses, [dict(id='D1', queue_id=2, batch_id=start['ref'], step=i) for i in range(1,10)])
        self.assertEqual(debug.dispatch.get(), {'id':'D1', 'queue_id':2})
        self.assertNotIn('batch_id', metric['link'])

    async def test_backend_metric_trace(self):
        from genie_core.skydive.livepilot_backend.compat import Metrics
        with patch('genie_core.skydive.metrics.record'):
            Metrics().emit('action', task='T1', op='click', ok=False, exec_ms=42.5, detail='missed')
        row = trace.pending[-1]
        self.assertEqual((row['lane'], row['origin'], row['module']), ('brain', 'metric', 'livepilot.planner'))
        self.assertEqual(row['data']['event'], 'action')
        self.assertEqual(row['ms'], 42.5)
        self.assertEqual(row['level'], 'warn')

    async def test_livepilot_llm_trace(self):
        from genie_core.skydive.livepilot_backend.llm import LLMClient

        class Response:
            status_code = 200
            async def __aenter__(self):
                return self
            async def __aexit__(self, *exc):
                pass
            def aiter_lines(self):
                async def gen():
                    yield 'data: ' + json.dumps({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text'}})
                    yield 'data: ' + json.dumps({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'hi'}})
                    yield 'data: ' + json.dumps({'type': 'content_block_stop', 'index': 0})
                    yield 'data: ' + json.dumps({'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}, 'usage': {'output_tokens': 2}})
                    yield 'data: [DONE]'
                return gen()

        class Client:
            def stream(self, *args, **kwargs):
                return Response()

        class Slot:
            @asynccontextmanager
            async def use(self):
                yield Client()

        llm = LLMClient('https://fixture.invalid', 'fixture', 'demo')
        llm._clients = Slot()
        res = await llm.stream_turn('sys', [{'name': 'lookup'}], [{'role': 'user', 'content': 'hello'}])
        self.assertEqual(res.texts, ['hi'])
        self.assertEqual([r['title'] for r in trace.pending], ['LivePilot 模型 · 调用', 'LivePilot 模型 · 首个输出', 'LivePilot 模型 · 返回'])
        self.assertEqual(trace.pending[0]['data']['latest']['content'], 'hello')
        self.assertEqual(trace.pending[-1]['data']['text'], 'hi')
        self.assertEqual(trace.pending[0]['ref'], trace.pending[-1]['ref'])

    async def test_tool_error_and_cancel(self):
        brain = Brain(None, None, '')
        block = NS(name='test', input={'q':'sample'}, id='tool1')
        brain._run_tool = AsyncMock(return_value={'is_error':True,'content':'no access'})
        await brain._execute(None, block, None)
        self.assertEqual(trace.pending[-1]['level'], 'error')
        self.assertEqual(trace.pending[-1]['ref'], 'tool1')
        for exc, level in [(RuntimeError('error'), 'error'), (asyncio.CancelledError(), 'warn')]:
            brain._run_tool.side_effect = exc
            with self.assertRaises(type(exc)):
                await brain._execute(None, block, None)
            self.assertEqual(trace.pending[-1]['level'], level)
        with trace.span('tool','old',{}) as result:
            trace.reset()
            trace.key = 'new'
            result.update(data='stale')
        self.assertFalse(trace.pending)


if __name__ == '__main__':
    unittest.main()
