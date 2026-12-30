"""The shell tool's permission levels and the 放行 5 分钟 window (docs/04 §7.7), headless: a fake bridge and
conductor, a temp support folder. Commands that would change anything are never run for real — only `echo` / `ls`.

    core/.venv/bin/python core/tests/shell_e2e.py
"""
from __future__ import annotations

import asyncio
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-shell-"))
config_mod.SUPPORT = TMP

from genie_core import settings  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolContext, ToolError, build_registry, shell  # noqa: E402
from genie_core.tools.coord import interpret  # noqa: E402

PASSED: list[str] = []


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


class FakeBridge:
    def __init__(self):
        self.fired = []

    def fire(self, method, **p):
        self.fired.append((method, p))

    async def call(self, method, timeout=None, **p):
        self.fired.append((method, p))
        return {}


class FakeConductor:
    """Plays the user answering the next question with `answer`."""
    def __init__(self, bridge):
        self.bridge = bridge
        self.asked: list[dict] = []
        self.answer = None

    async def show_question(self, task, question, options, risk, preview, summary, window=False):
        self.asked.append({"question": question, "risk": risk, "window": window})
        asyncio.get_running_loop().call_soon(task.answer, self.answer)

    async def close_question(self, task):
        pass

    def default_anchor(self, task):
        return None


