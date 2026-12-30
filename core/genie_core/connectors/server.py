"""The connector port (docs/08): a small asyncio HTTP/1.1 server that also speaks SSE and WebSocket.

No new dependencies: requests are parsed by hand (one request per connection, JSON bodies up to 1 MB), and the
WebSocket upgrade runs on websockets' sans-I/O `ServerProtocol` over the same stream.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from websockets.frames import Frame, Opcode
from websockets.server import ServerProtocol

from .. import config as config_mod
from .hub import Session, err
from .store import ConnectorError, Store

if TYPE_CHECKING:
    from .hub import Hub

log = logging.getLogger("genie.connectors.server")

MAX_BODY = 1 << 20
REASONS = {200: "OK", 202: "Accepted", 204: "No Content", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden",
           404: "Not Found", 405: "Method Not Allowed", 408: "Request Timeout", 413: "Payload Too Large",
           429: "Too Many Requests", 500: "Internal Server Error", 503: "Service Unavailable"}
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Genie-Token",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS"}
# POST /v1/<type> is shorthand for POST /v1/send with {"type": <type>}
CARDS_GUIDE = Path(__file__).with_name("cards_guide.md")
SHORTHAND = {"notify", "ask", "status", "context", "sync", "task", "card", "result", "secret", "ping", "card_status", "service"}


class Request:
    def __init__(self, method: str, target: str, headers: dict[str, str], head: bytes):
        self.method = method
        u = urlsplit(target)
        self.path = u.path.rstrip("/") or "/"
        self.query = {k: v[-1] for k, v in parse_qs(u.query).items()}
        self.headers = headers
        self.head = head
        self.body = b""

    def token(self) -> str | None:
        a = self.headers.get("authorization", "")
        if a.lower().startswith("bearer "):
            return a[7:].strip()
        return self.headers.get("x-genie-token") or self.query.get("token")

    def json(self):
        if not self.body:
            return {}
        return json.loads(self.body.decode("utf-8"))


class Server:
    def __init__(self, hub: "Hub", host: str, port: int):
        self.hub = hub
        self.host = host
        self.want = port
        self.port = 0
        self._srv: asyncio.base_events.Server | None = None
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        last: OSError | None = None
        for p in (range(self.want, self.want + 10) if self.want else [0]):   # taken: try the next few (0 = any, tests)
            try:
                self._srv = await asyncio.start_server(self._client, self.host, p, reuse_address=True, limit=MAX_BODY)
                self.port = self._srv.sockets[0].getsockname()[1]
                break
            except OSError as e:
                last = e
        if self._srv is None:
            raise last or OSError("no port")
        self._write_info()
        log.info("connectors listening on %s:%d", self.host, self.port)

    async def stop(self) -> None:
        if self._srv is not None:
            self._srv.close()
            for t in list(self._tasks):
                t.cancel()
            try:
                await asyncio.wait_for(self._srv.wait_closed(), 2)
            except asyncio.TimeoutError:
                pass
            self._srv = None
        try:
            path = config_mod.SUPPORT / "connect.json"
            info = json.loads(path.read_text())
            if isinstance(info, dict) and info.get("pid") == os.getpid() and info.get("port") == self.port:
                path.unlink()
        except (OSError, ValueError):
            pass

    def _write_info(self) -> None:
        url = f"http://127.0.0.1:{self.port}"
        info = {"url": url, "port": self.port, "pid": os.getpid(), "docs": url + "/", "manifest": url + "/v1",
                "lan": self.host != "127.0.0.1"}
        path = config_mod.SUPPORT / "connect.json"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(info, indent=2), encoding="utf-8")
        except OSError as e:
            log.info("connect.json: %s", e)

    # ------------------------------------------------------------------ connection
    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            req = await self._read(reader)
            if req is None:
                return
            if self.hub.server is not self:
                return await self._respond(writer, 503, err("unavailable", "连接器正在重启"))
            if req.headers.get("upgrade", "").lower() == "websocket":
                return await self._websocket(req, reader, writer)
            await self._route(req, writer)
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.TimeoutError):
            pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("connector request failed")
            try:
                await self._respond(writer, 500, err("internal", "内部错误"))
            except Exception:  # noqa: BLE001
                pass
        finally:
            if task is not None:
                self._tasks.discard(task)
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    async def _read(self, reader: asyncio.StreamReader) -> Request | None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
        except asyncio.LimitOverrunError:
            return None
        lines = head.decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) < 3:
            return None
        headers: dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                k, v = ln.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        req = Request(parts[0].upper(), parts[1], headers, head)
        n = int(headers.get("content-length") or 0)
        if n > MAX_BODY:
            raise ValueError("body too large")
        if n:
            req.body = await asyncio.wait_for(reader.readexactly(n), 30)
        return req

    async def _respond(self, writer: asyncio.StreamWriter, status: int, body, ctype: str = "application/json") -> None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            ctype = "application/json; charset=utf-8"
        else:
            data = str(body).encode("utf-8")
        hdr = [f"HTTP/1.1 {status} {REASONS.get(status, 'OK')}", f"Content-Type: {ctype}", f"Content-Length: {len(data)}",
               "Connection: close", "Cache-Control: no-store", *(f"{k}: {v}" for k, v in CORS.items())]
        writer.write(("\r\n".join(hdr) + "\r\n\r\n").encode("latin-1") + data)
        await writer.drain()

    def _auth(self, req: Request) -> dict | None:
        c = self.hub.store.by_token(req.token())
        if c is not None:
            self.hub.store.touch(c["id"])
        return c

    # ------------------------------------------------------------------ routes
    async def _route(self, req: Request, w: asyncio.StreamWriter) -> None:
        m, p = req.method, req.path
        if m == "OPTIONS":
            return await self._respond(w, 204, "")
        if m == "GET" and p == "/":
            return await self._respond(w, 200, guide(self.hub.url, self.hub.mcp_command("$T")), "text/markdown; charset=utf-8")
        if m == "GET" and p == "/v1/cards":   # the card guide (genie_card_help): blocks, live sources, canvas, services
            return await self._respond(w, 200, CARDS_GUIDE.read_text("utf-8"), "text/markdown; charset=utf-8")
        if m == "GET" and p == "/v1":
            return await self._respond(w, 200, manifest(self.hub.url, self.hub.mcp_command()))
        if m == "POST" and p == "/v1/connect":
            try:
                info = req.json()
            except ValueError:
                return await self._respond(w, 400, err("invalid", "请求体不是 JSON"))
            c = self._auth(req)
            if c is not None:   # already paired: just (re)declare triggers
                status, body = await self.hub.receive(c, {"type": "triggers", "triggers": info.get("triggers") or []})
                return await self._respond(w, status, {**body, "connector": Store.public(c)})
            status, body = await self.hub.pair(info if isinstance(info, dict) else {}, req.headers.get("origin"))
            return await self._respond(w, status, body)

        if m == "POST" and p == "/v1/internal/permit":   # Claude Code sessions Genie started (connectors/cc_permit.py)
            peer = (w.get_extra_info("peername") or ("", 0))[0]
            if peer not in ("127.0.0.1", "::1", "localhost") or not self.hub.permit_key_ok(req.headers.get("x-genie-permit")):
                return await self._respond(w, 403, err("forbidden", "只给 Genie 自己开的 Claude Code 会话用"))
            try:
                body = req.json()
            except ValueError:
                return await self._respond(w, 400, err("invalid", "请求体不是 JSON"))
            out = await self.hub.permit(body if isinstance(body, dict) else {})
            return await self._respond(w, 200, out)

        c = self._auth(req)
        if c is None:
            return await self._respond(w, 401, err("unauthorized", "缺少或错误的 token（Authorization: Bearer …）"))
        if m == "GET" and p == "/v1/me":
            return await self._respond(w, 200, {"ok": True, "connector": Store.public(c), "url": self.hub.url})
        if m == "GET" and p == "/v1/inbox":
            since = int(req.query.get("since") or 0)
            wait = max(0.0, min(60.0, float(req.query.get("wait") or 0)))
            reader = str(req.query.get("reader") or "client")[:100]
            msgs = await self.hub.inbox(c["id"], since, wait, reader)
            return await self._respond(w, 200, {"ok": True, "messages": msgs,
                                                "next": max([x["seq"] for x in msgs], default=since)})
        if m == "GET" and p == "/v1/stream":
            return await self._sse(req, c, w)
        if m == "POST" and p in ("/v1/send", "/v1/triggers") or (m == "POST" and p.startswith("/v1/") and p[4:] in SHORTHAND):
            try:
                body = req.json()
            except ValueError:
                return await self._respond(w, 400, err("invalid", "请求体不是 JSON"))
            if p == "/v1/triggers":
                body = {"type": "triggers", **(body if isinstance(body, dict) else {"triggers": body})}
            elif p != "/v1/send":
                body = {**(body if isinstance(body, dict) else {}), "type": p[4:]}
            if isinstance(body, dict) and isinstance(body.get("messages"), list):
                results = [await self.hub.receive(c, x) for x in body["messages"][:20]]
                return await self._respond(w, 200, {"ok": all(s < 400 for s, _ in results), "results": [b for _, b in results]})
            status, out = await self.hub.receive(c, body)
            return await self._respond(w, status, out)
        return await self._respond(w, 404, err("not_found", f"没有 {m} {p}；看看 GET / 的说明"))

    # ------------------------------------------------------------------ SSE
    async def _sse(self, req: Request, c: dict, w: asyncio.StreamWriter) -> None:
        hdr = ["HTTP/1.1 200 OK", "Content-Type: text/event-stream; charset=utf-8", "Cache-Control: no-store",
               "Connection: keep-alive", "X-Accel-Buffering: no", *(f"{k}: {v}" for k, v in CORS.items())]
        w.write(("\r\n".join(hdr) + "\r\n\r\n").encode("latin-1"))
        lock = asyncio.Lock()

        class SSE(Session):
            kind = "sse"

            async def send(self, msg: dict) -> bool:
                if w.is_closing():
                    return False
                data = json.dumps(msg, ensure_ascii=False)
                async with lock:
                    w.write(f"id: {msg.get('seq', '')}\nevent: {msg.get('type', 'message')}\ndata: {data}\n\n".encode("utf-8"))
                    await w.drain()
                return True

        s = SSE(c["id"])
        since = int(req.query.get("since") or req.headers.get("last-event-id") or 0)
        await s.send({"type": "hello", "connector": Store.public(c), "seq": 0})
        for msg in (await self.hub.inbox(c["id"], since, 0)) if since else []:
            await s.send(msg)
        self.hub.add_session(s)
        try:
            while not w.is_closing():
                await asyncio.sleep(15)
                async with lock:
                    w.write(b": keep-alive\n\n")
                    await w.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self.hub.drop_session(s)

    # ------------------------------------------------------------------ WebSocket
    async def _websocket(self, req: Request, reader: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        proto = ServerProtocol(max_size=MAX_BODY)
        proto.receive_data(req.head)
        events = proto.events_received()
        if not events:
            return
        handshake = events[0]
        c = self._auth(req) if req.path == "/v1/ws" else None
        if c is None:
            resp = proto.reject(401 if req.path == "/v1/ws" else 404, "unauthorized: pass ?token=… or Authorization: Bearer …\n")
            proto.send_response(resp)
            w.write(b"".join(proto.data_to_send()))
            await w.drain()
            return
        proto.send_response(proto.accept(handshake))
        w.write(b"".join(proto.data_to_send()))
        await w.drain()
        lock = asyncio.Lock()

        async def flush() -> None:
            data = b"".join(proto.data_to_send())
            if data:
                w.write(data)
                await w.drain()

        class WS(Session):
            kind = "ws"

            async def send(self, msg: dict) -> bool:
                if w.is_closing():
                    return False
                async with lock:
                    proto.send_text(json.dumps(msg, ensure_ascii=False).encode("utf-8"))
                    await flush()
                return True

        s = WS(c["id"])
        await s.send({"type": "hello", "connector": Store.public(c), "seq": 0})
        since = int(req.query.get("since") or 0)
        for msg in (await self.hub.inbox(c["id"], since, 0)) if since else []:
            await s.send(msg)
        self.hub.add_session(s)
        parts: list[bytes] = []
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    proto.receive_eof()
                else:
                    proto.receive_data(data)
                for ev in proto.events_received():
                    if not isinstance(ev, Frame):
                        continue
                    if ev.opcode in (Opcode.TEXT, Opcode.CONT) and ev.opcode != Opcode.CLOSE:
                        parts.append(ev.data)
                        if ev.fin:
                            raw, parts = b"".join(parts), []
                            asyncio.create_task(self._ws_message(c, s, raw))
                async with lock:
                    await flush()
                if not data or proto.state.name == "CLOSED":
                    break
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self.hub.drop_session(s)

    async def _ws_message(self, c: dict, s: Session, raw: bytes) -> None:
        try:
            msg = json.loads(raw.decode("utf-8"))
        except ValueError:
            await s.send({"type": "error", **err("invalid", "不是 JSON")})
            return
        status, body = await self.hub.receive(self.hub.store.get(c["id"]) or c, msg)
        await s.send({"type": "ack", "in_reply_to": msg.get("id") if isinstance(msg, dict) else None,
                      "status": status, **body})


# ---------------------------------------------------------------------- self-description
def manifest(url: str, mcp: str) -> dict:
    return {
        "name": "OpenGenie connectors",
        "version": 1,
        "url": url,
        "auth": {"header": "Authorization: Bearer <token>", "query": "?token=<token>（SSE / WebSocket）",
                 "get_a_token": ["在 Genie 的 设置 › 连接 里新建连接器", "或 POST /v1/connect {name, description, triggers}，用户在桌面上点「允许」后返回 token"]},
        "endpoints": {
            "GET /": "这份说明（markdown）",
            "POST /v1/connect": "配对：{name, description?, triggers?, wait?} → {token}",
            "POST /v1/send": "发一条消息（下面的信封）；也可以 POST /v1/<type> 省掉 type",
            "POST /v1/triggers": "声明触发器：{triggers:[{name, kind:in|action, description, level, params}], replace?}",
            "GET /v1/inbox?since=&wait=": "取回传消息（长轮询，wait ≤ 60 秒）",
            "GET /v1/stream?since=": "SSE：持续推送回传消息",
            "GET /v1/ws?since=": "WebSocket：双向，同样的信封；每条入站消息回一个 ack",
            "GET /v1/me": "这个连接器的信息、权限和触发器",
        },
        "inbound": {
            "notify": {"text": "必填", "title": "可选", "trigger": "可选，如 task.done（新名字会自动注册）",
                       "level": "silent | notify | speak | ask（用户在设置里的选择优先）"},
            "ask": {"question": "必填", "options": "[{id,label}] 或 [\"字符串\"]，≤4", "free_text": "允许用户自由回答",
                    "wait": "阻塞等回答的秒数（≤900）", "ttl": "多久后过期（秒）"},
            "status": {"job": "任务名", "text": "进度说明", "progress": "0~1", "state": "running | done | failed"},
            "context": {"key": "名字", "text": "内容（空 = 删除）", "ttl": "秒"},
            "task": {"text": "请 Genie 在桌面上做的事（需要 task 权限）"},
            "card": {"card": "GenieUI spec", "markdown": "或者只给 markdown + title"},
            "result": {"in_reply_to": "invoke 的 id", "ok": True, "text": "结果"},
            "secret": {"name": "密钥库里的名字（{list: true} 只列名字，不给值）", "why": "拿去做什么（显示在用户的指纹验证框里）",
                       "→": "用户按指纹 / 输 Mac 密码同意后返回 {name, account, value}；每次都要同意，拒绝返回 403 denied（30 秒内别再要）。"
                            "需要 secret 权限；Genie 会告诉用户你拿到了哪一条。值只用于这一步，不要打印、写进文件或日志。"},
        },
        "outbound": {
            "reply": "用户对 ask 的回答：{in_reply_to, ask_id, choice, label, text, by}",
            "message": "用户让 Genie 转告的话：{text, from}",
            "invoke": "Genie 调用你声明的 action 触发器：{id, trigger, args} —— 用 result 回复",
            "task_result": "你派的任务做完了：{in_reply_to, status, say}",
            "secret": "你在任务里要的密钥（用户按指纹同意后）：{name, account, value}；取走后很快从内存里抹掉",
            "card_action": "用户点了你卡片上的按钮：{card, action}",
        },
        "mcp": {"command": mcp, "claude_code": f"claude mcp add genie -- {mcp}"},
    }


def guide(url: str, mcp: str) -> str:
    from .integrations import mcp_argv
    exe, *args = mcp_argv("$T")   # the bridge launcher in Genie's support folder, then --token $T
    add_json = json.dumps({"type": "stdio", "command": exe, "args": args, "env": {}}, ensure_ascii=False)
    return f"""# OpenGenie · 连接器（给 AI 和程序看的接入说明）

