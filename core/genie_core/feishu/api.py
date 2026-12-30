"""Feishu / Lark open platform, as a bot (tenant_access_token): messages, files, reactions, bot info, the long
connection's endpoint. docs/10.

Errors come back as `FeishuError(code, message)` with the message in plain Chinese where the code is a known one
(missing permission, bot not in the chat, wrong secret…) plus `fix`, a console link that fixes it when there is one.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

import httpx

log = logging.getLogger("genie.feishu")

DOMAINS = {"feishu": "https://open.feishu.cn", "lark": "https://open.larksuite.com"}
APPLINK = {"feishu": "https://applink.feishu.cn", "lark": "https://applink.larksuite.com"}

# The permissions Genie uses (tenant token). The one-click bot comes with them; a hand-made app needs them added.
# Required: without these the bot cannot work at all. They are the messaging scopes Feishu usually marks 免审.
CORE_SCOPES = {
    "im:message.p2p_msg:readonly": "收私聊消息",
    "im:message.group_at_msg:readonly": "收群里 @ 它的消息",
    "im:message:send_as_bot": "以机器人身份发消息",
}
# Optional: without them the bot still works — text only, no typing reactions, no group list — and asking for fewer
# permissions keeps the enterprise approval smaller.
OPTIONAL_SCOPES = {
    "im:resource": "收发图片和文件",
    "im:message.reactions:write_only": "回消息时点个“正在输入”",
    "im:chat:read": "知道自己在哪些群",
}
SCOPES = {**CORE_SCOPES, **OPTIONAL_SCOPES}
EVENT = "im.message.receive_v1"

TOKEN_CODES = {99991661, 99991663, 99991664, 99991665, 99991668}   # tenant token missing / invalid / expired


class FeishuError(Exception):
    def __init__(self, code: Any, message: str, fix: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.fix = fix

    def as_dict(self) -> dict:
        d = {"code": self.code, "message": self.message}
        if self.fix:
            d["fix"] = self.fix
        return d


def console(app_id: str, brand: str = "feishu", page: str = "") -> str:
    """A page of this app in the developer console: '' (overview) · auth?q=… (permissions) · event · bot · version."""
    base = DOMAINS.get(brand, DOMAINS["feishu"])
    return f"{base}/app/{app_id}" + (f"/{page}" if page else "")


def scope_link(app_id: str, brand: str, scopes: list[str] | None = None) -> str:
    q = ",".join(scopes or SCOPES)
    return console(app_id, brand, f"auth?q={q}&token_type=tenant")


def chat_link(app_id: str, brand: str = "feishu") -> str:
    """Opens the chat with the bot in the Feishu app (desktop or phone)."""
    return f"{APPLINK.get(brand, APPLINK['feishu'])}/client/bot/open?appId={app_id}"


def explain(code: Any, msg: str, app_id: str = "", brand: str = "feishu") -> FeishuError:
    m = (msg or "").strip()
    low = m.lower()
    try:
        c = int(code)
    except (TypeError, ValueError):
        c = -1
    if c in (10003, 10014) or "app secret invalid" in low or "invalid app_secret" in low or "app_id" in low and "invalid" in low:
        return FeishuError(code, "App ID 或 App Secret 不对", console(app_id, brand, "baseinfo") if app_id else None)
    if c == 99991672 or "scope" in low or "permission" in low and "denied" in low or c == 99991679:
        return FeishuError(code, f"机器人缺权限：{m[:160]}", scope_link(app_id, brand) if app_id else None)
    if c in (230002, 232011):
        return FeishuError(code, "机器人不在这个群里")
    if c in (230013, 230006):
        return FeishuError(code, "这个人用不了这个机器人（不在机器人的可用范围里，或者应用还没发布）",
                           console(app_id, brand, "version") if app_id else None)
    if c == 230001 or c == 99992402:
        return FeishuError(code, f"参数不对：{m[:160]}")
    if c == 230020 or c == 99991400 or "frequency" in low or "rate" in low:
        return FeishuError(code, "发得太快了，飞书限流，稍后再试")
    if c == 230011 or c == 231003:
        return FeishuError(code, "这条消息已经撤回或删掉了")
    if c == 211101 or c == 1000040350:
        return FeishuError(code, "这个机器人的长连接太多了（同一个机器人最多 50 个）：别的程序可能也在用它")
    return FeishuError(code, m[:200] or f"飞书返回错误 {code}")


class FeishuAPI:
    def __init__(self, app_id: str, app_secret: str, brand: str = "feishu", base: str | None = None,
                 client: httpx.AsyncClient | None = None, timeout: float = 15.0):
        self.app_id = app_id.strip()
        self.app_secret = app_secret.strip()
        self.brand = brand if brand in DOMAINS else "feishu"
        self.base = (base or DOMAINS[self.brand]).rstrip("/")
        self._client = client
        self._own_client = client is None
        self.timeout = timeout
        self._token: str | None = None
        self._token_until = 0.0
        self._token_lock = asyncio.Lock()

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self.timeout, headers={"User-Agent": "OpenGenie"})
        return self._client

    async def close(self) -> None:
        if self._own_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    def err(self, code: Any, msg: str) -> FeishuError:
        return explain(code, msg, self.app_id, self.brand)

    # ------------------------------------------------------------------ token
    async def token(self, force: bool = False) -> str:
        async with self._token_lock:
            if not force and self._token and time.time() < self._token_until:
                return self._token
            try:
                r = await self.client.post(f"{self.base}/open-apis/auth/v3/tenant_access_token/internal",
                                           json={"app_id": self.app_id, "app_secret": self.app_secret})
                d = r.json()
            except (httpx.HTTPError, ValueError) as e:
                raise FeishuError("network", f"连不上飞书：{type(e).__name__}") from None
            if d.get("code") != 0 or not d.get("tenant_access_token"):
                raise self.err(d.get("code"), d.get("msg") or "")
            self._token = d["tenant_access_token"]
            self._token_until = time.time() + max(60, int(d.get("expire") or 7200) - 300)
            return self._token

    async def request(self, method: str, path: str, *, json_body: Any = None, params: dict | None = None,
                      files: dict | None = None, data: dict | None = None, raw: bool = False) -> Any:
        for attempt in range(2):
            tok = await self.token(force=attempt > 0)
            try:
                r = await self.client.request(method, f"{self.base}{path}", json=json_body, params=params, files=files,
                                              data=data, headers={"Authorization": f"Bearer {tok}"})
            except httpx.HTTPError as e:
                raise FeishuError("network", f"连不上飞书：{type(e).__name__}") from None
            if raw and r.status_code == 200 and not r.headers.get("content-type", "").startswith("application/json"):
                return r.content
            try:
                d = r.json()
            except ValueError:
                raise FeishuError(r.status_code, f"飞书返回了看不懂的内容（HTTP {r.status_code}）") from None
            code = d.get("code")
            if code in TOKEN_CODES and attempt == 0:
                continue
            if code not in (0, None):
                raise self.err(code, d.get("msg") or "")
            if r.status_code >= 400:
                raise self.err(r.status_code, d.get("msg") or f"HTTP {r.status_code}")
            return d
        raise FeishuError("token", "飞书的访问凭证一直无效")

    # ------------------------------------------------------------------ the bot itself
    async def bot_info(self) -> dict:
        d = await self.request("GET", "/open-apis/bot/v3/info")
        b = d.get("bot") or (d.get("data") or {}).get("bot") or {}
        return {"name": b.get("app_name") or "", "open_id": b.get("open_id") or "", "avatar": b.get("avatar_url") or "",
                "active": b.get("activate_status") in (None, 2)}

    async def scopes(self) -> list[str] | None:
        """The permissions this app has (needs application:application:self_manage — None when we can't tell)."""
        try:
            d = await self.request("GET", f"/open-apis/application/v6/applications/{self.app_id}", params={"lang": "zh_cn"})
        except FeishuError:
            return None
        app = (d.get("data") or {}).get("app") or {}
        raw = app.get("scopes") or (app.get("online_version") or {}).get("scopes") or []
        return [s.get("scope") for s in raw if isinstance(s, dict) and s.get("scope")]

    async def subscribed_events(self) -> list[str] | None:
        """The events the published version subscribes to (needs application:application:self_manage — None when we
        can't tell). A one-click bot can come without im.message.receive_v1: it sends fine but never hears anything."""
        try:
            d = await self.request("GET", f"/open-apis/application/v6/applications/{self.app_id}", params={"lang": "zh_cn"})
            vid = ((d.get("data") or {}).get("app") or {}).get("online_version_id")
            if not vid:
                return []
            v = await self.request("GET", f"/open-apis/application/v6/applications/{self.app_id}/app_versions/{vid}",
                                   params={"lang": "zh_cn", "user_id_type": "open_id"})
        except FeishuError:
            return None
        ver = (v.get("data") or {}).get("app_version") or {}
        evs = ver.get("events")
        if evs is None and ver.get("event_infos") is None:
            return []
        out = [e if isinstance(e, str) else (e.get("event_type") or "") for e in (evs or [])]
        out += [e.get("event_type") or "" for e in ver.get("event_infos") or [] if isinstance(e, dict)]
        return [e for e in out if e]

    async def ws_endpoint(self) -> dict:
        """Where the long connection goes: {URL, ClientConfig: {PingInterval, ReconnectCount, ReconnectInterval, ReconnectNonce}}."""
        try:
            r = await self.client.post(f"{self.base}/callback/ws/endpoint", json={"AppID": self.app_id, "AppSecret": self.app_secret},
                                       headers={"locale": "zh"})
            d = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise FeishuError("network", f"连不上飞书：{type(e).__name__}") from None
        code = d.get("code")
        if code != 0:
            if code in (1, 1000040343):
                raise FeishuError(code, "飞书那边忙，稍后重连")
            if code in (403, 514):
                raise FeishuError(code, "App ID 或 App Secret 不对，或者这个应用没开机器人能力",
                                  console(self.app_id, self.brand) if self.app_id else None)
            raise self.err(code, d.get("msg") or "")
        return d.get("data") or {}

    # ------------------------------------------------------------------ messages
    async def send(self, to: str, msg_type: str, content: dict, id_type: str = "open_id") -> dict:
        """to: an open_id (id_type open_id) or a chat_id (id_type chat_id)."""
        d = await self.request("POST", "/open-apis/im/v1/messages", params={"receive_id_type": id_type},
                               json_body={"receive_id": to, "msg_type": msg_type,
                                          "content": json.dumps(content, ensure_ascii=False), "uuid": uuid.uuid4().hex})
        return d.get("data") or {}

    async def reply(self, message_id: str, msg_type: str, content: dict) -> dict:
        d = await self.request("POST", f"/open-apis/im/v1/messages/{message_id}/reply",
                               json_body={"msg_type": msg_type, "content": json.dumps(content, ensure_ascii=False),
                                          "uuid": uuid.uuid4().hex})
        return d.get("data") or {}

    async def update(self, message_id: str, content: dict) -> dict:
        """Replace the content of a card the bot sent (an answered question greys out its buttons)."""
        d = await self.request("PATCH", f"/open-apis/im/v1/messages/{message_id}",
                               json_body={"content": json.dumps(content, ensure_ascii=False)})
        return d.get("data") or {}

    async def upload_image(self, data: bytes, name: str = "image.jpg") -> str:
        d = await self.request("POST", "/open-apis/im/v1/images", data={"image_type": "message"},
                               files={"image": (name, data)})
        key = (d.get("data") or {}).get("image_key")
        if not key:
            raise FeishuError("upload", "图片没传上去")
        return key

    async def upload_file(self, data: bytes, name: str) -> str:
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        kind = {"pdf": "pdf", "doc": "doc", "docx": "doc", "xls": "xls", "xlsx": "xls", "ppt": "ppt", "pptx": "ppt",
                "mp4": "mp4", "opus": "opus"}.get(ext, "stream")
        d = await self.request("POST", "/open-apis/im/v1/files", data={"file_type": kind, "file_name": name},
                               files={"file": (name, data)})
        key = (d.get("data") or {}).get("file_key")
        if not key:
            raise FeishuError("upload", "文件没传上去")
        return key

    async def resource(self, message_id: str, key: str, kind: str = "image") -> bytes:
        out = await self.request("GET", f"/open-apis/im/v1/messages/{message_id}/resources/{key}", params={"type": kind}, raw=True)
        if not isinstance(out, (bytes, bytearray)):
            raise FeishuError("download", "没下载到这个文件")
        return bytes(out)

    async def react(self, message_id: str, emoji: str = "Typing") -> str | None:
        d = await self.request("POST", f"/open-apis/im/v1/messages/{message_id}/reactions",
                               json_body={"reaction_type": {"emoji_type": emoji}})
        return (d.get("data") or {}).get("reaction_id")

    async def unreact(self, message_id: str, reaction_id: str) -> None:
        await self.request("DELETE", f"/open-apis/im/v1/messages/{message_id}/reactions/{reaction_id}")

    async def user_name(self, open_id: str) -> str | None:
        """Best effort (needs a contact permission the one-click bot may not have)."""
        try:
            d = await self.request("GET", f"/open-apis/contact/v3/users/{open_id}", params={"user_id_type": "open_id"})
        except FeishuError:
            return None
        u = (d.get("data") or {}).get("user") or {}
        return u.get("name") or None

    async def chats(self, limit: int = 50) -> list[dict]:
        d = await self.request("GET", "/open-apis/im/v1/chats", params={"page_size": min(100, limit)})
        return [{"chat_id": c.get("chat_id"), "name": c.get("name") or "", "description": c.get("description") or ""}
                for c in (d.get("data") or {}).get("items") or [] if c.get("chat_id")]
