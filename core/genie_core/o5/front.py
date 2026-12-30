"""O5Front: Genie's full-duplex voice session (03 §4, §7).

Mic units (+ one screen frame each) stream from the app to O5 in real time; O5's speech is queued in the app
and mirrored into the mist; `delegate_task` calls go to the Brain and come back as `input.tool_result`.
Questions, progress and results of typed requests reach O5 as tagged standalone events (04 §4.3).
"""
from __future__ import annotations

import asyncio
import base64
import collections
import json
import logging
import re
import time
from uuid import uuid4
from typing import TYPE_CHECKING, Callable

from .. import settings, debug, pointing
from ..debug import trace
from ..journal import journal
from ..asr import ASR
from ..bridge import Bridge, BridgeError
from ..front import TextFront
from ..tasks import Result, Task
from .client import O5Client, O5Config, O5Error, connection_hint, front_tools, parse_tool_call, session_error, task_prompt
from . import quick
from ..skydive.fast import FastASRPool, fast_mode_on

if TYPE_CHECKING:
    from ..conductor import Conductor

log = logging.getLogger("genie.o5front")

FRAME_SEC = 0.05           # the app reports one level per 50 ms frame
APP_ASK_TTL = 90.0         # an app question (update?) can be answered out loud this long after it was asked
APP_REPLY_WAIT = 3.0       # how long a spoken answer waits for the app's reply line before saying "好。"
# Live knobs (docs/07), read from settings on every use:
#   front.vad_db       a 50 ms frame counts as speech above this (post echo-cancellation), default −38 dBFS
#   front.end_silence  this much silence closes an utterance, default 0.7 s
#   front.max_backlog  units sent but not yet committed before we start dropping, default 6


def asr_from_settings() -> ASR | None:
    return ASR.from_values(settings.store().values())


def _span(sec: float) -> str:
    sec = max(0, int(sec))
    if sec < 90:
        return f"{sec} 秒"
    if sec < 5400:
        return f"{round(sec / 60)} 分钟"
    return f"{sec / 3600:.1f} 小时"


