"""O5 authenticated discovery and session setup. No real credentials, App or network."""
import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core import settings
from genie_core.config import Config
from genie_core.o5.client import O5Client, O5Config, O5Error, fetch_info, session_error
from genie_core.o5.front import O5Front
from genie_core.rpc import SettingsRPC

URL = 'wss://voice.example.cn/e/private-pool/v1/realtime'
INFO = {'endpoint': 'private-pool', 'protocol_version': '5', 'models': [{'model': {}}],
        'realtime_paths': {'omni': 'omni'}, 'available_workers': 3}


class Gateway(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GENIE_SKYDIVE='1,planner'))
        self.request = self.enterContext(patch('urllib.request.urlopen', side_effect=lambda *a, **kw:
                                                io.BytesIO(json.dumps(INFO).encode())))
        self.cfg = O5Config(URL, 'unit-test-only')
        original_get = settings.get
        self.enterContext(patch.object(settings, 'get', side_effect=lambda k: 'voice.example.cn,voice.example.org' if k == 'front.discovery_host' else original_get(k)))

    def test_private_pool_header_is_not_redirected(self):
        self.assertEqual(fetch_info(self.cfg), INFO)
        req = self.request.call_args.args[0]
        self.assertIsInstance(req, urllib.request.Request)
        self.assertEqual(req.full_url, 'https://voice.example.cn/e/private-pool/v1/info')
        self.assertEqual(req.get_header('Authorization'), 'Bearer unit-test-only')
        redirect = urllib.request.HTTPRedirectHandler().redirect_request(
            req, None, 302, 'Found', {}, 'https://example.invalid/info')
        self.assertFalse(redirect.has_header('Authorization'))

    def test_custom_named_pool_only(self):
        url = 'wss://voice.example.org/e/example-pool/v1/realtime'
        fetch_info(O5Config(url, 'fixture'))
        req = self.request.call_args.args[0]
        self.assertEqual(req.get_header('Authorization'), 'Bearer fixture')
        self.assertEqual(req.full_url, 'https://voice.example.org/e/example-pool/v1/info')
        for other in (url.replace('.org/', '.org.invalid/'), url.replace('wss:', 'ws:'),
                      url.replace('.org/', '.org:1234/'), url.replace('voice.example.org', 'unknown.invalid')):
            cfg = O5Config(other, 'fixture')
            fetch_info(cfg)
            self.request.assert_called_with(cfg.info_url, timeout=12)

    def test_named_pool_auth_independent_of_cua(self):
        for value in ('', '0', 'off', 'false'):
            with patch.dict(os.environ, GENIE_SKYDIVE=value):
                fetch_info(self.cfg)
                req = self.request.call_args.args[0]
                self.assertEqual(req.get_header('Authorization'), 'Bearer unit-test-only')
                plain = O5Config(URL.replace('/e/private-pool',''), 'unit-test-only')
                fetch_info(plain)
                self.request.assert_called_with(plain.info_url, timeout=12)

    def test_untrusted_discovery_origins_stay_anonymous(self):
        for url in (URL.replace('wss:', 'ws:'), URL.replace('.cn/', '.cn.example.org/'),
                    URL.replace('.cn/', '.cn:8443/'), URL.replace('.cn/', '.cn@example.invalid/')):
            cfg = O5Config(url, 'unit-test-only')
            fetch_info(cfg)
            self.request.assert_called_with(cfg.info_url, timeout=12)

    def test_session_error_redacts_raw_and_encoded_credentials(self):
        key = 'fixture+test/suffix'
        error = session_error({'error': {'message': key + ' fixture%2Btest%2Fsuffix'}}, key)
        self.assertNotIn('fixture', str(error))
        self.assertNotIn(key, repr(O5Config(URL, key)))

    def test_custom_named_pool_keeps_auth_with_skydive_off(self):
        cfg = O5Config('wss://voice.example.org/e/example-pool/v1/realtime', 'unit-test-only')
        with patch.dict(os.environ, GENIE_SKYDIVE=''):
            fetch_info(cfg)
        req = self.request.call_args.args[0]
        self.assertIsInstance(req, urllib.request.Request)
        self.assertEqual(req.full_url, 'https://voice.example.org/e/example-pool/v1/info')
        self.assertEqual(req.get_header('Authorization'), 'Bearer unit-test-only')

    async def test_session_uses_discovered_protocol_without_pinning_endpoint(self):
        ws = AsyncMock()
        ws.recv.return_value = json.dumps({'type': 'session.created', 'session_config': {'input_mode': 'omni'}})
        with patch('genie_core.o5.client.connect', new=AsyncMock(return_value=ws)):
            client = O5Client(self.cfg)
            await client.open('test', [])
        payload = json.loads(ws.send.await_args.args[0])['payload']
        self.assertEqual(payload['protocol_version'], '5')
        self.assertNotIn('checkpoint_profile_id', payload['config'])
        self.assertEqual(client.endpoint_label, 'private-pool')
        self.assertEqual(self.request.call_args.args[0].get_header('Authorization'), 'Bearer unit-test-only')

    async def test_standalone_event_uses_session_input_shape(self):
        ws = AsyncMock()
        client = O5Client(self.cfg)
        client.ws = ws
        await client.send_event('[情境] 操作请求保持静默。')
        message = json.loads(ws.send.await_args.args[0])
        self.assertEqual(message['type'], 'input.standalone_event')
        self.assertEqual(message['event_id'], 'ev_0001')
        self.assertEqual(message['content'], '[情境] 操作请求保持静默。')

    async def test_settings_connection_test_uses_same_auth(self):
        form = {'front.url':URL, 'front.api_key':'unit-test-only'}
        ws = AsyncMock()
        ws.recv.side_effect = ['{"type":"session.created"}', '{"type":"session.closed"}']
        with patch('genie_core.o5.client.connect', new=AsyncMock(return_value=ws)) as dial:
            result = await SettingsRPC._test_front(None, form)
        self.assertEqual(parse_qs(urlsplit(dial.await_args.args[0]).query)['token'], ['unit-test-only'])
        frames = [json.loads(call.args[0]) for call in ws.send.await_args_list]
        self.assertEqual([f['type'] for f in frames], ['session.init', 'session.close'])
        self.assertFalse(frames[0]['payload']['generate_audio'])
        self.assertEqual(frames[0]['payload']['system']['tools'], [])
        ws.close.assert_awaited_once()
        self.assertTrue(result['ok'])
        self.assertIn('private-pool', result['detail'])
        self.assertNotIn('unit-test-only', str(result))
        self.assertIsNone(result['info']['profile_id'])
        self.assertEqual(self.request.call_args.args[0].get_header('Authorization'), 'Bearer unit-test-only')

    async def test_public_info_cannot_pass_as_valid_key(self):
        ws = AsyncMock()
        ws.recv.side_effect = [json.dumps({'type':'error','error':{'code':'unknown_pool','message':'private-fixture'}}),
                               '{"type":"session.closed"}']
        with patch('genie_core.o5.client.connect', new=AsyncMock(return_value=ws)):
            result = await SettingsRPC._test_front(None, {'front.url':URL, 'front.api_key':'private-fixture'})
        self.assertFalse(result['ok'])
        self.assertIn('unknown_pool', result['detail'])
        self.assertNotIn('private-fixture', str(result))
        ws.close.assert_awaited_once()

    async def test_only_identical_live_session_counts(self):
        form = {'front.url':URL, 'front.api_key':'unit-test-only'}
        cfg = O5Config.from_values(form)
        live = O5Client(cfg)
        live.info = INFO
        rpc = SimpleNamespace(front=SimpleNamespace(client=live, state='live', cfg=cfg))
        self.assertTrue((await SettingsRPC._test_front(rpc, form))['ok'])
        self.request.assert_not_called()
        for k,v in [('front.url',URL.replace('private','other')),('front.api_key','new-credential')]:
            self.request.side_effect = urllib.error.HTTPError(URL,404,'Not Found',{},None)
            result = await SettingsRPC._test_front(rpc, {**form,k:v})
            self.assertFalse(result['ok'])
            self.assertIn('404', result['detail'])
        self.assertEqual(self.request.call_count,2)


