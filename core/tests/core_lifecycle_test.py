"""Core ownership tests. Set OPENGENIE_TEST_APP to the built .app for macOS process tests.

Uses an isolated home, no user settings or microphone, and only signals processes
launched by the fixture (including a child verified by its parent and bridge PID).
"""
import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'core'))
from genie_core import lifecycle
from genie_core.bridge import Bridge
from genie_core.connectors.server import Server


class Ownership(unittest.TestCase):
    def test_owner_and_external_mode(self):
        pid = os.getppid()
        managed = {'pid': pid, 'managed': True}
        self.assertEqual(lifecycle.app_owner(managed, pid), pid)
        self.assertEqual(lifecycle.app_owner({'pid': pid, 'managed': False}, None), pid)
        for info, parent in ((managed, None), (managed, pid + 1), ({'managed': True}, pid),
                             ({'pid': pid + 1, 'managed': True}, pid), ({'pid': pid, 'managed': False}, pid)):
            with self.assertRaises(lifecycle.OwnershipError):
                lifecycle.app_owner(info, parent)

    def test_process_lock_and_crash_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            support = Path(tmp)
            lock = support / 'core.lock'
            lock.write_text('123456\n')  # stale text is not a live lock
            cmd = 'from genie_core.lifecycle import core_lock; from pathlib import Path; import time, sys\n' \
                  'with core_lock(Path(sys.argv[1])): print("ready", flush=True); time.sleep(30)'
            with subprocess.Popen([sys.executable, '-c', cmd, tmp], cwd=ROOT/'core', stdout=subprocess.PIPE) as p:
                try:
                    self.assertEqual(p.stdout.readline(), b'ready\n')
                    with self.assertRaises(lifecycle.OwnershipError), lifecycle.core_lock(support):
                        self.fail('concurrent owner')
                    self.assertEqual(int(lock.read_text()), p.pid)
                finally:
                    p.kill()
            with lifecycle.core_lock(support):
                self.assertEqual(int(lock.read_text()), os.getpid())

    def test_replaced_connector_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch('genie_core.config.SUPPORT', Path(tmp)):
            server = Server(None, '127.0.0.1', 0)
            server.port = 4321
            server._write_info()
            file = Path(tmp) / 'connect.json'
            for key in ('pid', 'port'):
                server._write_info()
                data = json.loads(file.read_text())
                data[key] += 1
                file.write_text(json.dumps(data))
                asyncio.run(server.stop())
                self.assertTrue(file.exists())

    def test_mismatched_app_never_dials(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / 'bridge.json'
            file.write_text(json.dumps({'port': 1, 'pid': 99}))
            with patch('genie_core.bridge.websockets.connect') as dial, self.assertRaises(lifecycle.OwnershipError):
                asyncio.run(Bridge(file).connect(wait=False, app_pid=100))
            dial.assert_not_called()


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


@unittest.skipUnless(sys.platform == 'darwin' and os.getenv('OPENGENIE_TEST_APP'), 'opt-in native lifecycle test')
class AppLifecycle(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='genie-lifecycle-')
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.support = home / 'Library/Application Support/OpenGenie'
        self.info = self.support / 'bridge.json'
        self.connector = self.support / 'connect.json'
        self.binary = Path(os.environ['OPENGENIE_TEST_APP']).resolve() / 'Contents/MacOS/OpenGenie'
        self.env = dict(HOME=tmp.name, CFFIXED_USER_HOME=tmp.name, OPENGENIE_NO_PROMPT='1',
                        PATH='/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin', GENIE_FRONT='text',
                        GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast', LANG='en_US.UTF-8')
        self.procs = []

    async def asyncTearDown(self):
        for proc in reversed(self.procs):
            if proc.poll() is None:
                proc.terminate()
                try:
                    await asyncio.to_thread(proc.wait, 6)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        await asyncio.sleep(.4)

    def launch(self, external=False):
        proc = subprocess.Popen([str(self.binary)], env={**self.env, 'OPENGENIE_NO_CORE': str(int(external))},
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(proc)
        return proc

    async def until(self, predicate, timeout=12):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(.1)
        self.fail(f'timeout: {predicate.__name__}')

    async def status(self):
        b = Bridge(self.info, role='test')
        await b.connect(wait=False)
        try:
            st = await b.call('sys.status', timeout=2)
            if st['core_managed'] and st['core_connected']:
                response = await b.call('settings.call', method='core.status', timeout=2)
                runtime = response['result']['runtime']
                self.assertEqual((runtime['pid'], runtime['parent_pid']), (st['core_pid'], st['app_pid']))
                self.assertTrue(runtime['livepilot'] and runtime['planner'])
            return st
        finally:
            await b.close()

    async def ready(self, proc, previous=None):
        def connected():
            self.assertIsNone(proc.poll())
            try:
                app = json.loads(self.info.read_text())
                pid = json.loads(self.connector.read_text())['pid']
                return app['pid'] == proc.pid and pid != previous and alive(pid)
            except (FileNotFoundError, json.JSONDecodeError):
                return False
        await self.until(connected)
        pid = json.loads(self.connector.read_text())['pid']
        st = await self.status()
        self.assertTrue(st['core_connected'] and st['core_managed'])
        self.assertEqual((st['app_pid'], st['core_pid']), (proc.pid, pid))
        self.assertFalse(st['voice'])
        self.assertEqual(int(subprocess.check_output(['ps', '-p', str(pid), '-o', 'ppid='])), proc.pid)
        self.assertEqual(int((self.support / 'core.lock').read_text()), pid)
        return pid

    async def test_reopen_duplicate_app_and_core(self):
        for _ in range(2):
            app = self.launch()
            pid = await self.ready(app)
            duplicate = self.launch()
            self.assertEqual(await asyncio.to_thread(duplicate.wait, 6), 0)
            # A real second CLI must fail before opening a connector or running any tools.
            second = await asyncio.create_subprocess_exec(sys.executable, '-m', 'genie_core', 'run',
                                                          cwd=ROOT/'core', env=self.env, stderr=asyncio.subprocess.PIPE)
            _, err = await asyncio.wait_for(second.communicate(), 5)
            self.assertEqual(second.returncode, 75)
            self.assertIn(b'manages its own core', err)
            with self.assertRaises(ConnectionError):
                await Bridge(self.info).connect(wait=False)
            self.assertEqual(await self.ready(app), pid)
            app.terminate()
            await asyncio.to_thread(app.wait, 6)
            await self.until(lambda: not alive(pid))
            self.assertFalse(self.info.exists() or self.connector.exists())

    async def test_force_quit_and_crash_recovery(self):
        app = self.launch()
        old = await self.ready(app)
        app.kill()
        await asyncio.to_thread(app.wait, 5)
        app = self.launch()  # no grace sleep before reopening
        pid = await self.ready(app, old)
        self.assertFalse(alive(old))
        os.kill(pid, signal.SIGKILL)
        await self.until(lambda: not alive(pid))
        # Even with a temporarily empty slot, no external client can win the restart race.
        with self.assertRaises(ConnectionError):
            await Bridge(self.info).connect(wait=False)
        recovered = await self.ready(app, pid)
        await asyncio.sleep(2.5)
        self.assertEqual(await self.ready(app), recovered)

    async def test_settings_reexec_keeps_child(self):
        app = self.launch()
        pid = await self.ready(app)
        b = Bridge(self.info, role='test')
        await b.connect(wait=False)
        try:
            for enabled in (True, False):
                before = self.connector.stat().st_mtime_ns
                result = await b.call('settings.call', method='settings.set',
                                      params={'values': {'front.enabled': enabled}}, timeout=3)
                self.assertEqual(result['result']['effect'], 'core')
                await self.until(lambda: self.connector.exists() and self.connector.stat().st_mtime_ns > before)
                self.assertEqual(await self.ready(app), pid)
                status = await b.call('settings.call', method='core.status', timeout=2)
                self.assertEqual(status['result']['front']['enabled'], enabled)
        finally:
            await b.close()

    async def test_backend_protocol_switch(self):
        # Real app + bundled core + ephemeral loopback. Never use the owner's profile.
        requests = []

        async def serve(reader, writer):
            try:
                head = (await reader.readuntil(b'\r\n\r\n')).decode()
                headers = dict(line.lower().split(': ', 1) for line in head.splitlines()[1:] if ': ' in line)
                payload = json.loads(await reader.readexactly(int(headers['content-length'])))
                requests.append((head.split()[1], headers, payload))
                if head.startswith('POST /v1/responses '):
                    data = {'output':[{'type':'message', 'content':[{'type':'output_text', 'text':'ok'}]}]}
                elif head.startswith('POST /v1/messages '):
                    data = {'id':'test', 'type':'message', 'role':'assistant', 'model':'fixture',
                            'content':[{'type':'text', 'text':'ok'}], 'stop_reason':'end_turn',
                            'usage':{'input_tokens':1, 'output_tokens':1}}
                else:
                    data = {'choices':[{'message':{'content':'ok'}}]}
                raw = json.dumps(data).encode()
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n'
                             + f'Content-Length: {len(raw)}\r\n\r\n'.encode() + raw)
                await writer.drain()
            finally:
                writer.close()

        app = self.launch()
        pid = await self.ready(app)
        bridge = Bridge(self.info, role='test')
        await bridge.connect(wait=False)
        try:
            async with await asyncio.start_server(serve, '127.0.0.1', 0) as server:
                url = f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1'
                values = {'brain.model':'fixture', 'brain.api_key':'fixture-only', 'brain.base_url':url}
                for protocol, path in [('openai', '/v1/chat/completions'), ('responses', '/v1/responses'),
                                       ('anthropic', '/v1/messages')]:
                    result = await bridge.call('settings.call', method='settings.set', timeout=4,
                                               params={'values': {**values, 'brain.protocol':protocol}})
                    self.assertEqual(result['result']['effect'], 'hot')
                    status = (await bridge.call('settings.call', method='core.status', timeout=3))['result']
                    self.assertEqual((status['runtime']['pid'], status['brain']['protocol']), (pid, protocol))
                    trial = await bridge.call('settings.call', method='settings.test', params={'target':'brain'}, timeout=8)
                    self.assertTrue(trial['result']['ok'], trial)
                    route, headers, payload = requests[-1]
                    self.assertEqual(route, path)
                    self.assertEqual('x-api-key' in headers, protocol == 'anthropic')
                    self.assertEqual(headers['authorization'], 'bearer fixture-only')
                    self.assertEqual(payload['model'], 'fixture')
                    values = {}  # switch protocol with no other changes
        finally:
            await bridge.close()

    async def test_cua_off_and_back(self):
        app = self.launch()
        pid = await self.ready(app)
        b = Bridge(self.info, role='test')
        await b.connect(wait=False)
        try:
            for mode in ('off', 'explore'):
                before = self.connector.stat().st_mtime_ns
                result = await b.call('settings.call', method='settings.set',
                                      params={'values': {'front.cua_mode': mode}}, timeout=3)
                self.assertEqual(result['result']['effect'], 'core')
                await self.until(lambda: self.connector.exists() and self.connector.stat().st_mtime_ns > before)
                runtime = (await b.call('settings.call', method='core.status', timeout=3))['result']['runtime']
                self.assertEqual((runtime['parent_pid'], runtime['pid']), (app.pid, pid))
                self.assertEqual(runtime['cua_mode'], mode)
                self.assertEqual((runtime['livepilot'], runtime['planner']), (mode == 'explore',) * 2)
        finally:
            await b.close()

    async def test_quit_during_retry_does_not_resurrect_core(self):
        app = self.launch()
        pid = await self.ready(app)
        os.kill(pid, signal.SIGKILL)
        await self.until(lambda: not alive(pid))
        app.terminate()
        await asyncio.to_thread(app.wait, 5)
        await asyncio.sleep(2.2)
        self.assertFalse(self.info.exists() or self.connector.exists())
        with lifecycle.core_lock(self.support):
            self.assertFalse(alive(pid))

    async def test_external_is_exclusive(self):
        app = self.launch(external=True)
        await self.until(self.info.exists)
        self.assertFalse((await self.status())['core_managed'])
        self.assertFalse(self.connector.exists())
        first = Bridge(self.info)
        await first.connect(wait=False)
        try:
            with self.assertRaises(ConnectionError):
                await Bridge(self.info).connect(wait=False)
            self.assertTrue((await first.call('sys.status'))['core_connected'])
        finally:
            await first.close()
        app.terminate()
        await asyncio.to_thread(app.wait, 5)
        self.assertFalse(self.info.exists())


if __name__ == '__main__':
    unittest.main()
