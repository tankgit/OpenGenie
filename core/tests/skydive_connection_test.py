"""Reproduce a stale HTTP client, with synthetic data and no external traffic or real desktop."""
import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from httpx import AsyncClient
from anthropic import APIConnectionError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core.asr import ASR
from genie_core.brain import BrainLLM
from genie_core.config import Config
from genie_core.skydive.livepilot_backend.llm import LLMClient, TurnResult
from genie_core.skydive.livepilot_backend.observe import Observation
from genie_core.skydive.livepilot_backend.compat import TaskResult
from genie_core.skydive.work_memory import current, Dispatch, Request
from skydive_work_memory_test import Session


async def unavailable(request):
    raise httpx.ConnectError('All connection attempts failed', request=request)


async def available(request):
    if request.url.path.endswith('transcriptions'):
        return httpx.Response(200, json={'code': 0, 'data': {'text': '打开访达'}})
    if not json.loads(request.content)['stream']:
        return httpx.Response(200, json={'usage': {}})
    events = [dict(type='content_block_start', index=0, content_block=dict(type='tool_use', name='act')),
              dict(type='content_block_delta', index=0, delta=dict(type='input_json_delta', partial_json='{"op":"done"}')),
              dict(type='content_block_stop', index=0)]
    return httpx.Response(200, text=''.join('data: ' + json.dumps(event) + '\n\n' for event in events))


def client(handler):
    return AsyncClient(transport=httpx.MockTransport(handler))


async def recovery():
    s = Session()
    engine = s.engine
    engine.planner.observer.observe = AsyncMock(return_value=Observation())
    engine.llm.base_url, engine.llm.api_key, engine.llm.model = 'https://fixture.invalid', 'fixture', 'fixture'
    first, fresh = client(unavailable), client(available)
    with patch('httpx.AsyncClient', side_effect=[first, fresh]) as factory:
        result = await engine.run('查看屏幕')
        assert result.status == 'done' and result.meta['turns'] == 2 and not s.bridge.calls
        assert first.is_closed and not fresh.is_closed and factory.call_count == 2
    await s.close()
    assert fresh.is_closed
    for enabled in [False, True]:
        asr_old, asr_new = client(unavailable), client(available)
        with patch.dict(os.environ, GENIE_SKYDIVE='1,planner' if enabled else 'off'), \
                patch('httpx.AsyncClient', side_effect=[asr_old, asr_new]) as factory:
            asr = ASR('https://fixture.invalid', 'fixture')
            assert await asr.transcribe(bytes(3200)) == ('打开访达' if enabled else '')
            assert factory.call_count == (2 if enabled else 1) and asr_old.is_closed == enabled
            await asr.close()
        await asr_new.aclose()
    old, new = Mock(), Mock()
    old.close = AsyncMock()
    old.messages.create = AsyncMock(side_effect=APIConnectionError(request=httpx.Request('POST','https://fixture.invalid')))
    new.messages.create = AsyncMock(return_value=Mock(content=[Mock(text='ok')]))
    with patch('genie_core.brain.llm.AsyncAnthropic', side_effect=[old, new]):
        brain = BrainLLM(Config(llm_base_url='https://fixture.invalid', llm_api_key='fixture', model='fixture'))
        await brain._cache_warm_once(lambda: 'sys', lambda: [])
        assert await brain.ping() == 'ok'
        old.close.assert_awaited_once()


async def concurrent_prewarm():
    # The prewarm can fail while another stream is still using the same pool.
    entered, release = asyncio.Event(), asyncio.Event()
    async def handler(request):
        if not json.loads(request.content)['stream']:
            return await unavailable(request)
        entered.set()
        await release.wait()
        return await available(request)

    old, new = client(handler), client(available)
    with patch('httpx.AsyncClient', side_effect=[old, new]):
        llm = LLMClient('https://fixture.invalid', 'fixture', 'fixture')
        stream = asyncio.create_task(llm.stream_turn('sys', [], []))
        await asyncio.wait_for(entered.wait(), 1)
        assert not (await llm.prewarm('sys', []))['ok'] and not old.is_closed
        assert (await llm.prewarm('sys', []))['ok']
        release.set()
        assert (await stream).blocks[0]['input']['op'] == 'done' and old.is_closed
        assert not new.is_closed
        await llm.close()


