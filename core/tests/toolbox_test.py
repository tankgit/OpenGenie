"""Headless check of 工具与技能 (docs/07): custom tools, skills, the registry hooks, the brain's management tools,
the settings methods and the front's 用工具 path. Uses temporary directories; never touches the app or real settings.

    core/.venv/bin/python core/tests/toolbox_test.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core import settings, skills, toolbox  # noqa: E402
from genie_core.o5 import quick  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolError, build_registry  # noqa: E402

ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    if not cond:
        raise SystemExit(f"✗ {what}")
    ok += 1
    print(f"✓ {what}")


class Echo(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"path": self.path}).encode())

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"got": body}).encode())

    def log_message(self, *a):
        pass


class FakeBridge:
    def __init__(self):
        self.fired = []
        self.connected = SimpleNamespace(is_set=lambda: False)

    def fire(self, method, **kw):
        self.fired.append((method, kw))

    def on(self, *a):
        pass


async def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="og-toolbox-"))
    settings.use_dir(tmp, ROOT)
    box = toolbox.use_dir(tmp / "tools")
    sk = skills.use_dir(tmp / "skills", None)
    reg = build_registry()
    reg.dynamic, reg.disabled = box.brain_tools, box.disabled_builtins
    taken = box.taken_names(reg)

    # ---------------------------------------------------------------- skills
    s = sk.save("weekly-report", "写周报时用：按固定格式整理本周进展", "1. 先列完成的事\n2. 再列下周计划", "brain")
    check(s["name"] == "weekly-report" and s["scope"] == "brain" and s["enabled"], "skill saved")
    raw = (tmp / "skills/weekly-report/SKILL.md").read_text()
    meta, body = skills.parse(raw)
    check(meta["name"] == "weekly-report" and meta["metadata"]["scope"] == "brain" and "下周计划" in body, "SKILL.md round-trips (standard frontmatter)")
    sk.save_raw("---\nname: meeting-voice\ndescription: \"开会时：用户在开会就别插话\"\nmetadata:\n  scope: front\n---\n用户在开会时保持安静，除非被叫名字。\n")
    check([x["name"] for x in sk.enabled("front")] == ["meeting-voice"], "pasted SKILL.md becomes a front skill")
    check("weekly-report" in settings.brain_prompt() and "skill_read" in settings.brain_prompt(), "brain prompt lists brain skills by name")
    check("用户在开会时保持安静" in settings.front_prompt(), "front prompt carries the front skill's text")
    sk.set_enabled("meeting-voice", False)
    check("用户在开会时保持安静" not in settings.front_prompt(), "a switched-off skill leaves the front prompt")
    sk.save("weekly-digest", "写周报时用：按固定格式整理本周进展", "改过的正文", "both", original="weekly-report")
    check(sk.get("weekly-digest")["body"] == "改过的正文" and sk.get("weekly-report") is None, "skill renamed and edited")
    try:
        sk.save("Bad Name", "x", "y")
        check(False, "bad skill name rejected")
    except skills.SkillError:
        check(True, "bad skill name rejected")

    # ---------------------------------------------------------------- custom tools: python / shell / http
    py = box.save({"name": "word_count", "description": "数一段文字有多少个字", "kind": "python",
                   "params": {"text": {"type": "string"}}, "code": "def run(args):\n    print('counting')\n    return {'n': len(args['text'])}\n"},
                  taken=taken)
    check(py["params"]["type"] == "object" and py["scopes"] == ["brain"], "bare properties become a JSON Schema")
    out = await box.run(py, {"text": "你好世界"})
    check(out.get("result") == {"n": 4} and out.get("output") == "counting", "python tool runs isolated and returns its result")
    sh = box.save({"name": "say_hi", "description": "打个招呼（测试 shell）", "kind": "shell", "scopes": "both",
                   "params": {"name": {"type": "string"}}, "command": "echo hi {{name}}; echo $GENIE_ARG_NAME"}, taken=taken)
    out = await box.run(sh, {"name": "a b; rm -rf /"})
    check(out["output"].splitlines() == ["hi a b; rm -rf /", "a b; rm -rf /"], "shell tool quotes template values")
    srv = HTTPServer(("127.0.0.1", 0), Echo)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    hg = box.save({"name": "lookup", "description": "查东西（测试 http）", "kind": "http", "url": f"http://127.0.0.1:{port}/q?x={{{{q}}}}",
                   "params": {"q": {"type": "string"}}}, taken=taken)
    out = await box.run(hg, {"q": "北京 天气"})
    check(out["status"] == 200 and out["body"]["path"].startswith("/q?x=%E5%8C%97"), "http GET url-encodes params")
    hp = box.save({"name": "post_it", "description": "发东西（测试 http POST）", "kind": "http", "method": "POST",
                   "url": f"http://127.0.0.1:{port}/p", "params": {"v": {"type": "integer"}}}, taken=taken)
    out = await box.run(hp, {"v": 3})
    check(out["body"] == {"got": {"v": 3}}, "http POST sends the args as JSON")
    srv.shutdown()
    try:
        box.save({"name": "see_windows", "description": "撞名了", "kind": "shell", "command": "true"}, taken=taken)
        check(False, "a custom tool can't take a built-in name")
    except toolbox.ToolboxError:
        check(True, "a custom tool can't take a built-in name")
    try:
        box.save({"name": "broken", "description": "语法错误", "kind": "python", "code": "def run(:\n"}, taken=taken)
        check(False, "python syntax errors are caught on save")
    except toolbox.ToolboxError as e:
        check("语法错误" in str(e), "python syntax errors are caught on save")

    # ---------------------------------------------------------------- registry
    names = {d["name"] for d in reg.definitions()}
    check({"word_count", "say_hi", "lookup", "tool_create", "skill_read"} <= names, "brain sees custom + management tools")
    box.set_enabled("act_type", False, builtin_names={t.name for t in reg})
    check("act_type" not in {d["name"] for d in reg.definitions()} and reg.get("act_type") is None, "a switched-off built-in disappears")
    try:
        box.set_enabled("finish", False, builtin_names={t.name for t in reg})
        check(False, "protected tools can't be switched off")
    except toolbox.ToolboxError:
        check(True, "protected tools can't be switched off")
    box.set_enabled("act_type", True, builtin_names={t.name for t in reg})
    cat = {e["name"]: e for e in box.catalog(reg)}
    check(cat["delegate_task"]["scopes"] == ["front"] and cat["remember"]["scopes"] == ["brain", "front"]
          and cat["see_ocr"]["scopes"] == ["brain"] and cat["say_hi"]["scopes"] == ["brain", "front"], "catalog tags front / brain / both")
    check(cat["see_ocr"]["category"] == "看" and cat["tool_create"]["category"] == "工具管理" and cat["word_count"]["source"] == "custom",
          "catalog has categories and sources")

    # ---------------------------------------------------------------- the brain's management tools
    task = Task(id="t1", text="test")
    conductor = SimpleNamespace(brain=SimpleNamespace(registry=reg))
    ctx = SimpleNamespace(bridge=FakeBridge(), task=task, conductor=conductor)
    create = reg.get("tool_create").handler
    spec = {"name": "add_two", "description": "两个数相加", "kind": "python",
            "params": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}, "required": ["a", "b"]},
            "code": "def run(args):\n    return args['a'] + args['b']\n"}
    try:
        await create(ctx, spec)
        check(False, "creating a code tool needs the user's OK")
    except ToolError as e:
        check(e.code == "needs_confirmation", "creating a code tool needs the user's OK")
    task.l2_grants = 1
    r = await create(ctx, spec)
    check(r["ok"] and task.l2_grants == 0, "with the OK, tool_create saves it")
    tool = reg.get("add_two")
    check(tool is not None and (await tool.handler(ctx, {"a": 2, "b": 3})) == {"result": 5}, "the new tool is callable right away")
    upd = reg.get("tool_update").handler
    r = await upd(ctx, {"name": "add_two", "changes": {"description": "两个数相加（改过）"}})
    check(r["ok"] and box.custom_get("add_two")["description"].endswith("（改过）"), "tool_update changes the description without a new OK")
    try:
        await upd(ctx, {"name": "see_ocr", "changes": {"description": "x"}})
        check(False, "built-ins can only be switched on/off")
    except ToolError:
        check(True, "built-ins can only be switched on/off")
    dele = reg.get("tool_delete").handler
    try:
        await dele(ctx, {"name": "add_two"})
        check(False, "deleting needs the user's OK")
    except ToolError as e:
        check(e.code == "needs_confirmation", "deleting needs the user's OK")
    task.l2_grants = 1
    await dele(ctx, {"name": "add_two"})
    check(box.custom_get("add_two") is None and reg.get("add_two") is None, "tool_delete removes it")
    sc = reg.get("skill_create").handler
    await sc(ctx, {"name": "inbox-zero", "description": "整理收件箱时用", "body": "先归档通知类邮件。"})
    rd = await reg.get("skill_read").handler(ctx, {"name": "inbox-zero"})
    check("先归档通知类邮件" in rd and sk.get("inbox-zero")["author"] == "genie", "skill_create / skill_read")
    lst = await reg.get("tool_list").handler(ctx, {"scope": "front"})
    check("delegate_task" in lst and "say_hi" in lst and "see_ocr" not in lst, "tool_list filters by scope")

    # ---------------------------------------------------------------- front: 用工具
    r = await quick.handle_tool("用工具：say_hi 小明")
    check(r is not None and r.status == "done" and "hi 小明" in r.facts, "front runs a front-scoped tool via delegate_task")
    r = await quick.handle_tool("用工具：word_count 你好")
    check(r is not None and r.status == "failed", "front can't run a brain-only tool")
    check("用工具：say_hi" in settings.front_prompt(), "front prompt tells the front how to call its tools")

    # ---------------------------------------------------------------- settings methods
    from genie_core.rpc import RPCError, SettingsRPC
    rpc = SettingsRPC(FakeBridge(), SimpleNamespace(has_llm=True, model="m", llm_base_url="u", reload=lambda: None, max_steps=30),
                      SimpleNamespace(brain=SimpleNamespace(registry=reg)), None)
    rpc.toolbox.attach()
    lst = await rpc.dispatch("tools.list", {})
    check(len(lst["tools"]) > 40 and "看" in lst["categories"], "tools.list returns the catalog")
    r = await rpc.dispatch("tools.test", {"tool": {"name": "tmp_x", "description": "试运行", "kind": "python", "code": "result = 42"}, "args": {}})
    check(r == {"ok": True, "result": {"result": 42}}, "tools.test runs an unsaved tool")
    await rpc.dispatch("tools.save", {"tool": {**box.custom_get("say_hi"), "description": "打招呼（改）"}, "original": "say_hi"})
    check(box.custom_get("say_hi")["description"] == "打招呼（改）", "tools.save edits a custom tool")
    try:
        await rpc.dispatch("tools.delete", {"name": "see_ocr"})
        check(False, "tools.delete refuses built-ins")
    except RPCError:
        check(True, "tools.delete refuses built-ins")
    sl = await rpc.dispatch("skills.list", {})
    check({x["name"] for x in sl["skills"]} == {"weekly-digest", "meeting-voice", "inbox-zero"}, "skills.list")
    await rpc.dispatch("skills.delete", {"name": "inbox-zero"})
    check(sk.get("inbox-zero") is None and (tmp / "skills/.trash").is_dir(), "skills.delete moves it to the trash")
    check(rpc.toolbox.status()["rev"] > 0, "changes bump the toolbox revision")
    print(f"\nall {ok} checks passed ({tmp})")


asyncio.run(main())
