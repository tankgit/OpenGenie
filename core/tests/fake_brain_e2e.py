"""End-to-end check of the Brain loop against the running app, with a scripted fake LLM.

    OPENGENIE_NO_CORE=1 ./build/OpenGenie &      # app running
    core/.venv/bin/python core/tests/fake_brain_e2e.py

Verifies: context pack building, streaming tool dispatch (serial + free lanes), tool results fed back,
cards, the confirmation gate for L2 actions, and finish → say.
"""
from __future__ import annotations

import asyncio
import itertools
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config  # noqa: E402
from genie_core.bridge import Bridge  # noqa: E402
from genie_core.brain import Brain  # noqa: E402
from genie_core.conductor import Conductor  # noqa: E402
from genie_core.front import TextFront  # noqa: E402
from genie_core.tools import build_registry  # noqa: E402

_ids = itertools.count(1)


@dataclass
class Block:
    type: str
    text: str | None = None
    id: str | None = None
    name: str | None = None
    input: dict | None = None

    def model_dump(self, exclude_none: bool = True) -> dict:
        d = {"type": self.type, "text": self.text, "id": self.id, "name": self.name, "input": self.input}
        return {k: v for k, v in d.items() if v is not None}


@dataclass
class Msg:
    content: list[Block] = field(default_factory=list)


def use(name: str, **inp) -> Block:
    return Block(type="tool_use", id=f"toolu_{next(_ids)}", name=name, input=inp)


class FakeLLM:
    """Plays a fixed script; records what the Brain sends back."""

    def __init__(self, script):
        self.script = script
        self.seen: list[list[dict]] = []

    async def turn(self, system, messages, tools, on_tool_use=None):
        self.seen.append(messages[-1]["content"] if isinstance(messages[-1]["content"], list) else [])
        step = len(self.seen) - 1
        blocks = self.script(step, messages)
        for b in blocks:
            if b.type == "tool_use" and on_tool_use:
                r = on_tool_use(b)
                if r is not None:
                    await r
        return Msg(blocks)


async def main() -> int:
    cfg = config.load()
    cfg.llm_api_key = "fake"
    bridge = Bridge(cfg.bridge_file, role="test")   # a side connection: never displaces (or is displaced by) the running core
    await bridge.connect(wait=False)
    wins = (await bridge.call("see.windows")).get("windows", [])
    first = wins[0]["win"] if wins else None
    print(f"windows on screen: {len(wins)}")

    def script(step, messages):
        if step == 0:
            ctx_text = messages[0]["content"][0]["text"]
            assert "# 用户的请求" in ctx_text, "context pack missing request"
            return [Block("text", text="我看一下。"), use("see_windows"),
                    *( [use("show_frame", target={"win": first}, label="测试框", number=1, ttl=4)] if first else [])]
        if step == 1:
            return [use("report", text="整理结果"),
                    use("ui_card", card={"kind": "panel", "title": "测试卡片", "sigil": "check",
                                         "blocks": [{"type": "metric", "label": "窗口数", "value": str(len(wins))},
                                                    {"type": "list", "items": ["上下文 ✓", "工具分发 ✓", "卡片 ✓"]}]})]
        if step == 2:
            # An L2 action without confirmation must be refused by the policy layer.
            return [use("act_key", combo="cmd+return")]
        if step == 3:
            return [use("finish", status="done", say="测试完成，卡片放在右边了。", facts="fake e2e")]
        return [Block("text", text="(unexpected extra turn)")]

    fake = FakeLLM(script)
    brain = Brain(fake, build_registry(), "system", max_steps=8)  # type: ignore[arg-type]
    conductor = Conductor(cfg, bridge, brain, TextFront(bridge))
    conductor.attach()

    await conductor.on_request({"text": "帮我数一下窗口并做张卡片", "referents": [], "pointer": [100, 100]})
    task = next(iter(conductor.tasks.values()))
    await asyncio.wait_for(task.runner, 60)

    ok = True
    print(f"task {task.id}: {task.result}")
    if task.result.status != "done":
        ok = False
    # Turn 2's tool results: see_windows text, show_frame ok.
    t1 = [c for c in fake.seen[1] if c.get("type") == "tool_result"]
    print("turn1 results:", [(r.get("is_error", False), str(r["content"])[:60]) for r in t1])
    ok &= all(not r.get("is_error") for r in t1)
    t2 = [c for c in fake.seen[2] if c.get("type") == "tool_result"]
    print("turn2 results:", [(r.get("is_error", False), str(r["content"])[:60]) for r in t2])
    ok &= all(not r.get("is_error") for r in t2) and any("c_" in str(r["content"]) for r in t2)
    t3 = [c for c in fake.seen[3] if c.get("type") == "tool_result"]
    print("turn3 (L2 gate):", [(r.get("is_error", False), str(r["content"])[:80]) for r in t3])
    ok &= bool(t3) and t3[0].get("is_error") and "needs_confirmation" in str(t3[0]["content"])
    print("cards created:", task.cards, "task card:", task.card_id)

    # Scenario 2: ask_user(L2) answered by typing "发吧" → confirmed, one L2 grant issued (no real action taken).
    def script2(step, messages):
        if step == 0:
            return [use("ask_user", question="要把回复发给张三吗？", risk="L2", summary="把回复发给 张三", preview="周四下午没问题。")]
        if step == 1:
            return [use("finish", status="done", say="好，已确认。")]
        return [Block("text", text="(extra)")]
    fake2 = FakeLLM(script2)
    conductor.brain = Brain(fake2, build_registry(), "system", max_steps=4)  # type: ignore[arg-type]
    await conductor.on_request({"text": "回复他说周四可以", "referents": []})
    task2 = conductor.tasks["t2"]
    for _ in range(50):
        if task2.waiting_answer:
            break
        await asyncio.sleep(0.1)
    print("question card:", task2.question_card, "waiting:", task2.waiting_answer)
    # a reply that lands sooner than ANSWER_GUARD (2 s) is not taken for the user's answer (conductor.on_request)
    await asyncio.sleep(2.3)
    await conductor.on_request({"text": "发吧", "referents": []})
    await asyncio.wait_for(task2.runner, 30)
    ans = [c for c in fake2.seen[1] if c.get("type") == "tool_result"]
    print("ask_user result:", ans[0]["content"] if ans else None, "grants:", task2.l2_grants)
    ok &= bool(ans) and '"confirmed":true' in str(ans[0]["content"]) and task2.l2_grants == 1

    await asyncio.sleep(4)
    for c in task.cards:
        await bridge.call("ui.card_close", id=c)
    await bridge.close()
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
