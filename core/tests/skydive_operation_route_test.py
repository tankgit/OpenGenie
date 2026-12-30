"""Natural-language operation routing and single-click completion checks."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.o5.front import O5Front  # noqa: E402
from genie_core.skydive import zh  # noqa: E402
from genie_core.skydive.voice import VoiceTurn  # noqa: E402
from genie_core.tasks import Result  # noqa: E402
from genie_core.skydive.livepilot_backend.compat import Metrics, Task  # noqa: E402
from genie_core.skydive.livepilot_backend.llm import TurnResult  # noqa: E402
from genie_core.skydive.livepilot_backend.observe import Observation  # noqa: E402
from genie_core.skydive.livepilot_backend.planner import Planner, PlannerHooks  # noqa: E402


class StaticObserver:
    async def observe(self, force_image=False):
        return Observation(app_name="Feishu", window_title="calendar", n_elements=4,
                           sig="calendar", ax_sig="calendar")


class ClickLLM:
    async def stream_turn(self, system, tools, messages, on_block=None):
        block = {"id": "click-1", "name": "act",
                 "input": {"op": "click", "x": 300, "y": 400},
                 "t_start": 0, "t_done": 1, "error": None}
        if on_block is not None:
            on_block(block)
        return TurnResult(blocks=[block], t_first_ms=1, t_end_ms=1, stop_reason="tool_use")


class Executor:
    async def execute(self, action, obs=None, task=None):
        return {"ok": True, "op": action.get("op"), "label": "click (300,400)", "ms": 1}


async def click_task_finishes_after_dispatch() -> None:
    planner = Planner(
        ClickLLM(), StaticObserver(), Executor(), Metrics(), PlannerHooks(),
        cfg=SimpleNamespace(max_turns=3, image_min_elements=8, screenshot="off", idle_observe=False),
        system_path=Path(__file__).resolve().parents[2] / "prompts" / "backend_system_livepilot.md",
    )
    result = await planner.run(Task("click-1", "点击飞书日历中周六下午七点到八点的格子"))
    assert result.status == "done", result


def natural_manipulation_phrases_are_operations() -> None:
    phrases = [
        "把这个窗口放到右半边",
        "在飞书日历里点周六下午六点到七点的格子",
        "把这张图放到右边",
        "把光标放到输入框里",
        "帮我点一下屏幕右上角",
    ]
    for text in phrases:
        assert zh.is_operation(text), text
    assert VoiceTurn._retry_phrase("再试一下")
    assert VoiceTurn._retry_phrase("重试")
    assert not VoiceTurn._retry_phrase("你在吗")




async def livepilot_fallback_queues_natural_command() -> None:
    class Bridge:
        def on(self, *args):
            pass

        def fire(self, *args, **kwargs):
            pass

    front = O5Front(None, Bridge())
    conductor = SimpleNamespace(
        skydive=SimpleNamespace(livepilot_engine=object(), busy=False, browser=None,
                                looks_instant=lambda text: False, browser_task=lambda text: False),
        active=lambda: [], _voice_lane_lock=asyncio.Lock(),
        stop_lane=lambda: None, _interrupt_voice_action=lambda: None,
    )
    front.conductor = conductor
    front.client = object()
    turn = VoiceTurn(front)
    front._voice_turn = turn

    async def fake_run(text, source, call_id, previous=None):
        return Result("done")

    turn._run = fake_run
    old = os.environ.get("SKYDIVE_LIVEPILOT_FALLBACK_MS")
    os.environ["SKYDIVE_LIVEPILOT_FALLBACK_MS"] = "500"
    try:
        await turn.transcript("把这个窗口放到右半边", final=True)
        await asyncio.sleep(0.58)
        assert turn.calls, "explicit manipulation was not queued by the fallback"
    finally:
        if old is None:
            os.environ.pop("SKYDIVE_LIVEPILOT_FALLBACK_MS", None)
        else:
            os.environ["SKYDIVE_LIVEPILOT_FALLBACK_MS"] = old
        turn.stop()

async def main() -> None:
    natural_manipulation_phrases_are_operations()
    await click_task_finishes_after_dispatch()
    await livepilot_fallback_queues_natural_command()
    print("operation routing checks passed")


if __name__ == "__main__":
    asyncio.run(main())
