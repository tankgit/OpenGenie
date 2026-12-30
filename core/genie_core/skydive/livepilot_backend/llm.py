"""Streaming Anthropic Messages, OpenAI Responses or Chat Completions for the backend planner.

One HTTP/1.1 keep-alive connection is reused across turns. Tool-use blocks are handed to
`on_block` as each complete tool call becomes available, so the executor
can start acting while the model is still decoding further blocks of the same turn.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from ...http_clients import CONNECT_ERRORS, ClientSlot
from ... import debug, openai_chat
from ...config import brain_root
from ...debug import trace


@dataclass
class TurnResult:
    blocks: list[dict] = field(default_factory=list)   # tool_use blocks: {id, name, input, t_start, t_done, error}
    texts: list[str] = field(default_factory=list)
    stop_reason: str | None = None
    usage: dict = field(default_factory=dict)
    t_first_ms: float = 0.0
    t_end_ms: float = 0.0
    http_status: int = 200
    error: str | None = None
    connection_failed: bool = False

    @property
    def t_first_block_ms(self) -> float | None:
        return self.blocks[0]["t_done"] if self.blocks else None


class LLMClient:
    def __init__(self, base_url: str, api_key: str, model: str, thinking: str = "disabled",
                 max_tokens: int = 512, timeout: float = 60.0, first_timeout: float = 6.0,
                 protocol: str = "anthropic"):
        self.protocol = protocol
        self.first_timeout = first_timeout
        self.base_url = brain_root(base_url)
        self.api_key = api_key
        self.model = model
        self.thinking = thinking
        self.max_tokens = max_tokens
        self._clients = ClientSlot('livepilot', lambda: httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0),
            limits=httpx.Limits(max_keepalive_connections=4, max_connections=8)), lambda c: c.aclose())
        self.last_timings: dict = {}

    @property
    def endpoint(self) -> str:
        path = openai_chat.ENDPOINTS.get(self.protocol, '/v1/messages')
        return self.base_url + path

    def _headers(self) -> dict:
        if self.protocol in ('openai', 'responses'):
            return openai_chat.headers(self.api_key)
        return {"x-api-key": self.api_key, "Authorization": f"Bearer {self.api_key}",
                "anthropic-version": "2023-06-01", "content-type": "application/json",
                "accept-encoding": "identity"}

    def _body(self, system: str, tools: list[dict], messages: list[dict], limit: int | None = None) -> dict:
        if self.protocol in ('openai', 'responses'):
            return openai_chat.wire(self.protocol).body(self.model, system, messages, tools, limit or self.max_tokens)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": limit or self.max_tokens,
            "stream": True,
            "temperature": 0,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}] if system else [],
            "messages": messages,
        }
        if tools:
            body["tools"] = tools
        if self.thinking == "disabled":
            body["thinking"] = {"type": "disabled"}
        return body

    async def stream_turn(self, system: str, tools: list[dict], messages: list[dict],
                          on_block: Callable[[dict], None] | None = None, *, max_tokens: int | None = None,
                          channel: str = 'brain') -> TurnResult:
        """Stream one assistant turn. on_block fires when each tool_use block is complete."""
        if not self.base_url or not self.api_key or not self.model:
            return TurnResult(error='请在「想与做」填写后台接口、模型 ID 和 API Key')
        t0 = time.perf_counter()
        res = TurnResult()
        acc: dict[int, dict] = {}
        body = self._body(system, tools, messages, max_tokens)
        ref = debug.next_id('L') if trace.key else ''
        request_data = {
            'protocol': self.protocol, 'model': self.model, 'max_tokens': max_tokens or self.max_tokens,
            'thinking': body.get('thinking'), 'temperature': body.get('temperature'), 'stream': body.get('stream'),
            'tools': [t.get('name') if isinstance(t, dict) else getattr(t, 'name', None) for t in tools],
            'latest': messages[-1] if messages else None,
            'system': system, 'history_count': max(0, len(messages) - 1), 'history': messages[:-1] if len(messages) > 1 else [],
        }
        first_sent = [False]
        name, module = ('回复偏好模型', 'speech') if channel == 'context' else ('LivePilot 模型', 'livepilot.llm')

        def first(kind: str) -> None:
            if trace.key and not first_sent[0]:
                first_sent[0] = True
                trace.emit(channel, name + ' · 首个输出', {'type': kind}, ref=ref, ms=debug.elapsed(t0),
                           origin='llm', module=module, preview=kind)

        # Some gateways buffer large drawing calls until the first complete block.
        large = max_tokens and (max_tokens > self.max_tokens or self.protocol in ('openai', 'responses'))
        first_timeout = max(self.first_timeout, 40) if large else self.first_timeout
        with trace.span(channel, name, request_data, ref=ref, preview=self.model,
                        origin='llm', module=module) as out:
            try:
                async with self._clients.use() as client, client.stream(
                        "POST", self.endpoint, json=body, headers=self._headers()) as r:
                    res.http_status = r.status_code
                    if self.protocol in ('openai', 'responses'):
                        api = openai_chat.wire(self.protocol)
                        async for kind, data in api.events(r, tools, t0, first_timeout):
                            if kind == 'first':
                                label, res.t_first_ms = data
                                first(label)
                            elif kind == 'text':
                                res.texts.append(data)
                            elif kind == 'tool':
                                res.blocks.append(data)
                                if on_block is not None:
                                    on_block(data)
                            elif kind == 'usage':
                                res.usage = data
                            elif kind == 'finish':
                                res.stop_reason = data
                        return res
                    if r.status_code != 200:
                        raw = await r.aread()
                        res.error = f"HTTP {r.status_code}: {raw[:300].decode('utf-8', 'replace')}"
                        return res
                    it = r.aiter_lines().__aiter__()
                    first_deadline = (time.perf_counter() + first_timeout) if first_timeout else None
                    while True:
                        if res.t_first_ms == 0.0 and first_deadline is not None:
                            remaining = first_deadline - time.perf_counter()
                            if remaining <= 0:
                                res.error = f"first-token timeout ({first_timeout}s)"
                                break
                            try:
                                line = await asyncio.wait_for(it.__anext__(), timeout=remaining)
                            except asyncio.TimeoutError:
                                res.error = f"first-token timeout ({first_timeout}s)"
                                break
                            except StopAsyncIteration:
                                break
                        else:
                            try:
                                line = await it.__anext__()
                            except StopAsyncIteration:
                                break
                        if not line or not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            e = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        et = e.get("type")
                        now = (time.perf_counter() - t0) * 1000
                        if et == "content_block_start":
                            if res.t_first_ms == 0.0:
                                res.t_first_ms = now
                            b = e.get("content_block") or {}
                            first('工具调用' if b.get('type') == 'tool_use' else '文本')
                            idx = e.get("index", len(acc))
                            if b.get("type") == "tool_use":
                                acc[idx] = {"id": b.get("id"), "name": b.get("name"), "raw": "", "t_start": now}
                            elif b.get("type") == "text":
                                acc[idx] = {"text": True}
                        elif et == "content_block_delta":
                            if res.t_first_ms == 0.0:
                                res.t_first_ms = now
                            d = e.get("delta") or {}
                            first('工具参数' if d.get('type') == 'input_json_delta' else '文本')
                            idx = e.get("index")
                            if d.get("type") == "input_json_delta" and idx in acc and not acc[idx].get("text"):
                                acc[idx]["raw"] += d.get("partial_json") or ""
                            elif d.get("type") == "text_delta":
                                txt = d.get("text") or ""
                                if idx in acc and acc[idx].get("text"):
                                    res.texts.append(txt)
                        elif et == "content_block_stop":
                            idx = e.get("index")
                            b = acc.pop(idx, None)
                            if b and not b.get("text"):
                                raw = b.get("raw") or ""
                                err = None
                                try:
                                    inp = json.loads(raw) if raw.strip() else {}
                                except json.JSONDecodeError as ex:
                                    inp = {"raw": raw}
                                    err = f"bad tool json: {ex}"
                                blk = {"id": b.get("id"), "name": b.get("name"), "input": inp, "raw": raw,
                                       "t_start": round(b.get("t_start", now), 1), "t_done": round(now, 1), "error": err}
                                res.blocks.append(blk)
                                if on_block is not None:
                                    on_block(blk)
                        elif et == "message_delta":
                            d = e.get("delta") or {}
                            res.stop_reason = d.get("stop_reason") or res.stop_reason
                            if isinstance(e.get("usage"), dict):
                                res.usage = e["usage"]
            except openai_chat.ChatError as exc:
                res.error = str(exc)
            except TimeoutError:
                res.error = f"first-token timeout ({first_timeout}s)"
            except (httpx.HTTPError, OSError) as exc:
                res.connection_failed = isinstance(exc, CONNECT_ERRORS) and not res.blocks and not res.t_first_ms
                if res.connection_failed:
                    res.http_status = 0
                res.error = type(exc).__name__ if res.connection_failed else f"{type(exc).__name__}: {exc}"
            finally:
                res.t_end_ms = round((time.perf_counter() - t0) * 1000, 1)
                self.last_timings = {"ttft_ms": round(res.t_first_ms, 1), "total_ms": res.t_end_ms,
                                     "first_block_ms": res.t_first_block_ms}
                if out is not None:
                    text = ''.join(res.texts)
                    blocks = [{k: v for k, v in b.items() if k != 'raw'} for b in res.blocks]
                    tool_names = ', '.join(str(b.get('name') or '') for b in blocks)
                    out.update(
                        data={
                            'text': text, 'blocks': blocks, 'stop_reason': res.stop_reason, 'usage': res.usage,
                            'http_status': res.http_status, 'error': res.error,
                            't_first_ms': round(res.t_first_ms, 1), 't_end_ms': res.t_end_ms,
                            'first_block_ms': res.t_first_block_ms,
                        },
                        preview=text[:400] or tool_names or res.error or f'HTTP {res.http_status}',
                        level='error' if res.error else '',
                    )
            return res

    def _prewarm_body(self, system: str, tools: list[dict]) -> dict:
        body = self._body(system, tools, [{"role": "user", "content": [{"type": "text", "text": "ping"}]}], 1)
        body["stream"] = False
        return body

    async def prewarm(self, system: str, tools: list[dict]) -> dict:
        """One tiny request with the exact system+tools prefix: opens the keep-alive connection and writes
        the prompt cache so the first real turn starts warm (no cold prefill of the static prefix)."""
        t0 = time.perf_counter()
        out = {"ok": False, "ms": 0.0, "status": 0, "cache_read": None, "error": None}
        try:
            async with self._clients.use() as client:
                r = await client.post(self.endpoint, json=self._prewarm_body(system, tools),
                                      headers=self._headers())
            out["status"] = r.status_code
            out["ok"] = r.status_code == 200
            if r.status_code == 200:
                try:
                    u = r.json().get("usage") or {}
                    out["cache_read"] = u.get("cache_read_input_tokens")
                    out["cache_creation"] = u.get("cache_creation_input_tokens")
                except Exception:
                    pass
            else:
                out["error"] = f"HTTP {r.status_code}"
        except Exception as exc:  # noqa: BLE001
            out["error"] = f"{type(exc).__name__}: {exc}"
        out["ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return out

    async def close(self) -> None:
        try:
            await self._clients.aclose()
        except Exception:
            pass
