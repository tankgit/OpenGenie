"""Opt-in: use the current Genie's real session, never start a second core.

Use a trusted WAV asking only what two large characters are visible. voice.inject
is real input: it cannot be recalled once sent. afplay is optional monitoring.
"""

import argparse
import asyncio
import os
import random
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from genie_core.bridge import Bridge
from genie_core.config import Config
from genie_core.skydive.addendum import skydive_on

LOG = Path.home() / 'Library/Logs/OpenGenie/core.log'
BUSY = re.compile(r'genie.o5front: (?:user: |genie: |delegate_task |skydive first voice.play:)|genie.brain:')
SESSION = re.compile(r'genie.o5front: (?:duplex front live:|O5 session (?:ended|crashed)|front: restarting|front: 听 off)')


async def probe(panel, wav, monitor):
    bridge = Bridge(Config().bridge_file, role='test')
    await bridge.connect(wait=False)
    children = []
    word = random.choice('青山 星海 晴天 飞雪 白云 流星 月光 秋风 银杏 花园 晚霞 春雨'.split())

    async def ready():
        s = await bridge.call('sys.status')
        return (not s.get('locked', True) and s.get('idle', 0) > 10
                and all(s.get(k) for k in ('screen', 'voice', 'hearing')))

    try:
        with LOG.open(errors='replace') as log:
            # The mic can still be active during reconnects. Only test a stable omni session.
            live = False
            for line in log:
                if SESSION.search(line):
                    live = 'duplex front live: mode=omni' in line
            if not live:
                raise SystemExit('No live omni session. No audio sent.')

            def interrupted():
                lines = log.read()
                return SESSION.search(lines) or BUSY.search(lines) or LOG.stat().st_ino != os.fstat(log.fileno()).st_ino

            await asyncio.sleep(7)
            if not await ready() or interrupted():
                raise SystemExit('Busy or not listening. No audio sent.')
            pid = (await bridge.call('see.frontmost')).get('pid')
            win = await asyncio.create_subprocess_exec(panel, word, stdout=asyncio.subprocess.PIPE)
            children.append(win)
            if await asyncio.wait_for(win.stdout.readline(), 3) != b'ready\n':
                raise SystemExit('Panel unavailable.')
            await asyncio.sleep(2.25)
            if (not await ready() or not pid or pid != (await bridge.call('see.frontmost')).get('pid')
                    or interrupted() or win.returncode is not None):
                raise SystemExit('Takeover. No audio sent.')
            start = time.monotonic()
            duration = (await bridge.call('voice.inject', path=str(wav)))['duration']
            if monitor:
                children.append(await asyncio.create_subprocess_exec('afplay', wav))
            print(f'Injected {duration:.3f}s. Times relative to nominal WAV end.', flush=True)
            heard = delegated = answered = False
            while time.monotonic() - start < 33:
                await asyncio.sleep(.1)
                if win.returncode is not None:
                    raise SystemExit('Panel gone. Measurement invalid.')
                for line in log.readlines():
                    if SESSION.search(line):
                        raise SystemExit('Voice session changed. Measurement invalid.')
                    if 'genie.o5front: ' not in line:
                        continue
                    at = f'{time.monotonic() - start - duration:+.2f}s'
                    if 'genie.o5front: user: ' in line:
                        if not re.search('屏幕|中间|最大|两个字', line):
                            raise SystemExit('Unrelated speech. Measurement invalid.')
                        heard = True
                        print(at, 'ASR matched')
                    elif 'genie.o5front: delegate_task ' in line:
                        delegated = True
                        print(at, 'delegate')
                    elif 'genie.o5front: skydive first voice.play:' in line:
                        print(at, 'first PCM dispatched')
                    elif 'genie.o5front: O5 is falling behind' in line:
                        print(at, 'drop warning')
                    elif 'genie.o5front: genie: ' in line and word in line:
                        answered = True
                        print(at, 'spoken.end matched')
                if heard and answered:
                    if delegated:
                        raise SystemExit('Answer matched but was delegated.')
                    print('Direct answer matched.')
                    return
            raise SystemExit('Timed out without a matching question and answer.')
    finally:
        for child in children:
            if child.returncode is None:
                child.terminate()
            await child.wait()
        await bridge.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('wav', type=Path)
    parser.add_argument('--monitor', action='store_true')
    args = parser.parse_args()
    if not skydive_on() or os.getenv('SKYDIVE_LIVE') != '1':
        raise SystemExit('Requires GENIE_SKYDIVE=1 and SKYDIVE_LIVE=1.')
    wav = args.wav.resolve(strict=True)
    if not wav.is_file() or wav.suffix.lower() != '.wav' or wav.stat().st_size > 2_000_000:
        raise SystemExit('Use a short, trusted WAV.')
    with tempfile.TemporaryDirectory() as td:
        panel = Path(td) / 'visual'
        subprocess.run(['swiftc', HERE / 'skydive_native/visual.swift', '-o', panel], check=True)
        asyncio.run(probe(panel, wav, args.monitor))
