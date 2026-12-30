"""Claude Code permission prompts through Genie (docs/09 · 放行), end to end without the real CLI.

A stand-in `claude` that, like the real one with --permission-prompt-tool, starts the MCP server named in --mcp-config
(connectors/cc_permit.py) and asks it about each Bash command; the real connector port and hub turn that into a
question (chips on the Mac, a card with buttons on Feishu when the task came from there); the answer decides whether
the stand-in "runs" the command. Nothing is shown or said on this Mac: the app side is a fake bridge.

    core/.venv/bin/python core/tests/claude_permit_e2e.py           # a stand-in CLI
    core/.venv/bin/python core/tests/claude_permit_e2e.py --real    # + the real Claude Code (two short turns, uses your login)
"""
from __future__ import annotations

import asyncio
import json
import stat
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-permit-"))
config_mod.SUPPORT = TMP   # settings, connect.json, permit.key go here, not into the real support folder

from genie_core import claude, feishu, settings  # noqa: E402
from genie_core.connectors import hub as _hub_fn  # noqa: E402,F401
from genie_core.connectors.hub import Hub  # noqa: E402
from genie_core.connectors.server import Server  # noqa: E402
from genie_core.connectors.store import Store  # noqa: E402

PASSED: list[str] = []


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


async def until(pred, timeout: float = 10.0, what: str = "") -> None:
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    while loop.time() - t0 < timeout:
        if pred():
            return
        await asyncio.sleep(0.03)
    raise AssertionError(f"timed out: {what}")


# A stand-in `claude -p '<json list>'`: each item is a Bash command (a string) or {"tool": …, "input": …}. With
# --permission-prompt-tool it starts the MCP server from --mcp-config and asks it about each one, the way the real CLI
# does; without, everything is refused. It answers with what ran, what was refused (and why), and the answers it got.
FAKE_CLI = r'''#!/usr/bin/env python3
import json, subprocess, sys, uuid
a = sys.argv[1:]
items = json.loads(a[a.index("-p") + 1])
sid = a[a.index("--resume") + 1] if "--resume" in a else str(uuid.uuid4())
def out(x): print(json.dumps(x, ensure_ascii=False), flush=True)
out({"type": "system", "subtype": "init", "session_id": sid})
res = {"ran": [], "refused": [], "why": [], "answers": []}
if "--permission-prompt-tool" in a:
    tool = a[a.index("--permission-prompt-tool") + 1]
    server, name = tool.split("__")[1], tool.split("__")[2]
    cfg = json.loads(a[a.index("--mcp-config") + 1])["mcpServers"][server]
    p = subprocess.Popen([cfg["command"], *cfg["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    def rpc(i, method, params):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n"); p.stdin.flush()
        return json.loads(p.stdout.readline())
    rpc(1, "initialize", {"protocolVersion": "2025-06-18"})
    assert name in [t["name"] for t in rpc(2, "tools/list", {})["result"]["tools"]]
    for n, it in enumerate(items):
        t, inp = ("Bash", {"command": it}) if isinstance(it, str) else (it["tool"], it["input"])
        out({"type": "assistant", "session_id": sid, "message": {"content": [{"type": "tool_use", "name": t, "input": inp}]}})
        r = rpc(10 + n, "tools/call", {"name": name, "arguments": {"tool_name": t, "input": inp, "tool_use_id": f"t{n}"}})
        v = json.loads(r["result"]["content"][0]["text"])
        label = it if isinstance(it, str) else t
        if v.get("behavior") == "allow":
            res["ran"].append(label)
            if t == "AskUserQuestion":
                res["answers"].append(v["updatedInput"]["answers"])
        else:
            res["refused"].append(label); res["why"].append(v.get("message", ""))
    p.stdin.close(); p.wait(5)
else:
    res["refused"] = [it if isinstance(it, str) else it["tool"] for it in items]
out({"type": "result", "session_id": sid, "is_error": False, "total_cost_usd": 0, "result": json.dumps(res, ensure_ascii=False)})
'''


