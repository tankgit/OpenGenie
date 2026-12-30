"""The "front" is Genie's voice: who says things to the user.

v0.2 uses `TextFront` — lines appear in the mist and are read by the system TTS.
`O5Front` is where the full-duplex model plugs in (03 §4): it will own listening and speaking,
and turn O5's single `delegate` tool call into `Conductor.on_request`, while task results flow back as
`tool_response` / `standalone_event` input events instead of `say()`.
"""
from __future__ import annotations

from typing import Protocol

from .bridge import Bridge


class Front(Protocol):
    async def say(self, text: str) -> None: ...
    async def ask(self, task, question: str) -> None: ...
    async def notify(self, text: str) -> None: ...
    async def progress(self, task, text: str) -> None: ...
    async def done(self, task, result) -> None: ...


class TextFront:
    def __init__(self, bridge: Bridge):
        self.bridge = bridge

    async def say(self, text: str) -> None:
        if text:
            self.bridge.fire("ui.say", text=text)

    async def ask(self, task, question: str) -> None:
        await self.say(question)

    async def notify(self, text: str) -> None:
        await self.say(text)

    async def announce(self, text: str) -> None:
        """A connector's message the user should hear (docs/08)."""
        await self.say(text)

    async def app_say(self, text: str, ask: dict | None = None) -> None:
        """A line of the app's own (update checks, …). No voice model here: the mist and the system TTS say it."""
        await self.say(text)

    async def progress(self, task, text: str) -> None:
        pass

    async def done(self, task, result) -> None:
        await self.say(result.say)


# The duplex front lives in genie_core.o5.front.O5Front.