Genie 是这台 Mac 上的桌面助手：屏幕上的一个光球，用语音和用户交流，能看屏幕、操作电脑，替用户保管资料（信息库）和
密码 / API Key（密钥库），用户不在电脑前时还能通过飞书找到他。连到这里的 AI 或程序，可以借 Genie 找到用户：
干完活告诉他、需要决定时问他、要密钥时请他按指纹同意，以及读他让 Genie 转告的话。机器可读版：`GET {url}/v1`。

## 能接进来的
| 谁 | 怎么接 | 能做什么 |
|---|---|---|
| Claude Code（命令行 / 桌面版的 Code） | MCP（下面第 2 步） | genie_notify / ask / status / show / sync / inbox / secret |
| Codex、Cursor、Claude 桌面版对话、其他 MCP 客户端 | MCP | 同上 |
| 脚本、CI、定时任务 | HTTP（curl / Python） | 通知、提问、进度、卡片、要密钥 |
| 常驻服务 | WebSocket / SSE | 以上全部，并实时收到用户的回答、转告和动作调用 |
| 飞书 | Genie 设置 › 连接 › 飞书 | 用户在手机上跟 Genie 说话（不用接这个口） |

最省事：用户在 Genie 的 **设置 › 连接** 里点「一键接入」，Genie 自己把下面的配置写好。你是 AI、要自己接的话按下面做。

