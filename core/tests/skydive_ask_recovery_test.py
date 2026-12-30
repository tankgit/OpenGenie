"""The LivePilot planner pauses for user guidance on recoverable dead ends."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.skydive.livepilot_backend.compat import Metrics, Task  # noqa: E402
from genie_core.skydive.livepilot_backend.planner import ACT_TOOL, Planner, PlannerHooks  # noqa: E402
from genie_core.skydive.action_queue import ActionQueue  # noqa: E402
from genie_core.tasks import Result  # noqa: E402


class Overlay:
    def __init__(self):
        self.calls = []

    def status(self, *args, **kwargs):
        self.calls.append((args, kwargs))


async def queue_question_can_resume() -> None:
    queue = ActionQueue(epoch=1)
    attempts = []

    async def run():
        attempts.append(len(attempts))
        if len(attempts) == 1:
            return Result("need_input", say="请告诉我应该点击左边还是右边")
        return Result("done", say="已完成")

    first = queue.put(run, "o5", "action", text="点击目标")
    question = await asyncio.wait_for(first, 1)
    assert question.status == "need_input", question
    assert queue.waiting_question

    resumed = queue.answer("点击左边")
    assert resumed is not None
    result = await asyncio.wait_for(resumed, 1)
    assert result.status == "done", result
    assert attempts == [0, 1], attempts
    assert not queue.waiting_question


def dispatch_card_state_survives_rebind() -> None:
    from genie_core.skydive.work_memory import Dispatch, Request
    from genie_core.skydive.livepilot_backend.compat import Task as LivePilotTask
    work = Dispatch(Request("展示卡片", final=True))
    first = LivePilotTask("lp-1", "展示卡片", work=work)
    first.cards = work.cards
    first.card_transient = work.card_transient
    first.cards.append("c_keep")
    first.card_transient["c_keep"] = True
    resumed = LivePilotTask("lp-2", "展示卡片", work=work)
    resumed.cards = work.cards
    resumed.card_transient = work.card_transient
    assert resumed.cards == ["c_keep"] and resumed.card_transient == {"c_keep": True}


async def main() -> None:
    overlay = Overlay()
    planner = Planner(
        object(), object(), object(), Metrics(), PlannerHooks(overlay=overlay),
        cfg=SimpleNamespace(max_turns=3, image_min_elements=8, screenshot="off"),
        system_path=Path(__file__).resolve().parents[2] / "prompts" / "backend_system_livepilot.md",
    )
    task = Task("ask-1", "把图片保存下来")
    result = planner._ask_for_guidance(task, "截图范围不明确", turn=3, detail="截图范围不明确")
    assert result.status == "ask", result
    assert "截图范围不明确" in result.say
    assert "当前界面继续" in result.say
    assert overlay.calls and overlay.calls[-1][0][0] == "cancelled"
    assert "ask" in planner.system and "循环保护" in planner.system
    assert "用 ask" in ACT_TOOL["input_schema"]["properties"]["op"]["description"]
    assert "op=card" in planner.system and "op=effect" in planner.system

    await queue_question_can_resume()
    dispatch_card_state_survives_rebind()
    print("ask recovery checks passed")


if __name__ == "__main__":
    asyncio.run(main())
