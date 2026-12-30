"""Run real planner / Brain code against synthetic model traffic. No desktop or paid API."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx
from httpx import AsyncClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core import settings
from genie_core.brain import Brain, BrainLLM
from genie_core.config import Config
from genie_core.rpc import SettingsRPC
from genie_core.skydive.livepilot_backend.llm import LLMClient
from genie_core.skydive.livepilot_backend.observe import Observation
from genie_core.skydive.livepilot_backend.planner import planner_tools
from genie_core.skydive.speech_state import revise
from genie_core.tasks import Task
from genie_core.tools.registry import Registry, Tool, ToolOutput
from skydive_work_memory_test import Session


ROOT = 'https://example.invalid/gateway'
VALUES = {'brain.protocol': 'openai', 'brain.base_url': ROOT + '/v1/chat/completions/',
          'brain.model': 'vision-test', 'brain.api_key': 'fixture-only'}


def delta(stop=None, **fields):
    return {'choices': [{'index': 0, 'delta': fields, 'finish_reason': stop}]}


def call(i, args, name=None):
    fn = {'arguments': args}
    info = {'function': fn, 'index': i}
    if name:
        info.update(id=f'call_{i}', type='function')
        fn['name'] = name
    return info


def sse(*packets):
    return ''.join('data: ' + json.dumps(p) + '\n\n' for p in packets).encode()


def reply(*packets):
    return httpx.Response(200, content=sse(*packets) + b'data: [DONE]\n\n')


class Chat(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'GENIE_SKYDIVE': '1,planner'}, clear=True))
        self.store = settings.Settings(home, home)
        self.enterContext(patch.object(settings, '_store', self.store))
        self.cfg = Config().apply(self.store.overlay(VALUES))
        self.sent = []

    def transport(self, handler, responses=False):
        async def check(req):
            self.assertEqual(str(req.url), ROOT + ('/v1/responses' if responses else '/v1/chat/completions'))
            self.assertEqual(req.headers['Authorization'], 'Bearer fixture-only')
            self.assertNotIn('x-api-key', req.headers)
            self.assertNotIn('anthropic-version', req.headers)
            data = json.loads(req.content)
            self.assertFalse({'thinking', 'temperature', 'max_tokens', 'system'} & data.keys())
            self.assertIn('max_output_tokens' if responses else 'max_completion_tokens', data)
            self.assertFalse(data['store'])
            self.sent.append(data)
            return handler(data)
        self.enterContext(patch('httpx.AsyncClient', side_effect=lambda **kw: AsyncClient(
            transport=httpx.MockTransport(check), **kw)))

    def planner(self, **options):
        client = LLMClient(VALUES['brain.base_url'], 'fixture-only', 'vision-test', protocol=self.cfg.llm_protocol, **options)
        self.addAsyncCleanup(client.close)
        return client

    def test_config_and_key_isolation(self):
        self.assertEqual(Config().reload().llm_protocol, 'anthropic')
        self.assertEqual(self.cfg.llm_base_url, ROOT)
        for path in ('', '/', '/v1/', '/v1/messages', '/v1/chat/completions', '/v1/responses/'):
            self.assertEqual(self.store.overlay({'brain.base_url': ROOT + path})['brain.base_url'], ROOT)
        with self.assertRaises(settings.Invalid):
            self.store.set({'brain.protocol': 'auto'})
        self.store.set(VALUES)
        new = {'brain.protocol': 'anthropic', 'brain.base_url': 'https://other.invalid'}
        self.assertFalse(self.store.overlay(new)['brain.api_key'])
        self.store.set(new)
        self.assertIsNone(Config().reload().llm_api_key)

    async def test_hot_switch(self):
        s = Session()
        self.addAsyncCleanup(s.close)
        s.front.conductor.brain = Mock()
        rpc = SettingsRPC(Mock(), self.cfg, conductor=s.front.conductor)
        rpc.push_status = Mock()
        with patch('genie_core.rpc._settings_event'), patch.object(settings, 'front_prompt', return_value='test'):
            await rpc.settings_set({'values': VALUES})
            self.assertEqual(s.engine.planner.llm.endpoint, ROOT + '/v1/chat/completions')
            await rpc.settings_set({'values': {'brain.protocol':'anthropic'}})
            self.assertEqual(s.engine.planner.llm.endpoint, ROOT + '/v1/messages')

    async def test_model_list_and_ping(self):
        rpc = SettingsRPC(Mock(), self.cfg)
        with patch('urllib.request.urlopen') as fetch:
            fetch.return_value.__enter__.return_value.read.return_value = b'{"data":[{"id":"vision-test"}]}'
            for protocol in ('openai', 'anthropic'):
                result = await rpc.settings_models({'values': {**VALUES, 'brain.protocol':protocol}})
                self.assertEqual(result['models'], ['vision-test'])
                req = fetch.call_args.args[0]
                self.assertEqual(req.full_url, ROOT + '/v1/models')
                self.assertEqual(req.get_header('Authorization'), 'Bearer fixture-only')
                self.assertEqual(req.has_header('X-api-key'), protocol == 'anthropic')
        self.transport(lambda _: httpx.Response(200, json={'choices':[{'message':{'content':'在呢'}}]}))
        self.assertTrue((await rpc.settings_test({'target':'brain','values':VALUES}))['ok'])
        self.assertFalse(self.sent[0]['stream'])

    async def test_interleaved_tools_and_early_dispatch(self):
        seen = []
        class Wire(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield sse(delta(tool_calls=[call(0, '{"op":', 'act'), call(1, '{"op":"done"}', 'act')]))
                assert not seen
                yield sse(delta(tool_calls=[call(0, '"look"}')]))
                assert [b['input']['op'] for b in seen] == ['look']
                yield sse(delta('tool_calls'), {'choices':[], 'usage':{'completion_tokens': 25}})
                yield b'data: [DONE]\n\n'
        self.transport(lambda _: httpx.Response(200, stream=Wire()))
        result = await self.planner().stream_turn('sys', planner_tools(), [], seen.append, max_tokens=1800)
        self.assertIsNone(result.error)
        self.assertEqual(result.blocks, seen)
        self.assertEqual([b['input']['op'] for b in seen], ['look','done'])
        self.assertEqual(result.usage['completion_tokens'], 25)
        self.assertGreater(result.t_first_ms, 0)
        self.assertEqual(self.sent[0]['max_completion_tokens'], 1800)
        self.assertEqual([t['function']['name'] for t in self.sent[0]['tools']], ['act','ops_group'])

    async def test_real_planner_and_images(self):
        self.transport(lambda _: reply(delta(tool_calls=[call(0, '{"op":"done","say":"核实了"}', 'act')]), delta('tool_calls')))
        s = Session()
        self.addAsyncCleanup(s.close)
        s.engine.reconfigure(self.cfg)
        s.engine.planner.observer.observe = AsyncMock(return_value=Observation(screenshot=b'image', ax_text='fixture'))
        result = await s.engine.run('核对窗口标题')
        self.assertEqual(result.status, 'done')
        self.assertFalse(s.bridge.calls)
        parts = self.sent[-1]['messages'][-1]['content']
        self.assertTrue(any(p.get('image_url', {}).get('url') == 'data:image/jpeg;base64,aW1hZ2U=' for p in parts))

    async def test_brain_two_rounds_tool_receipts(self):
        def handle(data):
            if len(self.sent) == 1:
                return reply(delta(tool_calls=[call(0, '{}', 'picture'), call(1, '{}', 'inspect')]), delta('tool_calls'))
            return reply(delta(content='核实'), delta(content='完成'), delta('stop'))
        self.transport(handle)
        tools = Registry()
        for name, output in [('picture', ToolOutput('窗口', ['aW1hZ2U='])), ('inspect', ToolOutput('缺字段', is_error=True))]:
            tools.add(Tool(name, 'test', {'type':'object'}, AsyncMock(return_value=output)))
        llm = BrainLLM(self.cfg)
        self.addAsyncCleanup(llm.close)
        result = await Brain(llm, tools, 'sys', 2).run(Task('test','看窗口'), SimpleNamespace(bridge=None,skydive=None),
                                                      [{'type':'text','text':'看窗口'}])
        self.assertEqual(result.say, '核实完成')
        messages = self.sent[1]['messages']
        self.assertEqual([m['role'] for m in messages], ['system','user','assistant','tool','tool','user'])
        self.assertEqual([c['id'] for c in messages[2]['tool_calls']], [m['tool_call_id'] for m in messages[3:5]])
        self.assertIn('工具失败', messages[4]['content'])
        self.assertEqual(messages[-1]['content'][1]['image_url']['url'], 'data:image/jpeg;base64,aW1hZ2U=')

    async def test_provider_change_between_rounds(self):
        self.transport(lambda _: reply(delta(tool_calls=[call(0, '{}', 'inspect')]), delta('tool_calls')))
        tools = Registry()

        async def inspect(ctx, args):
            self.cfg.llm_base_url = 'https://other.invalid'
            return ToolOutput('private', ['aW1hZ2U='])

        tools.add(Tool('inspect', 'test', {'type':'object'}, inspect))
        llm = BrainLLM(self.cfg)
        self.addAsyncCleanup(llm.close)
        result = await Brain(llm, tools, 'sys', 2).run(Task('test','读取'), SimpleNamespace(bridge=None,skydive=None),
                                                      [{'type':'text','text':'读取'}])
        self.assertEqual(result.status, 'cancelled')
        self.assertEqual(len(self.sent), 1)

    async def test_prewarm_text_and_preferences(self):
        def respond(data):
            if not data['stream']:
                return httpx.Response(200, json={'choices':[{'message':{'content':'ok'}}]})
            return reply(delta(content='{"mode":'), delta(content='"speak"}'), delta('stop'))
        self.transport(respond)
        self.assertTrue((await self.planner().prewarm('sys', planner_tools()))['ok'])
        llm = BrainLLM(self.cfg)
        self.addAsyncCleanup(llm.close)
        await llm.prewarm('sys', [{'role':'user', 'content':'hi'}])
        self.assertEqual([r['max_completion_tokens'] for r in self.sent], [1,1])
        chunks = []
        self.assertEqual(await llm.stream_text('sys', [], chunks.append), '{"mode":"speak"}')
        self.assertEqual(chunks, ['{"mode":','"speak"}'])
        self.assertEqual(await revise(self.cfg, '', '请说话'), {'mode':'speak'})

    async def test_invalid_truncated_or_unavailable_tools_never_execute(self):
        wire = iter([reply(delta(tool_calls=[call(0, '{', 'act')]), delta('tool_calls')),
                     reply(delta(tool_calls=[call(0, '[]', 'act')]), delta('tool_calls')),
                     reply(delta(tool_calls=[call(0, '{}', 'missing')]), delta('tool_calls')),
                     reply(delta(tool_calls=[call(0, '{}', 'act')]), delta('length')),
                     reply(delta(tool_calls=[call(0, '{}', 'act')])),
                     reply(delta(tool_calls=[call(1, '{}', 'act')]), delta('tool_calls')),
                     reply({'error':{'message':'fixture-only'}}),
                     httpx.Response(401, text='fixture-only')])
        self.transport(lambda _: next(wire))
        llm = self.planner()
        seen = []
        for _ in range(8):
            result = await llm.stream_turn('sys', planner_tools(), [], seen.append)
            self.assertTrue(result.error)
            self.assertNotIn('fixture-only', result.error)
            self.assertFalse(seen)
        self.assertEqual(len(self.sent), 8)

    async def test_responses_replay_and_tool_image(self):
        self.cfg.llm_protocol = 'responses'
        reasoning = {'type':'reasoning', 'id':'rs_1', 'encrypted_content':'opaque-test', 'summary':[]}
        tool = dict(type='function_call', name='inspect', call_id='call_1', id='fc_1', arguments='{}', status='completed')
        def handle(data):
            if len(self.sent) == 1:
                return reply({'type':'response.output_item.done', 'output_index':0, 'item':reasoning},
                             {'type':'response.output_item.added', 'output_index':1, 'item':{**tool,'arguments':''}},
                             {'type':'response.function_call_arguments.delta', 'output_index':1, 'delta':'{'},
                             {'type':'response.output_item.done', 'output_index':1, 'item':tool},
                             {'type':'response.completed', 'response':{'output':[reasoning,tool]}})
            return reply({'type':'response.output_text.delta','delta':'已完成'},
                         {'type':'response.completed','response':{'status':'completed'}})
        self.transport(handle, responses=True)
        llm = BrainLLM(self.cfg)
        self.addAsyncCleanup(llm.close)
        tools = Registry()
        inspect = AsyncMock(return_value=ToolOutput('窗口', ['aW1hZ2U=']))
        tools.add(Tool('inspect', 'test', {'type':'object'}, inspect))
        result = await Brain(llm, tools, 'sys', 2).run(Task('test','查看'), SimpleNamespace(bridge=None,skydive=None),
                                                      [{'type':'text','text':'查看'}])
        self.assertEqual(result.say, '已完成')
        inspect.assert_awaited_once()
        next_input = self.sent[1]['input']
        self.assertEqual(next_input[1:3], [reasoning,tool])
        self.assertEqual(next_input[3]['call_id'], 'call_1')
        self.assertEqual(next_input[3]['output'][-1]['image_url'], 'data:image/jpeg;base64,aW1hZ2U=')
        self.assertEqual(self.sent[0]['include'], ['reasoning.encrypted_content'])
        self.assertFalse(self.sent[0]['tools'][0]['strict'])
        self.assertNotIn('messages', self.sent[0])

    async def test_responses_livepilot(self):
        self.cfg.llm_protocol = 'responses'
        group = {'ops':[{'op':'key', 'combo':'1'}, {'op':'key','combo':'2'}]}
        item = dict(type='function_call', name='ops_group', arguments=json.dumps(group), call_id='group_1')
        class Wire(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield sse({'type':'response.output_item.added', 'output_index':0,'item':{**item, 'arguments':''}},
                          {'type':'response.function_call_arguments.done','output_index':0,'arguments':item['arguments']})
                assert not seen
                yield sse({'type':'response.output_item.done', 'output_index':0, 'item':item})
                assert len(seen) == 1
                yield sse({'type':'response.completed', 'response':{'output':[item], 'usage':{'input_tokens':31}}})
        self.transport(lambda _: httpx.Response(200,stream=Wire()), responses=True)
        seen = []
        messages = [{'role':'user','content':[{'type':'image','source':{'type':'base64','media_type':'image/png','data':'aW1hZ2U='}}]}]
        result = await self.planner().stream_turn('sys', planner_tools(), messages, seen.append)
        self.assertIsNone(result.error)
        self.assertEqual([b['input'] for b in seen], [group])
        self.assertEqual(result.usage['input_tokens'], 31)
        self.assertEqual(self.sent[0]['input'][0]['content'][0]['image_url'], 'data:image/png;base64,aW1hZ2U=')

    async def test_responses_malformed_and_cut_short(self):
        self.cfg.llm_protocol = 'responses'
        item = dict(type='function_call', name='act', arguments='{', call_id='bad')
        cases = iter([reply({'type':'response.output_item.done','output_index':0,'item':item}),
                      reply({'type':'response.output_item.added','output_index':0,'item':item},
                            {'type':'response.incomplete','response':{}}),
                      reply({'type':'response.failed','response':{'error':'fixture-only'}}),
                      reply({'type':'response.output_text.delta','delta':'incomplete'})])
        self.transport(lambda _:next(cases), responses=True)
        seen = []
        client = self.planner()
        for _ in range(4):
            result = await client.stream_turn('sys', planner_tools(), [], seen.append)
            self.assertTrue(result.error)
            self.assertNotIn('fixture-only', result.error)
        self.assertFalse(seen)

    async def test_cancel_and_deadline(self):
        entered = asyncio.Event()
        class Stuck(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield sse(delta(role='assistant'))
                entered.set()
                await asyncio.Event().wait()
        self.transport(lambda _: httpx.Response(200, stream=Stuck()))
        seen = []
        result = await self.planner(first_timeout=.03).stream_turn('sys', [], [], seen.append)
        self.assertIn('timeout', result.error)
        entered.clear()
        task = asyncio.create_task(self.planner().stream_turn('sys', [], [], seen.append))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(seen)


if __name__ == '__main__':
    unittest.main()