## 1. 拿 token
用户已经给了就直接用。否则自助配对（用户会在桌面上看到"允许 / 拒绝"，同意后返回 token）：
```bash
curl -s {url}/v1/connect -d '{{"name":"Claude Code","description":"写代码的 AI 助手","wait":120,"triggers":[{{"name":"task.done","level":"notify"}},{{"name":"need.input","level":"ask"}}]}}'
```

## 2. 写进你的客户端（把 $T 换成 token；写一次，之后每个新会话都有这些工具）
- **Claude Code**（对所有项目生效）：
```bash
claude mcp add-json -s user genie '{add_json}'
```
- **Codex**：在 `~/.codex/config.toml` 末尾加
```toml
[mcp_servers.genie]
command = {json.dumps(exe)}
args = {json.dumps(args, ensure_ascii=False)}
```
- **Cursor**：`~/.cursor/mcp.json`；**Claude 桌面版对话**：`~/Library/Application Support/Claude/claude_desktop_config.json`
```json
{{"mcpServers": {{"genie": {{"command": {json.dumps(exe)}, "args": {json.dumps(args, ensure_ascii=False)}}}}}}}
```
写好后：Claude Code / Codex 新开一个会话，桌面 App 重启一次，工具就出现了。验证：`claude mcp get genie`。

