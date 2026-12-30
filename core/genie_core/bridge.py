"""WebSocket client for the app's local bridge (03 §10)."""
from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
from pathlib import Path
from typing import Any, Awaitable, Callable

import websockets
from .debug import trace
from .lifecycle import OwnershipError
from websockets.exceptions import ConnectionClosed, WebSocketException

log = logging.getLogger("genie.bridge")

Handler = Callable[[dict], Awaitable[None]]


class BridgeError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _timeout_for(method: str) -> float:
    if method.startswith("act."):
        return 90.0
    if method in ("see.screenshot", "see.ocr"):
        return 30.0
    if method in ("vault.reveal", "vault.copy", "vault.paste"):
        return 180.0   # the user is being asked (Touch ID / password)
    return 15.0


class Bridge:
    def __init__(self, info_path: Path, role: str = "core"):
        self.info_path = info_path
        self.role = role
        self._ws = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future] = {}
        self._handlers: dict[str, list[Handler]] = {}
        self._reader: asyncio.Task | None = None
        self.connected = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.status: dict = {}

    def on(self, event: str, handler: Handler) -> None:
        self._handlers.setdefault(event, []).append(handler)

    async def connect(self, wait: bool = True, *, app_pid: int | None = None) -> None:
        """Connect (retrying while the app is not up yet when `wait`)."""
        delay = 0.5
        while True:
            try:
                info = json.loads(self.info_path.read_text())
                if app_pid is not None and info.get('pid') != app_pid:
                    raise OwnershipError('App changed before bridge connection')
                uri = f"ws://127.0.0.1:{info['port']}"
                self._ws = await websockets.connect(uri, max_size=64 << 20, ping_interval=20, open_timeout=5, close_timeout=1)
                try:
                    await self._ws.send(json.dumps({"hello": info["token"], "role": self.role, "pid": os.getpid()}))
                    first = json.loads(await asyncio.wait_for(self._ws.recv(), 5))
                    if first.get("event") != "hello":
                        raise BridgeError("handshake", "expected App hello")
                except BaseException:
                    await self._ws.close()
                    raise
                self.status = first.get("data", {})
                self.disconnected.clear()
                self._reader = asyncio.create_task(self._read_loop())
                self.connected.set()
                log.info("connected to app on %s (ax=%s screen=%s)", uri, self.status.get("ax"), self.status.get("screen"))
                return
            except (OSError, FileNotFoundError, KeyError, json.JSONDecodeError, asyncio.TimeoutError,
                    WebSocketException, BridgeError) as e:
                if not wait:
                    raise ConnectionError(f"cannot reach OpenGenie.app via {self.info_path}: {e}") from e
                log.debug("bridge not ready (%s); retrying", e)
                await asyncio.sleep(delay)
                delay = min(delay * 1.5, 5)

    async def _read_loop(self) -> None:
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                if "id" in msg and msg["id"] in self._pending:
                    fut = self._pending.pop(msg["id"])
                    if fut.done():
                        continue
                    if "error" in msg:
                        e = msg["error"] or {}
                        fut.set_exception(BridgeError(e.get("code", "error"), e.get("message", "")))
                    else:
                        fut.set_result(msg.get("result") or {})
                elif "event" in msg:
                    name = msg["event"]
                    data = msg.get("data") or {}
                    if trace.key and name not in ("sense.unit", "debug.control", "_disconnected"):
                        trace.bridge_event(name, data)
                    for h in self._handlers.get(name, []):
                        asyncio.create_task(self._safe(h, data))
        except ConnectionClosed:
            pass
        finally:
            self.connected.clear()
            self.disconnected.set()
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(BridgeError("disconnected", "app connection lost"))
            self._pending.clear()
            log.warning("bridge disconnected")
            for h in self._handlers.get("_disconnected", []):
                asyncio.create_task(self._safe(h, {}))

    async def _safe(self, h: Handler, data: dict) -> None:
        try:
            await h(data)
        except Exception:  # noqa: BLE001 — handlers must never kill the reader
            log.exception("event handler failed")

    async def call(self, method: str, /, timeout: float | None = None, **params: Any) -> dict:
        if self.role == 'core' and method.startswith(('act.', 'vault.paste')):
            from .settings import chat_only
            if chat_only():
                raise BridgeError('disabled', '电脑操作已关闭')
        if trace.key and method.startswith('act.'):
            private = method in ('act.skydive.new_note', 'act.attach_picture')
            with trace.span('tool', method, '[本机备忘录]' if private else params,
                            origin='bridge', module='bridge') as output:
                result = await self._call(method, timeout, **params)
                output.update(data=result, level='error' if result.get('ok') is False else '')
                return result
        if trace.key and method == 'voice.play':
            first = not trace.marked('play')
            ms = trace.mark('play')
            try:
                result = await self._call(method, timeout, **params)
            except Exception as e:
                trace.emit('front', '播放失败', str(e), level='error', preview=str(e), origin='bridge', module='bridge')
                raise
            # Capture after sending so debug bookkeeping never adds latency before the App receives audio.
            # A silent operation turn may have O5 speech on the wire yet nothing in the playback lane.
            trace.audio_play_b64(params.get('audio', ''), text=params.get('text') or '')
            if result.get('ok') is False:
                trace.emit('front', 'App 拒绝播放', result, level='error', origin='bridge', module='bridge')
            elif first:
                trace.emit('front', '首包送播', result, ms=ms, preview=params.get('text', ''),
                          origin='bridge', module='bridge')
            return result
        if trace.key and method == 'voice.turn_end':
            trace.flush_playback()
        if trace.key and method != 'debug.batch':
            lane = ('front' if method.startswith('voice.') else
                    'system' if method.startswith(('sys.', 'settings.')) else 'tool')
            with trace.span(lane, f'Core → App · {method}', params, preview=method,
                            origin='bridge', module='bridge') as output:
                result = await self._call(method, timeout, **params)
                output.update(data=result, level='error' if result.get('ok') is False else '')
                return result
        return await self._call(method, timeout, **params)

    async def _call(self, method: str, /, timeout: float | None = None, **params: Any) -> dict:
        if not self.connected.is_set():
            raise BridgeError("disconnected", "not connected to OpenGenie.app")
        mid = next(self._ids)
        fut = asyncio.get_running_loop().create_future()
        self._pending[mid] = fut
        clean = {k: v for k, v in params.items() if v is not None}
        await self._ws.send(json.dumps({"id": mid, "method": method, "params": clean}, ensure_ascii=False))
        try:
            return await asyncio.wait_for(fut, timeout or _timeout_for(method))
        except asyncio.TimeoutError:
            self._pending.pop(mid, None)
            raise BridgeError("timeout", f"{method} timed out")

    def fire(self, method: str, **params: Any) -> None:
        """Fire-and-forget (visual effects); errors are logged, never raised."""
        async def go():
            try:
                await self.call(method, **params)
            except BridgeError as e:
                log.debug("%s failed: %s", method, e)
        asyncio.create_task(go())

    async def close(self) -> None:
        if self._ws is not None:
            await self._ws.close()