async def main() -> None:
    print("tiers")
    cases = {"ls ~/Desktop": "read", "git log --oneline -5": "read", "mkdir -p /tmp/x": "write", "echo hi > f.txt": "write",
             "cat a | grep b": "write", "npm test": "write", "rm -rf build": "danger", "sudo ls": "danger",
             "curl https://example.com": "danger", "git push": "danger", "brew install jq": "danger", "pip install x": "danger",
             "ls && rm x": "danger", "find . -delete": "danger"}
    bad = [c for c, t in cases.items() if shell.tier(c) != t]
    ok(not bad, f"{len(cases)} commands sorted into read / write / danger" + (f" (wrong: {bad})" if bad else ""))

    print("what runs without asking, by level")
    shell.close_window()
    grid = {"ask": ("ask", "ask", "ask"), "read": ("run", "ask", "ask"), "write": ("run", "run", "ask"), "all": ("run", "run", "run")}
    for level, want in grid.items():
        settings.store().set({"shell.allow": level})
        got = tuple("ask" if shell.needs_asking(c)[0] else "run" for c in ("ls", "mkdir -p /tmp/x", "rm -rf /tmp/x"))
        ok(got == want, f"{level:5} → read {got[0]}, write {got[1]}, danger {got[2]}")
    settings.store().set({"shell.allow": "read", "behavior.confirm_all": True})
    ok(shell.needs_asking("ls")[0], "动手前都先确认 still asks even for read-only commands")
    settings.store().set({"behavior.confirm_all": False})

    print("calls to services on this Mac (访问本机服务不用问)")
    local = {"curl -s http://127.0.0.1:8000/visit": "local", "curl -s http://localhost:8000/api | jq .": "local",
             "curl -X POST -d '{\"n\":1}' -H 'Content-Type: application/json' http://127.0.0.1:5001/hit": "local",
             "curl -sS --max-time 3 http://[::1]:8080/health 2>/dev/null": "local", "wget -qO- http://localhost:3000/": "local",
             "http GET localhost:8000/visit": "local", "nc -z 127.0.0.1 8000": "local", "lsof -i :8000": "read",
             "curl -s https://example.com": "danger", "curl http://127.0.0.1.evil.com/": "danger",
             "curl -s http://127.0.0.1:8000 -o /tmp/x.json": "danger", "curl -s http://127.0.0.1:8000 > /tmp/x": "danger",
             "wget -qO/tmp/x http://localhost:3000/": "danger", "curl -sO http://127.0.0.1:8000/a.txt": "danger",
             "curl -x http://proxy.example:8080 http://127.0.0.1:8000": "danger",
             "curl --resolve localhost:80:1.2.3.4 http://localhost/": "danger",
             "curl http://127.0.0.1:8000 && rm -rf ~/x": "danger", "curl $(cat url)": "danger"}
    bad = [c for c, t in local.items() if shell.tier(c) != t]
    ok(not bad, f"{len(local)} commands: loopback-only calls are 'local'; a file, a proxy, a lookalike host or a chain is not"
       + (f" (wrong: {bad})" if bad else ""))
    settings.store().set({"shell.allow": "read"})
    ok(not shell.needs_asking("curl -s http://127.0.0.1:8000/visit | jq .")[0], "on (the default): a local call runs without asking")
    ok(shell.needs_asking("curl -s https://example.com")[0], "…a call to the internet still asks")
    settings.store().set({"shell.localhost": False})
    ok(shell.needs_asking("curl -s http://127.0.0.1:8000/visit")[0], "off: a local call asks like going online")
    settings.store().set({"shell.allow": "all"})
    ok(not shell.needs_asking("curl -s http://127.0.0.1:8000/visit")[0], "…unless everything is allowed")
    settings.store().set({"shell.allow": "read", "shell.localhost": True})

    print("the tool, end to end")
    reg = build_registry()
    br = FakeBridge()
    cond = FakeConductor(br)
    task = Task(id="t1", text="")
    ctx = ToolContext(bridge=br, task=task, conductor=cond)
    run = reg.get("shell").handler
    ask = reg.get("ask_user").handler

    out = await run(ctx, {"command": "echo hello-genie"})
    ok("hello-genie" in out and "exit 0" in out, "a read-only command just runs")
    try:
        await run(ctx, {"command": "echo hi > /dev/null"})
        ok(False, "a write command asks at level read")
    except ToolError as e:
        ok(e.code == "needs_confirmation" and "改动" in e.message, "a write command at level read → needs_confirmation, with its tier")
    ok(task.shell_ask, "…and the next question will offer 放行 5 分钟")

    cond.answer = {"confirm": True}
    r = await ask(ctx, {"question": "要跑 echo hi > /dev/null 吗？", "risk": "L2", "preview": "echo hi > /dev/null"})
    ok(cond.asked[-1]["window"] is True, "the confirmation shows 确认 / 放行 5 分钟 / 取消")
    ok(r["confirmed"] and task.l2_grants == 1 and not r.get("window"), "确认 lets that one command through")
    out = await run(ctx, {"command": "echo hi > /dev/null"})
    ok("exit 0" in out and task.l2_grants == 0, "it runs once, and the next one asks again")
    try:
        await run(ctx, {"command": "echo again > /dev/null"})
        ok(False, "asks again")
    except ToolError:
        ok(True, "the next write command asks again")

    cond.answer = {"window": True, "label": "放行 5 分钟"}
    r = await ask(ctx, {"question": "要跑 echo again > /dev/null 吗？", "risk": "L2"})
    ok(r.get("window") and 290 < shell.window_left() <= 300, "放行 5 分钟 opens a five-minute window")
    for c in ("echo again > /dev/null", "echo third > /dev/null", "ls /tmp > /dev/null"):
        out = await run(ctx, {"command": c})
        assert "exit 0" in out
    ok(True, "inside the window, every command runs without asking")
    ok(shell.needs_asking("rm -rf /nonexistent-genie-test")[0] is False, "even a dangerous one (the user chose 放行)")
    shell._window_until = time.time() - 1
    ok(shell.needs_asking("mkdir -p /tmp/x")[0], "after five minutes the window closes by itself")

    print("saying it instead of clicking")
    for words in ("都放行吧", "放行", "5 分钟内都别再问了", "不用再问了"):
        ok(interpret(words, []).get("window") is True, f"「{words}」 → 放行")
    ok(interpret("好", []).get("window") is None and interpret("好", []).get("confirmed"), "「好」 is a plain yes")
    ok(interpret("取消", []).get("confirmed") is False, "「取消」 is a no")

    print("a 放行 answer to a non-shell question does nothing special")
    task2 = Task(id="t2", text="")
    ctx2 = ToolContext(bridge=br, task=task2, conductor=cond)
    shell.close_window()
    cond.answer = {"window": True}
    await ask(ctx2, {"question": "要发给张三吗？", "risk": "L2"})
    ok(cond.asked[-1]["window"] is False and shell.window_left() == 0, "a message confirmation has no 放行 button and opens no window")

    print(f"\n{len(PASSED)} passed")


if __name__ == "__main__":
    asyncio.run(main())
