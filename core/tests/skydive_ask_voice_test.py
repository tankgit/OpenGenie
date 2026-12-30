"""An actual queued question, not just an O5 prompt, must reach the app."""
from __future__ import annotations

import asyncio
import sys
import base64
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.o5.front import O5Front
from genie_core.o5.client import O5Config, build_init
from genie_core.skydive.question_audio import normalized_speech, synthesize as read_question
from genie_core.skydive.voice import VoiceTurn
from genie_core.skydive.work_memory import Dispatch, Request
from genie_core.tasks import Result, Task


class Bridge:
    def __init__(self, speak=True, locked=False):
        self.fired = []
        self.speak, self.locked = speak, locked

    def on(self, name, handler):
        pass

    def fire(self, event, **payload):
        self.fired.append((event, payload))

    def calls(self, name):
        return [d for event, d in self.fired if event == name]

    async def call(self, name, **data):
        self.fire(name, **data)
        if name == 'sys.senses':
            return {'speak': self.speak}
        if name == 'sys.status':
            return {'locked': self.locked}
        if name == 'voice.play':
            return {'duration': 1.5}
        assert name == 'ui.choices', name
        return {}


async def until(test):
    async with asyncio.timeout(2):
        while not test():
            await asyncio.sleep(.005)


async def scenario(*, speak=True, locked=False, interrupt=False, question='请问点哪边？'):
    bridge = Bridge(speak, locked)
    front = O5Front(O5Config('wss://example.invalid', 'test', voice=Path(__file__)), bridge)
    front.conductor = SimpleNamespace(skydive=object())
    front.client = AsyncMock()
    turn = front._voice_turn = VoiceTurn(front)
    work = Dispatch(Request('点击目标', final=True))
    run = AsyncMock(side_effect=[Result('need_input', say=question), Result('done')])
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def synthesize(cfg, text):
        assert cfg is front.cfg
        assert text and '密码' not in text
        entered.set()
        if interrupt:
            try:
                await asyncio.Future()
            finally:
                cancelled.set()
        return 'AAAB'

    with patch('genie_core.skydive.question_audio.synthesize', side_effect=synthesize):
        job = turn.queue.put(run, 'o5', 'action', work=work)
        job.livepilot_work = work
        turn.watch(job, turn.epoch)
        turn.watch(job, turn.epoch)
        turn.begin(speech=True)  # old VAD epoch; no work-memory row
        await until(lambda: turn.question_id and front.client.send_event.called)
        qid = turn.question_id
        assert turn.queue.waiting_question and turn.silent and not turn.expected
        assert turn.answer_question('同一句里的后续命令') is None
        assert front.client.send_event.await_count == 1
        assert not bridge.calls('ui.choices') if locked else bridge.calls('ui.choices')[0]['id'] == qid
        if interrupt:
            await until(entered.is_set)
            turn.stop()
            await until(cancelled.is_set)
        elif speak and not locked:
            await until(lambda: bridge.calls('voice.play'))
            assert bridge.calls('voice.play') == [dict(approved=True, audio='AAAB', text='')]
            assert bridge.calls('ui.choices')[0]['prompt'] == question
            assert bridge.calls('ui.choices')[0]['items'] == [{'label': '取消任务', 'cancel': True}]
            turn.begin(speech=True)
            resumed = turn.answer_question('右边')
            assert (await resumed).status == 'done' and run.await_count == 2
            assert work.hints == ['用户回答后台问题：右边'] and not turn.queue.waiting_question
        else:
            turn.stop()
        await asyncio.sleep(.03)
        assert bridge.calls('ui.choices_clear') == [{'id': qid}]
        assert len(bridge.calls('voice.play')) == int(speak and not locked and not interrupt)
        assert not turn.question_id
        assert not bridge.calls('voice.text')
        assert entered.is_set() == (speak and not locked)