## 3. 怎么用（工具名都以 genie_ 开头）
- **genie_notify**：做完一件花了一阵子的事、出错了、或需要用户回来看时用。一两句话，先说结论（"测试全过了，改了 3 个文件"）。
  只有现在就必须知道的才用 level=speak。日常步骤不要报，同一件事不要发两遍。
- **genie_ask**：需要用户拍板、而他可能不在你窗口前（要不要部署、选哪个方案）。≤4 个短选项，会一直等到回答或超时。
- **genie_status**：长任务的进度，job 名保持一致，最后 state=done / failed。
- **genie_show**：用户需要细看的长结果（总结、表格），做成桌面上的卡片。
- **genie_sync**：你正在做什么（分支、任务），用户之后问 Genie 时它知道。
- **genie_inbox**：用户让 Genie 转告你的话（"告诉 Claude Code 先别合并"）。开始干活时、长步骤之后看一眼。
- **genie_secret**：要密码 / API Key / token 时用，`why` 写清用途；用户按指纹同意后拿到值，Genie 会告诉用户你拿了哪一条。
  值只用于这一步：不要打印、写进文件 / 日志 / 提交记录，也不要让用户把密钥贴进聊天。`list: true` 只看有哪些名字。
- **genie_result**：回复 inbox 里的 `invoke`（Genie 调用你声明的动作）。

