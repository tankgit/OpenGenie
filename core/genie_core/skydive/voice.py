"""One voice session. Speculate only navigation and bounded, sealed Google searches."""

from __future__ import annotations

import asyncio
from ..debug import trace, elapsed, turn as debug_turn
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass

from ..tasks import Result
from .. import pointing
from . import findings, metrics, zh
from .action_queue import ActionQueue
from .work_memory import Dispatch, Request, current, delegated_report, front_record, pack, read_aloud
from ._freefall import instant
from .decision import LayaDecision
from .fast import fast_mode_on

log = logging.getLogger('genie.skydive')

_PARTIAL_VISUAL_PREFIX = re.compile(
    r'(?:屏幕|画面|网页|页面|窗口|界面).{0,12}'
    r'(?:输入|按钮|标题|文字|内容|颜色|位置|图标)$'
)


def _partial_frames(name: str, default_ms: int, *, minimum_ms: int = 100, maximum_ms: int = 2000) -> int:
    """Return a bounded partial-ASR window in 50 ms VAD frames.

    The values are read at call time so a running Skydive trial can be tuned without
    changing the default Genie voice path. They are deliberately local to this module
    and only used by VoiceTurn.sample.
    """
    try:
        value = int(float(os.environ.get(name) or default_ms))
    except (TypeError, ValueError):
        value = default_ms
    value = max(minimum_ms, min(maximum_ms, value))
    return max(1, round(value / 50))


def operation(lane, text: str) -> bool:
    from .. import settings
    from .explore import local_search
    if not lane:
        return False
    if getattr(lane, 'livepilot_engine', None) is not None:
        from .livepilot_backend.cards import close_all_requested, drawing_requested
        if close_all_requested(text) or (drawing_requested(text) and not zh.non_command(text)):
            return True
    looks_instant = getattr(lane, 'looks_instant', None)
    browser_task = getattr(lane, 'browser_task', None)
    instant = bool(looks_instant and looks_instant(text))
    browser = bool(browser_task and browser_task(text))
    if (zh.named_browser(text) or (settings.cua_mode() != 'queue' and local_search(text))) and not zh.non_command(text):
        return True
    return bool(text.startswith(('@', '筛选结果 ')) or zh.is_operation(text) or instant or browser)


def partial_visual_prefix(text: str) -> bool:
    """Keep an unfinished visible-control description on O5's answer path."""
    compact = re.sub(r'[，,。.!！?？、\s]+$', '', text or '')
    if compact in {'这个网页', '当前网页', '这个页面', '当前页面', '屏幕上', '画面上'}:
        return True
    return bool(_PARTIAL_VISUAL_PREFIX.search(compact))


def explicit_operation(lane, text: str) -> bool:
    """Recognize an actionable partial without treating a vague page hint as one."""
    if not lane:
        return False
    return bool(
        text.startswith(('@', '筛选结果 '))
        or zh.is_operation(text)
        or lane.looks_instant(text)
        or lane.browser_task(text)
    )


def spoken_result(text: str, result: Result) -> str:
    if result.status == "cancelled":
        return ""
    if result.status == "failed":
        return (result.say or "没能确认操作生效。")[:100]
    if result.status == "need_input":
        return result.say or "请确认这一步。"
    if zh.wants_report(text):
        return result.say
    return ""


def structured_action(args: dict) -> str | None:
    """Turn the optional front structured tool into one existing safe atomic command.

    Some realtime gateways return the declared object as ``{"action": ...,
    "target": ...}``, while older checkpoints flatten the selected action into
    ``{"open_app": "Chrome"}`` or put a scroll direction in ``target``. Accept
    those equivalent shapes here and keep the final command on the same allowlist.
    """
    if not isinstance(args, dict):
        return None
    fields = dict(args)
    action = str(fields.get('action') or '').strip().casefold()
    target = fields.get('target')
    if target is None:
        target = fields.get('app')
    if not action:
        for flattened in ('open_app', 'open_site', 'open_folder', 'scroll', 'new_tab',
                          'next_tab', 'previous_tab', 'back', 'reload'):
            if flattened not in fields:
                continue
            action = flattened
            value = fields.get(flattened)
            if isinstance(value, dict):
                target = value.get('target') or value.get('app') or value.get('direction') or target
                for key in ('direction', 'distance'):
                    if key in value:
                        fields[key] = value[key]
            elif flattened == 'scroll' and value not in (None, True, False):
                fields['direction'] = value
            elif flattened in ('open_app', 'open_site', 'open_folder'):
                target = value
            break
    target = str(target or '').strip()
    target_key = target.casefold()
    apps = {
        'chrome': '@开 Chrome', 'google chrome': '@开 Chrome', '谷歌浏览器': '@开 Chrome',
        'finder': '@开 Finder', '访达': '@开 Finder',
        'safari': '@开 Safari', 'safari浏览器': '@开 Safari',
        'notes': '@开 备忘录', '备忘录': '@开 备忘录',
    }
    sites = {'google': '@开 Google', '谷歌': '@开 Google'}
    folders = {'下载': '进入下载目录', 'downloads': '进入下载目录',
               '图片': '进入图片目录', 'pictures': '进入图片目录',
               '文稿': '进入文稿目录', 'documents': '进入文稿目录',
               '桌面': '进入桌面目录', 'desktop': '进入桌面目录'}
    if action == 'open_app':
        return apps.get(target_key) or ('打开 ' + app if (app := zh.local_launch('打开 ' + target)) else None)
    if action == 'open_site':
        return sites.get(target_key)
    if action == 'open_folder':
        return folders.get(target_key)
    if action == 'scroll':
        direction = str(fields.get('direction') or target).strip().casefold()
        if direction in ('up', 'down'):
            distance = str(fields.get('distance') or 'bit').strip().casefold()
            if distance == 'page':
                return '@上一页' if direction == 'up' else '@下一页'
            return '@上' if direction == 'up' else '@下'
        return None
    if action == 'new_tab':
        return '@新页'
    if action == 'next_tab':
        return '@下个标签'
    if action == 'previous_tab':
        return '切回上一个标签页'
    if action == 'back':
        return '@返回'
    if action == 'reload':
        return '@刷新'
    return None


def structured_action_requires_delegate(args: dict, transcript: str) -> bool:
    """Return whether a structured call would lose the user's background-web intent."""
    if not isinstance(args, dict):
        return False
    if requested := zh.named_browser(transcript or ''):
        cmd = structured_action(args) or ''
        if zh.local_launch(zh.atomic(cmd) or cmd) != requested or '后台' in transcript:
            return True
    if not re.search(r'后台', transcript or ''):
        return False
    action = str(args.get('action') or '').strip().casefold()
    target = args.get('target')
    if target is None:
        target = args.get('app')
    if not action:
        for flattened in ('open_app', 'open_site', 'open_folder'):
            if flattened in args:
                action = flattened
                target = args.get(flattened)
                break
    if isinstance(target, dict):
        target = target.get('target') or target.get('app') or target.get('url')
    target = str(target or '').strip().casefold()
    return action in ('open_app', 'open_site') and bool(re.search(r'chrome|浏览器|google|谷歌|网页|网站', target, re.I))


def structured_action_is_prefix(args: dict, transcript: str) -> bool:
    """Allow a safe structured action when it matches a complete prefix of a longer utterance.

    The whole transcript may already contain a later search, save, or click request. Those
    words must keep the remaining work on delegate_task, but they must not cancel an earlier
    open or navigation action that the user has already finished saying.
    """
    command = structured_action(args)
    if not command:
        return False
    if structured_action_requires_delegate(args, transcript):
        return False
    if not zh.cua_action_forbidden(transcript or ''):
        return True
    decoded = zh.atomic(command) or command
    wanted = nav_key(decoded)
    if not wanted:
        return False
    return wanted in {nav_key(part) for part in zh.early_commands(transcript or '', final=False)}


def nav_key(text: str) -> str:
    if folder := zh.finder_folder(text):
        return 'finder:' + folder
    if opening := zh.single_open(text):
        if app := zh.local_launch(opening):
            return 'open:' + app.casefold()
        return {zh.CHROME: 'open:chrome', zh.BACKGROUND_CHROME: 'open:chrome', zh.GOOGLE: 'open:google',
                zh.BACKGROUND_GOOGLE: 'open:google', zh.FINDER: 'open:finder',
                zh.BACKGROUND_FINDER: 'open:finder', zh.NOTES: 'open:notes'}[opening]
    if layout := zh.window_layout(text):
        return 'window:' + layout[0]
    scoped, tail = zh.chrome_navigation(text, final=True)
    if scoped:
        if tail or len(scoped) != 1:
            return ''
        text = scoped[0]
    en = zh.to_english_loose(text) or zh.to_english(text) or text
    intent = instant.match(en, platform="macos", app="Safari")
    if not intent:
        return ""
    if intent.kind == "scroll":
        return "up" if intent.dy < 0 or intent.pages < 0 else "down"
    if intent.kind == "press" and intent.keys in {
        ("cmd", "t"),
        ("control", "tab"),
        ("control", "shift", "tab"),
        ("cmd", "="),
        ("cmd", "-"),
        ("cmd", "["),
        ("cmd", "]"),
        ("cmd", "r"),
    }:
        return "+".join(intent.keys)
    return ""


@dataclass
class Claim:
    at: float
    key: str
    source: str
    result: asyncio.Future


