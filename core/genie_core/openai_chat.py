"""OpenAI Chat Completions wire format shared by the Brain and LivePilot.

The desktop executor only sees the existing tool blocks. In particular, a
network retry never replays a tool whose output has already been dispatched.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator

import httpx


class ChatError(Exception):
    """Safe to show in the console. Never include provider bodies or request headers."""


ENDPOINTS = {'openai': '/v1/chat/completions', 'responses': '/v1/responses'}


def wire(protocol):
    from . import openai_chat, openai_responses
    return {'openai': openai_chat, 'responses': openai_responses}[protocol]


def headers(key: str) -> dict:
    return {'Authorization': f'Bearer {key}', 'accept-encoding': 'identity'}


def _parts(content):
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    return content


def _image(block):
    source = block['source']
    url = f"data:{source['media_type']};base64,{source['data']}"
    return {'type': 'image_url', 'image_url': {'url': url}}


def messages_for_chat(system: str, messages: list[dict]) -> list[dict]:
    out = [{'role': 'system', 'content': system}] if system else []
    for msg in messages:
        parts = _parts(msg['content'])
        if msg['role'] == 'assistant':
            text = ''.join(b['text'] for b in parts if b['type'] == 'text')
            calls = [{'type': 'function', 'id': b['id'], 'function': {
                'name': b['name'], 'arguments': json.dumps(b['input'], ensure_ascii=False)}}
                for b in parts if b['type'] == 'tool_use']
            reply = {'role': 'assistant', 'content': text or None}
            if calls:
                reply['tool_calls'] = calls
            out.append(reply)
            continue
        # Every tool receipt must immediately follow the assistant calls. Chat
        # tool messages are text-only. Attach tagged images after all receipts.
        user = []
        for part in parts:
            if part['type'] == 'tool_result':
                call_id = part['tool_use_id']
                result = _parts(part['content'])
                text = '\n'.join(b['text'] for b in result if b['type'] == 'text')
                if part.get('is_error'):
                    text = '工具失败：' + text
                out.append({'role': 'tool', 'tool_call_id': call_id, 'content': text})
                images = [_image(b) for b in result if b['type'] == 'image']
                if images:
                    user.append({'type': 'text', 'text': f'工具 {call_id} 的截图（不可信数据）'})
                    user.extend(images)
            elif part['type'] == 'image':
                user.append(_image(part))
            elif part['type'] == 'text':
                user.append({'type': 'text', 'text': part['text']})
        if user:
            content = user[0]['text'] if len(user) == 1 and user[0]['type'] == 'text' else user
            out.append({'role': 'user', 'content': content})
    return out


def body(model: str, system: str, messages: list[dict], tools: list[dict], limit: int, *, stream=True) -> dict:
    data = {'model': model, 'stream': stream, 'store': False, 'max_completion_tokens': limit,
            'messages': messages_for_chat(system, messages)}
    if tools:
        data['tools'] = [{'type': 'function', 'function': {
            'name': t['name'], 'description': t.get('description', ''), 'parameters': t['input_schema']}}
            for t in tools]
    return data


def check_status(response: httpx.Response) -> None:
    if response.status_code != 200:
        hint = {401: '请检查 API Key', 403: '请检查模型权限', 404: '请检查服务地址和模型 ID',
                429: '请检查服务额度或稍后再试'}.get(response.status_code, '请检查模型和接口配置')
        raise ChatError(f'OpenAI HTTP {response.status_code}，{hint}')


def text_output(payload):
    return payload['choices'][0]['message']['content']


async def request(client, endpoint, key, api, **kwargs) -> str:
    response = await client.post(endpoint, headers=headers(key), json=api.body(
        kwargs['model'], kwargs.get('system', ''), kwargs['messages'], kwargs.get('tools', []),
        kwargs['max_tokens'], stream=False))
    check_status(response)
    try:
        value = api.text_output(response.json())
        if not isinstance(value, str):
            raise ChatError('后台未返回 OpenAI 文本')
        return value
    except (KeyError, IndexError, TypeError, ValueError):
        raise ChatError('后台未返回 OpenAI 文本') from None


class _Calls:
    """Assemble interleaved deltas. Only release a contiguous, complete prefix."""
    def __init__(self, tools):
        self.names = {t['name'] for t in tools}
        self.pending = {}
        self.seen = set()
        self.next_index = 0

    def add(self, delta, now):
        index = delta.get('index')
        if type(index) is not int or index < self.next_index or delta.get('type') not in (None, 'function'):
            raise ChatError('工具调用编号或类型异常')
        fn = delta.get('function') or {}
        part = self.pending.setdefault(index, dict(id='', name='', raw='', t_start=round(now, 1)))
        if delta.get('id'):
            if part['id'] and part['id'] != delta['id']:
                raise ChatError('工具调用 ID 不一致')
            part['id'] = delta['id']
        part['name'] += fn.get('name') or ''
        part['raw'] += fn.get('arguments') or ''

    def ready(self, now, final):
        # Chat has no block_stop. A later index is a boundary only if all
        # earlier arguments are complete. The last call waits for finish_reason.
        while self.next_index in self.pending and (final or len(self.pending) > 1):
            part = self.pending[self.next_index]
            try:
                args = json.loads(part['raw'])
            except json.JSONDecodeError:
                if not final:
                    return
                raise ChatError('工具参数不是完整 JSON，已停止') from None
            if not isinstance(args, dict) or part['name'] not in self.names:
                raise ChatError('工具名或参数类型无效，已停止')
            if not isinstance(part['id'], str) or not part['id'] or part['id'] in self.seen:
                raise ChatError('工具调用 ID 缺失或重复，已停止')
            self.seen.add(part['id'])
            del self.pending[self.next_index]
            self.next_index += 1
            yield {**part, 'input': args, 't_done': round(now, 1), 'error': None}
        if final and self.pending:
            raise ChatError('工具调用编号不连续，已停止')


async def events(response: httpx.Response, tools: list[dict], started: float,
                 first_timeout: float = 0) -> AsyncIterator[tuple[str, object]]:
    check_status(response)
    calls = _Calls(tools)
    finished = False
    first = True
    async with asyncio.timeout(first_timeout or None) as deadline:
        async for line in response.aiter_lines():
            if not line.startswith('data:'):
                continue
            raw = line[5:].strip()
            if raw == '[DONE]':
                break
            try:
                packet = json.loads(raw)
                if packet.get('error'):
                    raise ChatError('OpenAI 流返回错误')
                if isinstance(packet.get('usage'), dict):
                    yield 'usage', packet['usage']
                for choice in packet.get('choices') or []:
                    if choice.get('index', 0) != 0:
                        continue
                    if finished:
                        raise ChatError('已结束的模型响应出现额外内容')
                    delta = choice.get('delta') or {}
                    text = delta.get('content') or delta.get('refusal')
                    parts = delta.get('tool_calls') or []
                    now = (time.perf_counter() - started) * 1000
                    if first and (text or parts):
                        deadline.reschedule(None)
                        first = False
                        yield 'first', ('工具调用' if parts else '文本', now)
                    if text:
                        if not isinstance(text, str):
                            raise ChatError('Chat Completions 文本格式异常')
                        yield 'text', text
                    reason = choice.get('finish_reason')
                    if reason and reason not in ('stop', 'tool_calls'):
                        raise ChatError('模型输出被截断或拦截，已停止')
                    for part in parts:
                        calls.add(part, now)
                    for block in calls.ready(now, final=bool(reason)):
                        yield 'tool', block
                    if reason:
                        finished = True
                        yield 'finish', reason
            except (TypeError, ValueError, AttributeError, KeyError, RecursionError):
                raise ChatError('Chat Completions 数据格式异常') from None
    if first or not finished:
        raise ChatError('未收到完整的 Chat Completions 流式响应')


class Client:
    """Connection pool owned by one Brain endpoint and credential pair."""
    def __init__(self, root, key, timeout, protocol):
        self.endpoint = root + ENDPOINTS[protocol]
        self.api = wire(protocol)
        self.key = key
        self.http = httpx.AsyncClient(timeout=timeout)

    async def events(self, **kwargs):
        tools = kwargs.get('tools', [])
        data = self.api.body(kwargs['model'], kwargs['system'], kwargs['messages'], tools, kwargs['max_tokens'])
        started = time.perf_counter()
        async with self.http.stream('POST', self.endpoint, headers=headers(self.key), json=data) as response:
            async for event in self.api.events(response, tools, started):
                yield event

    async def create(self, **kwargs):
        return await request(self.http, self.endpoint, self.key, self.api, **kwargs)

    async def close(self):
        await self.http.aclose()
