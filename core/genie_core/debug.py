"""Opt-in, ephemeral tracing. Only the local debug window subscribes, never the journal/logger."""
from __future__ import annotations

import asyncio
import base64
import contextvars
import itertools
import json
import logging
import math
import re
import sys
import threading
import time
import traceback
from array import array
from collections import deque
from contextlib import contextmanager
from itertools import islice

# Child tasks inherit the initiating turn even when a second utterance interrupts it.
turn = contextvars.ContextVar('debug_turn', default='')
task = contextvars.ContextVar('debug_task', default='')
# A queue id can restart at 1, and a single speech turn can contain multiple jobs.
# Propagate only opaque identifiers to the planner and its async Bridge calls.
dispatch = contextvars.ContextVar('debug_dispatch', default=None)
private_task = contextvars.ContextVar('debug_private', default=None)
_ids = itertools.count(1)
_local = threading.local()

AUDIO_BUCKETS = 96
MAX_AUDIO_SECONDS = 30


def next_id(prefix='R'):
    return f'{prefix}{next(_ids):03d}'


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 1)


_mask = '••••••'
_sensitive = re.compile(r'(?i)password|passphrase|passwd|authorization|cookie|api[._ -]?key|secret|credential|private_key|^(?:.*[._-])?token$|密码|密钥|验证码')
_inline = re.compile(r'''(?ix)(?:bearer\s+|(?:token|authorization|api[._\s-]?key|password|secret|cookie|密码|密钥|验证码)["']?\s*(?:[:=：]|是)\s*["']?(?:bearer\s+)?)[^\s&"',;}]+|(?:sk-|o5g_|ghp_|xox[baprs]-)[\w-]{6,}|[A-Za-z0-9+/]{180,}={0,2}''')


_spoken_number = re.compile(r'(?:[\d零一二三四五六七八九幺两〇][\s,，、。-]*){4,}')


def log_text(text, lane):
    """Keep raw input out of Skydive console logs without changing delivered tool arguments."""
    if not lane or not isinstance(text, str):
        return text
    if re.search(r'输入(?!框)|键入|填入|填写|验证码|密码|密钥|手机号|\btype\b', text, re.I):
        return '[输入已隐藏]'
    return _spoken_number.sub(_mask, _inline.sub(_mask, text))


def _secret_values():
    try:
        from . import settings
        return [s for k in ('front.api_key', 'brain.api_key', 'asr.api_key') if (s := settings.get(k))]
    except Exception:
        return []


def _debug_media(data, lane, title):
    """Keep a bounded screenshot copy for the opt-in local debug console only."""
    if lane not in ('tool', 'system') or not isinstance(data, dict):
        return None
    if 'see.screenshot' not in str(title) or not isinstance(data.get('jpeg_b64'), str):
        return None
    encoded = data['jpeg_b64']
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        return None
    # A normal desktop JPEG is much smaller. Refuse unexpectedly large media so
    # one trace row cannot exhaust the in-memory debug window or an export.
    if not raw or len(raw) > 2 * 1024 * 1024:
        return None
    media = {'type': 'image', 'mime': 'image/jpeg', 'b64': encoded, 'bytes': len(raw)}
    for key in ('rect', 'pixels'):
        value = data.get(key)
        if isinstance(value, (list, tuple)) and len(value) <= 8:
            media[key] = list(value)
    return media


