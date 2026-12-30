"""Stateless OpenAI Responses API for desktop planning and multi-turn tasks."""
from __future__ import annotations

import asyncio
import json
import time

from .openai_chat import ChatError, check_status, _parts


class AssistantTurn(dict):
    """Keep replay items in this task only, outside the traceable message dict."""
    def __init__(self, content, items):
        super().__init__(role='assistant', content=content)
        self.items_for_replay = items


def _part(block):
    if block['type'] == 'image':
        src = block['source']
        return {'type': 'input_image', 'image_url': f"data:{src['media_type']};base64,{src['data']}"}
    return {'type': 'input_text', 'text': block['text']}


def _inputs(messages):
    items = []
    for message in messages:
        if isinstance(message, AssistantTurn):
            items.extend(message.items_for_replay)
            continue
        content = []
        for block in _parts(message['content']):
            if block['type'] == 'tool_result':
                result = [_part(p) for p in _parts(block['content'])]
                if block.get('is_error'):
                    result.insert(0, {'type': 'input_text', 'text': '工具失败'})
                items.append({'type': 'function_call_output', 'call_id': block['tool_use_id'], 'output': result})
            elif block['type'] == 'tool_use':
                items.append({'type': 'function_call', 'name': block['name'], 'call_id': block['id'],
                              'arguments': json.dumps(block['input'], ensure_ascii=False)})
            else:
                content.append(_part(block))
        if content:
            items.append({'role': message['role'], 'content': content})
    return items


def body(model, system, messages, tools, limit, *, stream=True):
    data = dict(model=model, stream=stream, store=False, input=_inputs(messages),
                max_output_tokens=max(16, limit), instructions=system)
    if tools:
        # With store=False, replay encrypted reasoning items locally on tool follow-ups.
        data['include'] = ['reasoning.encrypted_content']
        # The act schema has many optional, mutually exclusive fields.
        data['tools'] = [dict(type='function', name=t['name'], description=t.get('description', ''),
                              parameters=t['input_schema'], strict=False) for t in tools]
    return data


def text_output(payload):
    return ''.join(part['text'] for item in payload['output'] if item['type'] == 'message'
                   for part in item['content'] if part['type'] == 'output_text')


async def events(response, tools, started, first_timeout=0):
    check_status(response)
    names = {t['name'] for t in tools}
    starts, done, seen = {}, {}, set()
    first = True
    async with asyncio.timeout(first_timeout or None) as deadline:
        async for line in response.aiter_lines():
            if not line.startswith('data:'):
                continue
            raw = line[5:].strip()
            if raw == '[DONE]':
                break
            try:
                event = json.loads(raw)
                kind = event['type']
                if kind in ('error', 'response.failed', 'response.incomplete'):
                    raise ChatError('Responses 请求失败或输出被截断，已停止')
                now = round((time.perf_counter() - started) * 1000, 1)
                item = event.get('item') or {}
                tool = item.get('type') == 'function_call'
                text = kind in ('response.output_text.delta', 'response.refusal.delta')
                if first and (tool or text):
                    first = False
                    deadline.reschedule(None)
                    yield 'first', ('工具调用' if tool else '文本', now)
                if text:
                    if not isinstance(event['delta'], str):
                        raise ChatError('Responses 文本格式异常')
                    yield 'text', event['delta']
                elif kind == 'response.output_item.added':
                    starts[event['output_index']] = now
                elif kind == 'response.output_item.done':
                    index = event['output_index']
                    if index in done:
                        raise ChatError('Responses 输出编号重复')
                    done[index] = item
                    if not tool:
                        continue
                    # The done item carries the complete JSON. Neither argument
                    # deltas nor the repeated final response trigger an action.
                    call_id = item['call_id']
                    args = json.loads(item['arguments'])
                    if (not isinstance(call_id, str) or not call_id or call_id in seen or
                            item.get('status', 'completed') != 'completed' or
                            item['name'] not in names or not isinstance(args, dict)):
                        raise ChatError('Responses 工具调用无效或重复，已停止')
                    seen.add(call_id)
                    yield 'tool', dict(id=call_id, name=item['name'], input=args, raw=item['arguments'],
                                       t_start=starts.get(index, now), t_done=now, error=None)
                elif kind == 'response.completed':
                    result = event['response']
                    output = result.get('output') or [done[i] for i in sorted(done)]
                    if result.get('status', 'completed') != 'completed' or first:
                        raise ChatError('Responses 未返回完整文本或工具调用')
                    if [x['call_id'] for x in output if x['type'] == 'function_call'] != [
                            x['call_id'] for x in done.values() if x['type'] == 'function_call']:
                        raise ChatError('Responses 工具回执不匹配')
                    yield 'replay', output
                    yield 'usage', result.get('usage') or {}
                    yield 'finish', 'tool_calls' if seen else 'stop'
                    return
            except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
                raise ChatError('Responses 数据格式异常') from None
    raise ChatError('Responses 流式响应意外中断')
