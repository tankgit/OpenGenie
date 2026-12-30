"""The app's own lines (update checks, …) in Genie's voice, headless: a fake app bridge, a fake O5 session, a temp data
folder. Nothing appears on screen and nothing is spoken.

    core/.venv/bin/python core/tests/app_voice_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

config_mod.SUPPORT = Path(tempfile.mkdtemp(prefix="genie-appvoice-"))   # never the real support folder

from genie_core.conductor import Conductor  # noqa: E402
from genie_core.front import TextFront  # noqa: E402
from genie_core.o5 import front as front_mod  # noqa: E402
from genie_core.o5.client import O5Config  # noqa: E402
from genie_core.o5.front import O5Front  # noqa: E402
from genie_core.tasks import Result  # noqa: E402

PASSED: list[str] = []


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


class FakeBridge:
    """Records what core fires at the app. `on_answer` plays the app: it gets each `app.answer`."""
    def __init__(self):
        self.fired: list[tuple[str, dict]] = []
        self.handlers: dict = {}
        self.on_answer = None

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def fire(self, method: str, **p):
        self.fired.append((method, p))
        if method == "app.answer" and self.on_answer:
            self.on_answer(p)

    async def call(self, method: str, timeout=None, **p):
        self.fired.append((method, p))
        return {}

    def last(self, method: str):
        return next((p for m, p in reversed(self.fired) if m == method), None)

    def count(self, method: str) -> int:
        return sum(1 for m, _ in self.fired if m == method)


class FakeClient:
    def __init__(self):
        self.events: list[str] = []
        self.results: list[tuple[str, dict]] = []

    async def send_event(self, content: str):
        self.events.append(content)

    async def send_tool_result(self, call_id: str, content: str):
        self.results.append((call_id, json.loads(content)))


class FakeConductor:
    def __init__(self):
        self.delegated: list[str] = []

    async def delegate(self, text, call_id=None):
        self.delegated.append(text)
        return Result("done", say="交给大脑了")


ASK = {"id": "genie-update", "options": [
    {"label": "跳过这个版本", "phrases": ["跳过"], "words": ["别提"], "action": {"label": "跳过这个版本", "update": "skip"}},
    {"label": "看看更新了什么", "phrases": ["更新了什么"], "words": ["看看", "什么"], "action": {"label": "看看更新了什么", "update": "notes"}},
    {"label": "稍后", "phrases": ["稍后", "先不更新"], "words": ["不", "算了"], "action": {"label": "稍后", "update": "later"}},
    {"label": "更新", "phrases": [], "words": ["更新", "好", "可以", "要"], "action": {"label": "更新", "update": "install"}},
]}


def make(live: bool = True, configured: bool = True):
    b = FakeBridge()
    f = O5Front(O5Config(url="wss://example.invalid/v1/realtime", token="t") if configured else None, b)
    f.conductor = FakeConductor()
    if live:
        f.client = FakeClient()
    return b, f


async def main() -> None:
    print("statements and questions go to the live session")
    b, f = make()
    await f.app_say("已经是最新版本了（0.3.9）。")
    ok(f.client.events == ["[结果] 已经是最新版本了（0.3.9）。"], "a statement is a [结果] event: the session says it in its voice")
    ok(b.count("ui.say") == 0, "no subtitle-only or system-TTS line on the side")
    await f.app_say("我有新版本了：0.4.0。要更新吗？", ASK)
    ok(f.client.events[-1] == "[待确认] 我有新版本了：0.4.0。要更新吗？", "a question is a [待确认] event")
    ok(f._app_ask is not None and f._app_ask[0] == "genie-update", "the question is open for a spoken answer")

    print("a spoken answer picks the chip; the app's reply is the tool result")
    b.on_answer = lambda p: asyncio.get_running_loop().call_soon(
        lambda: asyncio.ensure_future(f.app_say("好，我去取新版本。")))
    await f._delegate(f.client, "c1", "好啊，更新吧")
    ans = b.last("app.answer")
    ok(ans == {"id": "genie-update", "action": {"label": "更新", "update": "install"}}, "app.answer carries the picked chip's action")
    ok(f.client.results == [("c1", {"status": "done", "say": "好，我去取新版本。", "facts": "用户选了「更新」，已经照办。"})],
       "the app's reply line comes back as that delegate_task's result")
    ok(f.client.events[-1].startswith("[待确认]"), "and is not spoken a second time as an event")
    ok(f._app_ask is None and f._app_reply is None, "the question is closed")
    ok(f.conductor.delegated == [], "the brain never saw the answer")

    print("'not now' wins over 'yes'; a request is not an answer")
    b, f = make()
    b.on_answer = lambda p: None   # the app says nothing back: the result still comes, after a short wait
    front_mod.APP_REPLY_WAIT = 0.2
    await f.app_say("要更新吗？", ASK)
    await f._delegate(f.client, "c2", "先不更新")
    ok(b.last("app.answer")["action"]["update"] == "later", "先不更新 → 稍后")
    ok(f.client.results[-1][1]["say"] == "好。", "no reply line from the app → a plain 好。")
    await f.app_say("要更新吗？", ASK)
    await f._delegate(f.client, "c3", "可以帮我打开微信吗")
    ok(f.conductor.delegated == ["可以帮我打开微信吗"], "可以帮我打开微信吗 goes to the brain")
    ok(b.count("app.answer") == 1, "and picks nothing")
    ok(f._app_ask is not None, "the question stays open for the real answer")
    await f._delegate(f.client, "c4", "回复 OpenGenie：跳过")
    ok(b.last("app.answer")["action"]["update"] == "skip", "回复 OpenGenie：跳过 → 跳过这个版本")

    print("any other app line closes the question; so does time")
    b, f = make()
    await f.app_say("要更新吗？", ASK)
    await f.app_say("好，明天再提醒你。")   # the user clicked 稍后
    await f._delegate(f.client, "c5", "好")
    ok(b.count("app.answer") == 0 and f.conductor.delegated == ["好"], "after a click, 好 is just speech for the brain")
    await f.app_say("要更新吗？", ASK)
    f._app_ask = (f._app_ask[0], f._app_ask[1], time.time() - front_mod.APP_ASK_TTL - 1)
    await f._delegate(f.client, "c6", "好")
    ok(b.count("app.answer") == 0 and f._app_ask is None, "an answer after the question timed out picks nothing")

    print("without a live session")
    b, f = make(live=False)
    await f.app_say("已经是最新版本了。")
    ok(b.last("ui.say") == {"text": "已经是最新版本了。", "voice": False},
       "voice model configured but not live → subtitle only, never the system TTS")
    b, f = make(live=False, configured=False)
    await f.app_say("已经是最新版本了。")
    ok(b.last("ui.say") == {"text": "已经是最新版本了。", "voice": True}, "no voice model at all → the system TTS may speak it")

    print("the conductor routes app.say to whichever front is in use")
    b, f = make()
    c = Conductor.__new__(Conductor)
    c.front = f
    await c.on_app_say({"text": "  马上回来。 ", "ask": "nonsense"})
    ok(f.client.events == ["[结果] 马上回来。"], "O5 front: trimmed, a malformed ask is ignored")
    tb = FakeBridge()
    c.front = TextFront(tb)
    await c.on_app_say({"text": "马上回来。"})
    ok(tb.last("ui.say") == {"text": "马上回来。"}, "text front: the mist says it")
    await c.on_app_say({"text": ""})
    ok(tb.count("ui.say") == 1, "an empty line says nothing")

    print(f"\n{len(PASSED)} passed")


if __name__ == "__main__":
    asyncio.run(main())
