"""Isolated first launch, provider protocols and CUA switch. No user profile or paid API."""
import asyncio
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from websockets.asyncio.server import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast')
from genie_core import settings
from genie_core.asr import ASR
from genie_core.bridge import Bridge, BridgeError
from genie_core.config import Config
from genie_core.o5.client import O5Config, O5Client, front_tools, task_prompt
from genie_core.o5.front import O5Front
from genie_core.rpc import SettingsRPC
from genie_core.skydive.livepilot_engine import LivePilotEngine
from genie_core.tools.registry import Registry, Tool

CLOUD = 'wss://voice.example.org/v1/realtime?model=demo-duplex'


class Setup(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {'GENIE_SKYDIVE': '1,planner', 'GENIE_SKYDIVE_MODE': 'peer_fast'}, clear=True))
        self.store = settings.Settings(home, home)
        self.enterContext(patch.object(settings, '_store', self.store))

    def test_no_provider_until_configured(self):
        vals = self.store.values()
        for key in ('brain.base_url', 'brain.model', 'brain.api_key', 'asr.url', 'front.url'):
            self.assertFalse(vals[key])
        self.assertFalse(Config().reload().has_llm)
        self.assertIsNone(ASR.from_values(vals))
        self.assertIsNone(O5Config.from_values(vals))
        self.assertIsNone(O5Config.from_values({'front.url': CLOUD}))
        self.assertIsNone(O5Config.from_values({'front.url': 'wss://example.org/v1/realtime?model=test'}))
        self.assertIsNotNone(O5Config.from_values({'front.url': 'ws://127.0.0.1:8000/v1/realtime?model=test'}))

    def test_voice_protocol_selection(self):
        from genie_core.o5.client import build_init
        local = 'ws://127.0.0.1:8000/v1/realtime?model=example'
        for url, protocol, hosted in [(CLOUD, 'auto', True), (local, 'auto', False),
                                       (CLOUD, 'map', False), (local, 'hosted', True)]:
            with self.subTest(protocol=protocol, url=url):
                cfg = O5Config.from_values({'front.url': url, 'front.api_key': 'test',
                                            'front.realtime_protocol': protocol})
                self.assertIs(cfg.cloud, hosted)
                init = build_init(cfg, 'hello', [])
                self.assertEqual('system' in init, hosted)
                self.assertEqual('tts_prompt_audio' in init, not hosted)
        cfg = O5Config.from_env({'O5_REALTIME_URL': CLOUD, 'O5_API_KEY': 'test', 'O5_REALTIME_PROTOCOL': 'map'})
        self.assertFalse(cfg.cloud)
        self.assertIsNone(O5Config.from_values({'front.url': CLOUD.split('?')[0], 'front.api_key': 'test',
                                                'front.realtime_protocol': 'hosted'}))
        self.store.set({'front.realtime_protocol': 'map', 'front.url': CLOUD, 'front.api_key': 'test'})
        self.store.reload()
        self.assertFalse(O5Config.from_settings().cloud)

    async def test_explicit_protocol_requires_model(self):
        r = await SettingsRPC._test_front(None, {'front.url': CLOUD.split('?')[0],
                                                 'front.realtime_protocol': 'map', 'front.api_key': 'test'})
        self.assertFalse(r['ok'])
        self.assertIn('?model=', r['detail'])

    def test_front_invalid_addresses(self):
        for url in ['https://voice.example.org', 'ws://voice.example.org/v1/realtime?model=A',
                    CLOUD + '&model=B', CLOUD.split('?')[0] + '?model=',
                    CLOUD.split('?')[0] + '?model=YOUR_MODEL_ID']:
            with self.subTest(url=url), self.assertRaises(settings.Invalid):
                self.store.set({'front.url': url})

    def test_key_never_moves_to_new_provider(self):
        for field in ('front.url', 'asr.url', 'brain.base_url'):
            key = field.split('.')[0] + '.api_key'
            url = CLOUD if field == 'front.url' else 'https://voice.example.org'
            with self.assertRaises(settings.Invalid):
                self.store.set({field: url + ('&' if '?' in url else '?') + 'api_key=example'})
            self.store.set({field: url, key: 'fixture-only'})
            new = url.replace('voice.example.org', 'example.invalid')
            self.assertFalse(self.store.overlay({field: new, key: self.store.snapshot()['values'][key]})[key])
            self.assertEqual(self.store.get(key), 'fixture-only')
            self.store.set({field: new})
            self.store.reload()
            self.assertEqual(self.store.get(key), '')

    async def test_cloud_init_and_duplicate_receipts(self):
        mock = AsyncMock()
        done = {'type': 'response.tool_call.done', 'tool_call_id': '1'}
        mock.recv.side_effect = [json.dumps(event) for event in [
            {'type':'session.created', 'model':'demo-duplex'}, done, done,
            {**done, 'tool_call_id':'2', 'error': 'parse'}, {'type':'session.closed'}]]
        cfg = O5Config.from_values({'front.url': CLOUD, 'front.api_key':'fixture-only', 'front.mode':'audio'})
        client = O5Client(cfg)
        with patch('genie_core.o5.client.connect', new=AsyncMock(return_value=mock)) as dial, \
                patch('genie_core.o5.client.fetch_info', side_effect=AssertionError):
            await client.open('hello', front_tools())
            await client.send_unit(bytes(64000))
        self.assertEqual(parse_qs(urlsplit(dial.await_args.args[0]).query), {'mode':['audio'], 'model':['demo-duplex']})
        self.assertEqual(dial.await_args.kwargs['additional_headers']['Authorization'], 'Bearer fixture-only')
        self.assertEqual(client.info['protocol_version'], 'hosted')
        self.assertEqual(mock.method_calls[0][0], 'send')
        init, frame = [json.loads(call.args[0]) for call in mock.send.await_args_list]
        self.assertEqual(init['payload']['system']['tools'], front_tools())
        self.assertNotIn('tts_prompt_audio', init['payload'])
        self.assertNotIn('sample_rate', frame['input'])
        self.assertEqual(await anext(events := client.events()), done)
        self.assertEqual((await anext(events))['type'], 'session.closed')

    async def test_hosted_wire_without_queue_or_voice_upload(self):
        messages = []
        async def handler(ws):
            messages.append((ws.subprotocol, ws.request.headers.get('Authorization')))
            messages.append(json.loads(await ws.recv()))  # hosted server waits for init
            await ws.send('{"type":"session.created","model":"hosted-test"}')
            messages.append(json.loads(await ws.recv()))
            await ws.send('{"type":"session.closed"}')
        async with serve(handler, '127.0.0.1', 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = O5Config.from_values({'front.url': f'ws://127.0.0.1:{port}/v1/realtime?model=hosted-test',
                                        'front.realtime_protocol': 'hosted', 'front.api_key': 'fixture-only'})
            client = O5Client(cfg)
            try:
                await client.open('hello', front_tools(), timeout=3)
            finally:
                await client.close()
        self.assertEqual(messages[0], (None, 'Bearer fixture-only'))
        self.assertEqual(messages[1]['payload']['system']['tools'], front_tools())
        self.assertNotIn('tts_prompt_audio', messages[1]['payload'])
        self.assertEqual(messages[2]['type'], 'session.close')

    async def test_self_hosted_wire(self):
        messages = []
        async def handler(ws):
            messages.append((ws.subprotocol, ws.request.path, ws.request.headers.get('Authorization')))
            await ws.send('{"type":"session.queued"}')
            await ws.send('{"type":"session.queue_done"}')
            messages.append(json.loads(await ws.recv()))
            await ws.send('{"type":"session.created","model":"demo-local"}')
            messages.append(json.loads(await ws.recv()))
            await ws.send('{"type":"session.closed"}')
        async with serve(handler, '127.0.0.1', 0, subprotocols=['map.realtime']) as server:
            port = server.sockets[0].getsockname()[1]
            url = f'ws://127.0.0.1:{port}/v1/realtime?model=demo-local'
            cfg = O5Config.from_values({'front.url':url, 'front.mode':'audio'})
            client = O5Client(cfg)
            await client.open('hello', front_tools(), timeout=3)
            await client.close()
        self.assertEqual(messages[0], ('map.realtime','/v1/realtime?mode=audio&model=demo-local',None))
        init = messages[1]['payload']
        self.assertTrue(base64.b64decode(init['tts_prompt_audio']).startswith(b'RIFF'))
        self.assertEqual(init['tools'], front_tools())
        self.assertEqual(messages[2]['type'], 'session.close')

    async def test_transcription_formats(self):
        for legacy in (False, True):
            values = {'asr.url':'https://asr.invalid', 'asr.model':'example', 'asr.api_key':'test',
                      'asr.format': 'service' if legacy else 'transcriptions'}
            path = '/api/v1/asr/transcriptions' if legacy else '/v1/audio/transcriptions'
            async def handle(req):
                self.assertEqual(req.url.path, path)
                self.assertEqual(req.headers['Authorization'], 'Bearer test')
                for field in (('audio', 'service_id') if legacy else ('file', 'model')):
                    self.assertIn(f'name="{field}"'.encode(), req.content)
                body = {'text': '测试'}
                return httpx.Response(200, json={'data':body, 'code':0} if legacy else body)
            asr = ASR.from_values(values)
            real = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            with patch('httpx.AsyncClient', return_value=real):
                self.assertTrue((await asr.check())[0])
                self.assertEqual(await asr.transcribe(bytes(3200)), '测试')
                self.assertIsNone(asr._text(httpx.Response(200,json={'error':'rejected'})))
            await asr.close()

    async def test_chat_only_enforced(self):
        self.store.set({'front.cua_mode':'off'})
        self.assertEqual(front_tools(), [])
        self.assertIn('电脑操作已关闭', task_prompt())
        reg = Registry()
        reg.add(Tool('act_open', '', {}, Mock()))
        reg.dynamic = Mock(side_effect=AssertionError('no plugin lookup'))
        self.assertEqual(reg.definitions(), [])
        self.assertIsNone(reg.get('act_open'))
        self.assertIsNone(reg.get('shell'))
        reg.dynamic.assert_not_called()
        bridge = Bridge(self.store.dir / 'bridge.json')
        with self.assertRaisesRegex(BridgeError, 'disabled'):
            await bridge.call('act.click')
        front = O5Front(None, bridge)
        client = AsyncMock()
        await front._handle(client, {'type':'response.tool_call.done','tool_call_id':'q', 'name':'delegate_task'})
        self.assertIn('cancelled', client.send_tool_result.await_args.args[1])

    async def test_planner_reloads(self):
        cfg = Config().reload()
        lane = Mock()
        engine = lane.livepilot_engine = LivePilotEngine(lane, cfg)
        rpc = SettingsRPC(Mock(), cfg, conductor=Mock(skydive=lane))
        rpc.push_status = Mock()
        with patch('genie_core.rpc._settings_event'), patch.object(settings, 'front_prompt', return_value='fixture'):
            await rpc.settings_set({'values':{'brain.base_url':'https://example.invalid/v1/messages',
                                             'brain.model':'vision-test', 'brain.api_key':'fixture-only'}})
        self.assertTrue(cfg.has_llm)
        self.assertIs(engine.planner.llm, engine.llm)
        self.assertEqual((engine.llm.base_url, engine.llm.model, engine.llm.api_key),
                         ('https://example.invalid', 'vision-test', 'fixture-only'))
        await asyncio.sleep(0)
        await engine.llm.close()


if __name__ == '__main__':
    unittest.main()