def _clean(value, secrets, budget, depth=0):
    if depth > 10 or budget[0] <= 0:
        return '… [截断]'
    budget[0] -= 8
    if isinstance(value, str):
        # Bound work even for large OCR / HTML. Do not retain the source object.
        n = min(16384, max(0, budget[0]))
        s = value[:n + 512]
        for key in secrets:
            s = s.replace(key, _mask)
        s = _inline.sub(_mask, s)
        budget[0] -= min(n, len(s))
        return s[:n] + ('… [截断]' if len(value) > n else '')
    if isinstance(value, bytes):
        return f'[{len(value)} bytes]'
    if isinstance(value, dict):
        if str(value.get('name', '')).startswith(('vault_', 'secret_')):
            return '[密钥库已省略]'
        if value.get('type') in ('image', 'audio', 'base64', 'document'):
            return {'type': value['type'], 'content': '[媒体已省略]'}
        if value.get('type') in ('thinking', 'redacted_thinking'):
            return '[推理内容已省略]'
        out = {}
        for k, v in islice(value.items(), 100):
            if budget[0] <= 0:
                out['…'] = '已截断'
                break
            name = _clean(str(k)[:128], secrets, budget, depth + 1)
            if _sensitive.search(name) or name.lower() in (
                    'signature', 'headers', 'env', 'audio_base64', 'video_frames', 'jpeg', 'jpeg_b64', 'base64', 'pcm',
                    'tts_prompt_audio', 'audio', 'frame', 'reasoning', 'reasoning_content'):
                out[name] = _mask
            elif name == 'data' and isinstance(v, str) and v.startswith('data:'):
                out[name] = '[媒体已省略]'
            else:
                out[name] = _clean(v, secrets, budget, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value[:100]:
            if budget[0] <= 0:
                break
            out.append(_clean(item, secrets, budget, depth + 1))
        if len(out) < len(value):
            out.append(f'… [省略 {len(value) - len(out)} 项]')
        return out
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value if value is None or isinstance(value, (bool, float, int)) else f'[{type(value).__name__}]'


def _f32_clip(pcm, sample_rate, *, kind, lane, label, at=None, group='', task_name='', meta=None):
    """Convert mono f32le PCM into a small, playable s16le clip with waveform peaks."""
    if not isinstance(pcm, (bytes, bytearray, memoryview)):
        return None
    raw = bytes(pcm)
    usable = len(raw) - (len(raw) % 4)
    if usable < 4 * 32 or sample_rate <= 0:
        return None
    floats = array('f')
    try:
        floats.frombytes(raw[:usable])
    except (TypeError, ValueError):
        return None
    if sys.byteorder != 'little':
        floats.byteswap()
    cap = max(32, int(sample_rate * MAX_AUDIO_SECONDS))
    if len(floats) > cap:
        floats = floats[:cap]
    n = len(floats)
    if n < 32:
        return None

    pcm16 = array('h')
    append = pcm16.append
    peaks = [0.0] * AUDIO_BUCKETS
    max_amp = 0
    sum_sq = 0.0
    for i, original in enumerate(floats):
        x = original if math.isfinite(original) else 0.0
        if x > 1.0:
            x = 1.0
        elif x < -1.0:
            x = -1.0
        s = int(x * 32767.0)
        append(s)
        amp = abs(s)
        if amp > max_amp:
            max_amp = amp
        sum_sq += x * x
        bucket = (i * AUDIO_BUCKETS) // n
        if amp > peaks[bucket]:
            peaks[bucket] = amp
    if sys.byteorder != 'little':
        pcm16.byteswap()
    s16 = pcm16.tobytes()
    denom = float(max_amp or 1)
    secrets = _secret_values()
    safe_label = _clean(str(label or '音频'), secrets, [248])
    safe_meta = _clean(meta or {}, secrets, [4096])
    return {
        'id': next_id('A'),
        'kind': kind,
        'lane': lane,
        'module': 'audio',
        'origin': 'audio',
        'label': safe_label,
        'at': int(at if at is not None else time.time() * 1000),
        'durationMs': round(n * 1000.0 / sample_rate, 1),
        'sampleRate': int(sample_rate),
        'channels': 1,
        'encoding': 'pcm_s16le',
        'bytes': len(s16),
        'pcm': base64.b64encode(s16).decode('ascii'),
        'peaks': [round(v / denom, 3) for v in peaks],
        'peak': round(max_amp / 32768.0, 4),
        'rms': round(math.sqrt(sum_sq / n), 4),
        'group': group,
        'task': task_name,
        'meta': safe_meta,
    }


class Trace:
    def __init__(self):
        self.key = ''
        self.pending = deque(maxlen=96)
        self.pending_audio = deque(maxlen=32)
        self.lost = 0
        self.audio_lost = 0
        self.audio_count = 0
        self.audio_bytes = 0
        self.audio_enabled = True
        self.worker = None
        self.stats = {}
        self._clock = {}
        self._calls = {}
        self.current = ''
        self._lock = threading.RLock()
        self._log_handler = None
        self._mic_pre = deque(maxlen=2)
        self._mic_active = False
        self._mic_chunks = []
        self._mic_at = 0
        self._mic_bytes = 0
        self._mic_silence = 0
        self._mic_group = ''
        self._mic_task = ''
        self._mic_last = 0.0
        self._o5_pcm = None
        self._o5_at = 0
        self._o5_group = ''
        self._o5_task = ''
        self._o5_text = ''
        self._play_pcm = None
        self._play_at = 0
        self._play_group = ''
        self._play_task = ''
        self._play_text = ''

    def _audio_allowed(self):
        return bool(self.key and self.audio_enabled and not private_task.get())

    def emit(self, lane, title, data=None, *, level='', ms=None, ref='', group=None, preview='',
             origin='', module=''):
        if not self.key or getattr(_local, 'emitting', False):
            return
        _local.emitting = True
        try:
            secrets = _secret_values()
            if private_task.get():
                preview = data = '[涉及密钥库，本任务后续内容已隐藏]'
            row = dict(at=int(time.time() * 1000), lane=lane, title=title, level=level, ms=ms,
                       group=turn.get() if group is None else group, task=task.get(), ref=ref,
                       preview=_clean(preview, secrets, [248]) if isinstance(preview, str) else '',
                       origin=origin, module=module or lane)
            if link := dispatch.get():
                row['link'] = link
            row['data'] = data  # truncate large payloads after preserving correlation metadata
            media = None if private_task.get() else _debug_media(data, lane, title)
            cleaned = _clean(row, secrets, [32768])
            # _clean intentionally masks all base64 fields. Attach this one
            # bounded screenshot after cleaning so the debug UI can preview it.
            if media is not None:
                cleaned['media'] = media
            with self._lock:
                if len(self.pending) == self.pending.maxlen:
                    self.lost += 1
                self.pending.append(cleaned)
        except Exception:
            self.lost += 1  # telemetry must never break a model or tool call
        finally:
            _local.emitting = False

    def _append_clip(self, clip):
        if not clip or not self.key:
            return
        with self._lock:
            if len(self.pending_audio) == self.pending_audio.maxlen:
                self.audio_lost += 1
            self.pending_audio.append(clip)
            self.audio_count += 1
            self.audio_bytes += int(clip.get('bytes') or 0)

    def _clear_audio_buffers(self):
        self._mic_pre.clear()
        self._mic_active = False
        self._mic_chunks = []
        self._mic_bytes = self._mic_silence = 0
        self._mic_group = self._mic_task = ''
        self._mic_last = 0.0
        self._o5_pcm = None
        self._o5_text = self._o5_group = self._o5_task = ''
        self._play_pcm = None
        self._play_text = self._play_group = self._play_task = ''

    def flush_mic(self):
        if not self._mic_active:
            return
        chunks = self._mic_chunks
        at, group, task_name = self._mic_at, self._mic_group, self._mic_task
        self._mic_active = False
        self._mic_chunks = []
        self._mic_bytes = self._mic_silence = 0
        self._mic_group = self._mic_task = ''
        self._mic_pre.clear()
        if chunks and self._audio_allowed():
            clip = _f32_clip(b''.join(chunks), 16000, kind='mic', lane='audio_mic',
                             label='麦克风输入', at=at, group=group, task_name=task_name,
                             meta={'source': 'App VoiceIO · 16 kHz mono'})
            self._append_clip(clip)

    def audio_mic(self, pcm, levels=None, threshold=-38.0, sample_rate=16000):
        """Capture VAD-segmented microphone utterances as playable clips."""
        if not self._audio_allowed():
            return
        if not isinstance(pcm, (bytes, bytearray, memoryview)):
            return
        raw = bytes(pcm)
        if not raw:
            return
        levels = levels or []
        voiced = False
        for value in levels:
            try:
                if math.isfinite(float(value)) and float(value) > float(threshold):
                    voiced = True
                    break
            except (TypeError, ValueError):
                continue
        now = time.time()
        group = turn.get()
        if self._mic_active and (self._mic_group != group or (self._mic_last and now - self._mic_last > 1.5)):
            self.flush_mic()
        chunk_sec = len(raw) / 4.0 / sample_rate
        if not self._mic_active:
            if not voiced:
                self._mic_pre.append(raw)
                return
            pre = list(self._mic_pre)
            self._mic_chunks = pre
            self._mic_at = int((now - (len(pre) + 1) * chunk_sec) * 1000)
            self._mic_active = True
            self._mic_group = group
            self._mic_task = task.get()
            self._mic_bytes = sum(len(x) for x in pre)
            self._mic_silence = 0
            self._mic_pre.clear()
        self._mic_chunks.append(raw)
        self._mic_bytes += len(raw)
        self._mic_last = now
        if voiced:
            self._mic_silence = 0
        else:
            self._mic_silence += 1
        if self._mic_silence >= 3 or self._mic_bytes >= sample_rate * 4 * 12:
            self.flush_mic()

    def _flush_o5_audio(self):
        if self._o5_pcm is None:
            return
        pcm, at, group, task_name, text = self._o5_pcm, self._o5_at, self._o5_group, self._o5_task, self._o5_text
        self._o5_pcm = None
        self._o5_text = self._o5_group = self._o5_task = ''
        if len(pcm) >= 128 and self._audio_allowed():
            label = ('O5 原始语音 · ' + text[:36]) if text.strip() else 'O5 原始语音'
            clip = _f32_clip(pcm, 24000, kind='o5_output', lane='audio_o5', label=label,
                             at=at, group=group, task_name=task_name,
                             meta={'text': text[:4000], 'source': 'O5 response.spoken.delta · 24 kHz mono'})
            self._append_clip(clip)

    def audio_o5(self, pcm, text=''):
        if not self._audio_allowed() or not isinstance(pcm, (bytes, bytearray, memoryview)):
            return
        raw = bytes(pcm)
        if len(raw) < 4:
            return
        group = turn.get()
        if self._o5_pcm is not None and self._o5_group != group:
            self._flush_o5_audio()
        if self._o5_pcm is None:
            self._o5_pcm = bytearray()
            self._o5_at = int(time.time() * 1000)
            self._o5_group = group
            self._o5_task = task.get()
            self._o5_text = ''
        self._o5_pcm.extend(raw)
        if text:
            self._o5_text = (self._o5_text + text)[:4000]
        if len(self._o5_pcm) >= 24000 * 4 * MAX_AUDIO_SECONDS:
            self._flush_o5_audio()

    def audio_play_pcm(self, pcm, *, text='', sample_rate=24000):
        if not self._audio_allowed() or not isinstance(pcm, (bytes, bytearray, memoryview)):
            return
        raw = bytes(pcm)
        if len(raw) < 128:
            return
        group = turn.get()
        if self._play_pcm is not None and self._play_group != group:
            self.flush_playback()
        if self._play_pcm is None:
            self._play_pcm = bytearray()
            self._play_at = int(time.time() * 1000)
            self._play_group = group
            self._play_task = task.get()
            self._play_text = ''
        self._play_pcm.extend(raw)
        if text:
            self._play_text = (self._play_text + str(text))[:4000]
        if len(self._play_pcm) >= sample_rate * 4 * MAX_AUDIO_SECONDS:
            self.flush_playback()

    def audio_play_b64(self, audio_b64, *, text='', sample_rate=24000):
        if not self._audio_allowed() or not isinstance(audio_b64, str) or not audio_b64:
            return
        try:
            pcm = base64.b64decode(audio_b64)
        except Exception:
            return
        self.audio_play_pcm(pcm, text=text, sample_rate=sample_rate)

    def flush_playback(self, label=''):
        if self._play_pcm is None:
            return
        pcm, at, group, task_name, text = self._play_pcm, self._play_at, self._play_group, self._play_task, self._play_text
        self._play_pcm = None
        self._play_text = self._play_group = self._play_task = ''
        if len(pcm) >= 128 and self._audio_allowed():
            clip = _f32_clip(pcm, 24000, kind='playback', lane='audio_play',
                             label=label or 'App 播放音频', at=at, group=group, task_name=task_name,
                             meta={'text': text[:4000], 'source': 'voice.play → App VoiceIO · 24 kHz mono'})
            self._append_clip(clip)

    def _install_logging(self):
        if self._log_handler is not None:
            return
        handler = _TraceLogHandler(self)
        logging.getLogger().addHandler(handler)
        self._log_handler = handler

    def _uninstall_logging(self):
        if self._log_handler is None:
            return
        logging.getLogger().removeHandler(self._log_handler)
        self._log_handler = None

    @contextmanager
    def span(self, lane, name, args, *, ref='', preview='', origin='', module=''):
        if not self.key:
            yield None
            return
        start = time.monotonic()
        ref = ref or next_id('C')
        key = self.key
        self.emit(lane, name + ' · 调用', args, ref=ref, preview=preview, origin=origin, module=module)
        result = {}
        try:
            yield result
        except (asyncio.CancelledError, Exception) as exc:
            if self.key == key:
                cancel = isinstance(exc, asyncio.CancelledError)
                self.emit(lane, name + (' · 取消' if cancel else ' · 失败'),
                          {'error': type(exc).__name__, 'message': str(exc)},
                          level='warn' if cancel else 'error', ref=ref, ms=elapsed(start), preview=str(exc),
                          origin=origin, module=module)
            raise
        else:
            if self.key == key:
                self.emit(lane, name + ' · 返回', ref=ref, ms=elapsed(start), origin=origin,
                          module=module, **result)

    def reset(self):
        self.key = ''
        if self.worker:
            self.worker.cancel()
            self.worker = None
        self._uninstall_logging()
        with self._lock:
            self.pending.clear()
            self.pending_audio.clear()
            self.lost = 0
            self.audio_lost = 0
            self.audio_count = 0
            self.audio_bytes = 0
        self._clear_audio_buffers()
        self.session(flush_audio=False)

    def session(self, *, flush_audio=True):
        if flush_audio:
            self.flush_mic()
            self._flush_o5_audio()
            self.flush_playback()
        else:
            self._clear_audio_buffers()
        self._calls.clear()
        self._clock.clear()
        self.stats.clear()
        self.current = ''

    def begin(self):
        self.current = turn.get()
        self.stats.pop('first', None)
        self.stats.pop('play', None)

    def marked(self, what):
        return what in self._clock.get(turn.get(), {})

    def mark(self, what, *, group=None):
        group = turn.get() if group is None else group
        if not self.key:
            return None
        if group not in self._clock and len(self._clock) >= 64:
            self._clock.pop(next(iter(self._clock)))
        clock = self._clock.setdefault(group, {})
        if what in clock:
            return None
        clock[what] = time.monotonic()
        base = clock.get('end')
        if base is not None and what in ('first', 'play'):
            ms = elapsed(base)
            if group == self.current:
                self.stats[what] = ms
            return ms
        return None

    def o5(self, e, client):
        """Observe once on the wire, before Skydive may buffer or replay an event."""
        if not self.key:
            return
        kind = e.get('type', '')
        if kind == 'response.unit.started':
            self.emit('front', 'O5 输出单元开始', {'unit': e.get('unit_index')},
                      origin='o5', module='o5', preview=f'unit {e.get("unit_index", "—")}')
        elif kind == 'response.unit.committed':
            unit = e.get('unit_index')
            self.stats.update(committed=unit)
            self.emit('front', 'O5 输出单元完成', {'unit': unit},
                      origin='o5', module='o5', preview=f'unit {unit if unit is not None else "—"}')
        elif kind == 'response.spoken.delta':
            text = ''.join(s.get('text') or '' for s in e.get('steps') or [] if s.get('kind') == 'text')
            audio = e.get('_audio') or b''
            size = len(audio)
            if audio:
                self.audio_o5(audio, text)
            if text or size:
                first = not self.marked('first')
                ms = self.mark('first')
                self.emit('front', '首个输出片段' if first else '输出片段',
                          dict(text=text, audio_bytes=size, unit=e.get('unit_index')), preview=text or f'音频 {size} B',
                          ms=ms, origin='o5', module='o5')
        elif kind == 'response.spoken.end':
            self._flush_o5_audio()
            if self._play_pcm is not None:
                try:
                    asyncio.get_running_loop().call_later(0.18, self.flush_playback)
                except RuntimeError:
                    self.flush_playback()
            if e.get('full_text') or e.get('reason') != 'listen':
                self.emit('front', '前台输出',
                          {'text': e.get('full_text'), 'reason': e.get('reason'), 'unit': e.get('unit_index')},
                          preview=e.get('full_text') or e.get('reason'), origin='o5', module='o5')
        elif kind == 'response.tool_call.begin':
            call = e.get('call') if isinstance(e.get('call'), dict) else {}
            self.emit('front', 'O5 准备调用工具',
                      {'call_id': e.get('tool_call_id'), 'name': call.get('name')},
                      ref=e.get('tool_call_id') or '', preview=call.get('name') or '', origin='o5', module='o5')
        elif kind == 'response.tool_call.done':
            from .o5.client import parse_tool_call
            name, args = parse_tool_call(e)
            ref = e.get('tool_call_id') or ''
            if len(self._calls) >= 64:
                self._calls.pop(next(iter(self._calls)))
            self._calls[ref] = (time.monotonic(), turn.get())
            self.emit('tool', f'O5 → {name or "未知工具"}', {'arguments': args, 'error': e.get('error'), 'unit': e.get('unit_index')},
                      ref=ref, level='error' if e.get('error') else '', preview=args.get('task', ''),
                      origin='o5', module='o5')
        elif kind == 'session.created':
            self.emit('front', 'O5 会话已建立',
                      {'session_id': e.get('session_id'), 'model': e.get('model'), 'config': e.get('session_config')},
                      preview=(e.get('model') or {}).get('profile_id') if isinstance(e.get('model'), dict) else '',
                      origin='o5', module='o5')
        elif kind == 'session.closed':
            self.emit('front', 'O5 会话关闭', {'session_id': e.get('session_id'), 'reason': e.get('reason')},
                      level='warn', preview=e.get('reason') or '', origin='o5', module='o5')
        elif kind == 'error':
            self.emit('front', 'O5 协议错误', e, level='error', preview=e.get('message') or e.get('error') or str(kind),
                      origin='o5', module='o5')

    def bridge_event(self, name, data):
        """Record an inbound App → Core bridge event as an ordinary timeline row."""
        if not self.key:
            return
        lanes = {
            'user.request': 'input', 'user.cancel': 'input', 'voice.state': 'front', 'app.say': 'front',
            'sense.changed': 'system', 'settings.rpc': 'system', 'ui.action': 'tool', 'ui.closed': 'tool',
            'hands.interrupted': 'tool', 'services.used': 'tool',
        }
        titles = {
            'user.request': 'App → 用户请求', 'user.cancel': 'App → 用户取消',
            'voice.state': 'App → 语音状态', 'app.say': 'App → 请求播报',
            'sense.changed': 'App → 感知状态', 'settings.rpc': 'App → 设置调用',
            'ui.action': 'App → 卡片动作', 'ui.closed': 'App → 卡片关闭',
            'hands.interrupted': 'App → 操作被打断', 'services.used': 'App → 服务使用',
        }
        preview = ''
        if isinstance(data, dict):
            for key in ('text', 'say', 'method', 'reason', 'action', 'card', 'names', 'on'):
                if data.get(key) not in (None, '', [], {}):
                    preview = str(data.get(key))
                    break
        if name == 'user.request' and isinstance(data, dict) and isinstance(data.get('text'), str):
            preview = data['text']
        level = 'warn' if name == 'hands.interrupted' else 'error' if isinstance(data, dict) and data.get('error') else ''
        self.emit(lanes.get(name, 'system'), titles.get(name, f'App → {name}'), data,
                  level=level, preview=preview, origin='bridge', module='App')

    def returned(self, ref, content):
        if not self.key:
            return
        start, group = self._calls.pop(ref, (None, turn.get()))
        try:
            data = json.loads(content)
        except (ValueError, TypeError, RecursionError):
            data = content
        status = data.get('status') if isinstance(data, dict) else None
        self.emit('tool', '工具 → O5', data, ref=ref, group=group, ms=elapsed(start) if start else None,
                  level='error' if status == 'failed' else 'warn' if status == 'cancelled' else '',
                  preview=content if isinstance(content, str) else status,
                  origin='o5', module='o5')

    def attach(self, bridge, front, cfg, lane):
        async def pump():
            previous = None
            while self.key:
                c = getattr(front, 'client', None)
                with self._lock:
                    summary = {'model': getattr(front, 'model', None), 'state': getattr(front, 'state', 'off'),
                               'brain': cfg.model, 'skydive': bool(lane), 'planner': bool(getattr(lane, 'planner', False)),
                               'backlog': getattr(c, 'backlog', None), 'sent': getattr(c, 'sent', 0),
                               **{k: getattr(front, 'stats', {}).get(k, 0) for k in ('quiet_skipped', 'dropped', 'missing_frame')},
                               **self.stats, 'lost': self.lost, 'audio_lost': self.audio_lost,
                               'audio_count': self.audio_count, 'audio_bytes': self.audio_bytes,
                               'audio_enabled': self.audio_enabled}
                    if self.pending or self.pending_audio or previous != summary:
                        rows = [self.pending.popleft() for _ in range(min(8, len(self.pending)))]
                        clips = [self.pending_audio.popleft() for _ in range(min(2, len(self.pending_audio)))]
                    else:
                        rows, clips = [], []
                if rows or clips or previous != summary:
                    try:
                        await bridge.call('debug.batch', key=self.key, rows=rows, audio=clips, stats=summary, timeout=3)
                        previous = summary
                    except Exception:
                        with self._lock:
                            self.lost += len(rows)
                            self.audio_lost += len(clips)
                        await asyncio.sleep(.5)
                await asyncio.sleep(.05 if self.pending or self.pending_audio else .2)

        async def control(d):
            if d.get('audioOnly') and self.key:
                self.audio_enabled = bool(d.get('audio', True))
                if not self.audio_enabled:
                    self._clear_audio_buffers()
                return
            self.reset()
            if 'audio' in d:
                self.audio_enabled = bool(d['audio'])
            if d.get('key'):
                self.key = d['key']
                self._install_logging()
                client = getattr(front, 'client', None)
                self.emit('system', '调试已开启', {'state': getattr(front, 'state', 'off'), 'detail': getattr(front, 'detail', ''),
                          'model': getattr(front, 'model', None), 'brain': cfg.model, 'skydive': bool(lane),
                          'planner': bool(getattr(lane, 'planner', False)),
                          'session_config': getattr(client, 'created', {}).get('session_config')},
                          preview=getattr(front, 'detail', ''), level='error' if getattr(front, 'state', '') == 'error' else '',
                          origin='system', module='debug')
                self.worker = asyncio.create_task(pump())
        bridge.on('debug.control', control)
        bridge.on('_disconnected', control)


def _log_lane(name):
    name = name or ''
    if name.startswith(('genie.o5front', 'genie.o5')):
        return 'front'
    if name == 'genie.asr' or '.asr' in name:
        return 'input'
    if name.startswith(('genie.brain', 'genie.llm', 'genie.skydive.livepilot', 'livepilot')):
        return 'brain'
    if name.startswith(('genie.bridge', 'genie.tools', 'genie.rpc', 'genie.toolbox', 'genie.plugins', 'genie.hands')):
        return 'tool'
    if name.startswith(('genie.skydive', 'genie.conductor')):
        return 'route'
    return 'system'


class _TraceLogHandler(logging.Handler):
    """Mirror Genie/LivePilot module logs into the opt-in timeline without changing console logging."""

    def __init__(self, owner):
        super().__init__(logging.DEBUG)
        self.owner = owner

    def emit(self, record):
        try:
            name = record.name or ''
            if not (name.startswith('genie') or name.startswith('livepilot')):
                return
            if not self.owner.key or getattr(_local, 'emitting', False) or private_task.get():
                return
            message = record.getMessage()
            # Metrics are forwarded as structured events with their payload; keep the plain summary out.
            if name == 'genie.skydive.livepilot' and message.startswith('livepilot '):
                return
            if record.exc_info:
                message += '\n' + ''.join(traceback.format_exception(*record.exc_info))
            if record.stack_info:
                message += '\n' + record.stack_info
            first = next((line.strip() for line in message.splitlines() if line.strip()), '') or name
            level = 'error' if record.levelno >= logging.ERROR else 'warn' if record.levelno >= logging.WARNING else ''
            self.owner.emit(
                _log_lane(name), first[:140], {
                    'logger': name, 'level': record.levelname, 'message': message[:16000],
                    'line': record.lineno, 'func': record.funcName, 'thread': record.threadName,
                }, level=level, origin='log', module=name, preview=message[:4000],
            )
        except Exception:
            pass


trace = Trace()
