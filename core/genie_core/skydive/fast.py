"""Opt-in low-latency helpers for the peer_fast Skydive mode.

The regular Skydive path deliberately stays independent from this module.  The
fast mode borrows two bounded ideas from the realtime demo reviewed on this
machine:

* keep one Fun-ASR task warm and claim it when speech starts;
* let callers avoid sending an identical screenshot to a planner twice.

The ASR transport is optional.  It is enabled only when a Fun-ASR WebSocket
URL is configured and falls back to the existing HTTP ASR path otherwise.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import queue
import struct
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlparse

from websockets.sync.client import connect as ws_connect

from .. import settings

log = logging.getLogger("genie.skydive.fast")


FAST_MODE_NAMES = {"fast", "peer_fast", "fast_v1"}


def fast_mode_on() -> bool:
    """Return whether the independent peer_fast experiment is enabled."""
    skydive = (os.environ.get("GENIE_SKYDIVE") or "").strip().lower()
    if skydive in ("", "0", "off", "false") or settings.chat_only():
        return False
    raw = (os.environ.get("GENIE_SKYDIVE_MODE") or os.environ.get("SKYDIVE_MODE") or "").strip().lower()
    return raw in FAST_MODE_NAMES


def _setting_or_env(setting_key: str, env_names: tuple[str, ...], default: str = "") -> str:
    try:
        value = settings.get(setting_key)
    except (AttributeError, KeyError):
        value = None
    if value not in (None, ""):
        return str(value).strip()
    for name in env_names:
        value = os.environ.get(name)
        if value not in (None, ""):
            return str(value).strip()
    return default


def _ws_url_from_base(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if value.startswith(("ws://", "wss://")):
        return value.rstrip("/")
    parsed = urlparse(value)
    host = (parsed.hostname or "").lower()
    if host.endswith("ruiyumaas.com"):
        # The ruiyu Fun-ASR-compatible gateway exposes the DashScope-shaped
        # inference path.  Do not select it unless the user opted into fast mode.
        return f"wss://{host}/api-ws/v1/inference"
    return ""


@dataclass(frozen=True)
class FastASRConfig:
    ws_url: str
    api_key: str
    protocol: str = "dashscope_ws"
    model: str = "fun-asr-realtime"
    service_id: int = 2
    workspace_id: str = ""
    region: str = ""
    ttl_sec: float = 20.0
    open_timeout_sec: float = 12.0

    @classmethod
    def from_settings(cls) -> "FastASRConfig | None":
        if not fast_mode_on():
            return None
        explicit = _setting_or_env(
            "skydive.asr_ws_url",
            ("SKYDIVE_ASR_WS_URL", "ASR_WS_URL", "FUN_ASR_WS_URL"),
        )
        base = _setting_or_env("asr.url", ("TTS_CENTER_URL",), "")
        ws_url = explicit or _ws_url_from_base(base)
        protocol = str(os.environ.get("SKYDIVE_ASR_PROTOCOL") or "").strip().lower()
        if not protocol:
            protocol = "tts_center" if urlparse(ws_url).path == "/api/v1/asr/realtime" else "dashscope_ws"
        api_key = _setting_or_env("skydive.asr_api_key", ("SKYDIVE_ASR_API_KEY", "ASR_API_KEY"), "")
        if not api_key:
            try:
                api_key = str(settings.get("asr.api_key") or "").strip()
            except (AttributeError, KeyError):
                api_key = ""
        if not ws_url or not api_key:
            return None
        model = _setting_or_env("skydive.asr_model", ("SKYDIVE_ASR_MODEL", "ASR_MODEL"), "fun-asr-realtime")
        workspace = _setting_or_env("skydive.asr_workspace", ("SKYDIVE_ASR_WORKSPACE_ID", "ASR_WORKSPACE_ID"), "")
        region = _setting_or_env("skydive.asr_region", ("SKYDIVE_ASR_REGION", "ASR_REGION"), "")
        try:
            ttl = max(5.0, min(float(os.environ.get("SKYDIVE_ASR_PREWARM_TTL_SEC", "20")), 120.0))
        except ValueError:
            ttl = 20.0
        try:
            service_id = int(float(os.environ.get("SKYDIVE_ASR_REALTIME_SERVICE", "2")))
        except ValueError:
            service_id = 2
        return cls(ws_url=ws_url, api_key=api_key, protocol=protocol or "dashscope_ws",
                   model=model or "fun-asr-realtime", service_id=service_id,
                   workspace_id=workspace, region=region, ttl_sec=ttl)


@dataclass(frozen=True)
class FastASRResult:
    text: str
    finals: tuple[str, ...] = ()


class _FunASRStream:
    """One background Fun-ASR duplex task.

    The public methods never perform network I/O on the asyncio loop.  Audio is
    accepted before the WebSocket handshake completes, which is what makes a
    standby task useful even if the user starts speaking during connection.
    """

    CHUNK_BYTES = 3200  # 100 ms mono PCM16 at 16 kHz

    def __init__(self, cfg: FastASRConfig, on_partial: Callable[[str], None] | None = None):
        self.cfg = cfg
        self._on_partial = on_partial
        self._audio: queue.Queue[bytes | None] = queue.Queue()
        self._ready = threading.Event()
        self._done = threading.Event()
        self._finish = threading.Event()
        self._lock = threading.Lock()
        self._ws: Any | None = None
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None
        self._latest = ""
        self._finals: list[str] = []
        self._task_id = uuid.uuid4().hex

    @property
    def ready(self) -> bool:
        return self._ready.is_set() and not self._done.is_set() and self._error is None

    @property
    def error(self) -> BaseException | None:
        return self._error

    def set_callback(self, callback: Callable[[str], None] | None) -> None:
        with self._lock:
            self._on_partial = callback

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="skydive_fun_asr", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=self.cfg.open_timeout_sec + 4.0):
            self.abort()
            raise TimeoutError("Fun-ASR prewarm timed out")
        if self._error is not None:
            raise RuntimeError(f"Fun-ASR prewarm failed: {type(self._error).__name__}") from self._error

    def push(self, pcm_f32: bytes) -> None:
        if not pcm_f32 or self._done.is_set():
            return
        self._audio.put(_f32_to_pcm16(pcm_f32))

    def finish(self, timeout: float = 8.0) -> FastASRResult:
        if self._thread is None:
            return FastASRResult("")
        self._finish.set()
        self._audio.put(None)
        self._done.wait(timeout=max(0.1, timeout))
        with self._lock:
            latest = self._latest.strip()
            finals = tuple(x.strip() for x in self._finals if x.strip())
        text = " ".join(finals).strip() or latest
        return FastASRResult(text=text, finals=finals)

    def abort(self, wait_timeout: float = 1.0) -> None:
        self._finish.set()
        self._audio.put(None)
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        self._done.wait(timeout=max(0.0, wait_timeout))

    def _headers(self) -> list[tuple[str, str]]:
        headers = [("Authorization", f"bearer {self.cfg.api_key}")]
        if self.cfg.workspace_id:
            headers.append(("X-DashScope-WorkSpace", self.cfg.workspace_id))
        return headers

    def _run(self) -> None:
        try:
            ws = ws_connect(
                self.cfg.ws_url,
                additional_headers=self._headers(),
                open_timeout=self.cfg.open_timeout_sec,
                close_timeout=2,
                max_size=8 * 1024 * 1024,
            )
            self._ws = ws
            self._send({
                "header": {"action": "run-task", "task_id": self._task_id, "streaming": "duplex"},
                "payload": {
                    "task_group": "audio",
                    "task": "asr",
                    "function": "recognition",
                    "model": self.cfg.model,
                    "parameters": {"format": "pcm", "sample_rate": 16000},
                    "input": {},
                },
            })
            if not self._wait_started():
                raise RuntimeError("Fun-ASR task did not start")
            self._ready.set()
            while True:
                try:
                    chunk = self._audio.get(timeout=0.05)
                except queue.Empty:
                    self._drain()
                    if self._finish.is_set():
                        break
                    continue
                if chunk:
                    for offset in range(0, len(chunk), self.CHUNK_BYTES):
                        self._ws.send(chunk[offset:offset + self.CHUNK_BYTES])
                        self._drain()
                if chunk is None or self._finish.is_set():
                    break
            self._send({
                "header": {"action": "finish-task", "task_id": self._task_id, "streaming": "duplex"},
                "payload": {"input": {}},
            })
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                try:
                    event = self._recv(0.2)
                except TimeoutError:
                    continue
                if event is None:
                    continue
                name = str((event.get("header") or {}).get("event") or "")
                if name == "task-finished":
                    break
                if name == "task-failed":
                    raise RuntimeError(str((event.get("header") or {}).get("error_message") or "task failed"))
                self._consume(event)
        except BaseException as exc:  # keep the failure on the object for fallback
            self._error = exc
            log.info("fast Fun-ASR stream failed: %s", type(exc).__name__)
        finally:
            if not self._ready.is_set():
                self._ready.set()
            self._done.set()
            ws = self._ws
            self._ws = None
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

    def _wait_started(self) -> bool:
        deadline = time.monotonic() + self.cfg.open_timeout_sec
        while time.monotonic() < deadline:
            try:
                event = self._recv(max(0.05, deadline - time.monotonic()))
            except TimeoutError:
                continue
            if event is None:
                continue
            name = str((event.get("header") or {}).get("event") or "")
            if name == "task-started":
                return True
            if name == "task-failed":
                raise RuntimeError(str((event.get("header") or {}).get("error_message") or "task failed"))
            self._consume(event)
        return False

    def _send(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise RuntimeError("Fun-ASR socket is not connected")
        self._ws.send(json.dumps(payload, ensure_ascii=False))

    def _recv(self, timeout: float) -> dict[str, Any] | None:
        if self._ws is None:
            return None
        raw = self._ws.recv(timeout=timeout)
        if isinstance(raw, bytes):
            return None
        try:
            value = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def _drain(self) -> None:
        while True:
            try:
                event = self._recv(0)
            except (TimeoutError, Exception):
                return
            if event is None:
                return
            self._consume(event)

    def _consume(self, event: dict[str, Any]) -> None:
        header = event.get("header") or {}
        if header.get("event") == "task-failed":
            raise RuntimeError(str(header.get("error_message") or "task failed"))
        sentence = (((event.get("payload") or {}).get("output") or {}).get("sentence") or {})
        if not isinstance(sentence, dict) or sentence.get("heartbeat") is True:
            return
        text = str(sentence.get("text") or "").strip()
        if not text:
            return
        with self._lock:
            self._latest = text
            if sentence.get("sentence_end") is True:
                self._finals.append(text)
            callback = self._on_partial
        if callback is not None:
            try:
                callback(text)
            except Exception:
                log.exception("fast Fun-ASR partial callback failed")


class _TtsCenterRealtimeStream:
    """TTS Center realtime ASR protocol backed by the existing ASR access key."""

    CHUNK_BYTES = 3200

    def __init__(self, cfg: FastASRConfig, on_partial: Callable[[str], None] | None = None):
        self.cfg = cfg
        self._on_partial = on_partial
        self._audio: queue.Queue[bytes | None] = queue.Queue()
        self._ready = threading.Event()
        self._done = threading.Event()
        self._finish = threading.Event()
        self._lock = threading.Lock()
        self._ws: Any | None = None
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None
        self._latest = ""
        self._finals: list[str] = []
        self._partial = ""

    @property
    def ready(self) -> bool:
        return self._ready.is_set() and not self._done.is_set() and self._error is None

    @property
    def error(self) -> BaseException | None:
        return self._error

    def set_callback(self, callback: Callable[[str], None] | None) -> None:
        with self._lock:
            self._on_partial = callback

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="skydive_tts_center_asr", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=self.cfg.open_timeout_sec + 4.0):
            self.abort()
            raise TimeoutError("TTS Center realtime ASR prewarm timed out")
        if self._error is not None:
            raise RuntimeError(f"TTS Center realtime ASR failed: {type(self._error).__name__}") from self._error

    def push(self, pcm_f32: bytes) -> None:
        if pcm_f32 and not self._done.is_set():
            self._audio.put(_f32_to_pcm16(pcm_f32))

    def finish(self, timeout: float = 8.0) -> FastASRResult:
        if self._thread is None:
            return FastASRResult("")
        self._finish.set()
        self._audio.put(None)
        self._done.wait(timeout=max(0.1, timeout))
        with self._lock:
            finals = tuple(x.strip() for x in self._finals if x.strip())
            latest = self._latest.strip()
        return FastASRResult("\n".join(finals).strip() or latest, finals)

    def abort(self, wait_timeout: float = 1.0) -> None:
        self._finish.set()
        self._audio.put(None)
        ws = self._ws
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass
        self._done.wait(timeout=max(0.0, wait_timeout))

    def _run(self) -> None:
        try:
            self._ws = ws_connect(
                self.cfg.ws_url,
                subprotocols=["tts-center", f"tts-center.auth.{self.cfg.api_key}"],
                open_timeout=self.cfg.open_timeout_sec,
                close_timeout=2,
                max_size=8 * 1024 * 1024,
            )
            self._send({"type": "session.update", "service_id": self.cfg.service_id})
            if not self._wait_session():
                raise RuntimeError("TTS Center realtime ASR session did not start")
            self._ready.set()
            while True:
                try:
                    chunk = self._audio.get(timeout=0.05)
                except queue.Empty:
                    self._drain()
                    if self._finish.is_set():
                        break
                    continue
                if chunk:
                    for offset in range(0, len(chunk), self.CHUNK_BYTES):
                        self._send({
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(chunk[offset:offset + self.CHUNK_BYTES]).decode(),
                        })
                        self._drain()
                if chunk is None or self._finish.is_set():
                    break
            self._send({"type": "input_audio_buffer.commit"})
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline:
                try:
                    event = self._recv(0.2)
                except TimeoutError:
                    continue
                if event is None:
                    continue
                kind = str(event.get("type") or "")
                if kind == "transcript.done":
                    text = str(event.get("text") or "").strip()
                    if text:
                        with self._lock:
                            self._latest = text
                            if not self._finals or self._finals[-1] != text:
                                self._finals.append(text)
                    break
                self._consume(event)
        except BaseException as exc:
            self._error = exc
            log.info("TTS Center realtime ASR failed: %s", type(exc).__name__)
        finally:
            if not self._ready.is_set():
                self._ready.set()
            self._done.set()
            ws = self._ws
            self._ws = None
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass

    def _wait_session(self) -> bool:
        deadline = time.monotonic() + self.cfg.open_timeout_sec
        while time.monotonic() < deadline:
            try:
                event = self._recv(max(0.05, deadline - time.monotonic()))
            except TimeoutError:
                continue
            if event is None:
                continue
            kind = str(event.get("type") or "")
            if kind == "session.updated":
                return True
            if kind == "error":
                raise RuntimeError(str(event.get("message") or "realtime ASR error"))
        return False

    def _send(self, payload: dict[str, Any]) -> None:
        if self._ws is None:
            raise RuntimeError("TTS Center realtime ASR socket is not connected")
        self._ws.send(json.dumps(payload, ensure_ascii=False))

    def _recv(self, timeout: float) -> dict[str, Any] | None:
        if self._ws is None:
            return None
        raw = self._ws.recv(timeout=timeout)
        if isinstance(raw, bytes):
            return None
        try:
            event = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return event if isinstance(event, dict) else None

    def _drain(self) -> None:
        while True:
            try:
                event = self._recv(0)
            except (TimeoutError, Exception):
                return
            if event is None:
                return
            self._consume(event)

    def _consume(self, event: dict[str, Any]) -> None:
        kind = str(event.get("type") or "")
        if kind == "error":
            raise RuntimeError(str(event.get("message") or "realtime ASR error"))
        callback = None
        text = ""
        with self._lock:
            if kind == "transcript.text.delta":
                self._partial += str(event.get("delta") or "")
                text = self._partial.strip()
                self._latest = text
                callback = self._on_partial
            elif kind == "transcript.text.done":
                text = str(event.get("text") or self._partial).strip()
                self._partial = ""
                if text:
                    self._latest = text
                    self._finals.append(text)
                callback = self._on_partial
        if callback is not None and text:
            try:
                callback(text)
            except Exception:
                log.exception("TTS Center realtime ASR partial callback failed")


def _f32_to_pcm16(raw: bytes) -> bytes:
    count = len(raw) // 4
    if count <= 0:
        return b""
    values = struct.unpack(f"<{count}f", raw[:count * 4])
    out = bytearray(count * 2)
    for index, value in enumerate(values):
        value = max(-1.0, min(1.0, float(value)))
        struct.pack_into("<h", out, index * 2, int(value * 32767.0))
    return bytes(out)


class FastASRPool:
    """Standby/claim lifecycle for one session's Fun-ASR tasks."""

    def __init__(self, cfg: FastASRConfig):
        self.cfg = cfg
        self._standby: _FunASRStream | None = None
        self._standby_at = 0.0
        self._active: _FunASRStream | None = None
        self._prewarm_task: asyncio.Task | None = None
        self._prewarm_failures = 0
        self._prewarm_retry_at = 0.0
        self._closed = False
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls) -> "FastASRPool | None":
        cfg = FastASRConfig.from_settings()
        return cls(cfg) if cfg else None

    @property
    def available(self) -> bool:
        return not self._closed

    async def prewarm(self) -> None:
        if self._closed or self._standby is not None:
            return
        if time.monotonic() < self._prewarm_retry_at:
            return
        task = self._prewarm_task
        if task is not None and not task.done():
            return
        self._prewarm_task = asyncio.create_task(self._connect_standby())
        await asyncio.gather(self._prewarm_task, return_exceptions=True)

    def _new_stream(self, callback: Callable[[str], None] | None = None):
        cls = _TtsCenterRealtimeStream if self.cfg.protocol == "tts_center" else _FunASRStream
        return cls(self.cfg, callback)

    async def _connect_standby(self) -> None:
        stream = self._new_stream()
        try:
            await asyncio.to_thread(stream.start)
        except Exception as exc:
            self._prewarm_failures += 1
            delay = min(30.0, 0.5 * (2 ** min(self._prewarm_failures - 1, 6)))
            self._prewarm_retry_at = time.monotonic() + delay
            log.info("fast Fun-ASR standby unavailable: %s retry_in=%.1fs", type(exc).__name__, delay)
            await asyncio.to_thread(stream.abort, 0.05)
            return
        if self._closed:
            await asyncio.to_thread(stream.abort, 0.05)
            return
        self._standby = stream
        self._standby_at = time.monotonic()
        self._prewarm_failures = 0
        self._prewarm_retry_at = 0.0
        log.info("fast Fun-ASR standby ready")

    def begin_turn(self, on_partial: Callable[[str], None]) -> bool:
        if self._closed:
            return False
        stream = self._standby
        self._standby = None
        if stream is not None:
            age = time.monotonic() - self._standby_at
            if not stream.ready or age > self.cfg.ttl_sec:
                # Do not make speech-start wait on a stale socket. The old
                # stream is already detached and can finish closing in its
                # own daemon thread.
                threading.Thread(target=stream.abort, args=(0.05,),
                                 name="skydive_fun_asr_abort", daemon=True).start()
                stream = None
            else:
                log.info("fast Fun-ASR standby claimed age=%.1fs", age)
        if stream is None:
            stream = self._new_stream()
            # Start off the event loop. push() safely queues any early audio.
            threading.Thread(target=self._start_active, args=(stream,), name="skydive_fun_asr_start", daemon=True).start()
        stream.set_callback(on_partial)
        self._active = stream
        self._schedule_prewarm()
        return True

    @staticmethod
    def _start_active(stream: _FunASRStream) -> None:
        try:
            stream.start()
        except Exception:
            # finish() will return an empty result and the caller will use its
            # existing ASR fallback if the task never became usable.
            pass

    def push(self, pcm_f32: bytes) -> None:
        stream = self._active
        if stream is not None:
            stream.push(pcm_f32)

    async def finish(self, on_final: Callable[[str], None]) -> None:
        stream = self._active
        self._active = None
        if stream is None:
            on_final("")
            return
        result = await asyncio.to_thread(stream.finish)
        on_final(result.text)

    def _schedule_prewarm(self) -> None:
        if self._closed:
            return
        if time.monotonic() < self._prewarm_retry_at:
            return
        task = self._prewarm_task
        if task is None or task.done():
            self._prewarm_task = asyncio.create_task(self._connect_standby())

    async def close(self) -> None:
        self._closed = True
        active, standby = self._active, self._standby
        self._active = None
        self._standby = None
        for stream in (active, standby):
            if stream is not None:
                await asyncio.to_thread(stream.abort)
        task = self._prewarm_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class ScreenshotDeduper:
    """Exact duplicate guard for optional planner screenshots."""

    def __init__(self):
        self._last: dict[str, str] = {}

    def duplicate(self, scope: str, jpeg_b64: str) -> bool:
        if not jpeg_b64:
            return False
        try:
            raw = base64.b64decode(jpeg_b64, validate=False)
        except (ValueError, TypeError):
            raw = jpeg_b64.encode("utf-8", "ignore")
        digest = hashlib.blake2s(raw, digest_size=12).hexdigest()
        old = self._last.get(scope)
        self._last[scope] = digest
        return old == digest
