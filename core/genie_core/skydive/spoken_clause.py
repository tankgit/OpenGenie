"""Reserve a place for an incomplete parameter without stalling the voice uplink."""
from __future__ import annotations

import asyncio
import re
import time

from .early_open import split_open
from .question_audio import normalized_speech

# No keys, filenames, free-form text or new instructions can enter the payload.
_NUM = r'[0-9〇零一二两三四五六七八九十百千万]+'
_OP = r'(?:加上?|减去?|乘以?|除以?|[+×÷*/－−-])'
_CLAUSE = re.compile(
    rf'(?P<scope>在[\w ]{{1,12}}[中里])?(?:计算|算一下|算一算|算)\s*'
    rf'(?P<expr>{_NUM}(?:\s*{_OP}\s*{_NUM})+)\s*(?P<end>等于多少|的结果|是多少|等于几)?[？?。！!]*')


def _expression(text: str):
    return _CLAUSE.fullmatch(text.strip()) if len(text) <= 160 else None


def _key(expr: str) -> str:
    compact = re.sub(r'加上|减去|乘以|除以', lambda m: m[0][0], expr)
    return normalized_speech(compact.translate(str.maketrans('两加减乘除×÷－−', '二+-*/*/--')))


_UNSCOPED = re.compile(r'(?P<where>在桌面上?)?打开(?:对应的|其中的)文件[。！!]*')
_SCOPED = re.compile(r'(?P<where>在桌面上?)?打开(?:其中的?|对应的)?[一二两三四五六七八九十0-9]+[个份张本]?\s*'
                     r'(?:[a-zA-Z0-9]{1,10}\s*)?(?:文件|文档|图片)?[。！!]*')


class PendingClause:
    """A queue reservation, bounded from arrival, not from reaching the queue head."""
    def __init__(self, goal: str):
        self.goal = goal
        self.deadline = time.monotonic() + 3.25
        self.ready = asyncio.Event()
        self.job: asyncio.Future | None = None

    @staticmethod
    def incomplete(goal: str) -> bool:
        part = _expression(goal)
        return bool((part and not part['end']) or _UNSCOPED.fullmatch(goal))

    def extend(self, text: str, *, from_asr=False) -> bool:
        # A file target must always come from a formal O5 delegate, never ASR.
        if not from_asr and (vague := _UNSCOPED.fullmatch(self.goal)):
            scoped = _SCOPED.fullmatch(text)
            if not scoped or scoped['where'] != vague['where']:
                return False
            self.goal = text
            self.ready.set()
            return True
        # Only a strict extension at an operator boundary. 3 → 35 is not one.
        part, longer = _expression(self.goal), _expression(text)
        if not part or not longer or (longer['scope'] and part['scope'] != longer['scope']):
            return False
        before, after = _key(part['expr']), _key(longer['expr'])
        if not after.startswith(before) or after[len(before):len(before)+1] not in ('+', '-', '*', '/'):
            return False
        self.goal = part[0][:part.start('expr')] + longer['expr'] + (longer['end'] or '')
        if longer['end']:
            self.ready.set()
        return True

    async def resolve(self, request) -> str:
        if not request.final and not self.ready.is_set():
            try:
                await asyncio.wait_for(self.ready.wait(), self.deadline - time.monotonic())
            except TimeoutError:
                pass
        if request.final:
            _, tail = split_open(request.original)
            self.extend(tail, from_asr=True)
        return self.goal
