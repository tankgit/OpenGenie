"""听 off hangs up the voice session; 听 on reconnects and catches up (docs/07 · 接着聊), headless: a fake app bridge and
a fake O5 endpoint around the real O5Front, Conductor, journal and quick paths. Nothing is spoken.

    core/.venv/bin/python core/tests/front_sleep_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-sleep-"))
config_mod.SUPPORT = TMP

from genie_core import journal as journal_mod, settings  # noqa: E402
from genie_core.conductor import Conductor  # noqa: E402
from genie_core.o5 import front as front_mod, quick  # noqa: E402
from genie_core.o5.client import O5Config  # noqa: E402
from genie_core.o5.front import O5Front  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolContext, build_registry  # noqa: E402

PASSED: list[str] = []


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


async def until(pred, timeout=3.0, what=""):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out: " + what)


class FakeO5:
    """Stands in for O5Client: records the prompt each session opened with and the events it was sent."""
    opened: list[str] = []
    live: list["FakeO5"] = []

    def __init__(self, cfg):
        self.cfg = cfg
        self.events_sent: list[str] = []
        self.closed = asyncio.Event()
        self.created = {"model": {"profile_id": "fake-o5"}}
        self.voice_check = "ok"
        self.backlog = 0

    async def open(self, task_text, tools):
        FakeO5.opened.append(task_text)
        FakeO5.live.append(self)
        return self.created

    async def events(self):
        await self.closed.wait()
        return
        yield  # pragma: no cover

    async def close(self):
        self.closed.set()
        if self in FakeO5.live:
            FakeO5.live.remove(self)

    async def send_event(self, content):
        self.events_sent.append(content)

    async def send_tool_result(self, call_id, content):
        pass


class FakeBridge:
    def __init__(self):
        self.fired: list[tuple[str, dict]] = []
        self.handlers: dict = {}
        self.connected = asyncio.Event()
        self.connected.set()
        self.ears = True
        self.senses = {"hear": True, "speak": True, "see": True, "act": True, "mute": {}}

    def on(self, ev, fn):
        self.handlers.setdefault(ev, []).append(fn)

    async def emit(self, ev, d):
        for fn in self.handlers.get(ev, []):
            await fn(d)

    def fire(self, method, **p):
        self.fired.append((method, p))

    async def call(self, method, timeout=None, **p):
        self.fired.append((method, p))
        if method == "voice.start":
            return {"frames": False, "device": "fake mic", "fake_mic": True}
        if method == "sys.status":
            return {"ears": self.ears}
        if method == "sys.senses":
            return self.senses
        return {}

    def count(self, m):
        return sum(1 for x, _ in self.fired if x == m)


async def main() -> None:
    settings.use_dir(TMP)
    j = journal_mod.use_path(TMP / "journal.json")
    front_mod.O5Client = FakeO5
    bridge = FakeBridge()
    front = O5Front(O5Config(url="wss://example.invalid/v1/realtime", token="t"), bridge)
    conductor = Conductor(type("C", (), {"has_llm": True, "max_steps": 5})(), bridge, None, front)
    front.attach(conductor)
    journal_mod.attach(bridge, front)
    runner = asyncio.create_task(front.run())

    print("听 on: a live session")
    await until(lambda: front.state == "live", what="live")
    ok(len(FakeO5.opened) == 1 and "接着聊（你和用户" not in FakeO5.opened[0], "first session: nothing to catch up on yet")
    conductor.add_dialog("user", "帮我把上周的发票整理一下")
    await front._handle(FakeO5.live[-1], {"type": "response.spoken.end", "reason": "turn_eos", "full_text": "好，我把发票放进信息库了。"})
    ok([e["kind"] for e in j.entries()] == ["user", "genie"], "what both sides said goes into the journal")

    print("听 off: the session is hung up")
    bridge.ears = False
    await front._on_voice_state({"on": True, "hearing": False, "ears": False})
    await until(lambda: front.state == "asleep", what="asleep")
    ok(not FakeO5.live, "the voice model connection is closed")
    ok(bridge.count("voice.stop") == 1, "the app's audio engine is stopped too")
    ok(j.entries()[-1]["kind"] == "front" and "断开" in j.entries()[-1]["text"], "the journal notes when it went down")
    await asyncio.sleep(0.3)
    ok(len(FakeO5.opened) == 1, "and it stays down (no reconnect loop)")
    await front.say("Claude Code 做完了「跑测试」：全部通过。")
    ok(bridge.fired[-1][0] == "ui.say" and bridge.fired[-1][1].get("voice") is False, "while down, Genie's lines are subtitles (no system voice)")
    ok(j.entries()[-1]["how"] == "subtitle", "…and they're journaled as said-in-subtitle")
    ok(await front.converse("你好", []) is False, "typed messages go straight to the brain while it's down")
    await bridge.emit("sense.changed", {"sense": "see", "on": False, "by": "quiet", "until": time.time() + 600})
    bridge.senses = {"hear": False, "speak": True, "see": False, "act": True, "mute": {"see": time.time() + 600}}
    ok(j.entries()[-1]["kind"] == "sense" and j.entries()[-1]["sense"] == "see", "sense changes from the app are journaled")

    print("听 on again: reconnects and catches up")
    bridge.ears = True
    bridge.senses = {**bridge.senses, "hear": True}
    await front._on_voice_state({"on": True, "hearing": False, "ears": True})
    await until(lambda: front.state == "live" and len(FakeO5.opened) == 2, what="back")
    p = FakeO5.opened[-1]
    ok("接着聊（你和用户" in p and "帮我把上周的发票整理一下" in p and "好，我把发票放进信息库了。" in p, "the new session's prompt has the earlier talk")
    ok("Claude Code 做完了「跑测试」" in p and "只出了字幕" in p, "…what was said while it was down (as subtitles)")
    ok("「看」关掉了（安静模式）" in p and "「听」关了" in p, "…and when which sense was turned off, by whom")
    ok("现在：听 开 · 说 开 · 看 关（到" in p, "…and how its senses are right now")
    ok("查对话" in p, "…and how to look further back")
    ok(j.entries()[-1]["kind"] == "front" and "重新连上" in j.entries()[-1]["text"], "the journal notes the reconnect and how long it was down")

    print("a live session hears sense changes at once")
    await bridge.emit("sense.changed", {"sense": "see", "on": True, "by": "user"})
    ok(FakeO5.live[-1].events_sent[-1].startswith("[情境] 「看」打开了（用户）"), "[情境] 「看」打开了 goes to the live session")
    await bridge.emit("sense.changed", {"sense": "act", "on": True, "by": "startup"})
    ok(len(FakeO5.live[-1].events_sent) == 1, "the app's start-up report isn't sent as news")

    print("looking back (查对话 / conversation_history)")
    r = quick.handle("查对话：发票")
    ok(r is not None and "帮我把上周的发票整理一下" in r.facts and "放进信息库" in r.facts, "查对话：发票 finds the earlier exchange")
    r = quick.handle("查对话：刚才")
    ok(r is not None and "「看」打开了" in r.facts and "Claude Code 做完了" in r.facts, "查对话：刚才 gives the latest stretch, senses included")
    r = quick.handle("查对话：火星探测器")
    ok(r is not None and "没找到" in r.facts, "nothing found: says so, with the latest lines")
    reg = build_registry()
    out = await reg.get("conversation_history").handler(ToolContext(bridge=bridge, task=Task(id="t1", text=""), conductor=None), {"query": "发票"})
    ok("发票" in out and "<untrusted" in out, "the brain's conversation_history finds it too")

    print("keeping the session while deaf (setting off)")
    settings.store().set({"front.sleep_when_deaf": False})
    n = len(FakeO5.opened)
    await front._on_voice_state({"on": True, "hearing": False, "ears": False})
    await asyncio.sleep(0.3)
    ok(front.state == "live" and len(FakeO5.opened) == n, "with 关掉「听」时断开 off, 听 off keeps the session")
    settings.store().set({"front.sleep_when_deaf": True})
    # reconfigure reloads credentials. The deliberately empty temp settings must not drop our fake endpoint.
    with patch.object(O5Config, "from_settings", return_value=front.cfg):
        front.reconfigure(restart=False)
    await until(lambda: front.state == "asleep", what="asleep after setting flips")
    ok(True, "turning the setting back on while 听 is off hangs up right away")

    print("starting with 听 off")
    runner.cancel()
    b2 = FakeBridge()
    b2.ears = False
    f2 = O5Front(O5Config(url="wss://example.invalid/v1/realtime", token="t"), b2)
    n = len(FakeO5.opened)
    r2 = asyncio.create_task(f2.run())
    await until(lambda: f2.state == "asleep", what="starts asleep")
    ok(len(FakeO5.opened) == n, "a core that starts while 听 is off doesn't connect at all")
    r2.cancel()

    print("on disk")
    path = TMP / "journal.json"
    ok(oct(path.stat().st_mode & 0o777) == "0o600", "journal.json is 0600")
    again = journal_mod.Journal(path)
    ok(len(again.entries()) == len(j.entries()), "the journal survives a restart")
    for i in range(700):
        j.add("user", f"第 {i} 句")
    ok(len(journal_mod.Journal(path).entries()) == journal_mod.KEEP, f"it keeps the last {journal_mod.KEEP} entries")
    j.add("user", "重复的话")
    j.add("user", "重复的话")
    ok(sum(1 for e in j.entries()[-3:] if e["text"] == "重复的话") == 1, "the same line twice in a row is kept once")
    print(f"\nfront sleep e2e: {len(PASSED)} checks passed")


if __name__ == "__main__":
    asyncio.run(main())