async def interrupted_stream():
    # A broken stream after a complete tool call must not repeat the request
    # without first observing the action's effects.
    s = Session()
    engine = s.engine
    observer = engine.planner.observer.observe = AsyncMock(return_value=Observation())
    async def turn(system, tools, messages, on_block):
        second = engine.llm.stream_turn.await_count > 1
        if second:
            assert observer.await_count >= 2
        block = dict(input=dict(op='done' if second else 'open', app='Finder'), t_done=1)
        on_block(block)
        return TurnResult(blocks=[block], error='ReadError: stream ended')
    engine.llm.stream_turn = AsyncMock(side_effect=turn)
    engine.executor.execute = AsyncMock(side_effect=lambda a, **kw: dict(ok=True, op=a['op'], ms=1))
    result = await engine.run('打开 Finder')
    assert result.status == 'done' and engine.llm.stream_turn.await_count == 2
    assert [c.args[0]['op'] for c in engine.executor.execute.await_args_list] == ['open', 'done']
    assert not s.bridge.calls
    await s.close()


async def offline_open():
    s = Session()
    engine = s.engine
    engine.planner.observer.observe = AsyncMock(return_value=Observation())
    calls = []
    locked = False
    async def bridge(method, **kw):
        if method == 'sys.status':
            return dict(hands=True, locked=locked)
        if method == 'act.open':
            calls.append(kw)
            return dict(ok=True, pid=3, bundle='demo.app')
        if method == 'see.frontmost':
            return dict(pid=3, bundle='demo.app', window=dict(win=10))
        raise AssertionError(method)
    s.bridge.call = bridge
    engine.llm.base_url, engine.llm.api_key, engine.llm.model = 'https://fixture.invalid', 'fixture', 'fixture'
    with patch('httpx.AsyncClient', side_effect=lambda **_: client(unavailable)) as factory:
        await s.submit('voice1', '打开 Finder')
        await s.wait()
        assert factory.call_count == 3 and s.records()[-1]['state'] == 'done'
        assert calls == [dict(app='Finder', skydive_exact=True)]
        assert not any(m in ('ui.say', 'voice.play') for m, _ in s.bridge.out)
        engine.planner.max_turns = 1
        for text in ('打开访达然后进入下载目录', '打开 Finder.pdf', '在后台打开 Chrome', '打开浏览器',
                     '打开 https://example.com', '输入打开访达', '不要打开访达', '打开访达是什么意思？', '向下滚动'):
            r = await engine.run(text)
            assert r.status == 'failed' and '后台模型连接失败' in r.say and len(calls) == 1, text
        locked = True
        assert (await engine.run('打开 Finder')).status == 'failed'
        locked = False
        engine.lane.dry_run = True
        assert (await engine.run('打开 Finder')).status == 'failed'
        engine.lane.dry_run = False
        with patch('genie_core.settings.get', return_value=True):
            assert (await engine.run('打开 Finder')).status == 'failed'
        assert (await engine.run('打开 Finder', hints=['先等一下'])).status == 'failed'
        assert len(calls) == 1
        token = current.set(Dispatch(Request('在后台打开 Chrome', final=True)))
        try:
            assert (await engine.run('打开 Chrome')).status == 'failed'
        finally:
            current.reset(token)
        assert len(calls) == 1
        assert (await engine.run('打开 Chrome 浏览器')).status == 'done'
        assert calls[1:] == [dict(app='Google Chrome', skydive_exact=True)]
    async def after_action(task):
        task.actions = 1
        return TaskResult('failed', detail='model_connection_failed')
    with patch.object(engine.planner, 'run', after_action):
        assert (await engine.run('打开访达')).status == 'failed' and len(calls) == 2
    engine.llm.stream_turn = AsyncMock(return_value=TurnResult(error='HTTP 401', http_status=401))
    assert (await engine.run('打开 Finder')).status == 'failed' and len(calls) == 2
    await s.close()


async def main():
    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'), \
            patch('genie_core.settings.cua_mode', return_value='explore'), \
            patch('genie_core.settings.get', side_effect=lambda k: k == 'behavior.act_directly'):
        await recovery()
        await concurrent_prewarm()
        await interrupted_stream()
        await offline_open()
    print('Stale model/ASR clients, overlapping requests, verified offline launch and fallback guards passed')


if __name__ == '__main__':
    asyncio.run(main())
