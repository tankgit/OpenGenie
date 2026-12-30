"""一键创建飞书机器人: Feishu's app registration (an OAuth device flow, the same one its official OpenClaw installer uses).

    POST https://accounts.feishu.cn/oauth/v1/app/registration  action=init  → {supported_auth_methods: [...]}
    POST …  action=begin archetype=PersonalAgent auth_method=client_secret request_user_info=open_id
            → {device_code, user_code, verification_uri, verification_uri_complete, expires_in, interval}
    POST …  action=poll device_code=…  → {error: authorization_pending | slow_down | access_denied | expired_token}
            or {client_id, client_secret, user_info: {open_id, tenant_brand}}

The user opens `verification_uri_complete` (a QR code for the phone, or the browser) and confirms in Feishu: a new
bot app is created in their own name, already set up for messages and the long connection, and we get its App ID and
App Secret plus the open_id of the person who made it — that person is who Genie answers to. A Lark (international)
tenant shows up as tenant_brand=lark: polling moves to accounts.larksuite.com.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl

import httpx

log = logging.getLogger("genie.feishu.register")

ACCOUNTS = {"feishu": "https://accounts.feishu.cn", "lark": "https://accounts.larksuite.com"}
PATH = "/oauth/v1/app/registration"


class RegistrationError(Exception):
    pass


class Registration:
    """One attempt. state: starting · waiting · done · denied · expired · failed · cancelled."""

    def __init__(self, on_change: Callable[["Registration"], Any] | None = None,
                 accounts: dict[str, str] | None = None, client: httpx.AsyncClient | None = None):
        self.on_change = on_change
        self.accounts = accounts or ACCOUNTS
        self._client = client
        self.state = "starting"
        self.detail = ""
        self.url = ""
        self.user_code = ""
        self.expires_at = 0.0
        self.interval = 5.0
        self.brand = "feishu"
        self.result: dict | None = None       # {app_id, app_secret, open_id, brand}
        self.started = time.time()
        self._device = ""
        self._task: asyncio.Task | None = None

    def view(self) -> dict:
        return {"state": self.state, "detail": self.detail, "url": self.url, "user_code": self.user_code,
                "expires_in": max(0, int(self.expires_at - time.time())) if self.expires_at else 0}

    def _changed(self) -> None:
        if self.on_change:
            try:
                r = self.on_change(self)
                if asyncio.iscoroutine(r):
                    asyncio.ensure_future(r)
            except Exception:  # noqa: BLE001
                log.exception("registration on_change failed")

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=12, headers={"User-Agent": "OpenGenie"})
        return self._client

    async def _post(self, **form: str) -> dict:
        base = self.accounts.get(self.brand, ACCOUNTS["feishu"])
        try:
            r = await self.client.post(base + PATH, data=form)
        except httpx.HTTPError as e:
            raise RegistrationError(f"连不上飞书：{type(e).__name__}") from None
        try:
            return r.json()
        except ValueError:
            raise RegistrationError(f"飞书返回了看不懂的内容（HTTP {r.status_code}）") from None

    async def begin(self) -> dict:
        """Ask Feishu for a confirmation link; polling then runs in the background until it's done."""
        init = await self._post(action="init")
        if "client_secret" not in (init.get("supported_auth_methods") or []):
            raise RegistrationError("飞书现在不支持这种创建方式，请改用手动填写 App ID / Secret")
        b = await self._post(action="begin", archetype="PersonalAgent", auth_method="client_secret",
                             request_user_info="open_id")
        if not b.get("device_code") or not b.get("verification_uri_complete"):
            raise RegistrationError(b.get("error_description") or b.get("msg") or "飞书没有给出确认链接")
        self._device = b["device_code"]
        self.user_code = b.get("user_code") or ""
        u = urlparse(b["verification_uri_complete"])
        q = dict(parse_qsl(u.query))
        q.setdefault("from", "onboard")
        self.url = urlunparse(u._replace(query=urlencode(q)))
        self.interval = float(b.get("interval") or 5)
        self.expires_at = time.time() + float(b.get("expires_in") or b.get("expire_in") or 600)
        self.state = "waiting"
        self._changed()
        self._task = asyncio.create_task(self._poll())
        return self.view()

    async def wait(self) -> dict | None:
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        return self.result

    def cancel(self) -> None:
        if self.state in ("starting", "waiting"):
            self.state = "cancelled"
            self._changed()
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def _poll(self) -> None:
        switched = False
        try:
            while self.state == "waiting":
                if time.time() > self.expires_at:
                    self._end("expired", "二维码过期了，再点一次")
                    return
                await asyncio.sleep(self.interval)
                try:
                    d = await self._post(action="poll", device_code=self._device)
                except RegistrationError as e:   # a network blip: keep polling until it expires
                    self.detail = str(e)
                    continue
                ui = d.get("user_info") or {}
                if ui.get("tenant_brand") == "lark" and not switched:
                    self.brand, switched = "lark", True
                    continue
                if d.get("client_id") and d.get("client_secret"):
                    self.result = {"app_id": d["client_id"], "app_secret": d["client_secret"],
                                   "open_id": ui.get("open_id") or "", "brand": self.brand}
                    self._end("done", "")
                    return
                e = d.get("error")
                if e == "authorization_pending" or (not e and not d.get("client_id")):
                    continue
                if e == "slow_down":
                    self.interval += 5
                elif e == "access_denied":
                    self._end("denied", "在飞书里点了拒绝")
                    return
                elif e == "expired_token":
                    self._end("expired", "二维码过期了，再点一次")
                    return
                else:
                    self._end("failed", d.get("error_description") or str(e))
                    return
        except asyncio.CancelledError:
            if self.state == "waiting":
                self.state = "cancelled"
            raise

    def _end(self, state: str, detail: str) -> None:
        self.state, self.detail = state, detail
        log.info("feishu registration: %s %s", state, detail)
        self._changed()
