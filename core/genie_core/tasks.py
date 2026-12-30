"""Task state shared by the conductor, the Brain loop and the tools (03 §7.2)."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Result:
    status: str                 # done | failed | cancelled | need_input
    say: str = ""
    facts: str = ""
    reply: str = ""             # a task from Feishu: the full answer sent back there (Markdown)
    question_options: tuple[str, ...] = ()  # optional replies for a waiting desktop task


@dataclass
class Task:
    id: str
    text: str
    referents: list[dict] = field(default_factory=list)
    pointer: list[float] | None = None
    ref: str | None = None                       # previous task this amends
    origin: str = "typed"                        # typed (mist input) | o5 (delegate_task) | card
    call_id: str | None = None                   # O5 tool_call_id when origin == "o5"
    utterance: str | None = None                 # the user's own words (ASR) behind a delegated task
    created: float = field(default_factory=time.time)
    status: str = "created"                      # created|running|need_input|paused|done|failed|cancelled
    result: Result | None = None
    steps: list[str] = field(default_factory=list)
    card_id: str | None = None
    cards: list[str] = field(default_factory=list)  # cards produced by this task
    l2_grants: int = 0                           # confirmed consequential actions available
    shell_ask: bool = False                      # the pending L2 question is about a shell command (offers 放行 5 分钟)
    acts_confirmed: bool = False                 # user approved acting at all (behavior.confirm_all)
    ui: dict | None = None                       # interactive-card event: {card, action, spec}
    source: dict | None = None                   # origin connector: {cid, name, msg_id} · feishu: {chat_id, message_id, owner, files…}
    amendments: asyncio.Queue = field(default_factory=asyncio.Queue)
    runner: asyncio.Task | None = None
    _answer: asyncio.Future | None = None
    _resume: asyncio.Event = field(default_factory=asyncio.Event)
    _resume_ok: bool = True
    question_card: str | None = None
    question_options: list[str] = field(default_factory=list)
    question_asked_at: float = 0.0               # answers arriving sooner than the guard are not the user's

    @property
    def active(self) -> bool:
        return self.status in ("created", "running", "need_input", "paused")

    @property
    def waiting_answer(self) -> bool:
        return self._answer is not None and not self._answer.done()

    # ---- ask_user plumbing
    def begin_question(self) -> asyncio.Future:
        self._answer = asyncio.get_running_loop().create_future()
        self.status = "need_input"
        self.question_asked_at = time.time()
        return self._answer

    def answer(self, value: Any) -> None:
        if self._answer is not None and not self._answer.done():
            self._answer.set_result(value)
        self.status = "running"

    # ---- pause / resume after the user takes over the mouse
    def pause(self) -> None:
        self.status = "paused"
        self._resume.clear()

    def resume(self, ok: bool = True) -> None:
        self._resume_ok = ok
        self.status = "running"
        self._resume.set()

    async def wait_resume(self) -> bool:
        await self._resume.wait()
        return self._resume_ok