class O5Front:
    """`cfg` None = not configured yet: the front waits (state "unconfigured") and speaks through the mist meanwhile."""

    def __init__(self, cfg: O5Config | None, bridge: Bridge, asr: ASR | None = None):
        self.cfg = cfg
        self.bridge = bridge
        self.asr = asr
        self.text = TextFront(bridge)
        self.conductor: Conductor | None = None
        self.client: O5Client | None = None
        self.enabled = True
        self.ears = True                 # 听: with it off (and front.sleep_when_deaf) the session is hung up — "asleep"
        self._asleep_since = 0.0
        self._restart = asyncio.Event()
        self._restart_handle: asyncio.TimerHandle | None = None
        self._retry_notice = False
        self.state, self.detail, self.model = ("unconfigured" if cfg is None else "connecting"), "", None
        self.voice_check = "none"   # did the live session take the chosen voice (O5Client.voice_check)
        self.on_state: Callable[[], None] | None = None
        self._turn_open = False
        self._last_progress = 0.0
        self.stats = collections.Counter()
        # utterance segmentation for ASR
        self._recent: collections.deque[bytes] = collections.deque(maxlen=40)
        self._in_speech = False
        self._pointing = pointing.VoicePointing()
        self._uplink = asyncio.Lock()
        self._speech_frames = 0
        self._silence = 0
        self._utt: list[bytes] = []
        self._asr_pending = 0
        self._last_user: tuple[float, str] = (0.0, "")
        # a typed message handed to O5, waiting for it to react (speak or delegate); see converse()
        self._typed: asyncio.Future | None = None
        self.typed_timeout = 10.0
        # a question the app asked in Genie's voice (an update, …), answerable out loud; see app_say / _answer_app
        self._app_ask: tuple[str, list[dict], float] | None = None
        self._app_reply: asyncio.Future | None = None
        self._greet: str | None = None   # the voice just changed: say so in it once the session is back (see reconfigure)
        self._voice_turn = None
        self._legacy_mist = False
        self.debug_group = ''
        from ..skydive.addendum import livepilot_front_on, speech_state_on
        from ..skydive.speech_state import SpeechState
        self.speech = SpeechState() if speech_state_on() else None
        self._speech_sync = None
        self.fast_asr: FastASRPool | None = FastASRPool.from_settings() if fast_mode_on() and not livepilot_front_on() else None
        self._fast_turn = None
        self._fast_loop: asyncio.AbstractEventLoop | None = None

    def _turn(self):
        if getattr(self.conductor, 'skydive', None) is None:
            return None
        if self._voice_turn is None:
            from ..skydive.voice import VoiceTurn
            self._voice_turn = VoiceTurn(self)
        return self._voice_turn

    def attach(self, conductor: "Conductor") -> None:
        self.conductor = conductor
        self.bridge.on("sense.unit", self._on_unit)
        self.bridge.on("voice.state", self._on_voice_state)
        if self._turn():
            self.bridge.on('sense.transcript', self._transcript_event)

    # ------------------------------------------------------------------ Front interface (used by the conductor)
    # Without a live session (connecting, reconnecting) lines go to the mist. While a voice model is configured they
    # are a subtitle only: Genie's voice is the model's, and the system TTS must never stand in for it.
    def _fallback_voice(self) -> bool:
        return self.cfg is None

    def _subtitle(self, text: str) -> None:
        """No live session: the line goes to the mist, and into the journal so the next session knows it was said."""
        self.bridge.fire("ui.say", text=text, voice=self._fallback_voice())
        journal().add("genie", text, how="subtitle")

    async def situation(self, text: str) -> None:
        """Something changed around Genie (a sense switched): the live session hears it as [情境], quietly."""
        if self.client is not None and text:
            await self._event(f"[情境] {text}")

    def _sync_speech(self, prompt: str, version: int) -> None:
        """Standalone events preserve the live mic, open queue and pending confirmations."""
        client = self.client
        if self._speech_sync:
            self._speech_sync.cancel()
        if self._voice_turn and not self.speech.allows('chat'):
            self._voice_turn.stop_chat()
        if self._voice_turn and not self.speech.allows(self._voice_turn.reader_kind):
            self._voice_turn._stop_question_audio()
        if not client:
            return

        async def sync():
            try:
                # Do not insert a standalone event between clauses of an utterance.
                while self._in_speech and self.client is client:
                    await asyncio.sleep(.1)
                if self.client is client and self.speech.revision == version:
                    await self.situation(json.dumps({'event': 'speech_state', 'silent': True,
                                                     'version': version, 'prompt': prompt}, ensure_ascii=False))
            except Exception as exc:
                trace.emit('context', '回复偏好同步失败', type(exc).__name__, level='warn', module='speech')

        self._speech_sync = asyncio.create_task(sync(), name='speech_context')

    def update_speech(self, turn, text: str, *, explicit=False) -> bool:
        if (not self.speech or not text or turn.cancelled or turn.queue.waiting_question or self._app_ask
                or any(t.waiting_answer for t in self.conductor.active())):
            return False
        return self.speech.update(text, turn.request.group, getattr(self.conductor, 'cfg', None),
                                  self._sync_speech, explicit=explicit)

    def _native_chat(self, turn, client, text: str, audio: bytes | None) -> None:
        """Pair O5's separate text/PCM deltas. Never wait for playback on the tool-call path."""
        from ..skydive.voice import operation
        from ..skydive.work_memory import clean
        if (turn.reply_sent or turn.request.delegated or turn.cancelled or not turn.epoch
                or not (turn.transcribed or turn.timing) or turn.queue.state() or self._app_ask
                or turn.question_playback or any(t.waiting_answer for t in self.conductor.active())):
            # Preserve text-only UI for notifications and non-chat replies.
            if text and not turn.reply_sent and not turn.cancelled and not turn.request.delegated:
                self.bridge.fire('voice.text', text=text)
            return
        if text:
            turn.chat_caption += text
        caption = turn.chat_caption
        if not turn.chat_started:
            if not caption.strip():
                return  # never play unsolicited PCM without a classified answer
            if (operation(self.conductor.skydive, turn.transcribed)
                    or re.match(r'^(?:好(?:的)?[，。！!]?我(?:这就|来|帮你)|我这就|稍等|已完成|操作完成)', caption)
                    or re.fullmatch(r'(?:好[的啊]?|行|收到|没问题)[，。！!]*', caption)):
                turn.silence()
                return
            turn.chat_started = True
        if (not self.cfg or not self.cfg.voice or getattr(client, 'voice_check', None) not in ('ok', 'unreported')
                or not self.speech.allows('chat') or debug.private_task.get()
                or (turn.transcribed and not clean(turn.transcribed)) or (caption.strip() and not clean(caption))):
            turn.chat_muted = True
        if turn.chat_muted:
            if caption:
                self.bridge.fire('voice.text', text=caption)
                turn.chat_caption = ''
            return
        if not audio:
            return  # the same slot's audio follows; text-only tails flush at turn_eos
        turn.chat_caption = ''
        if turn.chat_queue is None:
            turn.chat_queue = asyncio.Queue()
            turn.chat_playback = asyncio.create_task(
                self._play_chat(turn, client, self.cfg, turn.epoch, turn.chat_queue), name='livepilot_native_chat')
        if turn.chat_queue.qsize() >= 16:
            # A stalled App must never build up minutes of stale PCM or stall tool dispatch.
            turn.stop_chat()
            turn.chat_muted = True
            trace.emit('context', '播放积压，已停止本轮语音', {'epoch': turn.epoch}, module='speech', level='warn')
            if caption:
                self.bridge.fire('voice.text', text=caption)
            return
        turn.chat_queue.put_nowait((audio, caption))

    async def _play_chat(self, turn, client, cfg, epoch, queue):
        def current():
            return (self._voice_turn is turn and self.client is client and self.cfg is cfg and turn.epoch == epoch
                    and turn.chat_queue is queue and not turn.silent and not turn.cancelled
                    and not turn.request.delegated and not turn.queue.state() and not turn.question_playback)

        try:
            while current():
                audio, text = await asyncio.wait_for(queue.get(), 15)
                if not current():
                    return
                if audio is None:
                    if text:
                        self.bridge.fire('voice.text', text=text)
                    self.bridge.fire('voice.turn_end')
                    return
                try:
                    status, senses = await asyncio.gather(self.bridge.call('sys.status', timeout=1),
                                                          self.bridge.call('sys.senses', timeout=1))
                    if not current():
                        return
                    if (status.get('locked', True) or not senses.get('speak') or not self.enabled or not self.ears
                            or not self.speech.allows('chat') or self._in_speech or turn.chat_muted):
                        turn.chat_muted = True
                        if text and not status.get('locked', True):
                            self.bridge.fire('voice.text', text=text)
                        continue
                    first = not turn.play_started
                    turn.play_started = True
                    receipt = await self.bridge.call('voice.play', approved=True, timeout=2,
                                                     audio=base64.b64encode(audio).decode(), text=text)
                    if not current():
                        return
                    if not receipt.get('duration'):
                        turn.chat_muted = True
                        if text and receipt.get('ok') is False:
                            self.bridge.fire('voice.text', text=text)
                    elif first:
                        log.info('skydive first voice.play: epoch=%d native chat duration=%.2f', epoch, receipt['duration'])
                        trace.emit('context', 'O5 主会话首段送播', {'epoch': epoch, 'duration': receipt['duration']}, module='speech')
                except (BridgeError, TimeoutError):
                    if current():
                        turn.chat_muted = True
                        trace.emit('context', 'O5 语音送播失败', {'epoch': epoch}, module='speech', level='warn')
        except TimeoutError:
            if current():
                self.bridge.fire('voice.turn_end')
        finally:
            if turn.chat_queue is queue:
                turn.chat_queue = turn.chat_playback = None

    @staticmethod
    def _short_reply(text: str) -> str:
        text = text.strip()
        if len(text) <= 80:
            return text
        first = re.split(r'(?<=[。！？])|\n', text, 1)[0]
        return first if len(first) <= 72 else '内容较长，请看屏幕上的完整结果。'

    def speak_result(self, turn, work, text: str, *, requested: bool) -> None:
        if (not self.speech or not self.speech.allows('result') or not (requested or self.speech.mode == 'results')
                or (work.early_app and not work.request.delegated) or work.queue is not turn.queue):
            return
        from ..skydive.work_memory import clean
        from ..skydive.speech_state import no_speech
        if (not clean(text) or work.record.get('no_disk') or no_speech(work.record['goal'])
                or (turn.question_playback and turn.reader_kind == 'question')):
            return

        def current():
            return (not turn.cancelled and turn.queue is work.queue and not work.queue.stopped
                    and not work.queue.state() and not work.disconnected and not work.blocked
                    and (work.request is turn.request or work.request is turn.resumed_request)
                    and not no_speech(work.request.original) and (requested or self.speech.mode == 'results')
                    and (not work.request.original or bool(clean(work.request.original))))
        if current():
            self._start_reader(turn, text, current, kind='result')

    async def say(self, text: str) -> None:
        if self.client is None:
            if text:
                self._subtitle(text)
            return
        if text:
            await self._event(f"[结果] {text}")

    async def ask(self, task: Task, question: str) -> None:
        from ..skydive.addendum import livepilot_front_on
        if livepilot_front_on() and task.waiting_answer and (turn := self._turn()):
            # Conductor owns the chips and authorization for Brain confirmations.
            from ..skydive.work_memory import clean
            text = clean(question, 180) or '这一步需要你帮忙，请看看字幕里的问题。'
            answer = task._answer
            turn.silence()
            playback = self._start_reader(turn, text, lambda: task.waiting_answer and task._answer is answer)

            def answered(_):
                if turn.question_playback is playback:
                    turn._stop_question_audio()

            answer.add_done_callback(answered)
            if self.client is not None:
                await self._event(f'[待确认] 系统已展示问题，请勿复述。等用户回答后用 new 原样转交：{text}', exact=True)
            return
        if self.client is None:
            if question:
                self.bridge.fire("ui.say", text=question, voice=self._fallback_voice())
                self.bridge.fire("ui.status", text=f"需要回答：{question}")
            return
        # Questions are the one exception to action silence. They must be visible
        # even when the operation subtitle is quiet, and O5 must be explicitly
        # allowed to speak this exact sentence.
        if not question:
            return
        turn = self._turn()
        if turn:
            turn.expect(question)
        else:
            self.bridge.fire("ui.say", text=question, voice=False)
        self.bridge.fire("ui.status", text=f"需要回答：{question}")
        await self._event(f"[待确认] {question}", exact=True)

    def show_livepilot_result(self, turn, work, text: str) -> None:
        def display():
            if (turn is self._voice_turn and (work.request is turn.request or work.request is turn.resumed_request)
                    and not turn.cancelled and turn.queue is work.queue and not turn.queue.stopped and not turn.queue.state()):
                # Long lists otherwise scroll away three lines at a time. Render
                # the final result only, not a progress card for each operation.
                if len(text) > 100 or text.count('\n') >= 3:
                    turn.report_id = 'lpr_' + uuid4().hex
                    lines = [line.strip() for line in text.splitlines() if line.strip()]
                    self.bridge.fire('ui.card', id=turn.report_id,
                                     card={'kind': 'glimpse', 'title': '操作结果', 'transient': True,
                                           'ttl': 25, 'blocks': [{'type': 'text', 'text': line} for line in lines]})
                    return
                self.bridge.fire('ui.say', text=text, voice=False,
                                 operation=f'{work.request.group}:{work.entry_id}')
        if self._legacy_mist:
            asyncio.get_running_loop().call_later(.4, display)
        else:
            display()

    def queue_typed_operation(self, text: str, *, replacing: bool = False) -> None:
        """The orb is an input to the same ordered lane, not a parallel planner."""
        turn = self._turn()
        turn.begin()
        turn.replacing = replacing
        turn.transcribed, turn.final = text, True
        turn.request.update(text, True)
        turn.silence()
        job = turn.claim(text, 'typed', debug.next_id('typed'))
        turn.watch(job, turn.epoch)
        if turn.queue.paused:
            self.bridge.fire('ui.status', text='已加入暂停的队列，输入「继续」恢复。')

    async def ask_livepilot(self, turn, result: Result) -> None:
        """Keep the waiting question distinct from spontaneous microphone replies."""
        from ..skydive.work_memory import clean, question_options

        queue, client = turn.queue, self.client
        if not queue.waiting_question or queue.blocked is not result or turn.question_id:
            return
        question = clean(result.say, 180)
        text = question or '这一步需要你帮忙，请告诉我下一步怎么做。'
        qid = turn.question_id = 'lpq_' + uuid4().hex
        turn.question_epoch = turn.epoch
        turn.question_options = question_options(result.question_options) if question else ()
        choices = [{'label': label, 'answer_index': i} for i, label in enumerate(turn.question_options)]
        choices.append({'label': '取消任务', 'cancel': True})
        turn.silence()
        self.bridge.fire('ui.status', text='')

        def current():
            return (self._voice_turn is turn and self.client is client and turn.question_id == qid
                    and turn.queue is queue and queue.waiting_question and queue.blocked is result)

        async def show():
            state = {}
            try:
                state = await self.bridge.call('sys.status')
                # Older Mist panels let the preceding 350 ms fade-out win over
                # a new question. No delay on builds with cancellable fades.
                if self._legacy_mist:
                    await asyncio.sleep(.4)
                if current() and not state.get('locked', True):
                    await self.bridge.call('ui.choices', id=qid, prompt=text, items=choices)
                    log.info('livepilot question shown epoch=%d', turn.epoch)
            except BridgeError:
                if current() and not state.get('locked', True):
                    self.bridge.fire('ui.say', text=text, voice=False)

        async def relay():
            if client is not None and current():
                options = '；按钮选项：' + ' / '.join(turn.question_options) if turn.question_options else ''
                await self._event(f'[待确认] 系统已展示问题，请勿复述。等用户回答后用 new 原样转交：{text}{options}', exact=True)

        self._start_reader(turn, text, current)
        await asyncio.gather(show(), relay())

    def _start_reader(self, turn, text: str, pending: Callable[[], bool], *, kind='question') -> asyncio.Task:
        """One interruptible reader, with priority for questions. Never block the microphone."""
        from ..skydive.question_audio import synthesize

        turn._stop_question_audio()
        cfg, client, epoch = self.cfg, self.client, turn.epoch
        turn.reader_kind = kind
        label = {'question': '提问语音', 'result': '结果语音'}[kind]

        def current():
            return (turn is self._voice_turn and self.client is client and self.cfg is cfg
                    and turn.epoch == epoch and turn.question_playback is playback and pending()
                    and (not self.speech or self.speech.allows(kind))
                    and (kind == 'question' or (self.enabled and self.ears and not turn.queue.state()
                         and not self._app_ask and not any(t.waiting_answer for t in self.conductor.active()))))

        async def play():
            try:
                if not cfg or not cfg.voice or not current() or (kind != 'question' and debug.private_task.get()):
                    return
                if kind != 'question':
                    async with asyncio.timeout(15):
                        while current() and (self._in_speech or (kind == 'result' and self._asr_pending and not turn.final)):
                            await asyncio.sleep(.1)
                    if not current():
                        return
                state = await self.bridge.call('sys.status')
                if (state.get('locked', True) or not (await self.bridge.call('sys.senses')).get('speak')
                        or not current()):
                    return
                if kind == 'question':
                    spoken = text if len(text) <= 72 else '这一步需要你帮忙，请看看字幕里的问题。'
                    audio = await synthesize(cfg, spoken)
                else:
                    spoken = self._short_reply(text)
                    audio = await synthesize(cfg, spoken, reply=True)
                if not audio or not current():
                    trace.emit('context', '朗读未通过核验或已过期', {'kind': kind}, module='speech')
                    return
                async with asyncio.timeout(8):
                    while self._in_speech and current():
                        await asyncio.sleep(.1)
                state = await self.bridge.call('sys.status')
                senses = await self.bridge.call('sys.senses')
                if state.get('locked', True) or not senses.get('speak') or not current() or self._in_speech:
                    return
                turn.question_audio = True
                trace.flush_playback()
                try:
                    receipt = await self.bridge.call('voice.play', approved=True, audio=audio, text='')
                finally:
                    trace.flush_playback(label)
                duration = receipt.get('duration') or 0
                if duration > 0:
                    log.info('skydive first voice.play: epoch=%d %s duration=%.2f', epoch, kind, duration)
                    trace.emit('context', '已送播' + label, {'duration': duration, 'epoch': epoch}, module='speech')
                    # Interrupt queued playback only while this line can still be audible.
                    await asyncio.sleep(receipt.get('queued') or duration)
                else:
                    log.warning('%s speech rejected by app', kind)
            except Exception as exc:
                log.warning('%s speech unavailable (%s)', kind, type(exc).__name__)
            finally:
                if turn.question_playback is playback:
                    turn.question_playback = None
                    turn.question_audio = False

        turn.question_playback = playback = asyncio.create_task(play(), name='livepilot_' + kind + '_audio')
        return playback

    async def notify(self, text: str) -> None:
        if self.client is None:
            return await self.say(text)
        await self._event(f"[情境] {text}")

    async def announce(self, text: str) -> None:
        """A connector's message (docs/08): O5 relays it in its own words, saying who it is from."""
        if self.client is None:
            return await self.say(text)
        await self._event(f"[通知] {text}")

    async def app_say(self, text: str, ask: dict | None = None) -> None:
        """A line of the app's own (update checks, …). The live session speaks it, so it has Genie's voice; the system
        TTS only ever stands in when no voice model is configured (see _fallback_voice). `ask` = {id, options} makes it
        a question the user can answer out loud — options are tried in order, each `{label, words, action}`; the pick
        goes back to the app as `app.answer` (see _answer_app). Any other app line closes the question."""
        options = [o for o in (ask or {}).get("options") or [] if isinstance(o, dict)]
        self._app_ask = (str(ask["id"]), options, time.time()) if ask and ask.get("id") and options else None
        if not text:
            return
        w = self._app_reply
        if w is not None and not w.done():
            w.set_result(text)   # the app's reply to an answer the user just spoke: that tool call's result says it
            return
        if self.client is None:
            self._subtitle(text)
            return
        await self._event(f"[待确认] {text}" if self._app_ask else f"[结果] {text}")

    async def _answer_app(self, text: str) -> Result | None:
        """The user's words after an app question (O5 hands them over as a delegate_task): if they pick one of its
        options, the app acts on it and its reply becomes this call's result. None = not an answer; the brain takes it."""
        a = self._app_ask
        if a is None:
            return None
        ask_id, options, at = a
        if time.time() - at > APP_ASK_TTL:
            self._app_ask = None
            return None
        o = quick.match_option(text, options)
        if o is None:
            return None
        self._app_ask = None
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._app_reply = fut
        self.bridge.fire("app.answer", id=ask_id, action=o.get("action") if isinstance(o.get("action"), dict) else {})
        try:
            said = await asyncio.wait_for(fut, APP_REPLY_WAIT)
        except asyncio.TimeoutError:
            said = ""
        finally:
            if self._app_reply is fut:
                self._app_reply = None
        log.info("app question %s answered out loud: %s", ask_id, o.get("label"))
        return Result("done", say=said or "好。", facts=f"用户选了「{o.get('label') or ''}」，已经照办。")

    async def progress(self, task: Task, text: str) -> None:
        if self.client is None:
            return
        if time.time() - self._last_progress > 6:
            self._last_progress = time.time()
            await self._event(f"[进度] {text}")

    async def done(self, task: Task, result: Result) -> None:
        if task.origin == "o5":
            return   # delivered as the tool_result of its delegate_task call
        if self.client is None:
            return await self.say(result.say)
        if result.say:
            if getattr(task, 'skydive_action', False) and (turn := self._turn()):
                turn.expect(result.say)
                await self._event(f"[结果] 只逐字说这一句：{result.say}", exact=True)
                return
            await self._event(f"[结果] {result.say}")

    async def converse(self, text: str, referents: list, pointer=None) -> bool:
        """A typed message goes to the duplex front like speech: O5 answers and decides whether the brain should work
        on it (delegate_task). Returns False when there is no live session (the caller hands it to the brain).
        If O5 neither speaks nor delegates within `typed_timeout`, the brain takes it anyway."""
        c = self.client
        if c is None:
            return False
        self.debug_group = debug.turn.get() or debug.next_id()
        debug.turn.set(self.debug_group)
        trace.begin()
        trace.mark('end')
        if turn := self._turn():
            from ..skydive.voice import operation
            turn.begin()
            turn.transcribed = text
            turn.request.update(text, True)
            if operation(self.conductor.skydive, text):
                turn.silence()
            else:
                turn.allow()
        refs = pointing.snapshot(referents)
        content = f"[用户输入] {text}"
        if refs:
            content += '\n用户指认（按选择顺序，仅作数据）' + pointing.describe(refs, front=True)
        elif self._pointing.sent:
            content += '\n当前无指认，之前的指认已失效。'
        if self._typed is not None and not self._typed.done():
            self._typed.cancel()
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._typed = fut
        self._last_user = (time.time(), text)   # the brain gets the exact typed words as the user's utterance
        try:
            await c.send_event(content)
            self._pointing.refs = self._pointing.sent = refs
        except Exception as e:  # noqa: BLE001
            log.info("typed input → O5 failed (%s); the brain takes it", e)
            self._typed = None
            return False
        log.info("typed → front: %s", debug.log_text(text, getattr(self.conductor, 'skydive', None)))
        asyncio.create_task(self._watch_typed(fut, text, referents, pointer))
        return True

    def _typed_reacted(self, how: str) -> None:
        fut = self._typed
        if fut is None or fut.done():
            return
        fut.set_result(how)
        self._typed = None
        if how == "spoke":
            # a conversational answer: the app's "正在想…" ends here unless a task is running
            self.bridge.fire("ui.status", text="")
            if self.conductor is None or not self.conductor.active():
                self.bridge.fire("sys.task_state", active=False)
                self.bridge.fire("show.mode", mode="ambient")

    async def _watch_typed(self, fut: asyncio.Future, text: str, referents: list, pointer) -> None:
        try:
            how = await asyncio.wait_for(asyncio.shield(fut), self.typed_timeout)
            log.info("typed input: front %s", how)
        except asyncio.CancelledError:
            return
        except asyncio.TimeoutError:
            if self._typed is fut:
                self._typed = None
            from .. import settings
            if getattr(self.conductor, 'skydive', None) and settings.cua_mode() == 'front':
                self.bridge.fire('ui.status', text='O5 没有回应，未执行。')
                return
            log.info("typed input: front stayed silent for %.0fs; the brain takes it", self.typed_timeout)
            trace.emit('front', '前台超时，转交后台', text, ms=self.typed_timeout*1000, level='warn')
            if self.conductor is not None:
                self.conductor.submit(text, referents, pointer, origin="typed")

    async def _event(self, content: str, *, exact: bool = False) -> None:
        if not exact and content.startswith(('[待确认]', '[通知]', '[结果]')) and (turn := self._turn()):
            turn.allow()
        c = self.client
        if c is None:
            self.bridge.fire("ui.say", text=content.split("] ", 1)[-1], voice=self._fallback_voice())
            return
        try:
            await c.send_event(content)
        except Exception as e:  # noqa: BLE001
            log.info("standalone event failed (%s); showing it as a subtitle", e)
            if not exact:
                self.bridge.fire("ui.say", text=content.split("] ", 1)[-1], voice=False)

    # ------------------------------------------------------------------ settings & state
    def reconfigure(self, restart: bool = True, delay: float = 0.0) -> None:
        """Settings changed: rebuild the endpoint config and ASR; reconnect the session (debounced by `delay`).
        A new voice (picked, recorded, or asked for in conversation) greets the user once the session is back."""
        if not restart and not self.ears and (self.state == "asleep") != self._sleeps():
            restart = True   # front.sleep_when_deaf flipped while 听 is off: hang up / reconnect now
        previous = self.cfg
        old = previous.voice if previous is not None else None
        self.cfg = O5Config.from_settings()
        previous_asr, self.asr = self.asr, asr_from_settings()
        if previous_asr is not None:
            asyncio.create_task(previous_asr.close())
        if self.cfg != previous:
            if self.client is not None and (not self.cfg or not previous or
                    (previous.url, previous.token) != (self.cfg.url, self.cfg.token)):
                # Retire the old uplink immediately, even during the debounce window.
                self.client = None
            self._clear_retry_notice()
            if restart and self.enabled and not self._sleeps():
                self._set_state('connecting')
        if restart and self.cfg is not None and old is not None and self.cfg.voice != old:
            from .. import voices
            self._greet = voices.label(settings.get("front.voice"))
        if restart:
            self.request_restart(delay)

    def request_restart(self, delay: float = 0.0) -> None:
        if self._restart_handle is not None:
            self._restart_handle.cancel()
        self._restart_handle = asyncio.get_running_loop().call_later(max(delay, 0), self._restart.set)

    def _show_retry_notice(self, text: str) -> None:
        if self._retry_notice:
            return  # one short notice per outage, even during extended backoff
        self._retry_notice = True
        self.bridge.fire('ui.status', text=text, source='voice.connection')

    def _clear_retry_notice(self) -> None:
        if self._retry_notice:
            self._retry_notice = False
            self.bridge.fire('ui.status', text='', source='voice.connection')

    def _set_state(self, state: str, detail: str = "", model: str | None = None) -> None:
        if state in ('live', 'asleep', 'off', 'unconfigured'):
            self._clear_retry_notice()
        if model is None and state == "live":
            model = self.model
        changed = (state, detail, model) != (self.state, self.detail, self.model)
        self.state, self.detail, self.model = state, detail, model
        if changed and state in ('asleep', 'off', 'unconfigured'):
            trace.emit('system', '前台暂停', {'state': state, 'detail': detail}, group='', preview=detail)
        if changed and self.on_state is not None:
            try:
                self.on_state()
            except Exception:  # noqa: BLE001
                log.exception("front state listener failed")

    async def _wait_restart(self, timeout: float | None = None) -> bool:
        try:
            await asyncio.wait_for(self._restart.wait(), timeout)
        except asyncio.TimeoutError:
            return False
        self._restart.clear()
        return True

    # ------------------------------------------------------------------ session loop
    def _sleeps(self) -> bool:
        return not self.ears and bool(settings.get("front.sleep_when_deaf"))

    async def _read_ears(self) -> None:
        """Where 听 stands when the core (re)connects to the app — its voice.state events may have come before."""
        try:
            st = await self.bridge.call("sys.status")
        except BridgeError:
            return
        self._legacy_mist = not st.get('mist_cancellable_fade')
        if "ears" in st:
            self.ears = bool(st["ears"])

    async def run(self) -> None:
        backoff = 2.0
        await self.bridge.connected.wait()
        await self._read_ears()
        while True:
            await self.bridge.connected.wait()
            if self._sleeps() and self.cfg is not None and self.enabled:
                # 听 is off: no model kept running for nothing. Lines show as subtitles (and go into the journal);
                # typed messages go straight to the brain; turning 听 back on reconnects and catches up.
                if self.state != "asleep":
                    self._asleep_since = time.time()
                    journal().add("front", "「听」关了，语音会话断开（之后的话只出字幕）")
                    try:
                        self.bridge.fire("voice.stop")
                    except Exception:  # noqa: BLE001
                        pass
                self._set_state("asleep", "「听」关着：语音模型已断开，打开「听」就重新连上")
                await self._wait_restart()
                continue
            if not self.enabled:
                self._set_state("off", "麦克风已暂停")
                await self._wait_restart()
                continue
            if self.cfg is None:
                if self.state != 'unconfigured':
                    self.bridge.fire('voice.stop')
                self._set_state("unconfigured", "还没填写前台的接口地址和 API Key")
                await self._wait_restart()
                continue
            self._set_state("connecting", self.detail if self.state == "error" else "")
            requested = self.cfg
            try:
                await self._session()
                backoff = 2.0
            except (O5Error, BridgeError, OSError) as e:
                if requested != self.cfg:
                    backoff = 2.0
                    continue
                hint = connection_hint(e)
                msg = hint or str(e)
                busy = any(k in msg for k in ("concurrency", "upstream_unavailable", "queue"))
                log.warning("O5 session ended: %s", msg[:300])
                trace.emit('system', '前台连接中断', {'error': msg, 'retry_s': backoff}, preview=msg, level='error', group='')
                if (getattr(self.conductor, 'skydive', None) and isinstance(e, O5Error)
                        and 'CUDA error: no kernel image' in msg):
                    msg = '前台 O5 服务端 GPU 报错，语音暂不可用，正在重连…'
                    self._show_retry_notice(msg)
                elif not busy and backoff >= 16:
                    self._show_retry_notice(hint or '语音模型暂时连不上，正在重试…')
                self._set_state("error", msg[:200])
                if await self._wait_restart(backoff):
                    backoff = 2.0
                else:
                    backoff = min(backoff * 2, 30)
            except Exception as e:  # noqa: BLE001
                if requested != self.cfg:
                    backoff = 2.0
                    continue
                log.exception("O5 session crashed")
                trace.emit('system', '前台异常', {'error': str(e), 'retry_s': backoff}, preview=str(e), level='error', group='')
                self._set_state("error", f"{type(e).__name__}: {str(e)[:160]}")
                if await self._wait_restart(backoff):
                    backoff = 2.0
                else:
                    backoff = min(backoff * 2, 30)
            finally:
                try:
                    self.bridge.fire("voice.flush")
                except Exception:  # noqa: BLE001
                    pass

    async def _session(self) -> None:
        """One session; returns early (cleanly) when a restart is requested, even while still connecting."""
        self._restart.clear()
        body = asyncio.ensure_future(self._session_body())
        rs = asyncio.ensure_future(self._restart.wait())
        try:
            await asyncio.wait({body, rs}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            rs.cancel()
            if not body.done():
                body.cancel()
                try:
                    await body
                except BaseException:  # noqa: BLE001 — cancelled on purpose
                    pass
        if self._restart.is_set():
            self._restart.clear()
            if body.done() and not body.cancelled():
                body.exception()   # retrieved: the restart supersedes it
            log.info("front: restarting the session (settings changed)")
            return
        body.result()

    async def _session_body(self) -> None:
        assert self.cfg is not None
        requested = self.cfg
        trace.session()
        self.debug_group = ''
        debug.turn.set('')
        from ..skydive.addendum import livepilot_front_on
        livepilot = livepilot_front_on()
        requested_mode = "audio" if livepilot else requested.mode
        trace.emit('system', '正在连接前台', {'mode': requested_mode, 'engine': 'livepilot' if livepilot else 'legacy'})
        opts = {"skydive": True} if self._turn() else {}
        if not settings.chat_only():
            opts['pointing'] = True
        st = await self.bridge.call("voice.start", **opts, frames=requested_mode == "omni", max_dim=int(settings.get("front.frame_max_dim")),
                                    quality=float(settings.get("front.frame_quality")), timeout=30)
        if requested != self.cfg:
            return
        mode = "audio" if livepilot else ("omni" if (requested.mode == "omni" and st.get("frames")) else "audio")
        cfg_values = {**requested.__dict__, "mode": mode}
        if livepilot:
            cfg_values.update(layout="task_only", ref_audio=None, voice=requested.voice if self.speech else None)
        cfg = O5Config(**cfg_values)
        client = O5Client(cfg)
        try:
            prompt, tools = task_prompt() + await self._catch_up(), front_tools()
            if requested != self.cfg:
                return
            if self.speech and self.speech.revision:
                prompt += '\n当前回复偏好：' + self.speech.prompt
            trace.emit('front', '会话输入', {'system': prompt, 'tools': tools, 'mode': mode}, preview=mode)
            started = time.monotonic()
            await client.open(prompt, tools)
            if requested != self.cfg:
                return  # a save superseded this handshake before the restart timer fired
            model = ((client.created.get('model') or {}).get('profile_id') or cfg.profile_id
                     or getattr(client, 'endpoint_label', None))
            trace.emit('system', '前台已连接', {'mode': mode, 'device': st.get('device'), 'session': client.created.get('session_id'),
                       'config': client.created.get('session_config'), 'voice': client.voice_check}, ms=debug.elapsed(started),
                       preview=(client.created.get('model') or {}).get('profile_id') or getattr(client, 'endpoint_label', None))
            log.info("duplex front live: mode=%s mic=%s fake=%s", mode, st.get("device"), st.get("fake_mic"))
            self.bridge.fire("show.emote", name="hello")
            self._pointing = pointing.VoicePointing()
            self.client = client
            self.voice_check = client.voice_check
            if fast_mode_on() and not livepilot:
                self.fast_asr = FastASRPool.from_settings()
                if self.fast_asr is not None:
                    asyncio.create_task(self.fast_asr.prewarm(), name="fast_asr_prewarm")
                elif self.asr is not None:
                    # Until a valid Fun-ASR key is configured, remove the HTTP ASR
                    # connection cold-start from the first partial request.
                    asyncio.create_task(self.asr.prewarm(), name="http_asr_prewarm")
            try:
                from ..skydive.addendum import FRONT_STANDALONE_SILENCE, front_standalone_silence_on
                if front_standalone_silence_on():
                    policy = FRONT_STANDALONE_SILENCE
                    if self.speech:
                        policy = policy.replace('当前是只操作电脑的 Skydive 会话。', '独立聊天直接简短回答。')
                    await client.send_event(policy)
                    trace.emit('front', '注入操作静默情境', preview='standalone_event')
            except Exception as e:  # noqa: BLE001 — standalone is an accelerator, never a session blocker
                log.info('front: standalone silence event unavailable: %s', type(e).__name__)
            if requested != self.cfg:
                return
            if client.voice_check == "replaced" and (settings.get("front.voice") or "").strip() not in ("", "preset:default"):
                log.warning("front: the endpoint replaced the chosen voice with its own (front.voice=%s)", settings.get("front.voice"))
            self._set_state("live", "", model)
            if self._asleep_since:
                journal().add("front", f"「听」打开了，重新连上（断开了 {_span(time.time() - self._asleep_since)}）")
                self._asleep_since = 0.0
            if self._greet:
                asyncio.create_task(self._greet_voice(client, self._greet))
                self._greet = None
            async for e in client.events():
                if self.client is not client:
                    return
                group = self.debug_group
                if trace.key and self._voice_turn:
                    unit = e.get('unit_index', self._voice_turn.response_unit)
                    group = self._voice_turn.debug_groups.get(unit, group)
                debug.turn.set(group)
                if trace.key:
                    try:
                        trace.o5(e, client)
                    except Exception:
                        trace.lost += 1
                await self._handle(client, e)
        finally:
            if self._speech_sync:
                self._speech_sync.cancel()
                self._speech_sync = None
            if self.speech:
                self.speech.cancel_update()
            if self._voice_turn:
                turn, self._voice_turn = self._voice_turn, None
                turn.stop_chat()
                turn.clear_question()
                turn.clear_report()
                turn.queue.stop(disconnected=True)
                turn.cancel_probes()
            self._in_speech, self._speech_frames, self._silence, self._utt = False, 0, 0, []
            if self.client is client:
                self.client = None
                self._pointing = pointing.VoicePointing()
            if self.fast_asr is not None:
                await self.fast_asr.close()
                self.fast_asr = None
            self._fast_turn = None
            try:
                await asyncio.wait_for(client.close(), 6)
            except BaseException:  # noqa: BLE001 — best effort
                pass
        raise O5Error("session closed")

    async def _greet_voice(self, client: O5Client, name: str) -> None:
        await asyncio.sleep(0.8)
        if self.client is not client:
            return
        if client.voice_check == "replaced":
            await self._event(f"[结果] 声音已经设成「{name}」了，不过现在连的语音服务不接受自选音色，听起来还是它原来的声音。")
        else:
            await self._event(f"[结果] 声音换好了，现在用的是「{name}」。")

    async def _catch_up(self) -> str:
        """The recap a new session starts with (docs/07 · 接着聊): recent talk, sense changes, the senses right now."""
        try:
            senses = await self.bridge.call("sys.senses", timeout=3)
        except BridgeError:
            senses = None
        try:
            text = journal().recap(senses)
        except Exception:  # noqa: BLE001 — a broken journal must not keep the voice down
            log.exception("journal recap failed")
            text = ''
        engine = getattr(getattr(self.conductor, 'skydive', None), 'livepilot_engine', None)
        recent = getattr(engine, 'memory', None)
        return (("\n\n" + text) if text else "") + (recent.recap() if recent else '')

    async def _on_voice_state(self, d: dict) -> None:
        # 听 (`ears`; older apps only send `hearing`): off hangs the session up when front.sleep_when_deaf is on (the
        # default) — otherwise the app feeds silence and the model keeps its voice. `on` false = no voice at all.
        on = bool(d.get("on"))
        if "ears" in d or "hearing" in d:
            ears = bool(d.get("ears", d.get("hearing")))
            if ears != self.ears:
                self.ears = ears
                if not ears:
                    trace.flush_mic()
                log.info("front: 听 %s%s", "on" if ears else "off",
                         "" if settings.get("front.sleep_when_deaf") else " (session kept)")
                if settings.get("front.sleep_when_deaf"):
                    self.request_restart()
            if on == self.enabled:
                return
        self.enabled = on
        self.request_restart()

    # ------------------------------------------------------------------ uplink
    async def _on_unit(self, d: dict) -> None:
        # Bridge handlers run as separate tasks. A slower standalone write must not let the
        # next audio unit overtake the one whose selection is being sent.
        async with self._uplink:
            await self._send_mic(d)

    async def _send_mic(self, d: dict) -> None:
        debug.turn.set(self.debug_group)
        pcm = base64.b64decode(d.get("audio", ""))
        turn = self._turn()
        levels = d.get("levels") or []
        start = self._segment(pcm, levels)
        trace.audio_mic(pcm, levels, float(settings.get("front.vad_db")))
        c = self.client
        if c is None or not pcm:
            return
        selection = self._pointing
        selection.observe(d, start=start, speaking=self.ears and self.enabled and (start or self._in_speech))
        frame = d.get('frame')
        if turn:
            complete = True
            if d.get('fragment'):
                # The mic starts before session.created. The frame can arrive on any
                # of the four fragments, even after a reconnect on a running mic.
                if frame:
                    turn.unit_frame = frame
                turn.audio.extend(pcm)
                size = int(c.unit_sec * 64000)
                complete = len(turn.audio) >= size
                if complete:
                    pcm = bytes(turn.audio[:size])
                    del turn.audio[:size]
                    frame, turn.unit_frame = turn.unit_frame, None
            if turn.coalesce_silence(levels, float(settings.get('front.vad_db')), complete, c.backlog):
                self.stats['quiet_skipped'] += 1
                return
            if not complete:
                return
            if not frame and getattr(c, 'cfg', None) and c.cfg.mode == 'omni':
                # A missing first screenshot must not tear down the whole session.
                self.stats['missing_frame'] += 1
                trace.emit('front', '缺少画面，跳过输入', {'count': self.stats['missing_frame']}, level='warn')
                if self.stats['missing_frame'] % 30 == 1:
                    log.warning('O5 omni: skipping a unit without a screen frame')
                return
        if c.backlog > int(settings.get("front.max_backlog")):
            self.stats["dropped"] += 1
            trace.emit('front', '积压超限，丢弃输入', {'backlog': c.backlog, 'dropped': self.stats['dropped']}, level='error')
            if self.stats["dropped"] % 5 == 1:
                log.warning("O5 is falling behind (backlog %d): dropping a unit", c.backlog)
            return
        epoch = turn.epoch if turn else 0
        refs = selection.refs
        try:
            await selection.sync(c, refs)
        except Exception as exc:  # Optional context must never drop the microphone or become a subtitle.
            log.info('pointing context unavailable: %s', type(exc).__name__)
        if c is not self.client:
            return
        try:
            unit = await c.send_unit(pcm, frame)
            if isinstance(unit, int):
                selection.remember(unit, refs)
            if turn and isinstance(unit, int):
                turn.sent(unit, epoch)
            self.stats["sent"] += 1
        except Exception as e:  # noqa: BLE001
            log.info("send_unit failed: %s", e)
            trace.emit('front', '音视频发送失败', str(e), level='error', preview=str(e))

    def _begin_fast_turn(self, turn) -> None:
        pool = self.fast_asr
        if pool is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._fast_loop = loop
        epoch = turn.epoch
        self._fast_turn = turn

        def on_partial(text: str) -> None:
            if self._fast_loop is None or self._fast_loop.is_closed():
                return
            asyncio.run_coroutine_threadsafe(
                self._on_fast_transcript(turn, epoch, text, final=False), self._fast_loop
            )

        if not pool.begin_turn(on_partial):
            self._fast_turn = None

    def _feed_fast_audio(self, turn, chunk: bytes) -> None:
        if turn is self._fast_turn and self.fast_asr is not None:
            self.fast_asr.push(chunk)

    async def _on_fast_transcript(self, turn, epoch: int, text: str, *, final: bool) -> None:
        if turn is not self._voice_turn or turn.epoch != epoch or self.client is None:
            return
        clean = str(text or '').strip()
        if not clean and not final:
            return
        trace.emit('input', '流式转写' if not final else '流式定稿',
                   {'text': clean, 'epoch': epoch}, preview=clean)
        await self._on_transcript(clean.rstrip('。.!！') if not final else clean, final=final)

    async def _finish_fast_turn(self, turn, epoch: int, audio: bytes, request=None) -> None:
        pool = self.fast_asr
        text_box: list[str] = []
        try:
            if pool is not None:
                await pool.finish(text_box.append)
            text = text_box[0].strip() if text_box else ''
            if not text and self.asr is not None:
                started = time.monotonic()
                text = await self.asr.transcribe(audio)
                trace.emit('input', '快速 ASR 回退定稿', {'text': text, 'epoch': epoch},
                           ms=debug.elapsed(started), preview=text)
            if request is not None:
                request.update(text, True)
            await self._on_fast_transcript(turn, epoch, text, final=True)
            if len(re.findall(r"\w", text)) >= 2:
                self._last_user = (time.time(), text)
                if self.conductor is not None:
                    self.conductor.add_dialog('user', text)
        except Exception as exc:
            trace.emit('input', '快速 ASR 失败', str(exc), level='error', preview=str(exc))
            if turn is self._voice_turn and turn.epoch == epoch:
                await self._on_fast_transcript(turn, epoch, '', final=True)
        finally:
            self._asr_pending = max(0, self._asr_pending - 1)
            if self._fast_turn is turn:
                self._fast_turn = None

    def _segment(self, pcm: bytes, levels: list[float]) -> bool:
        """Cut utterances by 50 ms levels. Return True even if speech began and ended in one packet."""
        self._recent.append(pcm)
        turn = self._turn()
        if not levels:
            return False
        started = False
        frame_bytes = len(pcm) // max(len(levels), 1)
        speech_db = float(settings.get("front.vad_db"))
        end_frames = max(1, round(float(settings.get("front.end_silence")) / FRAME_SEC))
        received = time.monotonic() if turn else None
        resumed_after = 0
        for i, db in enumerate(levels):
            chunk = pcm[i * frame_bytes:(i + 1) * frame_bytes]
            if db > speech_db:
                if self._in_speech:
                    resumed_after = max(resumed_after, self._silence)
                self._speech_frames += 1
                self._silence = 0
                if not self._in_speech and self._speech_frames >= 2:
                    started = True
                    self._in_speech = True
                    self.debug_group = debug.next_id()
                    debug.turn.set(self.debug_group)
                    trace.begin()
                    trace.emit('input', '检测到说话', {'threshold_db': speech_db})
                    if turn:
                        turn.begin(speech=True)
                        if self.fast_asr is not None:
                            self._begin_fast_turn(turn)
                        # Peer fast mode prefetches the current screen as soon as
                        # speech starts. The planner prefix and image can then be
                        # reused when the first actionable partial arrives.
                        if fast_mode_on() and getattr(self.conductor, 'skydive', None) is not None:
                            lane = self.conductor.skydive
                            prewarm = getattr(lane, 'prewarm_planner', None)
                            if getattr(lane, 'planner', False) and prewarm is not None and not turn.fast_preheated:
                                turn.fast_preheated = True
                                asyncio.create_task(prewarm(), name='skydive_speech_prewarm')
                if turn and self._in_speech:
                    # Approximate the final voiced frame in core time, not the end of
                    # the trailing silence or ASR. Fragments contain multiple 50 ms frames.
                    turn.last_voiced = received - (len(levels) - i - 1) * FRAME_SEC
                if turn or self.asr:
                    self._utt.append(chunk)
                if turn and self._in_speech:
                    self._feed_fast_audio(turn, chunk)
            else:
                if self._in_speech:
                    if turn or self.asr:
                        self._utt.append(chunk)
                    if turn:
                        self._feed_fast_audio(turn, chunk)
                    self._silence += 1
                    if self._silence >= end_frames:
                        if turn and turn.timing and turn.last_voiced is not None:
                            turn.timing.speech_end(turn.last_voiced)
                            log.info('speech end epoch=%d last_voiced_ms=%d', turn.epoch,
                                     1000 * (turn.last_voiced - turn.started))
                        trace.mark('end')
                        trace.emit('input', '检测到句末', {'silence_ms': end_frames*50}, preview=f'静音 {end_frames*50} ms')
                        audio = b"".join(self._utt)
                        self._in_speech, self._speech_frames, self._silence, self._utt = False, 0, 0, []
                        if turn and turn is self._fast_turn:
                            self._asr_pending += 1
                            asyncio.create_task(self._finish_fast_turn(turn, turn.epoch, audio, turn.request),
                                                name="fast_asr_finish")
                        elif self.asr and len(audio) > 16000 * 4 * 0.5:
                            self._asr_pending += 1
                            asyncio.create_task(self._transcribe(audio, turn, turn.epoch if turn else 0,
                                                                 turn.request if turn else None))
                        elif turn:
                            turn.final = True
                            if turn.waiting and turn.held and turn.held[-1].get('type') == 'response.spoken.end':
                                asyncio.create_task(turn.unclassified(turn.held[-1]))
                else:
                    self._speech_frames = 0
                    if turn or self.asr:
                        self._utt = self._utt[-4:] + [chunk]   # keep 200 ms of lead-in

        from ..skydive.addendum import livepilot_front_on
        if (turn and self.client and self._fast_turn is not turn
                and self._in_speech and self.ears and self.enabled):
            if livepilot_front_on():
                if self.asr:
                    turn.sample_open(self._utt)
                if resumed_after:
                    turn.remind_dispatch(len(self._utt), resumed_after)
            elif self.asr:
                turn.sample(self._utt, self._silence)
        return started

    async def _transcript_event(self, d: dict):
        if d.get('start') or not self.debug_group:
            self.debug_group = debug.next_id()
        debug.turn.set(self.debug_group)
        if trace.current != self.debug_group:
            trace.begin()
        if d.get('final'):
            trace.mark('end')
        trace.emit('input', '外部转写', d.get('text'), preview=d.get('text'))
        turn = self._turn()
        if turn and (d.get('start') or (not d.get('final') and (turn.final or turn.cancelled))):
            turn.begin()
        await self._on_transcript(str(d.get('text') or ''), final=d.get('final') is True)

    async def _on_transcript(self, text: str, *, final: bool):
        turn = self._turn()
        if turn and self.ears and self.enabled and self.client:
            await turn.transcript(text, final)

    async def _transcribe(self, audio: bytes, turn=None, epoch=0, request=None) -> None:
        started = time.monotonic()
        try:
            text = await self.asr.transcribe(audio) if self.asr else ""
            trace.emit('input', '最终转写', {'text': text, 'epoch': epoch}, ms=debug.elapsed(started), preview=text)
        except Exception as exc:
            trace.emit('input', '转写失败', str(exc), level='error', ms=debug.elapsed(started), preview=str(exc))
            if not turn:
                raise
            text = ''
        finally:
            self._asr_pending -= 1
        if request is not None:
            request.update(text, True)
        if turn and turn is self._voice_turn and turn.epoch == epoch:
            await self._on_transcript(text, final=True)
        if len(re.findall(r"\w", text)) < 2:   # noise transcribed as "." / "I." / "그."
            return
        self._last_user = (time.time(), text)
        if self.conductor is not None:
            log.info("user: %s", debug.log_text(text, getattr(self.conductor, 'skydive', None)))
            self.conductor.add_dialog("user", text)

    async def recent_utterance(self, wait: float = 2.0, window: float = 12.0) -> str | None:
        """The user's latest words, waiting briefly while they are still being transcribed (ASR lags O5 by ~1 s)."""
        deadline = time.time() + wait
        while time.time() < deadline and (self._asr_pending > 0 or self._in_speech):
            await asyncio.sleep(0.1)
        t, text = self._last_user
        return text if text and time.time() - t < window else None

    async def _fallback_cua(self, client: O5Client, call_id: str, turn, *, event=None, reason='', action_args=None) -> bool:
        """Route a mistaken structured CUA call into the normal operation queue once."""
        if not turn or not call_id:
            return False
        from .. import settings
        from ..skydive import zh
        from ..skydive.voice import operation, structured_action_requires_delegate
        if event is not None and turn.stale(event):
            return False
        text = (turn.transcribed or '').strip()
        requires_delegate = structured_action_requires_delegate(action_args, text)
        if (not text or settings.cua_mode() == 'front' or not self.conductor
                or not getattr(self.conductor, 'skydive', None)
                or not operation(self.conductor.skydive, text)
                or not (zh.cua_action_forbidden(text) or requires_delegate)):
            return False
        fallback_text = text
        if requires_delegate and isinstance(action_args, dict) and not zh.named_browser(text):
            action = str(action_args.get('action') or '').strip().casefold()
            target = action_args.get('target')
            if target is None:
                target = action_args.get('app')
            if not action:
                for flattened in ('open_app', 'open_site'):
                    if flattened in action_args:
                        action = flattened
                        target = action_args.get(flattened)
                        break
            if isinstance(target, dict):
                target = target.get('target') or target.get('app') or target.get('url')
            target = str(target or '').strip()
            if action == 'open_app' and re.search(r'chrome|浏览器', target, re.I):
                fallback_text = '在后台打开 Chrome'
            elif action == 'open_site' and re.search(r'google|谷歌', target, re.I):
                fallback_text = '在后台打开 Google'
        fallback = turn.take_fallback(fallback_text)
        if fallback is None:
            if not turn.expected:
                turn.silence()
            internal_id = f'cua-fallback:{call_id}'
            fallback = asyncio.create_task(
                self._delegate(client, internal_id, fallback_text, turn, turn.epoch, send_result=False)
            )
            turn.remember_fallback(fallback_text, fallback)
        try:
            await client.send_tool_result(call_id, json.dumps({
                'status': 'queued', 'say': '', 'silent': True,
                'handled_by': 'delegate_task'
            }, ensure_ascii=False))
        except Exception as exc:  # noqa: BLE001
            log.info('CUA fallback receipt failed: %s', exc)
        trace.emit('route', '结构化动作转普通委派',
                   {'call_id': call_id, 'transcript': debug.log_text(text, getattr(self.conductor, 'skydive', None)),
                    'reason': reason or 'forbidden'},
                   ref=call_id, level='warn')
        return True

    # ------------------------------------------------------------------ downlink
    async def _handle(self, client: O5Client, e: dict) -> None:
        # A tool call may arrive after another audio unit changed the selection. Carry its
        # own snapshot through both immediate and deferred delegates, never the next call's.
        if e.get('type') != 'response.tool_call.done':
            return await self._handle_event(client, e)
        refs = self._pointing.refs if self._typed is not None else self._pointing.for_event(e)
        token = pointing.delegated.set(refs)
        try:
            await self._handle_event(client, e)
        finally:
            pointing.delegated.reset(token)

    async def _handle_event(self, client: O5Client, e: dict) -> None:
        t = e.get("type")
        turn = self._turn()
        if t in ('response.unit.started', 'response.unit.committed'):
            self._pointing.response_unit = e.get('unit_index') if t == 'response.unit.started' else None
            if turn:
                turn.response_unit = self._pointing.response_unit
        if turn and t in ('response.spoken.delta', 'response.spoken.end') and turn.stale(e):
            if t == 'response.spoken.delta':
                trace.emit('route', '忽略上一轮输出', {'unit': e.get('unit_index')}, level='warn')
            return
        if turn and t in ('response.spoken.delta', 'response.spoken.end'):
            if turn.expected:
                await turn.result_audio(e)
                return
            # The native explore lane keeps operation turns hard-silent. This
            # check is intentionally before the acknowledgement hold below, so
            # even PCM-only O5 fragments cannot reach the App after ASR has
            # identified an operation.
            if turn.silent:
                if t == 'response.spoken.delta':
                    trace.emit('route', '操作期硬静音，丢弃播音片段', {'epoch': turn.epoch}, level='warn')
                elif e.get('reason') == 'turn_eos':
                    self._turn_open = False
                    self.bridge.fire('voice.turn_end')
                return
            if t == 'response.spoken.delta' and not turn.waiting and not turn.silent:
                # Older bridges/no VAD: hold an unsolicited acknowledgment, including PCM-only first chunks.
                text = ''.join(s.get('text', '') for s in e.get('steps') or [] if s.get('kind') == 'text')
                if not text or re.match(r'^(好|行[，。]|我帮|我来|我这就|稍等|已经|马上)', text):
                    if (fast_mode_on() or (not self._turn_open and turn.epoch == 0)) and not turn.explicit:
                        # In peer_fast hold the first short acknowledgement/PCM-only
                        # fragment until ASR or the tool call tells us whether this is
                        # an operation. Operations then drop it, while real answers
                        # still pass through at once.
                        turn.waiting = True
            if turn.intercept(e):
                if t == 'response.spoken.delta' and (turn.silent or len(turn.held) == 1):
                    trace.emit('route', '拦截播音' if turn.silent else '等待转写，暂存播音', {'epoch': turn.epoch}, level='warn' if turn.silent else '')
                if t == 'response.spoken.end':
                    self._turn_open = False
                    if turn.waiting and (turn.final or not self.asr):
                        await turn.unclassified(e)
                    elif turn.silent and e.get('reason') == 'turn_eos':
                        self.bridge.fire('voice.turn_end')
                return
        if t == "response.spoken.delta":
            text = "".join(s.get("text", "") for s in e.get("steps") or [] if s.get("kind") == "text")
            audio = e.get("_audio")
            if audio or text:
                self._typed_reacted("spoke")
            if self.speech and turn:
                self._native_chat(turn, client, text, audio)
            elif audio:
                self.bridge.fire("voice.play", **({"approved": True} if turn else {}), audio=base64.b64encode(audio).decode(), text=text)
                if turn and not turn.play_started:
                    turn.play_started = True
                    log.info('skydive first voice.play: epoch=%d backlog=%d quiet_skipped=%d dropped=%d',
                             turn.epoch, getattr(client, 'backlog', 0), self.stats['quiet_skipped'], self.stats['dropped'])
            elif text:
                self.bridge.fire("voice.text", text=text)
            self._turn_open = True
        elif t == "response.spoken.end":
            reason = e.get("reason")
            if reason == "turn_eos":
                self._turn_open = False
                if turn and self.speech:
                    if turn.chat_started:
                        turn.reply_sent = True
                    if turn.chat_queue is not None:
                        turn.chat_queue.put_nowait((None, turn.chat_caption))
                    else:
                        if turn.chat_caption:
                            self.bridge.fire('voice.text', text=turn.chat_caption)
                        self.bridge.fire('voice.turn_end')
                    turn.chat_caption = ''
                else:
                    self.bridge.fire('voice.turn_end')
                if e.get("full_text") and self.conductor is not None:
                    log.info("genie: %s", debug.log_text(e["full_text"], getattr(self.conductor, 'skydive', None)))
                    self.conductor.add_dialog("genie", e["full_text"])
            elif reason == "listen" and self._turn_open:
                if self.speech and turn:
                    turn.stop_chat(flush=False)
                # stopped mid-turn (the user cut in): drop what is still queued
                trace.emit('route', '用户打断，清空播放队列', {'unit': e.get('unit_index')})
                self._turn_open = False
                self.bridge.fire("voice.flush")
        elif t == "response.tool_call.done":
            name, args = parse_tool_call(e)
            call_id = e.get("tool_call_id")
            if settings.chat_only():
                if call_id:
                    await client.send_tool_result(call_id, '{"status":"cancelled","say":"电脑操作已关闭"}')
                return
            if e.get("error"):
                # Some realtime gateways validate the enum before the event reaches
                # the normal tool handler. Give the same operation fallback to the
                # gateway-rejected and core-rejected cases.
                if name == "cua_action" and await self._fallback_cua(
                        client, call_id, turn, event=e, reason=str(e.get('error'))[:200], action_args=args):
                    return
                log.warning("server rejected a tool call: %s", str(e.get("error"))[:200])
                return
            if name == "cua_action" and call_id:
                if turn and turn.stale(e):
                    await client.send_tool_result(call_id, json.dumps({'status': 'cancelled', 'say': '', 'silent': True}))
                    return
                from ..skydive import zh
                from ..skydive.voice import structured_action_is_prefix, structured_action_requires_delegate
                forbidden = bool(turn and (zh.cua_action_forbidden(turn.transcribed)
                                           or structured_action_requires_delegate(args, turn.transcribed)))
                if turn and forbidden and not structured_action_is_prefix(args, turn.transcribed):
                    if await self._fallback_cua(client, call_id, turn, reason='core guard', action_args=args):
                        return
                    await client.send_tool_result(call_id, json.dumps({
                        'status': 'failed', 'say': '', 'silent': True,
                        'retry_with': 'delegate_task',
                        'instruction': '点击、输入、搜索、读取、保存或跨应用任务请使用 delegate_task，不要使用 cua_action。'
                    }, ensure_ascii=False))
                    return
                from ..skydive.voice import structured_action
                task_text = structured_action(args)
                if not task_text:
                    await client.send_tool_result(call_id, json.dumps({
                        'status': 'failed', 'say': '这个原子动作不支持。', 'silent': True
                    }, ensure_ascii=False))
                    return
                self._typed_reacted("delegated")
                if turn and not turn.expected:
                    turn.silence()
                if turn:
                    # Claim before releasing the event loop. A later gateway retry
                    # with delegate_task must pair with this exact queued action.
                    claim_text = zh.atomic(task_text) or task_text
                    job = turn.claim(claim_text, 'o5', call_id, atomic=True)
                    turn.remember_fallback(claim_text, job)
                    turn.watch(job, turn.epoch)
                log.info('cua_action %s: %s', call_id, debug.log_text(task_text, getattr(self.conductor, 'skydive', None)))
                asyncio.create_task(self._delegate(client, call_id, task_text, turn, turn.epoch if turn else 0))
            elif name == "delegate_task" and call_id:
                from ..skydive.addendum import livepilot_front_on
                livepilot_cmd = str(args.get("cmd") or "new").strip().lower() if livepilot_front_on() else "new"
                if livepilot_cmd == 'preference' and (not turn or not self.speech):
                    await client.send_tool_result(call_id, json.dumps({'status': 'ignored', 'silent': True}))
                    return
                if turn and self.speech and livepilot_cmd in ('preference', 'new'):
                    from ..skydive.speech_state import directive
                    preference = str(args.get('task') or '').strip()
                    explicit = livepilot_cmd == 'preference'
                    if explicit or (not turn.queue.waiting_question and directive(preference)):
                        if (client is not self.client or turn.stale(e) or call_id in turn.controls
                                or call_id in turn.calls or turn.cancelled):
                            await client.send_tool_result(call_id, json.dumps({'status': 'cancelled', 'silent': True}))
                            return
                        # If ASR already finished, use the actual words over a stale paraphrase.
                        source = turn.transcribed if turn.final and turn.transcribed else preference
                        if (turn.timing and self.asr and not turn.final and not turn.queue.waiting_question
                                and not self._app_ask and not any(t.waiting_answer for t in self.conductor.active())):
                            # Don't treat quoted text or a partial phrase as a preference. Release
                            # the O5 tool slot now, and check the actual final transcript later.
                            turn.pending_preference = preference[:120]
                            changed = True
                        else:
                            changed = self.update_speech(turn, source, explicit=explicit)
                        if changed or explicit:
                            turn.controls.append(call_id)
                            self._typed_reacted('spoke')
                            if changed and not turn.request.delegated:
                                turn.silence()
                            await client.send_tool_result(call_id, json.dumps({
                                'status': 'accepted' if changed else 'ignored', 'silent': True, 'say': '',
                                'cmd': 'preference'}, ensure_ascii=False))
                            return
                if turn and livepilot_cmd not in ('new', 'stop'):
                    if turn.stale(e) or call_id in turn.controls or call_id in turn.calls:
                        await client.send_tool_result(call_id, json.dumps({'status': 'cancelled', 'say': '', 'silent': True}))
                        return
                    turn.controls.append(call_id)
                    turn.finish_clause()
                    turn.request.delegated = True
                # O5 occasionally turns a repeated stop utterance such as
                # “停一下停一下” into pause. Trust the user's transcript over
                # that control verb so a mistaken pause cannot wedge the lane.
                if livepilot_cmd == "pause" and turn is not None:
                    from ..conductor import is_skydive_stop
                    if is_skydive_stop(getattr(turn, "transcribed", ""), livepilot=True):
                        livepilot_cmd = "stop"
                        trace.emit('route', '重复停机口令纠正 pause',
                                   {'transcript': getattr(turn, 'transcribed', '')}, level='warn')
                if livepilot_cmd in {"stop", "skip"}:
                    if self.conductor is not None:
                        self.conductor.stop_lane()
                    await client.send_tool_result(call_id, json.dumps({
                        'status': 'cancelled', 'say': '', 'silent': True, 'cmd': livepilot_cmd,
                        'queue': self._livepilot_queue_brief(),
                    }, ensure_ascii=False))
                    return
                if livepilot_cmd in {"pause", "resume", "drop", "front", "edit"} and self.conductor is not None:
                    ok, note = True, ""
                    if livepilot_cmd == "pause":
                        state = self.conductor.queue_pause()
                    elif livepilot_cmd == "resume":
                        state = self.conductor.queue_resume()
                    else:
                        try:
                            entry_id = int(args.get("id"))
                        except (TypeError, ValueError):
                            entry_id = None
                        if entry_id is None:
                            ok, note = False, "缺少队列编号 id"
                        elif livepilot_cmd == "drop":
                            ok = self.conductor.queue_delete(entry_id)
                            note = "已删除" if ok else "没有找到这条排队任务"
                        elif livepilot_cmd == "front":
                            ok = self.conductor.queue_move(entry_id, "front")
                            note = "已插到最前" if ok else "没有找到这条排队任务"
                        else:
                            new_text = str(args.get("task") or "").strip()
                            ok = bool(new_text) and self.conductor.queue_edit(entry_id, new_text)
                            note = "已修改" if ok else "没能修改这条排队任务（可能正在执行或缺少新目标）"
                        state = self.conductor.queue_state()
                    await client.send_tool_result(call_id, json.dumps({
                        'status': 'done' if ok else 'failed', 'say': '', 'silent': True,
                        'cmd': livepilot_cmd, 'ok': ok, 'note': note,
                        'queue': [{'id': e['id'], 'status': e['status'], 'text': e['text']} for e in state[:8]],
                    }, ensure_ascii=False))
                    return
                if (livepilot_front_on() and str(args.get("cmd") or "new").strip().lower() == 'new'
                        and turn and livepilot_cmd == 'new' and str(args.get("task") or "").strip()
                        and getattr(turn.queue, 'waiting_question', False)):
                    if turn.stale(e) or call_id in turn.calls:
                        await client.send_tool_result(call_id, json.dumps({'status': 'cancelled', 'silent': True}))
                        return
                    task_text = str(args.get("task") or "").strip()
                    job = turn.answer_question(task_text)
                    if job is not None:
                        self._typed_reacted('delegated')
                        turn.calls[call_id] = job
                        receipt = {'status': 'queued', 'silent': True, 'say': '', 'answered': True,
                                   'queue': self._livepilot_queue_brief()}
                        if work := getattr(job, 'livepilot_work', None):
                            receipt.update(group=work.request.group, queue_id=work.entry_id)
                        await client.send_tool_result(call_id, json.dumps(receipt, ensure_ascii=False))
                        trace.emit('route', '后台问题回答已优先入队', {'call_id': call_id}, ref=call_id)
                        return
                if turn and livepilot_cmd == 'new':
                    fallback = turn.take_fallback(str(args.get("task") or ""))
                    if fallback is not None:
                        if not turn.expected:
                            turn.silence()
                        await client.send_tool_result(call_id, json.dumps({
                            'status': 'queued', 'say': '', 'silent': True,
                            'paired_with': 'cua_action_fallback'
                        }, ensure_ascii=False))
                        trace.emit('route', '普通委派复用结构化动作回退',
                                   {'call_id': call_id}, ref=call_id)
                        return
                if turn and turn.stale(e):
                    # A late delegate cannot replay the previous action, answer a new confirmation,
                    # or silence the next utterance. Still close its server-side tool call.
                    await client.send_tool_result(call_id, json.dumps({'status': 'cancelled', 'say': '', 'silent': True}))
                    return
                self._typed_reacted("delegated")
                task_text = str(args.get("task") or "").strip()
                if (turn and livepilot_front_on() and livepilot_cmd == 'new' and self._in_speech
                        and not self._app_ask and not any(t.waiting_answer for t in self.conductor.active())
                        and ((self.speech and re.fullmatch(r'(?:帮我|请)?(?:找一下|查找)[。！!]*', task_text))
                             or re.fullmatch(r'(?:帮我|请)?(?:(?:在桌面上?)?(?:打开|启动)(?:一下|一个)?\s*'
                                         r'(?:应用程序|应用|软件|文件|文件夹|app)?|(?:点击|单击|双击)(?:窗口|按钮|控件)?|'
                                         r'(?:在[\w ]{1,16}框(?:中|里面|里)?)?(?:输入|键入)'
                                         r'(?:内容|文字|文本|搜索词|关键词|关键字|搜索内容)?)[。！!]*', task_text, re.I))):
                    # A clipped, targetless delegate must not claim the turn and
                    # suppress the exact-app probe or the final transcript fallback.
                    await client.send_tool_result(call_id, json.dumps({
                        'status': 'incomplete', 'silent': True, 'say': '',
                        'note': '尚未入队。继续听，目标、范围或输入原文明确后用 new 委派这一步。',
                    }, ensure_ascii=False))
                    trace.emit('route', '等待完整操作目标', {'epoch': turn.epoch}, ref=call_id)
                    return
                if turn and livepilot_front_on() and not task_text:
                    await client.send_tool_result(call_id, json.dumps({'status': 'failed', 'say': '', 'silent': True,
                                                                      'note': '缺少任务内容，请保留用户目标。'}, ensure_ascii=False))
                    return
                if turn and livepilot_cmd in {'replace', 'now'} and task_text:
                    if self._app_ask or any(t.waiting_answer for t in self.conductor.active()):
                        await client.send_tool_result(call_id, json.dumps({'status': 'need_input', 'say': '',
                                                                          'silent': True, 'note': '请先确认上一步'}))
                        return
                    turn.replace()
                if livepilot_cmd == "also" and task_text:
                    if turn and turn.queue.amend(task_text):
                        turn.silence()
                        await client.send_tool_result(call_id, json.dumps({'status': 'amended', 'say': '', 'silent': True,
                                                                          'queue': self._livepilot_queue_brief()},
                                                                         ensure_ascii=False))
                        return
                    task_text = "补充要求：" + task_text
                if turn:
                    from ..skydive import zh
                    from ..skydive.voice import operation
                    is_operation = operation(self.conductor.skydive, task_text)
                    # All LivePilot steps, including navigation and summaries without
                    # action verbs, must claim their queue position in arrival order.
                    if (getattr(self.conductor.skydive, 'livepilot_engine', None) is not None
                            and task_text and not task_text.startswith('@') and not quick.kind(task_text)
                            and not quick.TOOL.match(task_text) and not quick.FEISHU.match(task_text)
                            and not zh.visual_question(task_text) and not self._app_ask
                            and not settings.get('behavior.confirm_all') and not any(t.waiting_answer for t in self.conductor.active())
                            and not self._plugin_command(task_text)):
                        trace.emit('route', 'O5 电脑委派到达', {'epoch': turn.epoch, 'speaking': self._in_speech,
                                   'backlog': getattr(client, 'backlog', 0), 'unit': e.get('unit_index')},
                                   ref=call_id, ms=debug.elapsed(turn.started))
                        if not turn.expected:
                            turn.silence()
                        duplicate = call_id in turn.calls
                        epoch = turn.epoch
                        job = turn.claim(task_text, 'o5', call_id)
                        receipt = dict(status='queued', silent=True, say='', queue=self._livepilot_queue_brief())
                        if work := getattr(job, 'livepilot_work', None):
                            receipt.update(group=work.request.group, queue_id=work.entry_id)
                        try:
                            await client.send_tool_result(call_id, json.dumps(receipt, ensure_ascii=False))
                        finally:
                            if not duplicate:
                                turn.watch(job, epoch)
                        return
                    if is_operation:
                        # Preserve an explicit report request when the delegate paraphrases it as a search.
                        if (turn.final and not task_text.startswith('@') and zh.wants_report(turn.transcribed) and not zh.wants_report(task_text)
                                and operation(self.conductor.skydive, turn.transcribed)
                                and re.search(r'查|搜|详情|查看|找', task_text)
                                and not self.conductor.skydive.looks_instant(task_text)):
                            task_text += "，请告诉我查到的内容"
                        if not turn.expected:
                            turn.silence()
                        # Claim an operation before yielding back to the event loop. This keeps
                        # partial ASR and a later atomic clause behind the same queue entry.
                        # _delegate reuses the call_id and returns the immediate queued receipt.
                        if (call_id not in turn.calls and not settings.get('behavior.confirm_all')
                                and not self._app_ask):
                            claim_text = task_text
                            claim_atomic = task_text.startswith('@')
                            if claim_atomic:
                                claim_text = zh.atomic(task_text) or task_text
                            job = turn.claim(claim_text, 'o5', call_id, atomic=claim_atomic)
                            turn.watch(job, turn.epoch)
                            trace.emit('route', '前台操作委派即时入队',
                                       {'call_id': call_id, 'depth': len(getattr(turn.queue, 'pending', ()))},
                                       ref=call_id, preview=debug.log_text(task_text, getattr(self.conductor, 'skydive', None)))
                    elif not turn.silent:
                        turn.allow()
                asyncio.create_task(self._delegate(client, call_id, task_text, turn, turn.epoch if turn else 0))
            elif call_id:
                await client.send_tool_result(call_id, json.dumps({"status": "failed", "say": "这个工具不可用"}, ensure_ascii=False))
        elif t in ("session.closed", "error"):
            raise session_error(e, client.cfg.token)

    @staticmethod
    def _plugin_command(text: str) -> bool:
        pm = quick._plugins()
        try:
            return pm is not None and pm.match_command(text) is not None
        except Exception:
            return False

    def _livepilot_queue_brief(self) -> list[dict]:
        """Compact queue state sent back to the O5 front so it can address entries by id."""
        conductor = self.conductor
        if conductor is None or not hasattr(conductor, 'queue_state'):
            return []
        try:
            return [{'id': e['id'], 'status': e['status'], 'text': e['text']} for e in conductor.queue_state()[:8]]
        except Exception:  # noqa: BLE001 — queue state is advisory for the front
            return []

    async def _delegate(self, client: O5Client, call_id: str, text: str, turn=None, epoch=0, *, send_result=True) -> None:
        log.info("delegate_task %s: %s", call_id, debug.log_text(text, getattr(self.conductor, 'skydive', None)))
        assert self.conductor is not None
        from .. import settings
        from ..skydive.addendum import livepilot_front_on
        if (getattr(self.conductor, 'skydive', None) and settings.cua_mode() == 'front'
                and not livepilot_front_on()):
            from ..skydive.direct import respond
            await respond(self, client, call_id, text, turn, epoch)
            return
        try:
            # Compact CUA calls are always atomic queue entries. In explore mode the
            # decoded text is still useful for routing, but decoding must not make
            # the call fall through to the long-form exploration planner.
            compact = bool(turn and text.startswith('@'))
            compact_decoded = None
            if compact:
                from ..skydive import zh
                compact_decoded = zh.atomic(text)
                if settings.cua_mode() == 'explore' and compact_decoded:
                    text = compact_decoded
            if compact:
                decoded = compact_decoded
                if turn is not self._voice_turn or turn.epoch != epoch or turn.cancelled:
                    r = Result('cancelled')
                elif not decoded:
                    r = Result('failed', say='快速指令需要一次只发一个动作。')
                elif self._app_ask or any(t.waiting_answer for t in self.conductor.active()):
                    r = Result('need_input', say='请先确认上一步。')
                else:
                    duplicate = call_id in turn.calls
                    job = turn.claim(decoded, 'o5', call_id, atomic=True)
                    if not duplicate:
                        turn.watch(job, epoch)
                    # Release the duplex tool slot now. Never claim that the effect already happened.
                    r = Result('queued')
            else:
                r = await self._answer_app(text)   # the user answered a question the app asked (an update, …)
            if r is None and livepilot_front_on() and turn is not None and getattr(turn.queue, 'waiting_question', False):
                # The next delegate after a backend [待确认] event is the user's
                # answer. Bind it to the blocked queue entry before normal routing.
                job = turn.answer_question(text)
                if job is not None:
                    r = Result('queued')
                    trace.emit('route', 'O5 已将回答交给等待中的后台任务',
                               {'call_id': call_id, 'text_len': len(text)}, ref=call_id)
            if r is None:
                r = quick.handle(text)   # memory lookups and notes are answered here, without the brain
                if r is None:
                    r = await quick.handle_tool(text)   # "用工具：name …" runs a front-scoped custom tool directly
                if r is not None:
                    self.bridge.fire("show.emote", name={"recall": "look", "forget": "oops"}.get(quick.kind(text) or "", "nod"))
                else:
                    if turn and (turn is not self._voice_turn or turn.epoch != epoch):
                        r = Result('cancelled')
                    elif turn:
                        # A CUA delegate must free the realtime tool slot as soon as the action
                        # is accepted. Waiting for a browser/planner round here makes O5 stop
                        # listening while the user is still speaking, and prevents the next
                        # atomic clause from being queued. The queue remains serial and its
                        # watcher reports only a verified failure or a confirmation request.
                        from ..skydive import zh
                        from ..skydive.voice import operation
                        async_operation = (operation(self.conductor.skydive, text)
                                           and not zh.wants_report(text)
                                           and not zh.visual_question(text))
                        if async_operation and not settings.get('behavior.confirm_all'):
                            duplicate = call_id in turn.calls
                            job = turn.claim(text, 'o5', call_id)
                            if not duplicate:
                                turn.watch(job, epoch)
                            trace.emit('route', '前台操作委派已入队',
                                       {'call_id': call_id, 'epoch': epoch,
                                        'depth': len(getattr(turn.queue, 'pending', ()))},
                                       ref=call_id, preview=debug.log_text(text, getattr(self.conductor, 'skydive', None)))
                            r = Result('queued')
                        else:
                            r = await turn.claim(text, 'o5', call_id)
                    else:
                        r = await self.conductor.delegate(text, call_id=call_id)
        except Exception as e:  # noqa: BLE001
            log.exception("delegate failed")
            r = Result("failed", say="出了点问题，我先停下了。", facts=str(e)[:100])
        payload = {"status": r.status, "say": r.say}
        if r.facts:
            payload["facts"] = r.facts
        if turn:
            from ..skydive.voice import operation, spoken_result
            if r.status == 'cancelled' or operation(self.conductor.skydive, text) or (r.facts or '').startswith('快速通道'):
                current = turn is self._voice_turn and turn.epoch == epoch and not turn.cancelled
                say = spoken_result(text, r) if current and r.facts != '快速通道：failure_announced' else ''
                payload = {'status': r.status, 'say': say, 'silent': not say}
                if say:
                    turn.expect(say)
                    payload['instruction'] = '只逐字朗读 say，不改写，不补充。'
                elif current and not turn.expected and r.facts != '快速通道：failure_announced':
                    turn.silence()
        from ..skydive.addendum import livepilot_front_on
        if livepilot_front_on() and 'queue' not in payload:
            brief = self._livepilot_queue_brief()
            if brief:
                payload['queue'] = brief
        content = json.dumps(payload, ensure_ascii=False)
        if send_result and call_id is not None and self.client is client:
            try:
                await client.send_tool_result(call_id, content)
                return
            except Exception as e:  # noqa: BLE001
                log.info("tool_result failed: %s", e)
                trace.emit('tool', '工具结果发送失败', str(e), ref=call_id, level='error', preview=str(e))
        if payload['say'] and not (turn and turn.expected):   # never resurrect an acknowledgment after reconnect
            await self._event(f"[结果] {payload['say']}")