class VoiceSettings(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, GENIE_SKYDIVE='off', O5_REALTIME_URL=URL,
                                    O5_API_KEY='inherited-fixture', GENIE_FRONT='1'))
        self.enterContext(patch.dict(os.environ, GENIE_O5_DISCOVERY_HOST='voice.example.cn'))
        self.store = settings.Settings(home, home)
        self.enterContext(patch.object(settings, '_store', self.store))
        self.enterContext(patch.object(settings, 'front_prompt', return_value='test'))
        self.enterContext(patch('genie_core.rpc._settings_event'))
        self.bridge = Mock()
        self.bridge.connected = asyncio.Event()
        self.bridge.connected.set()
        self.bridge.call = AsyncMock(return_value={'ears':True})
        self.front = O5Front(O5Config.from_settings(), self.bridge)
        self.rpc = SettingsRPC(self.bridge,Config(),front=self.front)
        self.rpc.push_status = Mock()

    async def test_immediate_test_uses_new_session_without_an_extra_dial(self):
        f = self.front
        f._catch_up = AsyncMock(return_value='')
        entered = asyncio.Event()
        async def responses():
            if not entered.is_set():
                entered.set()
                return '{"type":"session.created"}'
            await asyncio.Future()
        ws = AsyncMock()
        ws.recv.side_effect = responses
        ws.close = AsyncMock()
        with patch('genie_core.o5.client.fetch_info', return_value=INFO), \
                patch('genie_core.o5.client.connect',new=AsyncMock(return_value=ws)) as dial, \
                patch('genie_core.o5.client.O5Client._drain_until_closed',new=AsyncMock()):
            url = URL.replace('private','updated')
            f._set_state('live')
            f.client = O5Client(f.cfg)
            await self.rpc.settings_set({'values':{'front.url':url, 'front.api_key':'rotated+fixture'}})
            runner = asyncio.create_task(f.run())
            try:
                r = await self.rpc.settings_test({'target':'front'})
                self.assertTrue(r['ok'])
                self.assertIn('当前实时会话', r['detail'])
                self.assertEqual(dial.await_count, 1)
                target = urlsplit(dial.await_args.args[0])
                self.assertEqual(target.path, urlsplit(url).path)
                self.assertEqual(parse_qs(target.query)['token'], ['rotated+fixture'])
            finally:
                runner.cancel()
                await asyncio.gather(runner, return_exceptions=True)

    async def test_save_replaces_uplink_and_persists(self):
        f = self.front
        f.client = O5Client(f.cfg)
        f._set_state('live')
        url = URL.replace('private','other')
        with patch.object(f, 'request_restart') as restart:
            result = await self.rpc.settings_set({'values':{'front.url':url,'front.api_key':'new-credential'}})
            self.assertEqual(result['effect'],'front')
            restart.assert_called_once()
        self.assertIsNone(f.client)
        self.assertEqual(f.state,'connecting')
        self.assertEqual((f.cfg.url, f.cfg.token),(url,'new-credential'))
        self.assertNotIn('new-credential',str(self.store.snapshot()))
        self.store.reload()
        self.assertEqual(O5Config.from_settings(),f.cfg)
        self.store.set({'front.api_key':''})
        self.store.reload()
        self.assertIsNone(O5Config.from_settings())
        self.store.reset(['front.api_key'])
        self.assertEqual(O5Config.from_settings().token,'inherited-fixture')

    async def test_retry_notice_clears_once_on_recovery_and_sleep(self):
        f = self.front
        attempts = 0
        async def session():
            nonlocal attempts
            attempts += 1
            if attempts <= 6:
                raise O5Error('disconnected')
            f._set_state('live')
            raise asyncio.CancelledError
        f._session = session
        f._wait_restart = AsyncMock(return_value=False)
        with self.assertRaises(asyncio.CancelledError):
            await f.run()
        notices = [call.kwargs for call in self.bridge.fire.call_args_list if call.args[0]=='ui.status']
        self.assertEqual(len(notices),2)
        self.assertTrue(notices[0]['text'])
        self.assertEqual(notices[1],{'source':'voice.connection','text':''})
        for state in ('asleep','off','unconfigured'):
            f._show_retry_notice('retry')
            f._set_state(state)
            self.bridge.fire.assert_called_with('ui.status',source='voice.connection',text='')

    async def test_superseded_open_cannot_go_live(self):
        f = self.front
        f._catch_up = AsyncMock(return_value='')
        client = Mock()
        async def rotate(*args):
            self.store.set({'front.api_key':'new-credential'})
            f.reconfigure()
        client.open = rotate
        client.close = AsyncMock()
        with patch('genie_core.o5.front.O5Client',return_value=client), patch.object(f,'request_restart'):
            await f._session_body()
        client.close.assert_awaited_once()
        self.assertIsNone(f.client)
        self.assertEqual(f.state,'connecting')
        self.assertEqual(f.cfg.token,'new-credential')


if __name__ == '__main__':
    unittest.main()
