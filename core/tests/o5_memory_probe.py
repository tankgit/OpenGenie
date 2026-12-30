"""Does the voice front look things up in Genie's memory? (headless: talks to the O5 gateway directly, plays nothing)

    core/.venv/bin/python core/tests/o5_memory_probe.py

Uses Genie's real front prompt and delegate_task, a throw-away memory store with a few facts, and the same quick
handler the app uses for "查记忆：…" / "记住：…". Three turns: ask about a stored fact, ask it to remember
something new, then ask about that.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from genie_core import memory  # noqa: E402
from genie_core.config import REPO, _load_dotenv  # noqa: E402
from genie_core.o5 import DELEGATE_TOOL, O5Client, O5Config, parse_tool_call, quick, task_prompt  # noqa: E402
from o5_probe import SILENCE, speech, units  # noqa: E402

FACTS = ["我习惯用 VS Code 写代码，终端用 iTerm。", "周报每周五下午发给李雷，用飞书。", "我喜欢吃苹果。"]
TURNS = [
    ("Genie，我平时用什么写代码来着？", "VS Code"),
    ("帮我记住，下周三我要去北京出差。", None),
    ("Genie，我下周三要干嘛来着？", "北京"),
]
if os.environ.get("PROBE_TURNS"):   # [[question, expected word or null, "memory" | "brain" | "none"], ...]
    TURNS = [tuple(t[:2]) for t in json.loads(os.environ["PROBE_TURNS"])]
    EXPECT = [t[2] for t in json.loads(os.environ["PROBE_TURNS"])]
else:
    EXPECT = ["memory"] * len(TURNS)


async def main() -> int:
    env = {**_load_dotenv(REPO / ".env"), **os.environ}
    cfg = O5Config.from_env(env)
    if cfg is None:
        print("set O5_REALTIME_URL and O5_API_KEY in .env")
        return 1
    cfg.mode = "audio"
    memory._store = memory.Memory(Path(tempfile.mkdtemp()) / "memory.json")   # never touch the user's memories
    for f in FACTS:
        memory.store().add(f)

    plan: list[tuple[int | None, bytes]] = [(None, SILENCE)] * 2
    for i, (q, _) in enumerate(TURNS):
        plan += [(i, u) for u in units(speech(q))] + [(None, SILENCE)] * 9
    c = O5Client(cfg)
    t0 = time.time()
    await c.open(task_prompt(), [DELEGATE_TOOL])
    print(f"session open in {time.time() - t0:.1f}s")
    turn = -1
    said: dict[int, str] = {}
    calls: list[tuple[int, str, str]] = []
    events = c.events()
    for k, (ti, pcm) in enumerate(plan):
        if ti is not None and ti != turn:
            turn = ti
            print(f"\n用户：{TURNS[turn][0]}")
        await c.send_unit(pcm, None)
        while True:
            e = await asyncio.wait_for(events.__anext__(), 30)
            t = e.get("type")
            if t == "response.spoken.delta":
                text = "".join(s.get("text", "") for s in e.get("steps") or [] if s.get("kind") == "text")
                if text:
                    said[turn] = said.get(turn, "") + text
            elif t == "response.spoken.end" and e.get("full_text"):
                print(f"  Genie：{e.get('full_text')}")
            elif t == "response.tool_call.done":
                name, args = parse_tool_call(e)
                task = (args or {}).get("task", "")
                r = quick.handle(task)
                kind = "memory" if r is not None else "brain"
                payload = {"status": r.status, "say": r.say, **({"facts": r.facts} if r.facts else {})} if r else {"status": "done", "say": "好了"}
                calls.append((turn, kind, task))
                print(f"  → {name}({task!r}) [{kind}] → {json.dumps(payload, ensure_ascii=False)[:160]}")
                await c.send_tool_result(e["tool_call_id"], json.dumps(payload, ensure_ascii=False))
            elif t in ("session.closed", "error"):
                print("  closed:", json.dumps(e, ensure_ascii=False)[:300])
                return 1
            elif t == "response.unit.committed":
                break
    await c.close()
    print("\nmemory now:", [m["text"] for m in memory.store().list()])
    ok = True
    for i, (q, want) in enumerate(TURNS):
        used = [kd for tn, kd, _ in calls if tn == i]
        need = EXPECT[i]
        good = (need in used if need != "none" else "memory" not in used) and (want is None or want in said.get(i, ""))
        ok &= good
        print(f"{'PASS' if good else 'FAIL'}  {q}  calls={used}  said={said.get(i, '')!r}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
