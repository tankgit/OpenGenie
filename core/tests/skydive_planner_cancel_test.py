"""Planner cancellation must finish every child task it created for one streamed turn."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.skydive.livepilot_backend.compat import Metrics, Task  # noqa: E402
from genie_core.skydive.livepilot_backend.observe import Observation  # noqa: E402
from genie_core.skydive.livepilot_backend.planner import Aborted, Planner, PlannerHooks  # noqa: E402


class HangingLLM:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.release = asyncio.Event()

    async def stream_turn(self, system, tools, messages, on_block=None):
        if on_block is not None:
            on_block({
                "id": "b1", "name": "act",
                "input": {"op": "wait", "ms": 1000},
                "t_start": 0, "t_done": 0, "error": None,
            })
        self.started.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class HangingObserver:
    def __init__(self):
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.never = asyncio.Event()

    async def observe(self, force_image=False):
        self.started.set()
        try:
            await self.never.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


class Executor:
    async def execute(self, action, obs=None, task=None):
        return {"ok": True, "op": action.get("op"), "label": action.get("op"), "ms": 1}


async def run_cancel_case(*, external: bool) -> None:
    llm = HangingLLM()
    observer = HangingObserver()
    planner = Planner(
        llm, observer, Executor(), Metrics(), PlannerHooks(),
        cfg=SimpleNamespace(max_turns=1, image_min_elements=8, screenshot="off", idle_observe=False),
        system_path=Path(__file__).resolve().parents[2] / "prompts" / "backend_system_livepilot.md",
    )
    task = Task("cancel-1", "等待一下")
    obs = Observation(app_name="Preview", window_title="w", n_elements=3, sig="s", ax_sig="a")
    runner = asyncio.create_task(planner._run_turn(task, obs, [], [], {}, {}))
    await llm.started.wait()
    await observer.started.wait()

    if external:
        runner.cancel()
        try:
            await asyncio.wait_for(runner, 1.0)
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("externally cancelled planner turn did not cancel")
    else:
        task.cancel_event.set()
        try:
            await asyncio.wait_for(runner, 1.0)
        except Aborted:
            pass
        else:
            raise AssertionError("cancelled planner turn did not abort")

    assert llm.cancelled.is_set(), "stream task was not cancelled"
    assert observer.cancelled.is_set(), "prefetch observer task was not cancelled"
    await asyncio.sleep(0)
    leaked = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    assert not leaked, f"planner left pending tasks: {leaked}"


async def main() -> None:
    await run_cancel_case(external=False)
    await run_cancel_case(external=True)
    print("planner cancellation checks passed")


if __name__ == "__main__":
    asyncio.run(main())
