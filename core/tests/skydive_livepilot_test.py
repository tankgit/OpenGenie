"""Deterministic coverage for the LivePilot-mode switches:
- screenshot policy setting (always default, auto/off optional),
- no fast lane when the LivePilot engine is selected,
- the Chrome CDP browser tool is not wired in production.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.skydive.lane import FastLane, Outcome  # noqa: E402
from genie_core.skydive.voice import VoiceTurn  # noqa: E402
from genie_core.tasks import Result  # noqa: E402


class BoomBridge:
    """Any bridge call from the fast lane fails the test."""

    async def call(self, method, **params):
        raise AssertionError(f"fast lane touched the bridge: {method} {params}")

    def fire(self, *a, **k):
        pass


class FakeEngine:
    def __init__(self):
        self.calls = []

    async def run(self, text, *, hints=None):
        self.calls.append(text)
        return Outcome(True, "done", say="好了", meta={"engine": "livepilot", "turns": 1})


class FakeLock:
    def locked(self):
        return False


class FakeLane:
    def __init__(self, livepilot):
        self.native = True
        self.foreground_cua = True
        self.browser = None
        self.planner = True
        self.busy = False
        self.livepilot_engine = object() if livepilot else None

    async def front_app(self):
        return "Finder"


class FakeConductor:
    def __init__(self, lane):
        self.skydive = lane
        self._voice_lane_lock = FakeLock()
        self._voice_epoch = 0
        self._queued_voice_actions = set()

    def active(self):
        return []

    def stop_lane(self):
        pass

    def _interrupt_voice_action(self):
        pass


class FakeFront:
    def __init__(self, conductor):
        self.conductor = conductor
        self._app_ask = False
        self.client = object()
        self.ears = True
        self.enabled = True
        self.bridge = BoomBridge()


async def lane_routes_to_livepilot() -> None:
    lane = FastLane(BoomBridge(), native=True, browser=None, planner=True, record_metrics=False)
    engine = FakeEngine()
    lane.livepilot_engine = engine
    assert lane.livepilot_active()
    for text, instant in [("打开 Finder", False), ("打开 Finder", True), ("滚动到页面底部", False)]:
        out = await lane.try_text(text, instant_only=instant)
        assert out.handled and out.status == "done", (text, out)
        assert out.meta.get("tier") == "livepilot", out.meta
        assert out.meta.get("engine") == "livepilot", out.meta
    assert engine.calls == ["打开 Finder", "打开 Finder", "滚动到页面底部"], engine.calls

    # Without the LivePilot engine the legacy fast lane still handles the same phrase.
    plain = FastLane(BoomBridge(), native=True, browser=None, planner=False, record_metrics=False)
    assert not plain.livepilot_active()
    out = await plain.try_text("滚动到页面底部", instant_only=False)
    assert not out.handled or out.meta.get("tier") != "livepilot"


async def voice_transcript_skips_fast_lane_in_livepilot() -> None:
    for livepilot, expect_claim in [(True, False), (False, True)]:
        lane = FakeLane(livepilot)
        conductor = FakeConductor(lane)
        front = FakeFront(conductor)
        turn = VoiceTurn(front)
        claimed = []

        def fake_claim(text, source, call_id=None, *, atomic=False):
            claimed.append((text, source))
            fut = asyncio.get_running_loop().create_future()
            fut.set_result(None)
            return fut

        turn.claim = fake_claim
        with patch("genie_core.settings.cua_mode", return_value="explore"), \
                patch("genie_core.settings.get", return_value=False):
            await turn.transcript("打开 Finder", final=True)
        if expect_claim:
            assert claimed, "legacy fast lane should still claim ASR navigation commands"
        else:
            assert not claimed, f"LivePilot mode must not queue ASR fast-lane claims: {claimed}"
        turn.queue.stop()


async def claim_livepilot_hands_whole_task_to_engine() -> None:
    lane = FakeLane(True)
    conductor = FakeConductor(lane)
    front = FakeFront(conductor)
    turn = VoiceTurn(front)
    delegated = []

    async def fake_run(text, source, call_id, previous=None):
        delegated.append(text)
        return Result("done", say="")

    turn._run = fake_run
    with patch("genie_core.settings.get", return_value=False):
        job = turn.claim("帮我打开访达并进入下载目录，然后找到最新的 PDF", "o5", "call_1")
        result = await job
    assert result.status == "done", result
    assert delegated == ["帮我打开访达并进入下载目录，然后找到最新的 PDF"], delegated
    assert turn.calls.get("call_1") is job


async def failure_is_scoped_to_one_request() -> None:
    # In the recorded session the front received six new tool calls after a layout
    # failure. None reached the planner. Cover both idle and still-running queues.
    for overlap in (False, True):
        conductor = FakeConductor(FakeLane(True))
        turn = VoiceTurn(FakeFront(conductor))
        seen = []
        running, release = asyncio.Event(), asyncio.Event()

        async def delegate(text, call_id=None):
            seen.append(text)
            if call_id == 'layout':
                running.set()
                await release.wait()
                return Result('failed')
            return Result('done')

        conductor.delegate = delegate
        turn.begin(speech=True)
        first = turn.claim('把两个窗口左右分屏', 'o5', 'layout')
        dependent = turn.claim('输入到第二个窗口', 'o5', 'dependent')
        await asyncio.wait_for(running.wait(), 1)
        if not overlap:
            release.set()
            await first
        turn.begin(speech=True)
        retry = ['把两个窗口左右分屏', '打开Finder', '进入下载目录', '查找文件', '总结文件信息', '打开QQ音乐']
        jobs = [turn.claim(text, 'o5', f'new-{i}') for i, text in enumerate(retry)]
        release.set()
        results = await asyncio.wait_for(asyncio.gather(first, dependent, *jobs), 1)
        assert [r.status for r in results] == ['failed', 'failed'] + ['done'] * len(retry), results
        assert seen == ['把两个窗口左右分屏', *retry], seen


async def independent_open_after_failure() -> None:
    for status in ('failed', 'need_input', 'cancelled'):
        conductor = FakeConductor(FakeLane(True))
        turn = VoiceTurn(FakeFront(conductor))
        turn.begin(speech=True)
        seen = []

        async def delegate(text, call_id=None):
            seen.append(text)
            return Result(status if call_id == '0' and len(seen) == 1 else 'done')

        conductor.delegate = delegate
        goals = ['调整两个窗口', '点击第二个窗口', '打开QQ音乐']
        jobs = [turn.claim(t, 'o5', str(i)) for i, t in enumerate(goals)]
        if status == 'need_input':
            assert (await asyncio.wait_for(jobs[0], 1)).status == 'need_input'
            assert turn.queue.waiting_question and all(not job.done() for job in jobs[1:])
            turn.begin(speech=True)
            jobs.append(turn.claim('打开计算器', 'o5', '3'))
            await asyncio.sleep(0)
            assert seen == [goals[0]] and all(not job.done() for job in jobs[1:])
            resumed = turn.queue.answer('左右分屏')
            results = await asyncio.wait_for(asyncio.gather(resumed, *jobs[1:]), 1)
            assert all(r.status == 'done' for r in results) and not turn.queue.waiting_question
            assert seen == [goals[0], *goals, '打开计算器'], seen
            continue
        results = await asyncio.wait_for(asyncio.gather(*jobs), 1)
        assert seen == ([goals[0], goals[2]] if status == 'failed' else [goals[0]]), (status, seen)
        assert [r.status for r in results] == [status, status, 'done' if status == 'failed' else status]


async def front_replay_after_layout_failure() -> None:
    from genie_core.conductor import Conductor
    from genie_core.config import Config
    from genie_core.o5.front import O5Front

    bridge = BoomBridge()
    front = O5Front(None, bridge)
    front.conductor = Conductor(Config(), bridge, None, front)
    lane = front.conductor.skydive = FastLane(bridge, native=True, browser=None, planner=True, record_metrics=False)
    engine = lane.livepilot_engine = FakeEngine()
    original = engine.run

    async def run(text, **kwargs):
        if not engine.calls:
            engine.calls.append(text)
            return Outcome(True, 'failed', meta={'engine': 'livepilot'})
        return await original(text, **kwargs)

    engine.run = run
    front.client = AsyncMock()
    turn = front._turn()
    goals = ['打开Finder', '进入Finder下载目录', '在下载目录查找PDF文件', '总结PDF文件的元数据信息',
             '在桌面打开两个PDF并左右分屏占满屏幕', '打开QQ音乐']

    async def submit(i, text):
        await front._handle(front.client, dict(type='response.tool_call.done', tool_call_id=f'tc_{i:06d}',
                                              call=dict(name='delegate_task', arguments=dict(cmd='new', task=text))))
        await asyncio.sleep(0)

    with patch.dict(os.environ, GENIE_SKYDIVE='1,planner', GENIE_SKYDIVE_MODE='peer_fast'), \
            patch('genie_core.settings.cua_mode', return_value='explore'), \
            patch('genie_core.settings.get', return_value=False):
        turn.begin(speech=True)
        await submit(6, goals[4])
        assert (await asyncio.wait_for(turn.calls['tc_000006'], 1)).status == 'failed'
        await asyncio.sleep(0)
        turn.begin(speech=True)
        for i, goal in enumerate(goals, start=8):
            await submit(i, goal)
        await asyncio.wait_for(asyncio.gather(*turn.calls.values()), 1)
        await asyncio.sleep(0)
        assert engine.calls == [goals[4], *goals], engine.calls
        assert front.client.send_event.await_count == 1
        assert front.client.send_tool_result.await_count == 7
        assert not turn.queue.state() and not turn.queue.worker


def settings_screenshot_policy() -> None:
    script = """
