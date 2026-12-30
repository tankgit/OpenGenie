"""Opt-in: configured backend model + temporary headless Chrome, loopback fixture only.

No desktop, microphone or user browser profile. Only fixture screenshots and
accessibility text are sent to the model. The executor refuses all UI mutations.
"""
from __future__ import annotations

import asyncio
import base64
import sys
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from skydive_browser_live import Browser, NoDesktop, serve
from genie_core.config import REPO, load
from genie_core.skydive.livepilot_backend.actions import WAIT_SECONDS
from genie_core.skydive.livepilot_backend.bridge_io import BridgeExecutor
from genie_core.skydive.livepilot_backend.compat import Task
from genie_core.skydive.livepilot_backend.llm import LLMClient
from genie_core.skydive.livepilot_backend.observe import Observation
from genie_core.skydive.livepilot_backend.planner import Planner

PAGE = '''<!doctype html><meta charset=utf-8><title>演示报表</title>
<body style="margin:80px;font:36px sans-serif"><h2>演示报表</h2>
<div id="status" role="status">正在生成报表… 20%</div><progress value="20" max="100"></progress>
<script>
function stage(text,n) {
  document.getElementById('status').textContent=text;
  document.querySelector('progress').value=n;
}
setTimeout(()=>stage('正在生成报表… 70%',70),2200);
setTimeout(()=>stage('报表已生成，共 17 项。',100),7100);
</script>'''.encode()


class PageObserver:
    def __init__(self, browser):
        self.browser = browser
        self.seen = []
        self.start = time.monotonic()

    async def observe(self, force_image=False):
        tree = await self.browser._rpc('Accessibility.getFullAXTree')
        lines = [node['name']['value'] for node in tree['nodes'] if node.get('role', {}).get('value') == 'StaticText']
        text = ' '.join(lines)
        image = base64.b64decode((await self.browser.call('screenshot'))['jpeg_b64'])
        width, height = await self.browser._eval('[innerWidth,innerHeight]')
        self.seen.append(text)
        print(f'{time.monotonic() - self.start:.2f}s AX: {text}, screenshot: {len(image)} bytes')
        return Observation(app_name='Chrome', window_title='演示报表', screen_w=width, screen_h=height,
                           ax_text='AXStaticText ' + text, n_elements=len(lines), screenshot=image,
                           shot_w=width, shot_h=height, image_reason='always', sig=text, ax_sig=text)

    def invalidate(self):
        pass  # never cache a fixture observation


class ReadOnly(BridgeExecutor):
    async def execute(self, a, obs=None, task=None):
        if a.get('op') not in ('wait', 'look', 'done', 'ask'):
            raise AssertionError('Unexpected action blocked')
        return await super().execute(a, obs=obs, task=task)


class Receipts:
    def __init__(self):
        self.waits = []

    def emit(self, event, **params):
        if event == 'action':
            print('action', params['op'], params['ok'], params['exec_ms'])
            if params['op'] == 'wait':
                assert params['ok'] and params['exec_ms'] >= 1000 * WAIT_SECONDS[len(self.waits)] - 10
                self.waits.append(params['exec_ms'])


async def main():
    cfg = load()
    if not cfg.has_llm:
        raise SystemExit('需要已配置的后台模型')
    browser, metrics = Browser(), Receipts()
    llm = LLMClient(cfg.llm_base_url.rstrip('/').removesuffix('/v1'), cfg.llm_api_key, cfg.model, timeout=22)
    try:
        server = await asyncio.start_server(partial(serve, page=PAGE), '127.0.0.1', 0)
        async with server, asyncio.timeout(45):
            await browser.call('open', url=f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}/')
            observer = PageObserver(browser)
            executor = ReadOnly(SimpleNamespace(bridge=NoDesktop()), observer=observer)
            planner = Planner(llm, observer, executor, metrics,
                              cfg=SimpleNamespace(max_turns=6, screenshot='always', idle_observe=False),
                              system_path=REPO / 'prompts/backend_system_livepilot.md')
            result = await planner.run(Task('wait-live', '等这个网页的报表生成好了，告诉我有几项。'))
            assert result.status == 'done' and '17' in result.say
            assert '17' not in observer.seen[0] and '17' in observer.seen[-1] and metrics.waits
            print('Verified 17 items after', len(metrics.waits), 'wait(s).')
    finally:
        await browser.close()
        await llm.close()


if __name__ == '__main__':
    asyncio.run(main())
