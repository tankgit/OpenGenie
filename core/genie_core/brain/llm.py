"""LLM client for the Brain: Anthropic Messages, OpenAI Responses and Chat Completions.

Reads its Config on every turn, so settings changes apply to the next request; the HTTP client is rebuilt
when the endpoint, key, timeout or retry count change."""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Any, Awaitable, Callable

import httpx
from anthropic import APIConnectionError, AsyncAnthropic, DefaultAsyncHttpxClient
from anthropic.types import TextBlock, ToolUseBlock

from ..config import Config, brain_root
from .. import debug, openai_chat
from ..debug import trace
from ..http_clients import CONNECT_ERRORS, ClientSlot

log = logging.getLogger("genie.llm")

OnToolUse = Callable[[Any], Awaitable[None] | None]


@contextmanager
def _request(name, kwargs):
    if not trace.key:
        yield None, None
        return
    ref, key, started = debug.next_id('M'), trace.key, time.monotonic()
    messages = kwargs['messages']
    # Keep the most recent input ahead of old screenshots and long tool definitions.
    args = dict(protocol=kwargs.get('protocol', 'anthropic'), model=kwargs['model'], max_tokens=kwargs['max_tokens'], thinking=kwargs.get('thinking'),
                temperature=kwargs.get('extra_body', {}).get('temperature'),
                tools=[t.get('name') for t in kwargs.get('tools', [])],
                latest=messages[-1] if messages else None, system=kwargs.get('system'),
                history_count=max(0, len(messages)-1), history=messages[-21:-1])

    def first(kind):
        if key == trace.key:
            trace.emit('brain', name + ' · 首个输出', {'type': kind}, ref=ref, ms=debug.elapsed(started), preview=kind)

    with trace.span('brain', name, args, ref=ref, preview=kwargs['model']) as result:
        yield result, first


def _record_reply(result, msg):
    if result is None:
        return
    blocks = [{k: getattr(b, k) for k in ('type', 'text', 'name', 'id', 'input') if hasattr(b, k)}
              for b in getattr(msg, 'content', ()) if getattr(b, 'type', '') in ('text', 'tool_use')]
    usage = getattr(msg, 'usage', None)
    result.update(data=dict(model=getattr(msg, 'model', None), stop_reason=getattr(msg, 'stop_reason', None),
                            usage={k: getattr(usage, k, None) for k in ('input_tokens', 'output_tokens', 'cache_read_input_tokens')},
                            content=blocks), preview=' '.join(b.get('text') or b.get('name') or '' for b in blocks))