def question(text: str, labels: list[str], multi: bool = False, header: str = "") -> dict:
    return {"tool": "AskUserQuestion", "input": {"questions": [{
        "question": text, "header": header or text[:12], "multiSelect": multi,
        "options": [{"label": lab, "description": f"{lab} 的说明"} for lab in labels]}]}}


class FakeBridge:
    """The app side: records the chips Genie shows."""
    def __init__(self):
        self.calls: list[tuple] = []
        self.fired: list[tuple] = []

    def fire(self, method, **p):
        self.fired.append((method, p))

    async def call(self, method, timeout=None, **p):
        self.calls.append((method, p))
        return {}

    def chips_for(self, words: str) -> dict | None:
        return next((c for c in reversed(self.chips()) if words in c["prompt"]), None)

    def chips(self) -> list[dict]:
        return [p for m, p in self.calls if m == "ui.choices" and str(p.get("id", "")).startswith("cx.ask.")]


class FakeFront:
    def __init__(self):
        self.said: list[str] = []

    async def announce(self, text):
        self.said.append(text)


class FakeFeishu:
    """Just enough of feishu.bot() for this path: records question cards and replies."""
    def __init__(self):
        self.cards: list[dict] = []
        self.relayed: list[dict] = []
        self.answered: list[tuple] = []
        self.replies: list[tuple] = []
        self.away = False

    async def ask_card(self, src, question, options, ask_id, detail=""):
        self.cards.append({"to": src, "question": question, "options": options, "ask": ask_id, "detail": detail})
        return True

    async def relay_ask(self, question, options, ask_id, detail=""):
        if not self.away:
            return False
        self.relayed.append({"question": question, "options": options, "ask": ask_id})
        return True

    async def ask_answered(self, key, answer):
        self.answered.append((key, answer))

    async def relay(self, *a, **k):
        return False

    async def reply(self, to, text, *a, **k):
        self.replies.append((to, text))


def verdicts(r) -> dict:
    return json.loads((r.turns[-1].get("result") or "{}")) if r.turns else {}


def press(hub: Hub, chip: dict, label: str) -> bool:
    return hub.on_ui_action(chip["id"], next(i for i in chip["items"] if i["label"] == label))


