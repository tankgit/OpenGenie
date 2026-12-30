"""Genie ⇄ Claude Code (docs/09), end to end. Reading the desktop sessions uses this Mac's real data, read-only.
The task part starts real Claude Code runs in a temp folder (a few short turns; uses your Claude Code login).

    core/.venv/bin/python core/tests/claude_e2e.py           # reading + a fake CLI
    core/.venv/bin/python core/tests/claude_e2e.py --real    # + real Claude Code turns
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-claude-"))
config_mod.SUPPORT = TMP

from genie_core import claude, settings  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolContext, ToolError, build_registry  # noqa: E402

PASSED: list[str] = []


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


class FakeBridge:
    def __init__(self):
        self.fired, self.calls = [], []

    def fire(self, method, **p):
        self.fired.append((method, p))

    async def call(self, method, timeout=None, **p):
        self.calls.append((method, p))
        return {}


class FakeFront:
    def __init__(self):
        self.said: list[str] = []

    async def announce(self, text):
        self.said.append(text)


FAKE_CLI = r'''#!/usr/bin/env python3
# A stand-in for `claude -p … --output-format stream-json`: echoes the prompt back as its answer, uses a tool once.
import json, sys, time, uuid
a = sys.argv[1:]
prompt = a[a.index("-p") + 1]
sid = a[a.index("--resume") + 1] if "--resume" in a else str(uuid.uuid4())
def out(x): print(json.dumps(x, ensure_ascii=False), flush=True)
out({"type": "system", "subtype": "init", "session_id": sid})
out({"type": "assistant", "session_id": sid, "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls -la"}}]}})
time.sleep(float(__import__("os").environ.get("FAKE_SLOW", "0")))
if "FAIL" in prompt:
    out({"type": "result", "session_id": sid, "is_error": True, "result": "Not logged in · Please run /login"}); sys.exit(1)
out({"type": "result", "session_id": sid, "is_error": False, "result": "做完了：" + prompt.split("\n")[0][:40], "total_cost_usd": 0.01})
'''


async def main(real: bool) -> None:
    print("reading the desktop app's sessions (this Mac, read-only)")
    ss = claude.sessions(10)
    ok(bool(ss), f"found {len(ss)} desktop sessions, newest first")
    ok(all(s["state"] in ("working", "open", "closed") for s in ss), "each one says whether it's working, open or closed")
    s0 = next((s for s in ss if s["cwd"]), ss[0])
    r = claude.read(s0["session"], s0["cwd"], turns=3)
    ok(r["exchanges"] and r["exchanges"][-1]["user"], f"read the end of 「{s0['title'][:16]}」: {len(r['exchanges'])} exchanges")
    ok(r["bytes"] > 0 and Path(r["transcript"]).is_file(), "from its transcript under ~/.claude/projects")
    hit = claude.find_session(s0["title"][:4])
    ok(hit is not None, f"find_session by a few words of the title → 「{(hit or {}).get('title', '')[:16]}」")
    today = claude.sessions(50, since=claude.today_start())
    ok(all(s["last"] >= claude.today_start() for s in today), f"today's sessions only: {len(today)}")

    print("handing work to Claude Code (a stand-in CLI)")
    fake = TMP / "claude"
    fake.write_text(FAKE_CLI)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    settings.store().set({"claude.path": str(fake)})
    ok(claude.find_claude() == str(fake), "the CLI path from settings wins")
    reg = build_registry()
    names = {d["name"] for d in reg.definitions()}
    ok({"claude_task", "claude_task_status", "claude_task_reply", "claude_task_stop", "claude_sessions", "claude_session_read"} <= names,
       "the brain has the six Claude Code tools")
    br, front = FakeBridge(), FakeFront()
    claude.attach(br, front)
    ctx = ToolContext(bridge=br, task=Task(id="t1", text=""), conductor=None)
    run = lambda name, **a: reg.get(name).handler(ctx, a)   # noqa: E731
    work = TMP / "proj"
    work.mkdir()
    out = await run("claude_task", task="把测试跑一下", where=str(work), title="跑测试")
    ok(out["status"] == "done" and out["result"] == "做完了：把测试跑一下", "claude_task runs it in that folder and returns Claude's answer")
    ok(out["session"] and "ls -la" in "".join(out["steps"]), "with its session id and the steps it took")
    ok(not front.said, "a task the tool waited on is reported by the tool, not announced twice")
    again = await run("claude_task_reply", id=out["id"], text="再加一个用例")
    ok(again["session"] == out["session"] and again["turns"] == 2, "claude_task_reply continues the same session (--resume)")
    bad = await run("claude_task", task="FAIL please", where=str(work))
    ok(bad["status"] == "failed" and "没有登录" in bad["error"], "a failure is reported plainly (here: not logged in)")
    os.environ["FAKE_SLOW"] = "2"
    bg = await run("claude_task", task="大活", where=str(work), wait_s=0)
    ok(bg["status"] == "running" and "做完会说" in bg["note"], "a big job runs in the background and the brain is told so")
    r = claude.runs().get(bg["id"])
    await asyncio.wait_for(r.done.wait(), 10)      # nobody is waiting through the tool now (like a real background job)
    for _ in range(40):
        if front.said:
            break
        await asyncio.sleep(0.05)
    ok(any("做完了「大活」" in x for x in front.said), "when it finishes, Genie tells the user by itself")
    from genie_core import connectors
    ok(any(n["title"] == "做完了「大活」" and n["name"] == "Claude Code" for n in connectors.hub().notices)
       and not any(m == "ui.card" and str(p.get("id", "")).startswith("claude.") for m, p in br.calls),
       "…and its whole answer is an entry in the notices card, not a card of its own")
    os.environ["FAKE_SLOW"] = "0"
    st = await run("claude_task_status")
    ok(len(st["tasks"]) == 3 and {t["status"] for t in st["tasks"]} == {"done", "failed"}, "claude_task_status lists Genie's three tasks")
    try:
        await run("claude_task", task="x", where="no-such-project-xyz")
        ok(False, "an unknown folder is refused")
    except ToolError as e:
        ok("找不到" in e.message, "an unknown folder is refused with the projects it knows")
    lst = await run("claude_sessions", today=False, limit=3)
    ok("会话" in lst and "<untrusted" in lst, "claude_sessions lists desktop sessions, their text marked untrusted")
    rd = await run("claude_session_read", session=s0["title"][:6], turns=2)
    ok(s0["title"][:6] in rd and "Claude：" in rd, "claude_session_read reads one by name")
    settings.store().set({"claude.read_sessions": False})
    ok("claude_sessions" not in {d["name"] for d in reg.definitions()}, "switched off: the brain can't read desktop sessions")
    settings.store().set({"claude.read_sessions": True, "claude.path": ""})

    if real:
        print("real Claude Code")
        exe = claude.find_claude()
        ok(exe is not None, f"found the CLI: {exe}")
        real_dir = Path(tempfile.mkdtemp(prefix="genie-claude-real-"))
        out = await run("claude_task", task="在当前目录创建 hello.txt，内容是 hi from genie。只做这一件事。", where=str(real_dir),
                        title="写 hello.txt", wait_s=240)
        ok(out["status"] == "done", f"a real Claude Code turn finished ({out.get('error') or out['result'][:60]})")
        ok((real_dir / "hello.txt").is_file() and "hi from genie" in (real_dir / "hello.txt").read_text(), "and it actually did the work")
        out2 = await run("claude_task_reply", id=out["id"], text="把 hello.txt 的内容改成 hi again，然后只回复文件现在的内容。", wait_s=240)
        ok(out2["status"] == "done" and "hi again" in (real_dir / "hello.txt").read_text(), "a follow-up in the same session worked too")
    print(f"\n{len(PASSED)} passed")


if __name__ == "__main__":
    asyncio.run(main("--real" in sys.argv))