import os, tempfile
from unittest.mock import patch
from genie_core import settings, rpc
with tempfile.TemporaryDirectory() as d:
    store = settings.use_dir(d)
    assert 'front.cua_screenshot' in settings.SCHEMA
    assert 'front.cua_screenshot' in rpc.FRONT_KEYS
    assert settings.cua_screenshot() == 'always'
    assert settings.SCHEMA['front.cua_screenshot'].choices == ('auto', 'always', 'off')
    for value in ('auto', 'off', 'always'):
        store.set({'front.cua_screenshot': value})
        store.reload()
        assert settings.cua_screenshot() == value, value
    try:
        store.set({'front.cua_screenshot': 'sometimes'})
    except settings.Invalid:
        pass
    else:
        raise AssertionError('invalid screenshot mode accepted')
    with patch.dict(os.environ, {'SKYDIVE_CUA_SCREENSHOT': 'auto'}):
        assert settings.cua_screenshot() == 'auto'
    with patch.dict(os.environ, {'SKYDIVE_CUA_SCREENSHOT': 'bogus'}):
        assert settings.cua_screenshot() == 'always'
from types import SimpleNamespace
from genie_core.skydive.livepilot_engine import LivePilotEngine
class Lane:
    bridge = object()
    progress = None
class Cfg:
    llm_base_url = 'http://127.0.0.1:1'
    llm_api_key = ''
    model = 'm'
    request_timeout = 1