async def main() -> None:
    fake = TMP / "claude"
    fake.write_text(FAKE_CLI)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    work = TMP / "proj"
    work.mkdir()
    settings.store().set({"claude.path": str(fake)})

    store = Store(TMP / "connectors.json")
    hub = Hub(store)
    sys.modules["genie_core.connectors.hub"]._hub = hub   # claude.py and the permit route reach this hub
    sys.modules["genie_core.connectors.store"]._store = store
    br, front, fb = FakeBridge(), FakeFront(), FakeFeishu()
    hub.attach(br, None, front)
    hub.server = Server(hub, "127.0.0.1", 0)
    await hub.server.start()
    port = hub.server.port
    ok(json.loads((TMP / "connect.json").read_text())["port"] == port, f"the connector port is up ({port}) and connect.json says where")
    feishu.bot = lambda: fb
    claude.attach(br, front)

    print("the CLI flags, per 权限 setting")
    settings.store().set({"claude.permission_mode": "ask", "claude.allowed_tools": "Bash(git status), Bash(npm test:*)",
                          "claude.disallowed_tools": "Bash(rm -rf /*)"})
    a = claude.permission_args("cc9")
    ok(a[:2] == ["--permission-mode", "acceptEdits"] and a[a.index("--permission-prompt-tool") + 1] == "mcp__genie_permit__ask",
       "每步问我: edits go through; anything else is asked through Genie")
    i = a.index("--allowedTools")
    ok(a[i + 1:i + 3] == ["Bash(git status)", "Bash(npm test:*)"], "…the allow list goes along, split outside parentheses")
    ok(a[a.index("--disallowedTools") + 1] == "Bash(rm -rf /*)", "…and so does the deny list")
    mcp = json.loads(a[a.index("--mcp-config") + 1])["mcpServers"]["genie_permit"]
    ok(mcp["args"][1:] == ["--run", "cc9", "--mode", "ask", "--support", str(TMP)], "the permit server knows its task, its 权限 and Genie's folder")
    ok((TMP / "permit.key").is_file() and oct((TMP / "permit.key").stat().st_mode & 0o777) == "0o600",
       "the permit key exists before Claude Code starts, 0600")
    settings.store().set({"claude.permission_mode": "acceptEdits", "claude.allowed_tools": "", "claude.disallowed_tools": ""})
    a = claude.permission_args("cc9")
    ok(a[:2] == ["--permission-mode", "acceptEdits"] and "--mode" in json.loads(a[a.index("--mcp-config") + 1])["mcpServers"]["genie_permit"]["args"],
       "能改文件: the bridge goes along (for Claude's own questions), told not to bother the user")
    settings.store().set({"claude.permission_mode": "bypassPermissions"})
    a = claude.permission_args("cc9")
    ok(a[:2] == ["--permission-mode", "bypassPermissions"] and "--permission-prompt-tool" in a, "全部放行: nothing is asked, but questions still reach the user")
    settings.store().set({"claude.permission_mode": "plan"})
    ok(claude.permission_args("cc9")[:2] == ["--permission-mode", "plan"], "只出方案: plan mode")
    settings.store().set({"claude.permission_mode": "auto"})
    a = claude.permission_args("cc9")
    ok(a[:2] == ["--permission-mode", "auto"] and "--permission-prompt-tool" in a, "自动判断: its classifier decides, the risky ones come to the user")
    settings.store().set({"claude.permission_mode": "default"})
    ok(claude.permission_args("cc9")[:2] == ["--permission-mode", "acceptEdits"], "an old 'default' setting reads as 每步问我")

    print("a command it isn't allowed to run comes to the user, under the orb")
    settings.store().set({"claude.permission_mode": "ask", "claude.model": "claude-sonnet-5-5"})
    r = claude.runs().start(json.dumps(["rm -rf build"]), str(work), title="清理")
    await until(lambda: br.chips(), what="the question reaches the Mac")
    chip = br.chips()[-1]
    ok("Claude Code「清理」" in chip["prompt"] and "rm -rf build" in chip["prompt"], "the chips say which task wants to run what")
    ok([x["label"] for x in chip["items"]] == ["允许", "本任务都允许", "不允许"], "…with 允许 / 本任务都允许 / 不允许")
    ok("rm -rf build" in r.waiting and r.public()["waiting"], "the task shows it is waiting for the user")
    ok(any(a.cid == "claude" for a in hub.pending_asks()) and "Claude Code" in (hub.context_text() or ""),
       "the brain sees the question too (so a spoken answer can be passed on)")
    ok(press(hub, chip, "不允许"), "pressing 不允许 is handled")
    await asyncio.wait_for(r.done.wait(), 10)
    v = verdicts(r)
    ok(v["refused"] == ["rm -rf build"] and not v["ran"] and "没有同意" in v["why"][0], "…and Claude Code is told no, and why")
    ok(not r.waiting, "the task isn't waiting any more")
    ok(("ui.choices_clear", {"id": chip["id"]}) in br.fired, "the chips go away once answered")

    print("本任务都允许 lets the same program through for the rest of the task")
    br.calls.clear()
    r = claude.runs().start(json.dumps(["npm run build", "npm run lint", "curl -s https://example.com"]), str(work), title="构建")
    await until(lambda: br.chips(), what="the first question")
    ok("npm run build" in br.chips()[-1]["prompt"], "the first npm command is asked")
    press(hub, br.chips()[-1], "本任务都允许")
    await until(lambda: len(br.chips()) >= 2, what="the curl question")
    ok("curl" in br.chips()[-1]["prompt"] and not any("npm run lint" in c["prompt"] for c in br.chips()),
       "the second npm command isn't asked; curl, a different program, is")
    press(hub, br.chips()[-1], "允许")
    await asyncio.wait_for(r.done.wait(), 10)
    ok(verdicts(r)["ran"] == ["npm run build", "npm run lint", "curl -s https://example.com"], "all three ran")
    r2 = claude.runs().start(json.dumps(["npm publish"]), str(work), title="另一个")
    await until(lambda: any("npm publish" in c["prompt"] for c in br.chips()), what="a new task asks again")
    ok(True, "…and 本任务都允许 doesn't carry over to another task")
    press(hub, br.chips()[-1], "不允许")
    await asyncio.wait_for(r2.done.wait(), 10)

    print("Claude Code's own questions become buttons")
    br.calls.clear()
    r = claude.runs().start(json.dumps([question("用哪个数据库？", ["SQLite", "Postgres", "MySQL"]),
                                        question("要哪些页面？", ["首页", "设置", "关于"], multi=True)]), str(work), title="建项目")
    await until(lambda: br.chips_for("用哪个数据库"), what="the first question")
    chip = br.chips_for("用哪个数据库")
    ok(chip["prompt"] == "Claude Code「建项目」问：用哪个数据库？", "the question says who asks")
    ok([x["label"] for x in chip["items"]] == ["SQLite", "Postgres", "MySQL", "回答…"], "its options are the buttons, plus 回答… for your own words")
    ok(r.waiting.startswith("问你"), "the task shows it is waiting for an answer")
    press(hub, chip, "Postgres")
    await until(lambda: br.chips_for("要哪些页面"), what="the second question")
    a2 = next(a for a in hub.pending_asks() if "要哪些页面" in a.question)
    hub.reply(a2.id, text="1，3")   # typed (or said) as numbers: a multi-select
    await asyncio.wait_for(r.done.wait(), 10)
    ok(verdicts(r)["answers"] == [{"用哪个数据库？": "Postgres"}, {"要哪些页面？": "首页, 关于"}],
       "the answers go back to Claude Code by label; 「1，3」 picks two")
    br.calls.clear()
    r = claude.runs().start(json.dumps([question("部署到哪？", ["测试", "正式"])]), str(work), title="部署问")
    await until(lambda: br.chips_for("部署到哪"), what="a question to answer in words")
    hub.reply(next(a for a in hub.pending_asks() if "部署到哪" in a.question).id, text="先别部署，等我看看")
    await asyncio.wait_for(r.done.wait(), 10)
    ok(verdicts(r)["answers"] == [{"部署到哪？": "先别部署，等我看看"}], "an answer in the user's own words goes back as it is")

    print("what each 权限 does when Claude Code would need asking")
    br.calls.clear()
    settings.store().set({"claude.permission_mode": "acceptEdits"})
    r = claude.runs().start(json.dumps(["docker compose up -d", question("端口用哪个？", ["3000", "8080"])]), str(work), title="不打扰")
    await until(lambda: br.chips_for("端口用哪个"), what="the question (the command was refused without asking)")
    ok(not br.chips_for("docker"), "能改文件: the command is refused without asking anyone…")
    press(hub, br.chips_for("端口用哪个"), "8080")
    await asyncio.wait_for(r.done.wait(), 10)
    v = verdicts(r)
    ok(v["refused"] == ["docker compose up -d"] and "能改文件" in v["why"][0] and v["answers"] == [{"端口用哪个？": "8080"}],
       "…told why, while its own question still reaches the user")
    settings.store().set({"claude.permission_mode": "plan"})
    r = claude.runs().start(json.dumps([{"tool": "ExitPlanMode", "input": {"plan": "1. 改 a.py"}}]), str(work), title="方案")
    await asyncio.wait_for(r.done.wait(), 10)
    v = verdicts(r)
    ok(v["refused"] == ["ExitPlanMode"] and "只要方案" in v["why"][0], "只出方案: it can't leave plan mode; it writes the plan up instead")
    settings.store().set({"claude.permission_mode": "ask"})

    print("a task started from Feishu asks there, with buttons")
    br.calls.clear()
    claude_start = claude.runs().start

    def start_from_feishu(*a, **k):   # what the Feishu path does: the run remembers where to report
        run = claude_start(*a, **k)
        run.reply_to = {"chat_id": "oc_p2p", "chat_type": "p2p", "message_id": "om_1"}
        return run
    r = start_from_feishu(json.dumps(["git push origin main"]), str(work), title="推送")
    await until(lambda: fb.cards, what="a Feishu card")
    c = fb.cards[-1]
    ok(c["to"]["chat_id"] == "oc_p2p" and "git push origin main" in c["question"], "the card goes to that chat and says what")
    ok("```" in c["detail"] and "git push origin main" in c["detail"], "…with the full command in a code block")
    ok([o["label"] for o in c["options"]] == ["允许", "本任务都允许", "不允许"] and c["options"][-1].get("danger"),
       "…and the same three buttons (不允许 in red)")
    ok(br.chips() and br.chips()[-1]["id"] == f"cx.ask.{c['ask']}", "the chips show on the Mac as well (either answers)")
    hub.reply(c["ask"], choice="once", by="feishu")   # what pressing 允许 on the card does (feishu/bot.py on_card_action)
    await asyncio.wait_for(r.done.wait(), 10)
    ok(verdicts(r)["ran"] == ["git push origin main"], "pressing 允许 on Feishu lets it run")
    await asyncio.sleep(0.05)
    ok((c["ask"], "允许") in fb.answered, "…and the card turns into 已选：允许")
    await until(lambda: fb.replies, what="the result goes back to Feishu")
    ok(fb.replies[-1][0]["chat_id"] == "oc_p2p" and "推送" in fb.replies[-1][1], "the result is reported to that chat")
    fb.cards.clear()
    r = start_from_feishu(json.dumps([question("先修哪个？", ["登录", "支付"])]), str(work), title="修 bug")
    await until(lambda: fb.cards, what="a question card on Feishu")
    c = fb.cards[-1]
    ok([o["label"] for o in c["options"]] == ["登录", "支付"] and "登录 的说明" in c["detail"], "Claude's question is a card there, options as buttons, with their notes")
    hub.reply(c["ask"], choice="2", by="feishu")
    await asyncio.wait_for(r.done.wait(), 10)
    ok(verdicts(r)["answers"] == [{"先修哪个？": "支付"}], "a button on Feishu answers it")

    print("away from the Mac, a question from a Mac task reaches Feishu too")
    br.calls.clear()
    fb.away = True
    r = claude.runs().start(json.dumps(["make deploy"]), str(work), title="部署")
    await until(lambda: fb.relayed, what="relayed to Feishu")
    ok("make deploy" in fb.relayed[-1]["question"], "the question is relayed with buttons")
    hub.reply(fb.relayed[-1]["ask"], choice="no", by="feishu")
    await asyncio.wait_for(r.done.wait(), 10)
    ok(verdicts(r)["refused"] == ["make deploy"], "不允许 on Feishu refuses it")
    fb.away = False

    print("a connector's question (e.g. a desktop Claude Code's genie_ask) reaches Feishu as a card")
    fb.relayed.clear()
    fb.away = True
    cx = store.create("Cursor", perms={"ask": True, "speak": False})
    status, body = await hub.receive(cx, {"type": "ask", "question": "要合并到 main 吗？", "options": ["合并", "先别"]})
    await until(lambda: fb.relayed, what="relayed")
    ok(status == 200 and "要合并到 main 吗" in fb.relayed[-1]["question"] and [o["label"] for o in fb.relayed[-1]["options"]] == ["合并", "先别"],
       "the question goes to Feishu with its options as buttons")
    ok(fb.relayed[-1]["ask"] == body["ask_id"], "…tied to the same question, so a button press answers it")
    fb.away = False

    print("nobody to ask: refused at once rather than hanging")
    hub.bridge = None
    r = claude.runs().start(json.dumps(["ls"]), str(work), title="没人")
    await asyncio.wait_for(r.done.wait(), 10)
    ok(verdicts(r)["refused"] == ["ls"], "with no Mac UI and no Feishu, the step is refused with a reason")
    hub.bridge = br

    print("the permit endpoint is Genie's own")
    for key, want in (("wrong", 403), ("", 403)):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/internal/permit", data=b'{"run":"cc1","tool":"Bash"}',
                                     method="POST", headers={"Content-Type": "application/json", "X-Genie-Permit": key})
        try:
            await asyncio.to_thread(urllib.request.urlopen, req, timeout=5)
            ok(False, "a wrong key is refused")
        except urllib.error.HTTPError as e:
            ok(e.code == want, f"{'a wrong' if key else 'no'} key is refused ({e.code})")

    print("the model setting reaches the CLI")
    seen = TMP / "argv.json"
    fake.write_text(FAKE_CLI.replace("items = json.loads", f"open({str(seen)!r}, 'w').write(json.dumps(a)); items = json.loads", 1))
    r = claude.runs().start(json.dumps([]), str(work), title="模型")
    await asyncio.wait_for(r.done.wait(), 10)
    argv = json.loads(seen.read_text())
    ok(argv[argv.index("--model") + 1] == "claude-sonnet-5-5", "claude.model → --model")

    if REAL:
        await real(hub, br, work)
    await hub.server.stop()
    print(f"\nclaude permit e2e: {len(PASSED)} checks passed")


