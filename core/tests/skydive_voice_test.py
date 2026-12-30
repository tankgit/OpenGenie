"""Repeat the five voice regressions with a deterministic bridge and delayed first line."""

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core.conductor import Conductor
from genie_core.config import Config
from genie_core.o5.front import O5Front
from genie_core.skydive import FastLane
from genie_core.tasks import Result
from skydive_eval import FakeLLM
from skydive_mvp_test import FakeBridge

VOICE = [
    "向下滚动页面",
    "将页面往上滚动一些",
    "下一个标签页",
    "按 cmd+t 快捷键",
    "在访达的下载目录窗口中向下滚动",
    "把当前网页往下翻一点",
    "往上滑一滑",
    "向下翻一屏",
    "把这个页面放大一点",
    "往下滚动一下页面",
    "切换至下一标签页",
    "按一下回车键",
    "新开一个标签页",
    "按 cmd+t 打开新标签页",
    "按下 Command T 组合键",
    "刷新当前网页",
    "滚动到页面顶部",
    "拉到最底部",
    "回到上一页",
    "在当前页面按下空格键",
]


class TestConductor(Conductor):
    def add_dialog(self, *a):
        pass

    async def _run(self, task):
        task.status = "done"
        task.result = Result("done", say="好了。")


class Client:
    async def send_tool_result(self, *a):
        pass


class Bridge(FakeBridge):
    async def call(self, method, **p):
        if method.startswith("act."):
            self.calls.append((method, p))
            return {"ok": True, "verified": True}
        return await super().call(method, **p)


class Slow:
    async def stream_text(self, system, messages, on_delta):
        await asyncio.sleep(0.65)
        on_delta("click 30 30\n")
        await asyncio.sleep(0.15)
        on_delta('done "好了"\n')


async def main():
    data = {}
    b = Bridge()
    f = O5Front(None, b)
    c = TestConductor(Config(), b, None, f)
    f.conductor = c
    cl = Client()
    f.client = cl
    lane = c.skydive = FastLane(b, record_metrics=False)
    misses = []
    for s in VOICE:
        out = await lane.try_text(s, loose=True)
        if not out.handled:
            misses.append(s)
    data["hits"] = len(VOICE) - len(misses)
    data["misses"] = misses
    b.calls.clear()
    c.skydive = FastLane(b, planner=True, llm=Slow(), record_metrics=False)
    old = asyncio.create_task(c.delegate("点黄色按钮"))
    await asyncio.sleep(0.05)
    t = time.monotonic()
    receipt = await c.delegate("向下滚动")
    data["blocked_ms"] = round(1000 * (time.monotonic() - t), 1)
    # Ordinary new work queues behind a running action. Only stop/replace
    # cancels it. Wait for the tail before changing lanes for the next test.
    assert receipt.status == 'queued' and not old.done() and not b.acts()
    pending = list(c._queued_voice_actions)
    assert len(pending) == 1
    data["old"] = (await old).status
    assert (await asyncio.wait_for(pending[0], 1)).status == 'done'
    data["acts"] = [m for m, p in b.acts()]
    c.skydive = lane
    b.calls.clear()
    b.fired.clear()

    async def speak(text):
        n = sum(m == "voice.play" for m, p in b.fired)
        await f._handle(
            cl, {"type": "response.spoken.delta", "steps": [{"kind": "text", "text": text}], "_audio": b"abc"}
        )
        await f._handle(cl, {"type": "response.spoken.end", "reason": "turn_eos", "full_text": text})
        return sum(m == "voice.play" for m, p in b.fired) - n

    data["preamble"] = await speak("好，我这就帮你操作")
    await f._handle(
        cl,
        {
            "type": "response.tool_call.done",
            "call": {"name": "delegate_task", "arguments": {"task": "向下滚动页面"}},
            "tool_call_id": "c1",
        },
    )
    await asyncio.sleep(0.03)
    await speak("好。")
    data["after"] = await speak("已经向下滚动了。")
    if hasattr(f, "_on_transcript"):
        f._turn().begin()
        await f._on_transcript("往上滚动，然后往下滚动，", final=False)
        await asyncio.sleep(0.05)
    data["partial_actions"] = len(b.acts()) - 1

    class Miss(FakeBridge):
        async def call(self, method, **p):
            if method.startswith("act."):
                return {"ok": True, "verified": False}
            return await super().call(method, **p)

    statuses = []
    for bridge, text, llm in [
        (Miss(), "点击这里", None),
        (FakeBridge(shots=[b"same"]), "点击这里", None),
        (Miss(shots=[b"a", b"b"]), "点击黄色按钮", FakeLLM(['click 20 20\ndone "好了"\n'])),
        (FakeBridge(shots=[b"same"]), "点击黄色按钮", FakeLLM(["click 20 20\n"], ['done "好了"\n'])),
    ]:
        c.skydive = FastLane(bridge, planner=llm is not None, llm=llm, record_metrics=False)
        r = await c.delegate(text)
        statuses.append([r.status, r.say])
    data["miss_results"] = statuses
    print(json.dumps(data, ensure_ascii=False))
    assert data["hits"] == 20 and data["blocked_ms"] < 450
    assert data["old"] == "done" and data["acts"] == ["act.click", "act.scroll"]
    assert data["partial_actions"] == 2 and not data["preamble"] and not data["after"]
    assert all(status == "failed" and say for status, say in statuses)


if __name__ == "__main__":
    asyncio.run(main())
