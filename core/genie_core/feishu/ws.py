"""The long connection (飞书「使用长连接接收事件」): Feishu pushes events to us over a WebSocket we open, so the bot
works without a public address or a callback URL. docs/10.

Protocol (the official SDKs' WSClient): POST {domain}/callback/ws/endpoint {AppID, AppSecret} → a wss URL (with
device_id / service_id in its query) and ClientConfig. Frames are protobuf (`proto.Frame`): we ping every
PingInterval seconds (control frame, header type=ping); the pong may carry a new ClientConfig. An event arrives as a
data frame (header type=event, maybe split into `sum` parts by `seq`); we answer each one at once with the same frame
and payload {"code": 200} — Feishu redelivers anything not acknowledged within ~3 s — and only then handle it.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import random
import time
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urlparse

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from .api import FeishuAPI, FeishuError
from .proto import CONTROL, DATA, Frame

log = logging.getLogger("genie.feishu.ws")

Handler = Callable[[dict], Awaitable[Any]]


class LongConnection:
    """state: idle · connecting · online · retrying · failed (detail says why; a wrong secret stays failed until the
    credentials change). Every event is handed to `on_event` as the decoded JSON envelope."""

    def __init__(self, api: FeishuAPI, on_event: Handler, on_state: Callable[[str, str], None] | None = None):
        self.api = api
        self.on_event = on_event
        self.on_state = on_state
        self.state = "idle"
        self.detail = ""
        self.since = 0.0             # online since
        self.events = 0              # events received since start
        self.last_event = 0.0
        self.ping_interval = 120.0
        self.reconnect_interval = 120.0
        self.reconnect_nonce = 30.0
        self._task: asyncio.Task | None = None
        self._ws = None
        self._service = 0
        self._parts: dict[str, dict] = {}
        self._handlers: set[asyncio.Task] = set()
        self._stop = False
        self.first_wait = 0.0        # tests shorten the waits

    def _set(self, state: str, detail: str = "") -> None:
        if (state, detail) == (self.state, self.detail):
            return
        self.state, self.detail = state, detail
        if state == "online":
            self.since = time.time()
        log.info("feishu long connection: %s %s", state, detail)
        if self.on_state:
            try:
                self.on_state(state, detail)
            except Exception:  # noqa: BLE001
                log.exception("feishu on_state failed")

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop = False
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stop = True
        t, self._task = self._task, None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:  # noqa: BLE001
                pass
        if t is not None:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        for h in list(self._handlers):
            h.cancel()
        self._set("idle")

    async def _run(self) -> None:
        failures = 0
        while not self._stop:
            self._set("connecting" if failures == 0 else "retrying", self.detail if failures else "")
            try:
                ep = await self.api.ws_endpoint()
                url = str(ep.get("URL") or "")
                cfg = ep.get("ClientConfig") or {}
                self._config(cfg)
                q = parse_qs(urlparse(url).query)
                self._service = int((q.get("service_id") or ["0"])[0] or 0)
                async with connect(url, max_size=None, ping_interval=None, open_timeout=15, close_timeout=3) as ws:
                    self._ws = ws
                    failures = 0
                    self._set("online")
                    await self._serve(ws)
                if self._stop:
                    break
                self._set("retrying", "连接断开了，正在重连")
            except asyncio.CancelledError:
                raise
            except FeishuError as e:
                if e.code in (403, 514) or "App Secret" in e.message:
                    self._set("failed", e.message)   # wrong credentials: retrying won't help
                    return
                self._set("retrying", e.message)
            except InvalidStatus as e:
                status = getattr(e.response, "status_code", 0)
                hs = {k.lower(): v for k, v in (getattr(e.response, "headers", None) or {}).items()}
                msg = hs.get("handshake-msg") or f"HTTP {status}"
                if hs.get("handshake-status") in ("403", "514") or hs.get("handshake-autherrcode"):
                    self._set("failed", f"飞书拒绝了长连接：{msg}")
                    return
                self._set("retrying", f"飞书拒绝了长连接：{msg}")
            except (OSError, WebSocketException, asyncio.TimeoutError) as e:
                self._set("retrying", f"网络断了（{type(e).__name__}）")
            except Exception as e:  # noqa: BLE001
                log.exception("feishu long connection crashed")
                self._set("retrying", f"{type(e).__name__}: {str(e)[:120]}")
            finally:
                self._ws = None
            if self._stop:
                break
            failures += 1
            # first retries come quickly, then back off to what the server asked for (ReconnectInterval + nonce)
            wait = min(self.reconnect_interval, 2 ** min(failures, 6)) + random.random() * min(self.reconnect_nonce, 5)
            await asyncio.sleep(self.first_wait or wait)

    def _config(self, cfg: dict) -> None:
        try:
            if cfg.get("PingInterval"):
                self.ping_interval = max(10.0, float(cfg["PingInterval"]))
            if cfg.get("ReconnectInterval"):
                self.reconnect_interval = max(5.0, float(cfg["ReconnectInterval"]))
            if cfg.get("ReconnectNonce") is not None:
                self.reconnect_nonce = max(0.0, float(cfg["ReconnectNonce"]))
        except (TypeError, ValueError):
            pass

    async def _serve(self, ws) -> None:
        last_in = time.monotonic()
        pinger = asyncio.create_task(self._pings(ws))
        try:
            while True:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=self.ping_interval * 2.5 + 10)
                except asyncio.TimeoutError:
                    log.info("feishu long connection: nothing for %.0fs, reconnecting", time.monotonic() - last_in)
                    return
                last_in = time.monotonic()
                if isinstance(raw, str):
                    continue
                try:
                    frame = Frame.decode(raw)
                except ValueError as e:
                    log.info("feishu: bad frame (%s)", e)
                    continue
                if frame.method == CONTROL:
                    self._control(frame)
                elif frame.method == DATA:
                    await self._data(ws, frame)
        except ConnectionClosed:
            return
        finally:
            pinger.cancel()

    async def _pings(self, ws) -> None:
        try:
            while True:
                f = Frame(service=self._service, method=CONTROL, headers=[("type", "ping")])
                await ws.send(f.encode())
                await asyncio.sleep(self.ping_interval)
        except (ConnectionClosed, asyncio.CancelledError):
            pass
        except Exception as e:  # noqa: BLE001
            log.info("feishu ping failed: %s", e)

    def _control(self, frame: Frame) -> None:
        if frame.header("type") == "pong" and frame.payload:
            try:
                self._config(json.loads(frame.payload.decode("utf-8")))
            except (ValueError, UnicodeDecodeError):
                pass

    async def _data(self, ws, frame: Frame) -> None:
        kind = frame.header("type")
        mid = frame.header("message_id")
        try:
            total, seq = int(frame.header("sum", "1") or 1), int(frame.header("seq", "0") or 0)
        except ValueError:
            total, seq = 1, 0
        payload = frame.payload
        if total > 1:   # a big event comes in parts
            slot = self._parts.setdefault(mid, {"at": time.time(), "parts": {}})
            slot["parts"][seq] = payload
            if len(slot["parts"]) < total:
                return
            payload = b"".join(slot["parts"][i] for i in sorted(slot["parts"]))
            self._parts.pop(mid, None)
        for k in [k for k, v in self._parts.items() if time.time() - v["at"] > 30]:
            self._parts.pop(k, None)
        t0 = time.time()
        evt = None
        if kind in ("event", "card"):
            try:
                evt = json.loads(payload.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                log.info("feishu: event %s is not JSON", mid)
        h = None
        if evt is not None:
            self.events += 1
            self.last_event = time.time()
            h = asyncio.create_task(self._handle(evt))
            self._handlers.add(h)
            h.add_done_callback(self._handlers.discard)
        # Acknowledge: anything not answered within ~3 s comes again. A button press on a card is the exception that
        # waits a moment for its handler, because the ack is also the callback's response (its toast goes in `data`).
        body: dict = {"code": 200}
        if h is not None and ((evt.get("header") or {}).get("event_type") == "card.action.trigger"):
            try:
                res = await asyncio.wait_for(asyncio.shield(h), 2.5)
                if isinstance(res, dict) and res:
                    body["data"] = base64.b64encode(json.dumps(res, ensure_ascii=False).encode()).decode()
            except asyncio.TimeoutError:
                pass
            except Exception:  # noqa: BLE001 — _handle logs its own failures
                pass
        ack = Frame(seq_id=frame.seq_id, log_id=frame.log_id, service=frame.service, method=frame.method,
                    headers=frame.headers + [("biz_rt", str(int((time.time() - t0) * 1000)))],
                    payload=json.dumps(body).encode())
        try:
            await ws.send(ack.encode())
        except ConnectionClosed:
            pass

    async def _handle(self, evt: dict) -> Any:
        try:
            return await self.on_event(evt)
        except Exception:  # noqa: BLE001
            log.exception("feishu event handler failed")
            return None