async def configured_reader():
    voice = Path(__file__).resolve().parents[2] / 'assets/voices/zh-female-bright.wav'
    cfg = O5Config('wss://example.invalid', 'test', mode='audio', voice=voice, protocol_version='5')
    question = '已等了 30 秒，继续吗？'
    audio = b'\0\0\0?' * 12000
    release = asyncio.Event()

    class Reader:
        unit_sec = 1
        voice_check = 'ok'
        closed = 0
        said = '已等了三十秒，继续吗？'
        chunk = audio

        def __init__(self, copy):
            self.cfg = copy

        async def open(self, prompt, tools, **kw):
            assert self.cfg is not cfg and self.cfg.ref_audio == cfg.voice and not tools
            payload = build_init(self.cfg, prompt, tools, question_only=kw['question_only'])
            assert payload['generate_audio'] and payload['input_mode'] == 'audio'
            assert base64.b64decode(payload['tts_prompt_audio']['data']) == voice.read_bytes()

        async def send_event(self, text):
            assert text == '[待确认] ' + question

        async def send_unit(self, pcm):
            assert pcm == bytes(64000)

        async def events(self):
            yield {'type': 'response.spoken.delta', 'steps': [{'kind': 'text', 'text': self.said}], '_audio': self.chunk}
            yield {'type': 'response.spoken.end', 'reason': 'slot_eos'}
            yield {'type': 'response.unit.committed'}
            yield {'type': 'response.spoken.delta', '_audio': self.chunk}
            yield {'type': 'response.spoken.end', 'reason': 'turn_eos', 'full_text': self.said}

        async def close(self):
            await release.wait()
            Reader.closed += 1

    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'), \
            patch('genie_core.skydive.question_audio.O5Client', Reader):
        main = build_init(cfg, 'live front', [])
        assert main['generate_audio'] and main['input_mode'] == 'audio'
        assert base64.b64decode(main['tts_prompt_audio']['data']) == voice.read_bytes()
        with patch.dict(os.environ, SKYDIVE_SPEECH_STATE='0'):
            silent = build_init(cfg, 'silent front', [])
            assert not silent['generate_audio'] and 'tts_prompt_audio' not in silent
        assert base64.b64decode(await asyncio.wait_for(read_question(cfg, question), 1)) == audio * 2
        assert Reader.closed == 0
        release.set()
        await until(lambda: Reader.closed == 1)
        Reader.chunk = audio[:9600]
        assert not await read_question(cfg, question)
        Reader.chunk = audio
        Reader.said = '已等了十三秒，继续吗？'
        assert not await read_question(cfg, question)
        Reader.said = '好呀。'
        assert not await read_question(cfg, question)
        Reader.said = question
        Reader.voice_check = 'replaced'
        assert not await read_question(cfg, question)
        assert Reader.closed == 5 and cfg.ref_audio is None
        assert normalized_speech('十六秒') == normalized_speech('16 秒')
        assert normalized_speech('三点一秒') != normalized_speech('三十一秒')


async def brain_question():
    """The fallback Brain's ask_user shares the reader, not LivePilot queue state."""
    bridge = Bridge()
    front = O5Front(O5Config('wss://example.invalid', 'test', voice=Path(__file__)), bridge)
    front.conductor = SimpleNamespace(skydive=object())
    front.client = AsyncMock()
    task = Task('fallback', '查看报告')
    answer = task.begin_question()
    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'), \
            patch('genie_core.skydive.question_audio.synthesize', return_value='AAAB') as read:
        await front.ask(task, '选哪个报告？')
        await until(lambda: bridge.calls('voice.play'))
        read.assert_awaited_once_with(front.cfg, '选哪个报告？')
        turn = front._voice_turn
        assert turn.silent and not turn.question_id and not bridge.calls('ui.choices')
        task.answer('右边')
        await until(lambda: not turn.question_playback)
        assert (await answer) == '右边' and not turn.question_audio


async def stale_reader():
    for change in ('choice', 'voice', 'mute', 'lock'):
        bridge = Bridge()
        front = O5Front(O5Config('wss://example.invalid', 'test', voice=Path(__file__)), bridge)
        front.conductor = SimpleNamespace(skydive=object())
        front.client = AsyncMock()
        turn = front._turn()
        work = Dispatch(Request('移动窗口', final=True))
        question = Result('need_input', say='放哪边？', question_options=('左边', '右边'))
        run = AsyncMock(side_effect=[question, Result('done')])
        ready, release = asyncio.Event(), asyncio.Event()

        async def slow_reader(*args):
            ready.set()
            await release.wait()
            return 'AAAB'

        with patch('genie_core.skydive.question_audio.synthesize', side_effect=slow_reader):
            job = turn.queue.put(run, 'o5', 'action', work=work)
            await front.ask_livepilot(turn, await job)
            await until(ready.is_set)
            reader = turn.question_playback
            assert bridge.calls('ui.choices') and not bridge.calls('voice.play')
            if change == 'choice':
                resumed = turn.choose_question(turn.question_id, 1)
                assert (await resumed).status == 'done' and work.hints == ['用户回答后台问题：右边']
            elif change == 'voice':
                front.cfg = O5Config('wss://example.invalid', 'test', voice=Path(__file__))
            elif change == 'mute':
                bridge.speak = False
            else:
                bridge.locked = True
            release.set()
            await until(reader.done)
            assert not bridge.calls('voice.play') and not turn.question_playback
            assert turn.queue.waiting_question == (change != 'choice')
            turn.stop()
            await asyncio.sleep(0)


async def main():
    await configured_reader()
    await brain_question()
    await stale_reader()
    await scenario()
    await scenario(speak=False, question='')
    await scenario(locked=True)
    await scenario(interrupt=True)
    print('queued question, audio, cancellation, mute and lock checks passed')


if __name__ == '__main__':
    asyncio.run(main())