## 4. 用 HTTP 直接发（脚本、CI）
```bash
T=gk_你的token
curl -s {url}/v1/notify -H "Authorization: Bearer $T" -d '{{"text":"测试全过了","trigger":"task.done"}}'
curl -s {url}/v1/ask    -H "Authorization: Bearer $T" -d '{{"question":"要部署到 staging 吗？","options":["部署","先别"],"wait":120}}'
curl -s {url}/v1/status -H "Authorization: Bearer $T" -d '{{"job":"build","text":"编译中","progress":0.4}}'
curl -s {url}/v1/context -H "Authorization: Bearer $T" -d '{{"key":"分支","text":"feature/login","ttl":3600}}'
curl -s {url}/v1/secret -H "Authorization: Bearer $T" -d '{{"name":"OpenAI API Key","why":"跑一下评测脚本"}}' --max-time 200
```
level：`silent`（只记下）· `notify`（光球打招呼 + 字幕）· `speak`（开口转告）· `ask`（开口 + 选项，等回答）。
`secret` 每次都要用户按指纹（或输 Mac 密码）同意；`{{"list":true}}` 只列名字。

收回传：长轮询 `GET {url}/v1/inbox?since=0&wait=30` · SSE `GET {url}/v1/stream?token=$T` ·
WebSocket `{url.replace('http', 'ws')}/v1/ws?token=$T`（发送同样的 JSON 信封，每条回一个 `ack`）。
回传类型：`reply`（用户的回答）· `message`（转告）· `invoke`（用 `result` 回复）· `task_result` · `card_action` · `secret`。

只监听本机；token 在 Genie 的 设置 › 连接 里管理，随时可以重置或删除。
"""