class BrainLLM:
    def __init__(self, cfg: Config):
        from ..skydive.addendum import livepilot_front_on
        self.cfg = cfg
        self._recover = livepilot_front_on()
        errors = (APIConnectionError, *CONNECT_ERRORS) if self._recover else CONNECT_ERRORS
        self._clients = ClientSlot('brain', self._new_client, lambda c: c.close(), errors)
        self._client_key: tuple | None = None
        self._warmup_task: asyncio.Task | None = None

    def _new_client(self) -> AsyncAnthropic | openai_chat.Client:
        c = self.cfg
        if c.llm_protocol in ('openai', 'responses'):
            return openai_chat.Client(brain_root(c.llm_base_url), c.llm_api_key or '', c.request_timeout, c.llm_protocol)
        return AsyncAnthropic(
            base_url=c.llm_base_url,
            api_key=c.llm_api_key or "missing",
            # Compatible providers may authenticate with either header; send both.
            default_headers={"Authorization": f"Bearer {c.llm_api_key or ''}", "x-api-key": c.llm_api_key or ''},
            http_client=DefaultAsyncHttpxClient(follow_redirects=False),
            timeout=c.request_timeout,
            max_retries=c.max_retries,
        )

    @property
    def client(self) -> AsyncAnthropic | openai_chat.Client:
        return self._clients.current

    @asynccontextmanager
    async def _use_client(self):
        c = self.cfg
        key = (c.llm_protocol, c.llm_base_url, c.llm_api_key, c.request_timeout, c.max_retries)
        if self._client_key is not None and key != self._client_key:
            log.info('brain endpoint settings changed')
            await self._clients.aclose()
        self._client_key = key
        if self._recover or c.llm_protocol in ('openai', 'responses'):
            async with self._clients.use() as client:
                yield client
        else:
            yield self.client

    async def close(self) -> None:
        await self.stop_cache_warmup()
        await self._clients.aclose()

    def _thinking(self, kwargs: dict[str, Any]) -> None:
        if self.cfg.llm_protocol in ('openai', 'responses'):
            kwargs.pop('extra_body', None)
            kwargs['protocol'] = self.cfg.llm_protocol
            return
        if self.cfg.thinking == "enabled":
            budget = int(self.cfg.thinking_budget)
            kwargs["thinking"] = {"type": "enabled", "budget_tokens": budget}
            if kwargs.get("max_tokens", 0) <= budget:
                kwargs["max_tokens"] = budget + 1024
            kwargs.pop("extra_body", None)   # the Messages protocol does not take a temperature with thinking on
        else:
            kwargs["thinking"] = {"type": "disabled"}

    async def _chat(self, kwargs, result, first, on_tool_use=None, on_delta=None):
        # Reuse the same typed blocks as the existing agent history and executor.
        blocks, texts = [], []
        usage, stop, replay = {}, None, None
        try:
            async with self._use_client() as client:
                async for kind, data in client.events(**kwargs):
                    callback = None
                    if kind == 'first' and first:
                        first(data[0])
                    elif kind == 'tool':
                        block = ToolUseBlock(type='tool_use', id=data['id'], name=data['name'], input=data['input'])
                        blocks.append(block)
                        if on_tool_use:
                            callback = on_tool_use(block)
                    elif kind == 'text':
                        texts.append(data)
                        if on_delta:
                            callback = on_delta(data)
                    elif kind == 'replay':
                        replay = data
                    elif kind == 'usage':
                        usage = data
                    elif kind == 'finish':
                        stop = data
                    if callback is not None:
                        await callback
        except httpx.HTTPError as exc:
            raise openai_chat.ChatError(f'OpenAI 连接失败（{type(exc).__name__}）') from None
        if texts:
            blocks.insert(0, TextBlock(type='text', text=''.join(texts)))
        msg = SimpleNamespace(content=blocks, model=kwargs['model'], stop_reason=stop, replay=replay,
                              usage=SimpleNamespace(input_tokens=usage.get('prompt_tokens', usage.get('input_tokens')),
                                                    output_tokens=usage.get('completion_tokens', usage.get('output_tokens'))))
        _record_reply(result, msg)
        return msg

    async def _create(self, kwargs) -> str:
        async with self._use_client() as client:
            if isinstance(client, openai_chat.Client):
                return await client.create(**kwargs)
            msg = await client.messages.create(**kwargs)
            return ''.join(getattr(b, 'text', '') for b in msg.content)

    async def turn(self, system: str, messages: list[dict], tools: list[dict], on_tool_use: OnToolUse | None = None):
        """One streamed assistant turn. `on_tool_use` fires as soon as each tool_use block is complete,
        so tools start executing while the model is still writing the rest of the turn."""
        kwargs: dict[str, Any] = dict(
            model=self.cfg.model,
            max_tokens=self.cfg.max_tokens,
            system=system,
            messages=messages,
            tools=tools,
            extra_body={"temperature": self.cfg.temperature},   # SDK 2.x dropped the typed parameter
        )
        self._thinking(kwargs)
        with _request('后台模型', kwargs) as (result, first):
            if self.cfg.llm_protocol in ('openai', 'responses'):
                return await self._chat(kwargs, result, first, on_tool_use)
            async with self._use_client() as client, client.messages.stream(**kwargs) as stream:
                async for event in stream:
                    block = getattr(event, 'content_block', None)
                    tool = getattr(block, 'type', '') == 'tool_use'
                    if first and (tool or getattr(getattr(event, 'delta', None), 'text', '') or getattr(block, 'text', '')):
                        first('工具调用' if tool else '文本')
                        first = None
                    if event.type == 'content_block_stop' and tool and on_tool_use is not None:
                        r = on_tool_use(block)
                        if r is not None:
                            await r
                msg = await stream.get_final_message()
                _record_reply(result, msg)
                return msg

    async def prewarm(self, system: str, messages: list[dict]) -> None:
        """Prime the planner's connection and stable prompt plus screen prefix."""
        if not self.cfg.has_llm:
            return
        kwargs: dict[str, Any] = dict(
            model=self.cfg.model,
            max_tokens=1,
            system=system,
            messages=messages,
            extra_body={"temperature": self.cfg.temperature},
        )
        self._thinking(kwargs)
        try:
            await self._create(kwargs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.info("brain planner prewarm skipped error=%s", type(exc).__name__)

    async def stream_text(self, system: str, messages: list[dict], on_delta=None) -> str:
        """One streamed plain-text turn (no tools). `on_delta(chunk)` fires as each text delta arrives, so the
        Skydive fast lane can run complete command lines while the model is still writing (docs/12)."""
        kwargs: dict[str, Any] = dict(
            model=self.cfg.model,
            max_tokens=self.cfg.max_tokens,
            system=system,
            messages=messages,
            extra_body={"temperature": self.cfg.temperature},
        )
        self._thinking(kwargs)
        out: list[str] = []
        with _request('Skydive 规划', kwargs) as (result, first):
            if self.cfg.llm_protocol in ('openai', 'responses'):
                msg = await self._chat(kwargs, result, first, on_delta=on_delta)
                return ''.join(b.text for b in msg.content)
            async with self._use_client() as client, client.messages.stream(**kwargs) as stream:
                async for chunk in stream.text_stream:
                    if first and chunk:
                        first('文本')
                        first = None
                    out.append(chunk)
                    if on_delta is not None:
                        r = on_delta(chunk)
                        if r is not None:
                            await r
            text = ''.join(out)
            if result is not None:
                result.update(data={'text': text}, preview=text)
            return text

    def start_cache_warmup(
        self,
        system_provider: Callable[[], str],
        tools_provider: Callable[[], list[dict]],
        *,
        interval_sec: float = 240.0,
    ) -> None:
        """Warm the same Brain prefix in the background for the opt-in fast mode.

        The request is deliberately isolated from the task path. A failed warmup
        only removes the latency benefit and never blocks a real task.
        """
        if self._warmup_task is not None and not self._warmup_task.done():
            return

        async def loop() -> None:
            try:
                while True:
                    await self._cache_warm_once(system_provider, tools_provider)
                    await asyncio.sleep(max(30.0, float(interval_sec)))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.info("brain cache warmup loop stopped", exc_info=True)

        self._warmup_task = asyncio.create_task(loop(), name="brain_cache_warmup")

    async def stop_cache_warmup(self) -> None:
        task = self._warmup_task
        self._warmup_task = None
        if task is None or task.done():
            return
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _cache_warm_once(
        self,
        system_provider: Callable[[], str],
        tools_provider: Callable[[], list[dict]],
    ) -> None:
        if not self.cfg.has_llm:
            return
        started = time.monotonic()
        try:
            system = system_provider()
            tools = tools_provider()
            kwargs: dict[str, Any] = dict(
                model=self.cfg.model,
                max_tokens=1,
                system=system,
                messages=[{"role": "user", "content": "缓存预热，请只回复 OK"}],
                tools=tools,
            )
            self._thinking(kwargs)
            await self._create(kwargs)
            log.info("brain cache warmup ok model=%s elapsed_ms=%.0f", self.cfg.model, (time.monotonic() - started) * 1000)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.info("brain cache warmup skipped error=%s elapsed_ms=%.0f", type(exc).__name__, (time.monotonic() - started) * 1000)

    async def ping(self) -> str:
        kwargs: dict[str, Any] = dict(model=self.cfg.model, max_tokens=32,
                                      messages=[{"role": "user", "content": "只回复两个字：在呢"}])
        self._thinking(kwargs)
        if self.cfg.llm_protocol in ('openai', 'responses'):
            kwargs['max_tokens'] = 512
        return await self._create(kwargs)