engine = LivePilotEngine(Lane(), Cfg())
assert engine.planner_cfg.screenshot == 'always', engine.planner_cfg.screenshot
with patch.dict(os.environ, {'SKYDIVE_CUA_SCREENSHOT': 'off'}):
    assert LivePilotEngine(Lane(), Cfg()).planner_cfg.screenshot == 'off'
with patch.dict(os.environ, {'SKYDIVE_CUA_SCREENSHOT': 'off', 'GENIE_SKYDIVE_LP_SCREENSHOT': 'auto'}):
    assert LivePilotEngine(Lane(), Cfg()).planner_cfg.screenshot == 'auto'
print('screenshot setting ok')
"""
    env = {**os.environ, "GENIE_SKYDIVE": "1,planner"}
    out = subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True, env=env)
    assert "screenshot setting ok" in out.stdout, out.stdout + out.stderr


def browser_tool_not_wired() -> None:
    root = Path(__file__).resolve().parents[1] / "genie_core"
    main = (root / "__main__.py").read_text()
    assert "register_browser" not in main
    assert "Browser()" not in main
    assert "from .skydive.browser import" not in main
    desktop = (root / "tools" / "desktop.py").read_text()
    assert "skydive.browser import entry_url" not in desktop
    # The old module may stay for isolated tests, but production must not register its tool.
    for path in root.rglob("*.py"):
        if path.name == "browser.py" and path.parent.name == "skydive":
            continue
        text = path.read_text()
        assert "register_browser(" not in text or "def register_browser" in text, path


async def main() -> None:
    settings_screenshot_policy()
    browser_tool_not_wired()
    await lane_routes_to_livepilot()
    await voice_transcript_skips_fast_lane_in_livepilot()
    await claim_livepilot_hands_whole_task_to_engine()
    await failure_is_scoped_to_one_request()
    await independent_open_after_failure()
    await front_replay_after_layout_failure()
    print("livepilot mode switches checks passed")


if __name__ == "__main__":
    asyncio.run(main())