async def real(hub: Hub, br: FakeBridge, work: Path) -> None:
    """The real CLI: a command its rules don't allow comes to Genie and runs once 允许 is pressed; its own
    AskUserQuestion comes as buttons and the pick goes back."""
    print("real Claude Code")
    settings.store().set({"claude.path": "", "claude.model": "haiku", "claude.permission_mode": "ask",
                          "claude.allowed_tools": "", "claude.disallowed_tools": ""})
    if claude.find_claude() is None:
        print("  (no claude CLI here; skipped)")
        return
    picks = {"可以吗": "允许", "颜色": "蓝"}

    async def answer_soon():   # the user, pressing buttons as they appear
        seen: set[str] = set()
        while True:
            for chip in br.chips():
                if chip["id"] in seen:
                    continue
                seen.add(chip["id"])
                label = next((v for k, v in picks.items() if k in chip["prompt"]), None)
                item = next((i for i in chip["items"] if i["label"] == label), None)
                print(f"    · {chip['prompt'][:70]}  → {label}")
                if item:
                    await asyncio.sleep(0.3)
                    hub.on_ui_action(chip["id"], item)
            await asyncio.sleep(0.1)
    presser = asyncio.create_task(answer_soon())
    try:
        br.calls.clear()
        marker = "genie-permit-" + str(int(asyncio.get_running_loop().time()))
        # (`echo … > file` inside the project is let through by acceptEdits itself; running python is not)
        cmd = f"python3 -c \"open('proof.txt','w').write('{marker}')\""
        r = claude.runs().start(f"用 Bash 原样运行这条命令：{cmd}  然后只回复 done。", str(work), title="真跑一条命令")
        await asyncio.wait_for(r.done.wait(), 240)
        asked = [c for c in br.chips() if "python3" in c["prompt"]]
        ok(bool(asked), "the real CLI asks Genie before running a command its rules don't allow")
        ok((work / "proof.txt").is_file() and marker in (work / "proof.txt").read_text(), f"…and runs it once 允许 is pressed ({r.status})")
        br.calls.clear()
        r = claude.runs().start("先用 AskUserQuestion 工具问我喜欢哪个颜色（选项：红、蓝），然后只回复我选的颜色，不要别的字。",
                                str(work), title="真问一个问题")
        await asyncio.wait_for(r.done.wait(), 240)
        q = [c for c in br.chips() if "颜色" in c["prompt"]]
        ok(bool(q) and {"红", "蓝"} <= {i["label"] for i in q[-1]["items"]}, "its AskUserQuestion arrives as buttons")
        res = (r.turns[-1].get("result") or "") if r.turns else ""
        ok("蓝" in res, f"…and the pick goes back to it: {res[:40]!r}")
    finally:
        presser.cancel()


REAL = "--real" in sys.argv

if __name__ == "__main__":
    asyncio.run(main())
