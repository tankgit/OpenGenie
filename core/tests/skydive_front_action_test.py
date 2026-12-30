"""Offline contract tests for the optional structured O5 CUA tool and compact toolsets."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import settings
from genie_core.brain.agent import Brain, MINIMAL_CUA_TOOLS
from genie_core.config import Config
from genie_core.conductor import Conductor
from genie_core.o5.client import DELEGATE_TOOL, front_tools
from genie_core.o5.front import O5Front
from genie_core.skydive import FastLane, zh
from genie_core.skydive.addendum import (
    EXPLORE_RULE,
    FRONT_STANDALONE_SILENCE,
    addendum_for,
    front_standalone_silence_on,
)
from genie_core.skydive.voice import structured_action, structured_action_is_prefix, structured_action_requires_delegate
from genie_core.tasks import Task
from skydive_voice_test import Bridge


class Client:
    def __init__(self):
        self.results = []

    async def send_tool_result(self, call_id, content):
        import json
        self.results.append((call_id, json.loads(content)))


class TestConductor(Conductor):
    def add_dialog(self, *args):
        pass


class Definitions:
    def __init__(self, names):
        self.names = names

    def definitions(self):
        return [{'name': name, 'input_schema': {'type': 'object', 'properties': {}}} for name in self.names]

    def get(self, name):
        return None


class EmptyLLM:
    def __init__(self):
        self.calls = []

    async def turn(self, system, messages, tools, on_tool_use):
        self.calls.append([tool['name'] for tool in tools])
        return SimpleNamespace(content=[])


async def main() -> None:
    with patch.dict(os.environ, {
        "GENIE_SKYDIVE": "1,planner",
        "SKYDIVE_FRONT_ACTION_TOOL": "1",
        "SKYDIVE_FRONT_MINIMAL": "1",
        "SKYDIVE_BRAIN_MINIMAL": "1",
    }, clear=False):
        names = [x["function"]["name"] for x in front_tools()]
        assert names == ["delegate_task", "cua_action"], names
        assert front_standalone_silence_on()
        assert "保持 listen" in FRONT_STANDALONE_SILENCE
        assert structured_action({"action": "open_app", "target": "Finder"}) == "@开 Finder"
        assert structured_action({"open_app": "Chrome"}) == "@开 Chrome"
        assert structured_action({"action": "open_site", "target": "Google"}) == "@开 Google"
        assert structured_action({"action": "scroll", "direction": "down"}) == "@下"
        assert structured_action({"action": "scroll", "target": "down"}) == "@下"
        assert structured_action({"scroll": "up"}) == "@上"
        assert structured_action({"action": "scroll", "direction": "up", "distance": "page"}) == "@上一页"
        assert structured_action({"action": "new_tab"}) == "@新页"
        assert structured_action({"action": "open_app", "target": "Terminal"}) is None
        description = front_tools()[1]["function"]["description"]
        assert "点击网页或未知控件、输入、搜索" in description
        assert "打开网站、进入目录" in description
        assert "Chrome 只能作为 open_app" in description
        action_enum = front_tools()[1]["function"]["parameters"]["properties"]["action"]["enum"]
        assert "open_site" not in action_enum and "open_folder" not in action_enum
        assert zh.cua_action_forbidden("帮我点击网页上的蓝色按钮")
        assert zh.cua_action_forbidden("搜索今天的新闻并保存到备忘录")
        assert not zh.cua_action_forbidden("帮我打开 Chrome 浏览器")
        assert not zh.cua_action_forbidden("打开 Google 网页")
        bg_args = {"action": "open_app", "target": "Chrome"}
        assert structured_action_requires_delegate(bg_args, "在后台打开 Chrome，然后打开 Google")
        assert not structured_action_is_prefix(bg_args, "在后台打开 Chrome，然后打开 Google")
        assert structured_action_requires_delegate({"open_app": {"app": "Chrome"}}, "后台打开 Chrome")
        assert structured_action_requires_delegate({"action": "open_site", "target": "Google"}, "后台打开 Google")

        b = Bridge()
        f = O5Front(None, b)
        c = TestConductor(Config(), b, None, f)
        f.conductor = c
        c.skydive = FastLane(b, record_metrics=False)
        cl = Client()
        f.client = cl
        f._turn().begin()
        await f._handle(cl, {
            "type": "response.tool_call.done",
            "call": {"name": "cua_action", "arguments": {"action": "open_app", "target": "Finder"}},
            "tool_call_id": "cua1",
        })
        await asyncio.wait_for(f._turn().calls["cua1"], timeout=1)
        assert [m for m, _ in b.acts()] == ["act.open"], b.acts()
        assert cl.results[-1][0] == "cua1"
        assert cl.results[-1][1]["status"] in ("queued", "done"), cl.results
        assert "好" not in str([x for x in b.fired if x[0] == "voice.play"])

        # A gateway may emit a natural-language delegate after the structured call.
        # Pair it with the completed action instead of opening Finder twice.
        before = list(b.acts())
        await f._handle(cl, {
            "type": "response.tool_call.done",
            "call": {"name": "delegate_task", "arguments": {"task": "打开 Finder"}},
            "tool_call_id": "delegate-after-cua",
        })
        await asyncio.sleep(0.01)
        assert b.acts() == before, b.acts()
        assert cl.results[-1][0] == "delegate-after-cua"
        assert cl.results[-1][1]["paired_with"] == "cua_action_fallback"
        assert cl.results[-1][1]["silent"] is True

        # Natural-language operation delegates are claimed before the handler
        # yields, so a following partial ASR clause sees the same queue.
        f._turn().begin()
        turn = f._turn()
        original_claim = turn.claim
        with patch.object(turn, "claim", wraps=original_claim) as claim:
            await f._handle(cl, {
                "type": "response.tool_call.done",
                "call": {"name": "delegate_task", "arguments": {"task": "向下滚动页面"}},
                "tool_call_id": "delegate-immediate",
            })
            assert claim.call_count == 1
        await asyncio.sleep(0.01)
        assert cl.results[-1][0] == "delegate-immediate"
        assert cl.results[-1][1]["silent"] is True

        # A completed low-risk prefix remains executable when the same cumulative
        # transcript already contains a later search/save clause.
        f._turn().begin()
        f._turn().transcribed = "帮我打开 Chrome，然后搜索今天的新闻并保存到本地备忘录"
        await f._handle(cl, {
            "type": "response.tool_call.done",
            "call": {"name": "cua_action", "arguments": {"action": "open_app", "target": "Chrome"}},
            "tool_call_id": "cua-prefix",
        })
        await asyncio.wait_for(f._turn().calls["cua-prefix"], timeout=1)
        assert cl.results[-1][0] == "cua-prefix"
        assert cl.results[-1][1]["status"] in ("queued", "done"), cl.results
        assert any(m == "act.open" and p.get("app") == "Chrome" for m, p in b.acts()), b.acts()

        # A mistaken structured navigation call must never execute when the live
        # transcript asks for a click/search/save operation. Core routes it to the
        # same delegate queue immediately.
        f._turn().begin()
        f._turn().transcribed = "帮我点击网页上的蓝色按钮"
        before = len(b.acts())
        await f._handle(cl, {
            "type": "response.tool_call.done",
            "call": {"name": "cua_action", "arguments": {"action": "open_site", "target": "Google"}},
            "tool_call_id": "cua-reject",
        })
        assert cl.results[-1][0] == "cua-reject"
        assert cl.results[-1][1]["status"] == "queued"
        assert cl.results[-1][1]["handled_by"] == "delegate_task"
        assert len(b.acts()) == before, b.acts()
        assert not any(m == "act.open" and payload.get("url") for m, payload in b.acts())

        # A gateway can reject an invalid enum before the normal tool handler.
        # Core must still enqueue the real operation and pair a later delegate retry.
        fallback = AsyncMock()
        f._turn().begin()
        f._turn().transcribed = "帮我点击网页上的蓝色按钮"
        with patch.object(f, "_delegate", fallback):
            await f._handle(cl, {
                "type": "response.tool_call.done",
                "error": "param 'action': click is invalid",
                "call": {"name": "cua_action", "arguments": {"action": "click", "target": "网页上的蓝色按钮"}},
                "tool_call_id": "gw-bad",
            })
            await asyncio.sleep(0)
            assert fallback.await_count == 1
            assert fallback.await_args.kwargs["send_result"] is False
            assert cl.results[-1][0] == "gw-bad"
            assert cl.results[-1][1]["status"] == "queued"
            await f._handle(cl, {
                "type": "response.tool_call.done",
                "call": {"name": "delegate_task", "arguments": {"task": "帮我点击网页上的蓝色按钮"}},
                "tool_call_id": "delegate-after-error",
            })
            assert fallback.await_count == 1
            assert cl.results[-1][0] == "delegate-after-error"
            assert cl.results[-1][1]["paired_with"] == "cua_action_fallback"

        # A partial transcript may already have dispatched the same open action. The
        # structured tool result must pair with that receipt instead of opening twice.
        f._turn().begin()
        partial = f._turn().claim("打开 Finder", "asr")
        await asyncio.wait_for(partial, 1)
        before = len([m for m, _ in b.acts()])
        await f._handle(cl, {
            "type": "response.tool_call.done",
            "call": {"name": "cua_action", "arguments": {"action": "open_app", "target": "Finder"}},
            "tool_call_id": "cua-paired",
        })
        await asyncio.sleep(0.05)
        assert len([m for m, _ in b.acts()]) == before, b.acts()

        # The current endpoint may still choose delegate_task even when the optional
        # schema is advertised. It must pair with the same partial receipt too.
        f._turn().begin()
        partial = f._turn().claim("打开 Finder", "asr")
        await asyncio.wait_for(partial, 1)
        before = len([m for m, _ in b.acts()])
        await f._handle(cl, {
            "type": "response.tool_call.done",
            "call": {"name": "delegate_task", "arguments": {"task": "打开 Finder"}},
            "tool_call_id": "delegate-paired",
        })
        await asyncio.sleep(0.05)
        assert len([m for m, _ in b.acts()]) == before, b.acts()

        front = settings.front_prompt()
        brain = settings.brain_prompt()
        assert len(front) < 3000, len(front)
        assert "补充（快速通道已开启" in brain
        assert "【Skydive 当前覆盖规则" in front
        assert "点击未知控件、输入文字、搜索" in front
        assert "长句按已听清的边界逐步发工具" in front
        assert "打开 Google 和搜索必须分开" in EXPLORE_RULE
        assert "@搜 今天的新闻" not in front
        assert "skills" not in front.lower()

        llm = EmptyLLM()
        registry = Definitions(['shell', 'browser', 'act_click', 'see_screenshot', 'feishu_send', 'finish'])
        brain = Brain(llm, registry, lambda: '', max_steps=1)
        conductor = SimpleNamespace(skydive=object(), bridge=b, action_brain=None)
        result = await brain.run(Task('minimal', '点一下', origin='typed'), conductor, [])
        assert result.status == 'done'
        assert set(llm.calls[0]) <= MINIMAL_CUA_TOOLS, llm.calls
        assert 'shell' not in llm.calls[0] and 'feishu_send' not in llm.calls[0], llm.calls

        with patch.dict(os.environ, {'GENIE_SKYDIVE': '0', 'SKYDIVE_FRONT_ACTION_TOOL': '1'}, clear=False):
            off_tools = front_tools()
            assert off_tools == [DELEGATE_TOOL]
            assert off_tools[0] is DELEGATE_TOOL
            assert 'Skydive' not in __import__('json').dumps(off_tools, ensure_ascii=False)
            assert addendum_for('front') == '' and addendum_for('brain') == ''
            assert not front_standalone_silence_on()
            assert '【Skydive' not in settings.front_prompt() and '快速通道' not in settings.brain_prompt()

    print("structured CUA tool and compact prompt checks passed")


if __name__ == "__main__":
    asyncio.run(main())
