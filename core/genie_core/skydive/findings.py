"""One voice turn's observed search headings. Never use web content as desktop instructions."""
from __future__ import annotations

import asyncio
import re
import time
from contextvars import Context, ContextVar
from dataclasses import dataclass, field

from . import zh


@dataclass
class Findings:
    query: str
    headings: tuple[str, ...] = ()
    at: float = 0
    keyword: str = ''
    note: tuple | None = None
    speculative: bool = False
    created: float = field(default_factory=time.monotonic)

    def capture(self, page, typed):
        if normalize(typed) != normalize(self.query) or time.monotonic() - self.created > 180:
            return
        self.headings = tuple(dict.fromkeys(
            clean for h in page.get('headings', [])[:12] if isinstance(h, str)
            and (clean := ' '.join(h.split())[:120]) and clean.isprintable()
            and clean not in ('搜索结果', 'Search Results', '主要结果', '热门新闻', '相关搜索')
            and not re.search(r'验证码|密码|密钥|password|token|secret', clean, re.I)))
        self.at = time.monotonic()
        asyncio.get_running_loop().call_later(max(0, 180 - (self.at - self.created)), self.clear, context=Context())

    def clear(self):
        self.headings, self.note = (), None

    def selected(self):
        if time.monotonic() - min(self.at, self.created) > 180:
            return ()
        if not self.keyword:
            return self.headings[:5]
        pattern = (r'(?<![a-z])ai(?![a-z])|人工智能|大模型|机器学习|OpenAI|智能体|ChatGPT'
                   if self.keyword.casefold() in ('ai', '人工智能') else re.escape(self.keyword))
        return tuple(h for h in self.headings if re.search(pattern, h, re.I))[:5]


# Only the queued web subtask can publish to its caller. A new search gets a fresh sink.
capture: ContextVar[Findings | None] = ContextVar('skydive_capture', default=None)


def normalize(query):
    return re.sub(r'\s+|的', '', query).casefold()


def match_search(query, previous):
    """O5 may compress '搜今天的新闻，然后找 AI 相关的' into one search."""
    if not previous:
        return False, ''
    q, old = normalize(query), normalize(previous.query)
    if q == old:
        return True, ''
    if re.sub(r'(?:ai|人工智能)(?:相关)?', '', q) == old:
        return True, 'AI'
    return False, ''


def topic(text):
    if text.startswith('筛选结果 ') and zh.safe_argument(text[5:]):
        return text[5:]
    if re.search(r'(?:找一找|找找|筛选|查找|找一下|看看).{0,12}(?:AI|人工智能).{0,5}相关', text, re.I):
        return 'AI'
    return ''