class VoiceTurn:
    """Track speculative and delegated actions one-to-one, not a time debounce on repeated user commands."""

    def __init__(self, front):
        self.front = front
        self.expected = ""
        self.explicit = False
        self.epoch = 0
        self.timing = None
        self.last_voiced = None
        self.input_epochs: dict[int, int] = {}
        self.debug_groups: dict[int, str] = {}
        self.response_unit: int | None = None
        self.transcribed = ""
        self.consumed: list[str] = []
        self.claims: deque[Claim] = deque(maxlen=24)
        # Pairing with ASR consumes a claim. Keep the ordered O5 prefix separately so
        # a later whole-sentence delegation can reuse even those consumed receipts.
        self.delegated_nav: list[tuple[str, asyncio.Future]] = []
        self.calls: dict[str, asyncio.Future] = {}
        self.audio = bytearray()
        self.unit_frame: str | None = None
        self.unit_quiet = True
        self.after_speech = False
        self.play_started = False
        self.partial: asyncio.Task | None = None
        self.decision_task: asyncio.Task | None = None
        self.decision_text = ''
        self.semantic = LayaDecision.from_settings()
        self.last_sample = 0
        self.waiting = False
        self.silent = False
        self.held: list[dict] = []
        self.cancelled = False
        self.final = False
        self.started = time.monotonic()
        self.direct_task = None
        self.pending_open = None
        self.open_key = ''
        self.pending_action = None
        self.delegated_tail = False
        # A later natural-language O5 call may take ownership of a speculative
        # partial-ASR action without being a recognizable navigation key itself.
        # Keep this separate from delegated_tail because it must not suppress
        # future partial clauses.
        self.o5_took_over = False
        # Speculative ASR jobs are tracked by their own text and future. A later O5
        # call may take over one of them, but an unrelated call must not suppress
        # its failure report.
        self.speculative_claims: dict[asyncio.Future, tuple[str, float]] = {}
        self.speculative_takeovers: set[asyncio.Future] = set()
        self.queue = ActionQueue(self.epoch)
        self.question_id = None
        self.report_id = None
        self.question_epoch = None
        self.question_audio = False
        self.question_playback: asyncio.Task | None = None
        self.reader_kind = ''
        self.chat_queue: asyncio.Queue | None = None
        self.chat_playback: asyncio.Task | None = None
        self.chat_caption = ''
        self.chat_started = self.chat_muted = False
        self.reply_sent = False
        self.pending_preference = ''
        self.completed_work = None
        self.question_options: tuple[str, ...] = ()
        self.follow_up = None
        # A gateway may reject an invalid structured CUA call before O5 can retry
        # with delegate_task. Keep one exact-text fallback per voice turn so a late
        # retry can pair with the work already started instead of duplicating it.
        self.fallbacks: dict[str, tuple[str, asyncio.Future]] = {}
        self.livepilot_fallback: asyncio.Task | None = None
        self.last_livepilot_goal = ''
        self._open_candidate = ''
        self._open_with_tail = False
        self._first_operation = ''
        self._early_open = None
        self._last_dispatch_frame = 0
        self._dispatch_reminders = 0
        self._reminder: asyncio.Task | None = None
        self._pending_clause = None
        self.request = Request(speech_state=getattr(front, 'speech', None))
        self.resumed_request: Request | None = None
        self.replacing = False
        self.controls = deque(maxlen=64)
        self.fast_preheated = False
        self._reset_search()

    def _reset_search(self):
        self.search = self.search_job = self.save_job = self.picture_job = None
        self.search_candidate = ''
        self.filter_jobs = {}

    def coalesce_silence(self, levels: list[float], threshold: float, complete: bool, backlog: int) -> bool:
        """Reserve input capacity for speech. Unknown levels and the first quiet tail must go through."""
        if not levels or not all(db < threshold - 6 for db in levels):
            self.unit_quiet = False
        if not complete:
            return False
        quiet, self.unit_quiet = self.unit_quiet, True
        skip = quiet and not self.after_speech and backlog >= 2
        self.after_speech = not quiet
        return skip

    def sent(self, unit: int, epoch: int):
        # O5 may still be decoding unit N while VAD has started a new utterance.
        self.input_epochs[unit] = epoch
        if trace.key:
            self.debug_groups[unit] = debug_turn.get()
        if len(self.input_epochs) > 64:
            oldest = next(iter(self.input_epochs))
            self.input_epochs.pop(oldest)
            self.debug_groups.pop(oldest, None)

    def stale(self, event: dict) -> bool:
        unit = event.get('unit_index', self.response_unit)
        return unit in self.input_epochs and self.input_epochs[unit] < self.epoch

    def finish_clause(self):
        if self._pending_clause:
            self._pending_clause.ready.set()
            self._pending_clause = None

    def cancel_probes(self):
        for job in (self.partial, self._reminder):
            if job and not job.done() and job is not asyncio.current_task():
                job.cancel()
        self.partial = self._reminder = None
        self._open_with_tail = False
        self._first_operation = ''
        self.finish_clause()

    def begin(self, *, speech=False):
        self.clear_report()
        # A new answer interrupts the reader but the chips stay until the
        # answer is actually bound to the waiting task.
        self.stop_chat()
        self._stop_question_audio()
        self.started = time.monotonic()
        self.request = Request(speech_state=getattr(self.front, 'speech', None))
        self.reply_sent = False
        self.pending_preference = ''
        self.completed_work = None
        self.resumed_request = None
        self.replacing = False
        self._open_candidate = ''
        self._early_open = None
        self._last_dispatch_frame = self._dispatch_reminders = 0
        self.cancel_probes()
        # A natural pause can split one request across VAD turns. Only an explicit
        # continuation may inherit the immediately preceding search and its queue.
        self.follow_up = None
        self.fast_preheated = False
        if self.search and not self.queue.stopped and self.started - self.search.created < 180:
            self.follow_up = (self.search, self.search_job, self.filter_jobs, self.save_job, self.picture_job)
        self._reset_search()
        self.direct_task = None
        self.pending_open = None
        self.open_key = ''
        self.pending_action = None
        self.delegated_tail = False
        self.o5_took_over = False
        self.speculative_claims.clear()
        self.speculative_takeovers.clear()
        self.play_started = False
        self.expected = ""
        self.explicit = False
        self.epoch += 1
        self.timing = metrics.VoiceTiming(self.epoch) if speech else None
        self.last_voiced = None
        self.transcribed = ""
        self.consumed.clear()
        self.claims.clear()  # never match a new user turn against last turn's same-direction command
        self.delegated_nav.clear()
        self.fallbacks.clear()
        if self.livepilot_fallback and not self.livepilot_fallback.done():
            self.livepilot_fallback.cancel()
        self.livepilot_fallback = None
        self.o5_took_over = False
        self.last_sample = 0
        self.decision_text = ''
        if self.decision_task and not self.decision_task.done():
            self.decision_task.cancel()
        if self.semantic is None:
            self.semantic = LayaDecision.from_settings()
        self.waiting = True
        self.silent = self.cancelled = self.final = False
        self.held.clear()
        self.front._turn_open = False

    def replace(self):
        """Old task cancellation must not stop the queue which owns its replacement."""
        self.clear_report()
        self.clear_question()
        paused = self.queue.paused
        self.queue.stop()
        self.front.conductor.replace_voice_lane()
        self.queue = ActionQueue(self.epoch)
        if paused:
            self.queue.pause()
        self.pending_action = None
        self.last_livepilot_goal = ''
        self.fallbacks.clear()
        self._early_open = None
        self._open_candidate = ''
        self._last_dispatch_frame = 0
        self.cancel_probes()
        self.replacing = True

    def stop(self):
        self.clear_report()
        self.clear_question()
        self.cancelled = True
        self.cancel_probes()
        self.queue.stop()
        self.follow_up = None
        self._reset_search()
        self.silence()
        if self.decision_task and self.decision_task is not asyncio.current_task():
            self.decision_task.cancel()
        self.decision_task = None
        self.decision_text = ''
        self.claims.clear()
        self.delegated_nav.clear()
        self.fallbacks.clear()

    @staticmethod
    def _fallback_key(text: str) -> str:
        raw = (text or '').strip()
        # Structured CUA uses compact commands while a gateway retry usually uses
        # natural language. Collapse both forms to the existing navigation key.
        decoded = zh.atomic(raw)
        key = nav_key(decoded or raw)
        if key:
            return 'nav:' + key
        return re.sub(r"[\s，,。.!！?？、;；:：]+", "", raw.casefold())

    def remember_fallback(self, text: str, task: asyncio.Future) -> None:
        key = self._fallback_key(text)
        if not key:
            return
        if len(self.fallbacks) >= 8:
            self.fallbacks.pop(next(iter(self.fallbacks)))
        self.fallbacks[key] = (text, task)

    def take_fallback(self, text: str):
        key = self._fallback_key(text)
        item = self.fallbacks.pop(key, None)
        if item is None:
            # O5 can paraphrase a late delegate. Pair only when the conservative
            # intent matcher agrees, so an unrelated later command is not swallowed.
            for candidate_key, candidate in list(self.fallbacks.items()):
                if self._same_claim(candidate[0], text):
                    item = self.fallbacks.pop(candidate_key)
                    break
        task = item[1] if item is not None else None
        if task is None or not task.done():
            return task
        try:
            result = task.result()
        except Exception:
            return None
        # A completed failure must remain retryable. A completed success is still
        # a duplicate and can safely satisfy the gateway's late retry.
        if getattr(result, 'status', '') in ('failed', 'cancelled', 'need_input'):
            return None
        return task

    @staticmethod
    def _retry_phrase(text: str) -> bool:
        return bool(re.fullmatch(
            r"(?:嗯|呃|那个|你就差一点点了?|刚才|刚刚)?(?:再试一下|再试试|重试(?:一下)?|重新试一下|再来一次|再来一遍|重做一遍|再做一遍)[。.!！吧了]*",
            str(text or '').strip(), re.I))

    def _schedule_livepilot_fallback(self, text: str, conductor) -> None:
        """Guarantee an explicit computer command reaches the action queue if O5 stays silent."""
        if self.livepilot_fallback and not self.livepilot_fallback.done():
            self.livepilot_fallback.cancel()
        epoch = self.epoch
        try:
            delay_ms = int(float(os.environ.get('SKYDIVE_LIVEPILOT_FALLBACK_MS') or 2200))
        except (TypeError, ValueError):
            delay_ms = 2200
        delay_ms = max(500, min(5000, delay_ms))

        async def run():
            try:
                await asyncio.sleep(delay_ms / 1000)
                if (self.cancelled or self.epoch != epoch or self.final is False
                        or self.front._voice_turn is not self or not self.front.client
                        or self.front._app_ask or self.queue.waiting_question or not operation(conductor.skydive, text)
                        or zh.visual_question(text) or zh.wants_report(text)):
                    return
                if self.request.delegated or any(self._same_claim(text, e.get('text', '')) for e in self.queue.state()):
                    return
                self.silence()
                internal_id = f'livepilot-fallback:{epoch}:{int(time.monotonic() * 1000)}'
                job = self.claim(text, 'o5', internal_id)
                self.remember_fallback(text, job)
                self.watch(job, epoch)
                trace.emit('route', 'LivePilot 操作转写兜底入队',
                           {'epoch': epoch, 'delay_ms': delay_ms}, preview=text, level='warn')
            except asyncio.CancelledError:
                return

        self.livepilot_fallback = asyncio.create_task(run(), name='livepilot_transcript_fallback')

    def silence(self):
        self.stop_chat(flush=False)
        if self.reader_kind == 'result' and self.question_playback:
            self._stop_question_audio()
        self.expected = ""
        self.held.clear()
        self.waiting = False
        if not self.silent:
            self.front.bridge.fire("voice.flush")
        self.silent = True

    def allow(self):
        self.expected = ""
        self.explicit = True
        self.silent = self.waiting = False
        self.held.clear()

    def expect(self, text: str):
        # A tool can finish in the middle of an unrelated spoken turn. Do not unmute
        # that tail (or the next invented success). Compare the actual buffered text.
        self.silence()
        self.expected = text
        self.explicit = True
        self.front.bridge.fire("ui.say", text=text, voice=False)

    async def result_audio(self, e: dict):
        if len(self.held) >= 128:
            trace.emit('route', '待核对播音超限，已丢弃', {'fragments': len(self.held)}, level='warn')
            self.held.clear()
            self.expected = ""  # subtitle already delivered; fail closed
            return
        self.held.append(e)
        if e["type"] != "response.spoken.end":
            return
        if e.get("reason") != "turn_eos":
            if e.get("reason") == "listen":
                self.held.clear()
            return

        from .question_audio import normalized_speech as normalized

        said = "".join(
            s.get("text", "") for d in self.held for s in d.get("steps") or [] if s.get("kind") == "text"
        )
        if (
            not normalized(said)
            or normalized(said) != normalized(self.expected)
            or (e.get("full_text") and normalized(e["full_text"]) != normalized(said))
        ):
            trace.emit('route', '播音与工具结果不符，已拦截', {'expected': self.expected, 'spoken': said,
                       'full_text': e.get('full_text')}, level='warn', preview=said)
            self.held.clear()
            self.front.bridge.fire("voice.turn_end")
            return
        await self.release()
        self.silent = True  # no flush: let just this answer finish

    async def release(self):
        held = self.held[:]
        if held:
            trace.emit('route', '放行暂存播音', {'fragments': len(held), 'epoch': self.epoch})
        self.allow()
        for event in held:
            await self.front._handle(self.front.client, event)

    def intercept(self, e: dict) -> bool:
        if self.silent:
            return True
        if self.waiting:
            # Never send unclassified PCM to the App. A late flush cannot undo playback.
            if len(self.held) < 96:
                self.held.append(e)
            return True
        return False

    def _can_sample_open(self):
        from .. import settings
        c = self.front.conductor
        return (not self.final and not self.cancelled and not self.request.delegated and not self._early_open
                and os.getenv('SKYDIVE_LIVEPILOT_EARLY_OPEN', '1').lower() not in ('0', 'off', 'false')
                and self.front._voice_turn is self and self.front._in_speech and self.front.client is not None
                and self.front.ears and self.front.enabled and not self.front._app_ask and not self.explicit
                and not self.queue.paused and not self.queue.state()
                and (not self.queue.blocked or (self.queue.blocked.status == 'failed' and self.queue.epoch != self.epoch))
                and (not self.queue.stopped or self.queue.epoch != self.epoch)
                and c and getattr(c.skydive, 'livepilot_engine', None) is not None
                and not c.active() and not c._voice_lane_lock.locked() and not c.skydive.busy
                and settings.get('behavior.act_directly') and not settings.get('behavior.confirm_all')
                and settings.cua_mode() != 'front')

    def remind_dispatch(self, frames: int, pause: int, *, first=False):
        """A soft clause break is not EOS. Prompt only an established operation,
        never convert a pause, a partial transcript or a reminder into a queue entry.
        """
        from .. import settings
        from .addendum import front_standalone_silence_on
        # 50 ms VAD frames: resumed after >=200 ms quiet, >=3.5 s without a dispatch.
        if first:
            if self._last_dispatch_frame or not self._can_sample_open():
                return
        elif (pause < 4 or not self._last_dispatch_frame or frames - self._last_dispatch_frame < 70
              or not (self.request.delegated or self._early_open)):
            return
        if (self._dispatch_reminders >= 2 or (self._reminder and not self._reminder.done())
                or not front_standalone_silence_on()):
            return
        client, epoch = self.front.client, self.epoch
        last = self._last_dispatch_frame

        async def remind():
            if (not client or epoch != self.epoch or client is not self.front.client or self.front._voice_turn is not self
                    or not self.front._in_speech or not self.front.enabled or not self.front.ears
                    or self._last_dispatch_frame != last or self.cancelled or self.final or self.explicit
                    or self.front._app_ask or self.queue.waiting_question or self.queue.blocked
                    or self.queue.paused or self.queue.stopped or self._pending_clause
                    or (first and not self._can_sample_open()) or (not first and not self.silent)
                    or settings.get('behavior.confirm_all') or not settings.get('behavior.act_directly')
                    or settings.cua_mode() == 'front'
                    or any(t.waiting_answer for t in self.front.conductor.active())):
                return
            self._last_dispatch_frame = frames
            self._dispatch_reminders += 1
            try:
                await client.send_event('[情境] 用户还在说话。如果已听全新的独立操作，现在就委派这一步。'
                                        '不要重发、不要猜测未说完的内容、不要口播。没有新步骤就继续听。')
                log.info('livepilot clause reminder epoch=%d audio_ms=%d first=%s', epoch, frames * 50, first)
            except Exception as exc:
                log.info('livepilot reminder skipped: %s', type(exc).__name__)

        self._reminder = asyncio.create_task(remind(), name='livepilot_clause_reminder')

    def sample_open(self, frames):
        """While O5 is silent, check the first few seconds only. At most one ASR request in flight."""
        n = len(frames)
        if (not 36 <= n <= 140 or n - self.last_sample < 12 or self._dispatch_reminders
                or (self.partial and not self.partial.done())
                or not self._can_sample_open()):
            return
        self.last_sample = n
        epoch, client, audio = self.epoch, self.front.client, b''.join(frames)

        async def sample():
            from .early_open import first_operation, split_open
            started = time.monotonic()
            try:
                text = await asyncio.wait_for(self.front.asr.transcribe(audio), 2.5)
                if epoch != self.epoch or client is not self.front.client or not self._can_sample_open():
                    return
                app, tail = split_open(text, probe=True)
                stable = bool(app and tail and self._open_candidate == app)
                self._open_candidate = app
                self._open_with_tail = bool(app and tail)
                if not app and not self._last_dispatch_frame:
                    head, continued = first_operation(text)
                    if head and continued and head == self._first_operation:
                        self.remind_dispatch(n, 0, first=True)
                    self._first_operation = head
                else:
                    self._first_operation = ''
                log.info('livepilot probe epoch=%d audio_ms=%d asr_ms=%d candidate=%s tail=%s stable=%s',
                         epoch, n * 50, elapsed(started), bool(app), bool(tail and app), stable)
                trace.emit('route', '首个应用动作核对', {'epoch': epoch, 'audio_ms': n * 50,
                           'asr_ms': elapsed(started), 'candidate': bool(app), 'tail': bool(tail and app),
                           'stable': stable}, ms=elapsed(self.started))
                if stable:
                    self.silence()
                    job = self.claim('打开 ' + app, 'prefix', early_app=app)
                    self._early_open = (app, job)
                    log.info('livepilot early open epoch=%d elapsed_ms=%d', epoch, elapsed(self.started))
                    result = await asyncio.shield(job)
                    if (result.status == 'done' and epoch == self.epoch and self._early_open and not self.cancelled
                            and self.front._voice_turn is self and self.front.client is client and self.front._in_speech
                            and not self.request.delegated and self.front.ears and self.front.enabled):
                        self._last_dispatch_frame = len(self.front._utt)
                        await client.send_event(f'[情境] 已核实打开 {app}。不要重复打开。用户还在说话，'
                                                '听全下一步就立即委派，不等句末。未说完的内容继续听。')
            except Exception as exc:
                if epoch == self.epoch:
                    self._open_candidate = ''
                    self._first_operation = ''
                log.info('livepilot early probe skipped: %s epoch=%d audio_ms=%d asr_ms=%d',
                         type(exc).__name__, epoch, n * 50, elapsed(started))

        self.partial = asyncio.create_task(sample(), name='livepilot_open_probe')

    def sample(self, frames: list[bytes], silence: int):
        n = len(frames)
        # The App sends 250 ms Skydive fragments and the local ASR is the path that
        # can act before O5 decides the turn is over. The old 800 ms minimum plus
        # 600 ms cadence made a short opening command wait for most of the sentence.
        # Keep a conservative lower bound, but let a trial tune it when the ASR
        # endpoint or language needs more context.
        minimum = _partial_frames('SKYDIVE_PARTIAL_MIN_MS', 400 if fast_mode_on() else 600)
        cadence = _partial_frames('SKYDIVE_PARTIAL_INTERVAL_MS', 200 if fast_mode_on() else 300)
        quiet_cadence = max(2, cadence // 2)
        if self.final or self.cancelled or n < minimum or n > 400 or n - self.last_sample < (quiet_cadence if silence >= 3 else cadence):
            return
        if self.partial and not self.partial.done():
            return
        self.last_sample = n
        epoch, asr = self.epoch, self.front.asr
        audio = b"".join(frames)

        async def run():
            start = time.monotonic()
            try:
                text = await asyncio.wait_for(asr.transcribe(audio), 2.5)
                trace.emit('input', '中间转写', {'text': text, 'audio_ms': n*50,
                                                    'min_ms': minimum*50, 'interval_ms': cadence*50},
                           preview=text, ms=elapsed(start))
                log.info('partial epoch=%d audio_ms=%d asr_ms=%d chars=%d min_ms=%d interval_ms=%d',
                         epoch, n*50, 1000*(time.monotonic()-start), len(text), minimum*50, cadence*50)
                if epoch == self.epoch and not self.final and not self.cancelled:
                    # ASR adds a period even to clipped audio; only an actual pause or next clause seals it.
                    await self.front._on_transcript(
                        text.rstrip("。.!！") + ("，" if silence >= 3 else ""), final=False
                    )
            except Exception as exc:
                log.info('partial failed epoch=%d audio_ms=%d error=%s', epoch, n*50, type(exc).__name__)
                trace.emit('input', '中间转写失败', str(exc), level='warn', ms=elapsed(start))

        self.partial = asyncio.create_task(run())

    def _schedule_semantic_decision(self, text: str) -> None:
        """Ask Laya in the background without delaying the local fast path or O5."""
        if not self.semantic or len((text or '').strip()) < 4:
            return
        self.decision_text = text
        if self.decision_task and not self.decision_task.done():
            return
        epoch = self.epoch

        async def run():
            while self.decision_text and epoch == self.epoch and not self.cancelled:
                candidate = self.decision_text
                self.decision_text = ''
                result = await self.semantic.classify(candidate, partial=True)
                if (
                    result
                    and result.is_action
                    and result.confidence >= self.semantic.threshold
                    and epoch == self.epoch
                    and not self.final
                    and not self.cancelled
                    and (self.transcribed == candidate or self.transcribed.startswith(candidate))
                ):
                    if not self.explicit:
                        self.silence()
                    trace.emit('route', '语义判别确认操作', {
                        'route': result.route,
                        'scope': result.scope,
                        'confidence': round(result.confidence, 3),
                    }, preview=candidate)

        self.decision_task = asyncio.create_task(run())

    async def transcript(self, text: str, final: bool):
        from ..conductor import is_skydive_stop

        c = self.front.conductor
        if self.cancelled or self.final or not c or not c.skydive:
            return
        self.final = final
        if text:
            self.transcribed = text
            self.request.update(text, final)
        if final:
            self.finish_clause()
        livepilot = getattr(c.skydive, 'livepilot_engine', None) is not None
        if livepilot and final and getattr(self.front, 'speech', None):
            preference, self.pending_preference = self.pending_preference, ''
            if not self.request.delegated and self.front.update_speech(self, text or preference, explicit=bool(preference)):
                self.silence()
                return
            # Recognition can finish after a fast operation. A trailing request
            # to read its result must not trigger a second desktop dispatch.
            if self.completed_work and self.request.delegated:
                from .speech_state import requested_once
                work, self.completed_work = self.completed_work, None
                if work.request is self.request and requested_once(text) and work.record:
                    self.front.speak_result(self, work, work.record.get('say') or '这次操作已经完成了。', requested=True)
        if is_skydive_stop(text.strip().rstrip("，,。！!"), livepilot=livepilot):
            self.follow_up = None
            if (
                c.skydive.busy
                or c._voice_lane_lock.locked() or (self.queue.worker and not any(t.waiting_answer for t in c.active()))
                or (self.pending_action and not self.pending_action.done() and not any(t.waiting_answer for t in c.active()))
                or any(
                    t.origin == "o5" and getattr(t, "skydive_action", False) and not t.waiting_answer
                    for t in c.active()
                )
            ):
                c.stop_lane()
                c._interrupt_voice_action()
            # Other tasks and confirmation replies need a real delegate, not an ASR guess.
            return
        fallback_text = text
        if (livepilot and final and self._retry_phrase(text) and self.last_livepilot_goal
                and (not self.pending_action or self.pending_action.done())):
            fallback_text = self.last_livepilot_goal
            trace.emit('route', '重试口令复用上一条电脑任务', preview=fallback_text)
        if livepilot and final and operation(c.skydive, fallback_text) and not zh.visual_question(text):
            self._schedule_livepilot_fallback(fallback_text, c)
        # LivePilot's bounded first-clause probe never enters the legacy ASR routes.
        commands = [] if livepilot else zh.early_commands(text, final=final)
        # A visible Chrome window is an ordinary native CUA surface. Its scoped
        # navigation grammar is deliberately checked only after observing the
        # frontmost app, so a sentence that merely mentions Chrome cannot send
        # shortcuts to Safari, Finder, or another app. This also lets a complete
        # partial phrase such as "在 Chrome 里往下滚，然后返回上一页" enter the
        # serial action queue before EOS.
        if not commands and not livepilot and getattr(c.skydive, 'native', False):
            chrome_actions, chrome_tail = zh.chrome_navigation(text, final=final)
            if chrome_actions and not chrome_tail:
                if c.skydive.visible_chrome and c.skydive.owned_tab_selected:
                    commands = chrome_actions
                elif c.skydive.foreground_cua:
                    # In production, the visible app is the authority. Never
                    # send a browser shortcut to another frontmost app merely
                    # because the sentence mentioned Chrome.
                    front_app = await c.skydive.front_app()
                    if front_app and (front_app.casefold() in {'google chrome', 'chrome'}
                                      or 'google chrome' in front_app.casefold()):
                        commands = chrome_actions
        log.info('transcript epoch=%d final=%s elapsed_ms=%d chars=%d matched=%d', self.epoch, final,
                 1000*(time.monotonic()-self.started), len(text), len(commands))
        if not c.skydive.browser and any(cmd in (zh.CHROME, zh.BACKGROUND_CHROME, zh.GOOGLE, zh.BACKGROUND_GOOGLE) for cmd in commands):
            commands = []
        if not getattr(c.skydive, 'native', False):
            commands = [cmd for cmd in commands if not zh.window_layout(cmd) and not zh.finder_folder(cmd)
                        and cmd not in (zh.FINDER, zh.BACKGROUND_FINDER) and not zh.local_launch(cmd)]
        # A partial like “这个网页…” may become a question. Keep buffering until
        # an actual action or the final transcript, not just a CDP routing hint.
        # Explicit operation intent also has to flush immediately even when the
        # target is still underspecified, for example “点一下这个按钮”. This
        # prevents the realtime model from speaking an acknowledgement before
        # the action delegate has a chance to run. Visual questions stay on the
        # answer path until the final transcript is available.
        action_intent = (
            not livepilot
            and not zh.visual_question(text)
            and not (not final and partial_visual_prefix(text))
            and explicit_operation(c.skydive, text)
        )
        if (not final and fast_mode_on() and not self.fast_preheated and (commands or action_intent)
                and getattr(c.skydive, 'planner', False)):
            self.fast_preheated = True
            prewarm = getattr(c.skydive, 'prewarm_planner', None)
            if prewarm is not None:
                asyncio.create_task(prewarm(), name='skydive_planner_prewarm')
        if not final and not commands and not action_intent and not partial_visual_prefix(text):
            self._schedule_semantic_decision(text)
        # In native explore mode every explicit computer operation is a hard-silent
        # turn. Standalone is still useful context for O5, but it cannot retract an
        # already generated PCM fragment. Keep the output gate closed until a real
        # failure, confirmation, or user-requested report is released by _delegate.
        # The final ASR can beat O5 by seconds. A clear operation must not release
        # a buffered acknowledgement while the first tool call is still pending.
        clear_operation = False
        if livepilot and final and self.waiting and not self.front._app_ask and not self.queue.waiting_question:
            from .early_open import first_operation, split_open
            clear_operation = bool(split_open(text)[0] or first_operation(text)[1])
        if commands or action_intent or clear_operation:
            if not self.explicit:
                self.silence()
        elif final and self.waiting:
            if text:
                await self.release()
            else:
                self.final = True  # no ASR: release substantive answers at EOS, never an acknowledgment
                if self.held and self.held[-1].get("type") == "response.spoken.end":
                    await self.unclassified(self.held[-1])
        from .. import settings

        mode = settings.cua_mode()
        if mode == 'front' or settings.get("behavior.confirm_all"):
            return
        # A whole-goal O5 delegate may arrive before EOS. Keep that Brain task
        # alive, while still allowing a sealed search/save suffix from later
        # partial ASR to join the same voice queue. Navigation commands remain
        # suppressed here because the cumulative transcript already has a
        # receipt path through delegated_nav/consumed.
        delegated_followup = bool(self.delegated_tail)
        if delegated_followup:
            commands = []
        if self.front._app_ask or any(t.waiting_answer for t in c.active()) or not self.front.client:
            return
        keys = [nav_key(cmd) for cmd in commands]
        if keys[: len(self.consumed)] != self.consumed:
            return  # revised prefix: never redo an already dispatched clause
        for i in range(len(self.consumed), len(keys)):
            if not keys[i]:
                break
            self.consumed.append(keys[i])
            self.claim(commands[i], "asr")
        if (not livepilot and mode in ('queue', 'explore') and c.skydive.native and c.skydive.browser
                and c.skydive.visible_chrome and c.skydive.owned_tab_selected
                and settings.get('behavior.act_directly')):
            # A partial is only eligible inside the selected, visible adapter.
            # check_early_search verifies the actual Google origin and control before typing.
            query = None if zh.named_browser(text) else zh.sealed_search(text, visible=True)
            # Require agreement on two snapshots, including an actual following clause.
            explicit_followup = bool(re.search(
                r'(?:并且?|[，,])\s*(?:最后\s*)?(?:保存|存|筛选|找|查|读|告诉)', text))
            if query and (query == self.search_candidate or explicit_followup) and not self.search_job:
                log.info('sealed search epoch=%d final=%s elapsed_ms=%d explicit_followup=%s', self.epoch, final,
                         1000*(time.monotonic()-self.started), explicit_followup)
                self.silence()
                self.claim('在 Google 搜索' + query, 'asr')
            self.search_candidate = query
            if query and self.search and findings.normalize(query) == findings.normalize(self.search.query):
                keyword = findings.topic(text)
                if keyword and keyword not in self.filter_jobs and re.search(r'相关的?[。，, ]*(?:然后|接着|再)', text):
                    self.claim('筛选结果 ' + keyword, 'asr')

            # A clear local destination is safe to append once the search clause is already
            # sealed.  Queue it behind the search so a long sentence can continue while the
            # Brain reads and verifies the page.  Questions and negations stay deferred.
            _, save = zh.notes_request(text)
            if save and self.search_job and not self.save_job and not zh.non_command(text):
                log.info('early save-to-notes epoch=%d elapsed_ms=%d', self.epoch,
                         1000*(time.monotonic()-self.started))
                self.claim(zh.SAVE_NOTES, 'asr')

    async def unclassified(self, event):
        text = event.get("full_text") or ""
        if (
            text
            and not re.match(r"^(好|行[，。]|我帮|我来|我这就|稍等|已经|马上)", text)
            and not zh.is_operation(text)
        ):
            await self.release()
        else:
            self.held.clear()

    @staticmethod
    def _claim_text(text: str) -> str:
        """Normalize a short task enough for matching an O5 retry to ASR work."""
        text = str(text or "").casefold()
        text = re.sub(r"[\s，,。.!！?？、；;：:‘’“”\"'（）()【】]", "", text)
        return re.sub(r"^(?:嗯|呃|那个|请|帮我|麻烦|你|给我|在后台|后台)", "", text)

    @staticmethod
    def _claim_signatures(text: str) -> set[str]:
        """Return small, conservative intent signatures for takeover matching.

        A natural-language O5 delegate can be a paraphrase or a compound sentence,
        so exact text equality is insufficient. Signatures stay at the level of an
        app/navigation key, a sealed search query, or a notes destination. Generic
        words such as ``操作`` never become a signature.
        """
        raw = VoiceTurn._claim_text(text)
        signatures = {"text:" + raw} if len(raw) >= 4 else set()
        try:
            pieces = [text]
            pieces.extend(zh.early_commands(text, final=True, complete=True))
            for piece in pieces:
                if key := nav_key(piece):
                    signatures.add("nav:" + key)
            if query := zh.search_query(text):
                signatures.add("search:" + findings.normalize(query))
            _, save = zh.notes_request(text)
            if save:
                destination = "notes" if zh.local_notes(text) or "备忘录" in text else "save"
                signatures.add("save:" + destination)
            if folder := zh.finder_folder(text):
                signatures.add("folder:" + folder)
        except (AttributeError, TypeError, ValueError):
            # Matching is advisory. A malformed model paraphrase must never break
            # the actual queue or turn handling.
            pass
        return {s for s in signatures if s and not s.endswith(":")}

    @classmethod
    def _same_claim(cls, speculative: str, delegated: str) -> bool:
        left, right = cls._claim_signatures(speculative), cls._claim_signatures(delegated)
        if left & right:
            return True
        # A full O5 goal often contains the already-heard clause verbatim. This
        # catches ``打开 Chrome，然后…`` against an ASR claim for ``打开 Chrome``
        # without treating two unrelated generic operations as the same task.
        a, b = cls._claim_text(speculative), cls._claim_text(delegated)
        if min(len(a), len(b)) < 6:
            return False
        return a in b or b in a

    def _take_over_speculative(self, text: str) -> bool:
        now = time.monotonic()
        matched = False
        for job, (speculative, at) in list(self.speculative_claims.items()):
            if now - at > 8.0:
                self.speculative_claims.pop(job, None)
                self.speculative_takeovers.discard(job)
                continue
            if self._same_claim(speculative, text):
                self.speculative_takeovers.add(job)
                matched = True
        if matched:
            # Kept as a diagnostic compatibility flag. Watchers use the per-job
            # set above, so this flag can no longer silence unrelated failures.
            self.o5_took_over = True
        return matched

    def _job(self, run, source, kind='', *, independent=False, text='', rebind=None, work=None):
        token = metrics.voice_timing.set((self.timing, source) if self.timing else None)
        try:
            if not kind:
                return asyncio.create_task(run())
            if self.queue.epoch != self.epoch:
                # A new VAD turn is not a stop command. Keep the running action
                # and let the serial queue continue across natural pauses.
                if self.queue.stopped:
                    self.queue = ActionQueue(self.epoch)
                else:
                    self.queue.epoch = self.epoch
            job = self.queue.put(run, source, kind, independent, text=text, rebind=rebind, work=work)
            if source == 'asr':
                self.watch(job, self.epoch, speculative=True)
            return job
        finally:
            metrics.voice_timing.reset(token)

    def watch(self, job, epoch, *, speculative=False):
        """Queued delegates already got a silent receipt. Announce failures once."""
        client = getattr(self.front, 'client', None)

        async def report():
            r = await asyncio.shield(job)
            if work := getattr(job, 'livepilot_work', None):
                if r.status == 'need_input' and self.queue.blocked is not r:
                    # A typed reply can rebind the work before this watcher runs.
                    # Its old question no longer owns the shared reported flag.
                    return
                if (work.reported or work.blocked or work.disconnected or self.cancelled or self is not self.front._voice_turn
                        or client is not self.front.client or r.status == 'cancelled'):
                    return
                work.reported = True
                row = work.record
                # The original VAD epoch can be long over. The queue, not the
                # last transcript or work-memory row, owns this question.
                if r.status == 'need_input':
                    if self.queue.waiting_question and self.queue.blocked is r:
                        trace.emit('route', '后台请求用户回答', {'queue_id': work.entry_id}, level='warn')
                        await self.front.ask_livepilot(self, r)
                    return
                if work.typed and r.say and not work.cards and not row and epoch == self.epoch:
                    self.front.bridge.fire('ui.say', text=r.say, voice=False)
                    return
                if row and row['state'] == r.status:
                    goal = ' '.join([row['goal'], *work.hints])
                    if r.status == 'done' and ((epoch == self.epoch and work.request is self.request)
                                               or work.request is self.resumed_request):
                        req = work.request
                        speech = req.speech_state
                        from .speech_state import requested_once
                        requested = (requested_once(goal) or requested_once(req.original)) if speech else read_aloud(goal)
                        if speech and requested and row.get('say'):
                            req.pending_speech = req.pending_report = row['say']
                        elif not speech and requested and r.say:
                            self.expect(r.say)
                            await self.front._event(f'[结果] 只逐字说这一句：{r.say}', exact=True)
                        elif work.typed or work.referents or delegated_report(goal, req.original) or zh.wants_report(goal):
                            # A subsequent beginOperation clears the previous line. Save the
                            # requested result, not an action acknowledgement, until the
                            # last step. Only an answer may resume the original report.
                            if work.cards:
                                req.pending_report = ''
                            elif row.get('say') and r.say:
                                req.pending_report = r.say[:1800]
                        if not self.queue.state() and not self.queue.stopped:
                            text, req.pending_report = req.pending_report, ''
                            if text:
                                self.front.show_livepilot_result(self, work, text)
                            if speech and (requested or req.pending_speech or speech.mode == 'results'):
                                spoken = req.pending_speech or text or row.get('say') or '这次操作已经完成了。'
                                self.front.speak_result(self, work, spoken, requested=bool(requested or req.pending_speech))
                                req.pending_speech = ''
                            elif speech and not self.final and not work.early_app:
                                self.completed_work = work
                    if client is not None and self.front.client is client:
                        try:
                            await client.send_event('[情境] ' + pack(front_record(row)))
                            trace.emit('route', '后台任务摘要已回传', {'state': r.status, 'task': row['task_id']})
                        except Exception:
                            log.info('LivePilot context delivery skipped')
                if work.typed and r.status == 'failed':
                    self.front.bridge.fire('ui.say', text=r.say or '操作未完成。', voice=False)
                    return
            if (self.cancelled or r.status not in ('failed',) or self is not self.front._voice_turn
                    or r.facts == '快速通道：failure_announced'):
                return
            if speculative and job in self.calls.values():
                return
            if speculative:
                # A partial ASR claim is intentionally optimistic. Its page or
                # window may still be coming up, and O5 may still replace it with
                # one verified compound delegate. Reporting the partial failure
                # immediately creates a false spoken error before the final task
                # has had a chance to take ownership.
                try:
                    grace_ms = int(float(os.environ.get('SKYDIVE_SPECULATIVE_FAILURE_GRACE_MS') or 2500))
                except (TypeError, ValueError):
                    grace_ms = 2500
                grace_ms = max(500, min(6000, grace_ms))
                deadline = time.monotonic() + grace_ms / 1000
                trace.emit('route', '等待正式委派接管 speculative 失败',
                           {'epoch': epoch, 'grace_ms': grace_ms}, level='warn')
                while (not self.cancelled and epoch == self.epoch and not self.delegated_tail
                       and job not in self.speculative_takeovers and not self.final
                       and time.monotonic() < deadline):
                    await asyncio.sleep(0.05)
                if self.cancelled or epoch != self.epoch:
                    return
                legacy_takeover = self.o5_took_over and not self.speculative_claims
                if self.delegated_tail or job in self.speculative_takeovers or legacy_takeover:
                    trace.emit('route', '正式委派已接管 speculative 失败，丢弃旧提示',
                               {'epoch': epoch, 'compound': self.delegated_tail,
                                'matched_job': job in self.speculative_takeovers}, level='warn')
                    return
                self.speculative_claims.pop(job, None)
                self.speculative_takeovers.discard(job)
            r.facts = '快速通道：failure_announced'
            say = spoken_result('', r)
            if epoch != self.epoch:
                self.front.bridge.fire('ui.say', text=say, voice=False)
                return
            self.expect(say)
            await self.front._event(f'[结果] 操作未完成。只逐字说这一句：{say}', exact=True)
        asyncio.create_task(report())

    def _parts(self, text, source, call_id):
        """Expand user clauses synchronously. Never enqueue a parent that waits for its children."""
        from . import native
        c = self.front.conductor
        switch = zh.split_native(text)
        pair = switch or zh.split_web_finder(text)
        head, save = zh.notes_request(pair[0] if pair else text)
        if pair and (switch or save or self.search_job):
            # A polite save can end in 吗 just before the next instruction. Only
            # strip it from an explicit local destination in a confirmed delegate.
            first_text = pair[0]
            if save and source == 'o5' and not zh.non_command(head):
                first_text = first_text.removesuffix('吗')
            first = self.claim(first_text, source)
            second = self.claim(pair[1], source)

            async def combined():
                a, b = await asyncio.gather(first, second)
                return b if a.status == 'done' else a
            return asyncio.create_task(combined())
        if zh.local_notes(head) and not save:
            self.open_key, self.pending_open = 'open:notes', None
            return self._job(lambda: native.notes(c, None), source, 'notes-open', independent=True)
        prefix, tail = zh.opening_prefix(head, final=True)
        if save and re.match(r'^(?:然后|再|帮我|请|\s)*(?:打开|在|进入)\s*(?:访达|finder)', head, re.I):
            # Do not silently save the previous web results again for an attachment request.
            data = self.search
            if not self.picture_job:
                self.picture_job = self._job(lambda: native.picture_note(c, head, data), source, 'picture', independent=True)
            return self.picture_job
        keyword = findings.topic(tail)
        if keyword and not tail.startswith('筛选结果 '):
            tail = re.split(r'[，,。；;]|然后|接着|并(?:且)?(?=筛选|查找|找)', tail, maxsplit=1)[0]
        query = zh.search_query(tail)
        if not query and not save and (not keyword or not self.search_job and not tail.startswith('筛选结果 ')):
            return None
        if query and (not c.skydive.browser or pair or any(x not in (zh.CHROME, zh.GOOGLE) for x in prefix)):
            return None
        if prefix and source == 'o5':
            self._claim_sequence(prefix)
        job = self.search_job
        if query:
            same, implied = findings.match_search(query, self.search)
            keyword = keyword or implied
            if save and re.search(r'(?<![a-z])ai(?![a-z])|人工智能', query, re.I):
                keyword = keyword or 'AI'
            if not same:
                self._reset_search()
                data = self.search = findings.Findings(query, speculative=source == 'asr')

                async def search():
                    if source == 'asr' and not (c.skydive.visible_chrome and c.skydive.owned_tab_selected):
                        return Result('failed', say='未定位到后台网页。')
                    token = findings.capture.set(data)
                    try:
                        result = await c.channel_task(tail, 'web', call_id, opened=bool(prefix))
                        if result.status != 'done':
                            data.headings = ()
                        elif not data.at and (data.speculative or c.action_brain):
                            return Result('failed', say='没有核实到指定搜索词的结果。')
                        return result
                    finally:
                        findings.capture.reset(token)
                job = self.search_job = self._job(search, source, 'search')
        if not job or (head and not query and not keyword):
            return self._job(lambda: asyncio.sleep(0, result=Result('failed', say='没有可核实的搜索结果。')),
                             source, 'missing-results')
        data = self.search
        if keyword:
            async def select():
                data.keyword = keyword
                if not data.selected():
                    # A fresh, scoped search is allowed only for a requested refinement.
                    if (data.headings and keyword.casefold() not in data.query.casefold() and c.skydive.owned_tab_selected
                            and time.monotonic() - data.at < 180 and not data.note):
                        narrowed = findings.Findings(data.query + ' ' + keyword, keyword=keyword, speculative=data.speculative)
                        token = findings.capture.set(narrowed)
                        try:
                            r = await c.channel_task('在 Google 搜索' + narrowed.query, 'web', call_id, opened=True)
                        finally:
                            findings.capture.reset(token)
                        if r.status != 'done':
                            return r
                        data.headings, data.at = narrowed.headings, narrowed.at
                    if not data.selected():
                        return Result('failed', say='已查到的标题里没有匹配项。')
                return Result('done')
            if keyword not in self.filter_jobs:
                self.filter_jobs[keyword] = self._job(select, source, 'filter')
            job = self.filter_jobs[keyword]
        if save:
            if not self.save_job:
                self.save_job = self._job(lambda: native.notes(c, data), source, 'notes-save')
            job = self.save_job
        return job

    def _use_previous(self, text):
        previous, self.follow_up = self.follow_up, None
        if not previous or self.queue.stopped or time.monotonic() - previous[0].created > 180:
            return
        head, save = zh.notes_request(text)
        if (save and (not head or re.search(r'^(?:打开|在|进入)\s*(?:访达|Finder)', head, re.I))
                or text.startswith('筛选结果 ') or (findings.topic(text) and not zh.web_search(text))):
            self.search, self.search_job, self.filter_jobs, self.save_job, self.picture_job = previous
            self.queue.epoch = self.epoch

    def _claim_sequence(self, parts: list[str]) -> list[asyncio.Future]:
        """Match a cumulative O5 request by position, never debounce individual actions."""
        jobs = []
        for part, (key, job) in zip(parts, self.delegated_nav):
            if (zh.single_open(part) or nav_key(part)) != key:
                break
            jobs.append(job)
        jobs.extend(self.claim(part, 'o5') for part in parts[len(jobs):])
        return jobs

    def clear_report(self):
        if self.report_id:
            self.front.bridge.fire('ui.card_close', id=self.report_id)
            self.report_id = None

    def stop_chat(self, *, flush=True):
        if self.chat_playback is not None:
            self.chat_playback.cancel()
        if self.chat_started and self.play_started and flush:
            self.front.bridge.fire('voice.flush')
        self.chat_queue = self.chat_playback = None
        self.chat_caption = ''
        self.chat_started = self.chat_muted = False

    def _stop_question_audio(self):
        if self.question_playback is not None:
            self.question_playback.cancel()
            self.question_playback = None
        if self.question_audio:
            self.front.bridge.fire('voice.flush')
            self.question_audio = False

    def clear_question(self):
        self._stop_question_audio()
        if self.question_id:
            self.front.bridge.fire('ui.choices_clear', id=self.question_id)
        self.question_id = self.question_epoch = None
        self.question_options = ()

    def answer_question(self, text: str, *, typed=False):
        """Bind the user's next words to the LivePilot queue entry waiting on act.ask."""
        if (not text.strip() or self.cancelled or not self.queue.waiting_question
                or (not typed and (self.question_epoch is None or self.epoch <= self.question_epoch))):
            return None
        # Resolve only unambiguous ordinal replies, never numbers inside free text.
        ordinal = re.fullmatch(r'(?:我)?(?:选|选择)?第([一二三四1-4])(?:个|项|个选项)?[。！!]*', text.strip())
        if ordinal and self.question_options:
            number = int(ordinal[1].translate(str.maketrans('一二三四', '1234')))
            if number <= len(self.question_options):
                text = self.question_options[number - 1]
        return self._resume_question(text, typed=typed)

    def choose_question(self, qid: str, index: int):
        """Resolve an app choice against the active question, never the event's text."""
        if (self.cancelled or not self.queue.waiting_question or not self.question_id
                or qid != self.question_id or type(index) is not int or not 0 <= index < len(self.question_options)):
            return None
        return self._resume_question(self.question_options[index])

    def _resume_question(self, text: str, *, typed=False):
        job = self.queue.answer(text)
        if job is not None:
            self.request.delegated = True
            # An answer starts its own VAD epoch. Preserve the original report
            # destination without overwriting the answer's late ASR transcript.
            if work := getattr(job, 'livepilot_work', None):
                self.resumed_request = work.request
                work.typed |= typed
                if refs := pointing.delegated.get():
                    work.referents = refs
            self.clear_question()
            self.front.bridge.fire("ui.status", text="")
            self.silence()
            self.watch(job, self.epoch)
            trace.emit('route', '用户回答转交后台任务', {'queue_id': getattr(getattr(job, 'livepilot_work', None), 'entry_id', None)})
        return job

    def claim(self, text: str, source: str, call_id: str | None = None, *, atomic: bool = False,
              early_app: str = '') -> asyncio.Future:
        if call_id in self.calls:
            return self.calls[call_id]
        from ..conductor import SKYDIVE_CANCEL, DELEGATE_CANCEL
        from .. import settings
        c = self.front.conductor
        if self.cancelled:
            return asyncio.create_task(asyncio.sleep(0, result=Result('cancelled')))
        if source == 'o5' and not zh.named_browser(text) and not zh.non_command(text):
            requested = zh.named_browser(self.transcribed)
            if requested and (zh.web_search(text) or c.skydive.browser_task(text) or zh.single_open(text) == zh.GOOGLE):
                # Keep the application constraint when a later delegate only contains the web clause.
                if zh.single_open(text) == zh.CHROME:
                    text = '打开 ' + requested
                else:
                    text = '用' + requested + '，' + text
        if SKYDIVE_CANCEL.fullmatch(text) and self.queue.worker and not any(t.waiting_answer for t in c.active()):
            c.stop_lane()
            c._interrupt_voice_action()
            return asyncio.create_task(asyncio.sleep(0, result=Result('cancelled')))
        now = time.monotonic()
        if getattr(c.skydive, 'livepilot_engine', None) is not None:
            from .early_open import split_open
            from .spoken_clause import PendingClause
            self.completed_work = None
            if self.reader_kind == 'result' and self.question_playback:
                self._stop_question_audio()
            prefix = None
            clause = None
            if source == 'o5' and not atomic:
                self._take_over_speculative(text)
                if getattr(self.front, '_in_speech', False):
                    self._last_dispatch_frame = len(self.front._utt)
                if self._early_open:
                    app, job = self._early_open
                    self._early_open = None
                    target, tail = split_open(text)
                    if app == target and not job.cancelled():
                        prefix = (job, tail)
                elif (self._open_candidate and self._open_with_tail and self._can_sample_open()
                      and len(self.front._utt) <= 140 and split_open(text) == (self._open_candidate, '')):
                    # A complete O5 launch corroborates an ASR prefix with a
                    # clear next step. This is a formal job, not a speculative one.
                    early_app = self._open_candidate
                    log.info('livepilot corroborated open epoch=%d elapsed_ms=%d', self.epoch, elapsed(self.started))
                log.info('livepilot delegate epoch=%d elapsed_ms=%d speaking=%s paired=%s', self.epoch,
                         elapsed(self.started), bool(getattr(self.front, '_in_speech', False)), bool(prefix))
            ordered = (not self.front._app_ask and not any(t.waiting_answer for t in c.active())
                       and (source == 'typed' or not (SKYDIVE_CANCEL.fullmatch(text) or DELEGATE_CANCEL.search(text))))
            if pending := self._pending_clause:
                prior = pending.job
                if (ordered and source == 'o5' and not atomic and call_id and prior and not prior.done()
                        and not self.queue.paused and not pending.ready.is_set() and now < pending.deadline
                        and prior.livepilot_work.request is self.request
                        and not prior.livepilot_work.correction and not prior.livepilot_work.hints
                        and pending.extend(text)):
                    self.queue.refresh_label(prior.livepilot_work, pending.goal)
                    if len(self.calls) >= 64:
                        self.calls.pop(next(iter(self.calls)))
                    self.calls[call_id] = prior
                    self.last_livepilot_goal = pending.goal
                    trace.emit('route', '补全尚未执行的操作参数', ref=call_id)
                    return prior
                self.finish_clause()
            if (ordered and source == 'o5' and not atomic and self.timing and not self.final
                    and getattr(self.front, '_in_speech', False) and getattr(self.front, 'asr', None)
                    and not self.replacing and not self.queue.paused and PendingClause.incomplete(text)):
                clause = PendingClause(text)
            self.request.update(self.transcribed, self.final)
            if source != 'prefix':
                self.request.delegated = True
            refs = pointing.delegated.get()
            if refs is None and source == 'o5' and self.timing and hasattr(self.front, '_pointing'):
                refs = self.front._pointing.refs  # same-epoch final transcript fallback
            work = Dispatch(self.request, call_id or '', early_app=early_app, typed=source == 'typed',
                            referents=refs or ())
            if self.replacing:
                work.correction = '用户已替换目标，之前未完成的目标全部作废'
                self.replacing = False
            # The serial queue owns ordering and failure propagation. Awaiting a
            # second, fixed predecessor here also deadlocks a reordered queue.
            def make_run(goal):
                async def run():
                    token = current.set(work)
                    try:
                        actual = goal
                        if prefix and goal == text and not work.correction and not work.hints:
                            prior, tail = prefix
                            if prior.done() and not prior.cancelled() and prior.result().status == 'done':
                                if not tail:
                                    if row := prior.livepilot_work.record:
                                        work.record = dict(row, call_id=work.call, queue_id=work.entry_id)
                                    return prior.result()
                                actual = tail
                        if clause and goal == text and not work.correction and not work.hints:
                            actual = await clause.resolve(work.request)
                            if actual != goal and work.queue is not None:
                                work.queue.refresh_label(work, actual)
                            if self._pending_clause is clause:
                                self.finish_clause()
                                self.last_livepilot_goal = actual
                        if work.early_app:
                            # Do not fall through to a general Brain request if a
                            # confirmation appeared while waiting for the lane.
                            result = await c.voice_action(actual, early=True) or Result('failed')
                        elif source == 'typed':
                            result = await c.voice_action(actual, typed=True) or Result('failed', say='这条操作没有执行。')
                        else:
                            result = await self._run(actual, source, call_id)
                        if source == 'prefix' and work.early_app and result.status == 'failed':
                            # The real delegate will observe and handle the full goal.
                            result.queue_policy = 'skip'
                        return result
                    finally:
                        current.reset(token)
                return run

            opening = zh.single_open(text)
            task = self._job(make_run(text), source, 'action' if ordered else '',
                             independent=bool(opening and opening not in (zh.GOOGLE, zh.BACKGROUND_GOOGLE)),
                             text=text, rebind=make_run, work=work)
            task.livepilot_work = work
            if clause:
                clause.job = task
                self._pending_clause = clause
            if source == 'o5' and not atomic:
                self.last_livepilot_goal = text
            if source == 'asr' and task not in self.speculative_claims:
                self.speculative_claims[task] = (text, now)
            if ordered:
                self.pending_action = task
            if call_id:
                if len(self.calls) >= 64:
                    self.calls.pop(next(iter(self.calls)))
                self.calls[call_id] = task
            return task
        key = nav_key(text)
        # A compound Chrome navigation sentence may be delegated as one whole
        # call after ASR has already queued each clause. Reuse those exact
        # receipts instead of creating a second Brain task for the same work.
        if source == 'o5' and not key and not zh.wants_report(text):
            scoped, tail = zh.chrome_navigation(text, final=True)
            if scoped and not tail and all(nav_key(part) for part in scoped):
                existing = self._existing_sequence(scoped)
                if existing:
                    task = self._navigation_result_jobs(existing)
                    if ordered := (not self.front._app_ask and not any(t.waiting_answer for t in c.active())):
                        self.pending_action = task
                    if call_id:
                        self.calls[call_id] = task
                    return task
        # Dependencies are scoped to one utterance. The next VAD start drops this tail, so a new
        # command can still preempt Brain. Never put stop, corrections or answers behind a tool.
        ordered = (not self.front._app_ask and not any(t.waiting_answer for t in c.active())
                   and not (SKYDIVE_CANCEL.fullmatch(text) or DELEGATE_CANCEL.search(text)
                            or re.match(r'^(?:不对|不是|改成|改为|换成|哦不|等等)', text))
                   and (bool(key) or operation(c.skydive, text)))
        previous = self.pending_action if ordered else None
        if ordered and self.follow_up:
            self._use_previous(text)
        if source == 'o5':
            if not atomic:
                # Only a delegate that overlaps a still-live speculative clause may
                # take over its failure report. A later, unrelated user request must
                # keep its own error visible.
                self._take_over_speculative(text)
            if key and re.match(r'^(?:请|帮我|在|用|给我|嗯|呃|那个|，|,|\s)*后台', self.transcribed):
                if key == 'open:chrome':
                    text = zh.BACKGROUND_CHROME
                elif key == 'open:google':
                    text = zh.BACKGROUND_GOOGLE
                elif key == 'open:finder':
                    text = zh.BACKGROUND_FINDER
            if (self.transcribed and re.match(r'^(?:请|帮我|在|用|给我)*后台', self.transcribed)
                    and zh.web_search(text) and '后台' not in text):
                text = '在后台' + text
            log.info('delegate epoch=%d elapsed_ms=%d chars=%d early=%d', self.epoch,
                     1000*(now-self.started), len(text), len(self.consumed))
        task = None
        explore_mode = settings.cua_mode() == 'explore' and source == 'o5' and not atomic
        if (explore_mode and ordered and not key and c.skydive.native and not settings.get('behavior.confirm_all')
                and not zh.wants_report(text) and not self.delegated_tail):
            # O5 may rephrase a sealed ASR clause or combine several into one call.
            # Reuse their receipts before handing whole goals to the exploration model.
            parts = zh.early_commands(text, final=True, complete=True)
            if parts and all(nav_key(part) for part in parts):
                if len(parts) == 1:
                    text = parts[0]
                    key = nav_key(text)
                else:
                    task = self._navigation_result(parts)
        if task is None and not key and ordered and source == 'o5' and zh.named_browser(text):
            self.delegated_tail = True
            async def named_goal():
                prior = await previous if previous else None
                if prior and prior.status != 'done':
                    return prior
                return await c.explore(text, call_id, prior=prior)
            task = self._job(named_goal, source, 'explore')
        if task is None and explore_mode and not key:
            # A single dependency for the whole goal, never precompute its intermediate actions.
            from .explore import is_goal
            pair = zh.split_web_finder(text)
            prefix, tail = zh.opening_prefix(text, final=True)
            implicit_finder_prefix = False
            if (not pair and not prefix and self.pending_open and self.open_key == 'open:finder'):
                # O5 often omits the already spoken app name and paraphrases
                # “进入下载目录” as “打开下载目录”. Recover that setup prefix
                # before the generic exploration route sees the whole goal.
                folder, rest = zh.folder_prefix(text, final=True)
                if folder:
                    prefix, tail = ['进入' + folder + '目录'], rest
                    implicit_finder_prefix = True
            dispatched = set(self.consumed) | {k for k, _ in self.delegated_nav}
            reused_prefix = bool(prefix and tail and any(nav_key(part) in dispatched for part in prefix))
            if ordered and is_goal(c.skydive, text) and not reused_prefix and not implicit_finder_prefix:
                self.delegated_tail = True
                if self.final and zh.finder_display(self.transcribed) and not zh.finder_display(text):
                    text += '，将结果展示在卡片上'
                if self.final and re.search('几个|几份|多少|统计|数一下', self.transcribed) and 'PDF' in text.upper():
                    text += '，统计 PDF 数量并说明核实范围'
                async def explore():
                    prior = await previous if previous else None
                    if prior and prior.status != 'done':
                        return prior
                    return await c.explore(text, call_id, prior=prior)
                task = self._job(explore, source, 'explore')
            elif not reused_prefix and not implicit_finder_prefix:
                task = self._job(lambda: self._run(text, source, call_id), source, 'action' if ordered else '')
        if (task is None and ordered and c.skydive.native and not settings.get('behavior.confirm_all')
                and not key and not zh.wants_report(text)):
            task = self._parts(text, source, call_id)
        if task is None and source == 'o5' and not key:
            pair = zh.split_web_finder(text)
            reuse_finder = False
            # Preserve output requirements that the front heard in a longer
            # cumulative transcript when O5 delegates a shortened goal.
            if self.final and zh.finder_display(self.transcribed) and not zh.finder_display(text):
                text += '，将结果展示在卡片上'
            if self.final and re.search('几个|几份|多少|统计|数一下', self.transcribed) and 'PDF' in text.upper():
                text += '，统计 PDF 数量并说明核实范围'
            prefix, tail = zh.opening_prefix(pair[0] if pair else text, final=True)
            # O5 often says “打开 Google 搜索页面” after the prefix was already
            # dispatched. The tail is only a restatement of the page destination.
            if prefix and re.fullmatch(r'(?:搜索|打开)\s*(?:页面|网页)', tail or ''):
                tail = ''
            if not pair and not prefix and self.pending_open and self.open_key == 'open:finder':
                folder, rest = zh.folder_prefix(text, final=True)
                if folder:
                    prefix, tail = ['进入' + folder + '目录'], rest
                    ordered, previous = True, self.pending_action
                elif re.match(r'^(?:然后|接着|再|请|帮我|在访达里|在当前目录|在这个目录|\s)*(?:查找|找一下|找找|统计|看看有没有)', text) and not zh.non_command(text):
                    # The front may delegate only the remaining clause, without the app name.
                    ordered, previous = True, self.pending_action
                    prefix = [zh.FINDER]
                    reuse_finder = True
            if tail and not pair and (zh.FINDER in prefix or any(zh.finder_folder(x) for x in prefix)) and self.final and zh.finder_display(self.transcribed) and not zh.finder_display(tail):
                # Preserve only the requested output medium, never ASR-supplied tool arguments.
                tail += '，将结果展示在卡片上'
            if not pair and not prefix and zh.web_search(text):
                # The delegate retains the site, full request and any read-out instruction.
                self.delegated_tail = True
            if (ordered and not zh.explicit_native(text) and not settings.get('behavior.confirm_all') and not self.front._app_ask
                    and not any(t.waiting_answer for t in c.active()) and c.skydive.native and c.skydive.browser
                    and (pair or prefix or (self.pending_open and operation(c.skydive, text)))):
                # A single compound delegate may arrive long after the first clause. Pair before
                # yielding so a final ASR update cannot race the remainder or interrupt its Brain.
                self.delegated_tail = bool(tail or pair)
                jobs = [] if reuse_finder else self._claim_sequence(prefix)
                if self.pending_open and self.pending_open not in jobs:
                    jobs.append(self.pending_open)
                if previous and previous not in jobs and zh.FINDER not in prefix:
                    jobs.insert(0, previous)
                task = self._job(lambda: self._continue(jobs, prefix, tail, pair, call_id, goal=text), source, 'tail')
        if task is None and source == "o5" and not key and not zh.wants_report(text):
            # Some gateway revisions return one tool call for an entire navigation sequence.
            # Pair each clause with its partial counterpart rather than replaying the whole task.
            parts = zh.early_commands(text, final=True, complete=True)
            if len(parts) > 1 and all(nav_key(x) for x in parts):
                task = self._navigation_result(parts)
        if key:
            for entry in self.claims:
                if entry.source != source and entry.key == key:
                    self.claims.remove(entry)
                    task = entry.result
                    ordered = False  # pairing an older prefix must not move the tail backwards
                    break
        if task is None:
            # Opening the isolated Google page is safe to retry after a visible Chrome
            # launch failed. A later browser task can still use the owned backend even
            # when the user's display is locked or the visible profile was unavailable.
            independent = key.startswith('open:') or zh.explicit_native(text)
            finder_layout = key.startswith('window:') and self.open_key == 'open:finder' and self.pending_open
            dependency = self.pending_open if finder_layout else previous if zh.finder_folder(text) else None
            task = self._job(lambda: self._run(text, source, call_id, dependency), source,
                             (key or 'action') if ordered else '', independent=independent)
            if key.startswith('open:'):
                self.open_key = key
            if key.startswith(('open:', 'finder:')):
                self.pending_open = task
            if key:
                self.claims.append(Claim(now, key, source, task))
        if source == 'asr' and task not in self.speculative_claims:
            self.speculative_claims[task] = (text, now)
        if key and source == 'o5' and len(self.delegated_nav) < 64:
            self.delegated_nav.append((zh.single_open(text) or key, task))
        if ordered:
            self.pending_action = task
        if call_id:
            if len(self.calls) >= 64:
                self.calls.pop(next(iter(self.calls)))
            self.calls[call_id] = task
        return task

    def _existing_sequence(self, parts: list[str]) -> list[asyncio.Future]:
        jobs: list[asyncio.Future] = []
        for part in parts:
            key = zh.single_open(part) or nav_key(part)
            job = next((entry.result for entry in reversed(self.claims) if entry.key == key), None)
            if job is None:
                return []
            jobs.append(job)
        return jobs

    def _navigation_result_jobs(self, tasks: list[asyncio.Future]):
        async def collect():
            results = await asyncio.gather(*tasks)
            return next((r for r in results if r.status != 'done'), results[-1])

        return asyncio.create_task(collect())

    def _navigation_result(self, parts):
        return self._navigation_result_jobs(self._claim_sequence(parts))

    async def _continue(self, jobs, prefix, tail, pair, call_id, goal=None):
        c = self.front.conductor
        result = Result('cancelled')

        async def run_finder_tail(text, prior, full_goal=None):
            """Keep simple gestures pinned to the selected Finder window.

            Search, inspection, and cross-application work must retain the verified
            Finder window as context while using the general exploration Brain. The
            isolated channel deliberately exposes too few tools for those goals.
            """
            from .. import settings
            from .explore import local_search
            window = getattr(prior, 'finder_window', None)
            if not window:
                return Result('failed', say='没有定位到可见的访达窗口。')
            if settings.cua_mode() == 'explore' and (local_search(text) or not zh.finder_gesture(text)):
                return await c.explore(full_goal or text, call_id, prior=prior)
            target_text = full_goal or text if local_search(text) else text
            return await c.channel_task(target_text, 'finder', call_id, opened=True, finder_window=window)

        for job in jobs:
            result = await job
            if result.status != 'done':
                return result
        if self.cancelled:
            return Result('cancelled')
        if tail:
            if pair or prefix:
                # A plain Finder gesture stays isolated. A search, inspection, or
                # cross-application tail needs the full exploration tool set, with the
                # already verified Finder window passed as context.
                finder = any(x in (zh.FINDER, zh.BACKGROUND_FINDER) or zh.finder_folder(x) for x in prefix)
                if finder:
                    # Keep the complete goal in the model context so it can account
                    # for output requirements. Mark the verified setup separately so
                    # the exploration prompt can tell the model what is already done.
                    result.completed_setup = '、'.join(prefix)
                    result = await run_finder_tail(tail, result, full_goal=goal)
                elif any(zh.local_launch(part) for part in prefix):
                    result.completed_setup = '、'.join(prefix)
                    return await c.explore(goal or tail, call_id, prior=result)
                else:
                    result = await c.channel_task(tail, 'web', call_id, opened=bool(prefix))
            else:
                return await c.delegate(tail, call_id=call_id)
        if not pair or result.status in ('cancelled', 'need_input'):
            return result
        if self.cancelled or any(t.waiting_answer for t in c.active()):
            return Result('cancelled')
        if result.status != 'done':
            return Result('failed', say='网页操作没能核验，访达步骤未执行。')
        # An explicit web → Finder split keeps the Finder channel isolated. It
        # has no prior Finder receipt to carry into a general exploration task.
        local = await c.channel_task(pair[1], 'finder', call_id)
        if local.status == 'done' and result.say:
            local.say = '。'.join(filter(None, [result.say, local.say]))
        return local

    async def _run(self, text, source, call_id, previous=None):
        c = self.front.conductor
        livepilot = getattr(c.skydive, 'livepilot_engine', None) is not None
        if not livepilot and c.skydive.native and (zh.single_open(text) == zh.NOTES or zh.local_notes(text)):
            from . import native
            return await native.notes(c, None)
        if previous:
            r = await previous
            if r.status != 'done':
                return r
        if self.cancelled:
            return Result("cancelled")
        if not livepilot and (source == "asr" or previous):
            window = getattr(r, 'finder_window', None) if previous else None
            if previous and not window:
                return Result('failed', say='没有定位到可见的访达窗口。')
            r = await c.voice_action(text, early=True, finder_window=window)
            return r
        return await c.delegate(text, call_id=call_id)
