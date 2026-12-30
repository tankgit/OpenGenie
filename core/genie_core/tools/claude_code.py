"""Claude Code tools (docs/09): hand work to Claude Code, follow up, and report what the desktop sessions have been doing."""
from __future__ import annotations

import os
import time
from pathlib import Path

from .. import claude, feishu, settings
from .registry import Registry, ToolContext, ToolError

STATE_WORD = {"working": "正在做", "open": "开着、空闲", "closed": "已关闭"}


def _on() -> bool:
    return bool(settings.get("claude.enabled"))


def _reading() -> bool:
    return bool(settings.get("claude.read_sessions"))


def _ago(t: float) -> str:
    d = time.time() - t
    return "刚刚" if d < 90 else f"{int(d // 60)} 分钟前" if d < 3600 else f"{int(d // 3600)} 小时前" if d < 86400 else time.strftime("%m-%d %H:%M", time.localtime(t))


def _folder(ctx: ToolContext, where: str | None) -> str:
    """Where Claude should work: a path, a folder name the user said (matched against known projects), the default
    setting, or the folder of the desktop session used most recently."""
    w = (where or "").strip()
    if w:
        p = Path(os.path.expanduser(w))
        if p.is_dir():
            return str(p)
        known = []
        for s in claude.sessions(200):
            if s["cwd"] and s["cwd"] not in known:
                known.append(s["cwd"])
        for test in (lambda c: Path(c).name.lower() == w.lower(), lambda c: w.lower() in Path(c).name.lower(), lambda c: w.lower() in c.lower()):
            hit = next((c for c in known if test(c) and os.path.isdir(c)), None)
            if hit:
                return hit
        raise ToolError("not_found", f"找不到叫「{w}」的项目文件夹。最近用过的：" + "、".join(Path(c).name for c in known[:8]))
    d = str(settings.get("claude.default_dir") or "").strip()
    if d and os.path.isdir(os.path.expanduser(d)):
        return os.path.expanduser(d)
    recent = next((s["cwd"] for s in claude.sessions(20) if s["cwd"] and os.path.isdir(s["cwd"])), None)
    if recent:
        return recent
    raise ToolError("invalid", "不知道该在哪个项目里做：说一下文件夹（比如 openGenie），或在 设置 › Claude Code 里设默认项目")


def _report(r: claude.Run, finished: bool) -> dict:
    d = r.public()
    if not finished:
        d["note"] = (f"Claude Code 还在做（{len(r.steps)} 步了，最近：{'、'.join(r.steps[-3:]) or '刚开始'}）。"
                     f"告诉用户已经交给它了、做完会说；之后用 claude_task_status(id=\"{r.id}\") 看结果。")
    elif r.status == "done":
        d["note"] = "做完了：把 result 里的结论用一两句话告诉用户；内容多就做一张卡片。"
    else:
        d["note"] = f"没做成：{d['error']}。如实告诉用户。"
    return d


def register(reg: Registry) -> None:
    @reg.tool("claude_task",
              "把一件事交给 Claude Code（写代码、改项目、跑测试、查资料、整理文件……）。Genie 会在指定的项目文件夹里开一个 Claude Code 会话，"
              "把 task 交给它，在后台做。task 要写清楚：用户要什么、相关背景（用户说过的话、文件名、报错原文），Claude 看不到你们的对话。"
              "where 是项目文件夹（路径或名字，如 openGenie；不写就用最近在用的项目）。"
              "about 可以写一个桌面版会话的名字，Genie 会先读那个会话最近的进展，一起交过去（接着那件事做）。"
              "wait_s：最多等几秒拿结果（默认 45，大事给 0 让它在后台做）。做完后用 claude_task_status 取结果。",
              {"task": {"type": "string"}, "where": {"type": "string"}, "about": {"type": "string"},
               "title": {"type": "string", "description": "一句话标题（≤20 字），显示在卡片和列表上"},
               "wait_s": {"type": "integer"}},
              ["task"], kind="coord", available=_on)
    async def claude_task(ctx: ToolContext, a: dict):
        task = str(a.get("task") or "").strip()
        if not task:
            raise ToolError("invalid", "task 不能为空")
        cwd = _folder(ctx, a.get("where"))
        prompt = task
        if a.get("about"):
            s = claude.find_session(str(a["about"]))
            if s is None:
                raise ToolError("not_found", f"没有叫「{a['about']}」的桌面版会话")
            if s["cwd"] and not a.get("where"):
                cwd = s["cwd"]
            try:
                hist = claude.read(s["session"], s["cwd"], turns=4, chars=5000)
            except claude.ClaudeError as e:
                raise ToolError("not_found", str(e)) from None
            lines = [f"用户：{x['user'][:400]}\nClaude：{x['assistant'][:1500]}" for x in hist["exchanges"]]
            prompt = (f"{task}\n\n——背景：这是接着桌面版会话「{s['title']}」（{s['session']}）的事，那里最近的进展如下（摘录）——\n"
                      + "\n\n".join(lines)
                      + (f"\n\n那个会话改过的文件：{', '.join(hist['files_changed'][-10:])}" if hist["files_changed"] else ""))
        try:
            r = claude.runs().start(prompt, cwd, title=str(a.get("title") or ""))
        except claude.ClaudeError as e:
            raise ToolError("invalid", str(e)) from None
        r.reply_to = feishu.bot().reply_target(ctx.task)   # from Feishu: the result goes back there (docs/10)
        ctx.bridge.fire("ui.status", text=f"交给 Claude Code：{r.title}")
        ctx.bridge.fire("show.emote", name="nod")
        finished = await claude.runs().wait(r, float(a.get("wait_s") if a.get("wait_s") is not None else 45))
        return _report(r, finished)

    @reg.tool("claude_task_status", "看 Genie 交给 Claude Code 的任务：做到哪了、结果是什么。不给 id 就列出最近的几个。",
              {"id": {"type": "string", "description": "claude_task 返回的 id，如 cc1"}, "wait_s": {"type": "integer"}},
              kind="see", available=_on)
    async def claude_task_status(ctx: ToolContext, a: dict):
        rs = claude.runs()
        if not a.get("id"):
            items = rs.list()
            return {"tasks": [{k: x[k] for k in ("id", "title", "folder", "status", "turns", "result", "error")} for x in items[:8]]} if items \
                else "还没有交给 Claude Code 的任务。"
        r = rs.get(str(a["id"]))
        if r is None:
            raise ToolError("not_found", f"没有这个任务：{a['id']}")
        finished = r.status not in ("starting", "running") or await rs.wait(r, float(a.get("wait_s") or 0))
        return _report(r, finished)

    @reg.tool("claude_task_reply", "在 Genie 交给 Claude Code 的那个会话里接着说（它记得之前的上下文）：追加要求、回答它的问题、让它改一改。",
              {"id": {"type": "string"}, "text": {"type": "string"}, "wait_s": {"type": "integer"}},
              ["text"], kind="coord", available=_on)
    async def claude_task_reply(ctx: ToolContext, a: dict):
        rs = claude.runs()
        rid = str(a.get("id") or "") or (rs.latest().id if rs.latest() else "")
        try:
            r = rs.follow_up(rid, str(a.get("text") or "").strip())
        except claude.ClaudeError as e:
            raise ToolError("invalid", str(e)) from None
        ctx.bridge.fire("ui.status", text=f"接着跟 Claude Code 说：{r.title}")
        finished = await rs.wait(r, float(a.get("wait_s") if a.get("wait_s") is not None else 45))
        return _report(r, finished)

    @reg.tool("claude_task_stop", "停掉 Genie 交给 Claude Code 的一个任务。", {"id": {"type": "string"}}, ["id"], kind="coord", available=_on)
    async def claude_task_stop(ctx: ToolContext, a: dict):
        try:
            r = await claude.runs().stop(str(a.get("id") or ""))
        except claude.ClaudeError as e:
            raise ToolError("not_found", str(e)) from None
        return f"停掉了「{r.title}」"

    @reg.tool("claude_sessions", "列出 Claude 桌面版（Code）的会话：标题、项目、正在做 / 空闲 / 已关闭、最后活动时间、每个最后说了什么。"
              "用户问“Claude 那边都在做什么 / 今天做了什么 / 哪个还在跑”时先用它，再按需用 claude_session_read 看细节。"
              "today=true 只看今天有活动的；query 按标题或项目过滤。",
              {"today": {"type": "boolean"}, "query": {"type": "string"}, "limit": {"type": "integer"}},
              kind="see", available=_reading)
    async def claude_sessions(ctx: ToolContext, a: dict):
        ss = claude.sessions(min(int(a.get("limit") or 12), 30), since=claude.today_start() if a.get("today") else 0,
                             query=str(a.get("query") or ""))
        if not ss:
            return "没有找到符合的 Claude Code 会话。"
        lines = []
        for s in ss:
            last = ""
            try:
                ex = claude.read(s["session"], s["cwd"], turns=1, chars=240)["exchanges"]
                if ex:
                    last = ex[-1]["assistant"].replace("\n", " ")[:160]
            except claude.ClaudeError:
                pass
            lines.append(f"- 「{s['title'] or '未命名'}」 · {s['folder']} · {STATE_WORD[s['state']]} · {_ago(s['last'])}"
                         + (f"\n  最后：<untrusted source=\"claude-session\">{last}</untrusted>" if last else ""))
        return f"共 {len(ss)} 个会话（新的在前）：\n" + "\n".join(lines)

    @reg.tool("claude_session_read", "读一个 Claude 桌面版会话最近的对话：用户说了什么、Claude 做了什么（用了哪些工具、改了哪些文件）、最后的结论。"
              "session 写会话标题（或其中几个字）或编号。用来汇报进展、回答“那边做到哪了”。",
              {"session": {"type": "string"}, "turns": {"type": "integer", "description": "看最近几轮，默认 4"}},
              ["session"], kind="see", available=_reading)
    async def claude_session_read(ctx: ToolContext, a: dict):
        s = claude.find_session(str(a.get("session") or ""))
        if s is None:
            raise ToolError("not_found", f"没有叫「{a.get('session')}」的会话；先用 claude_sessions 看看有哪些")
        try:
            r = claude.read(s["session"], s["cwd"], turns=min(int(a.get("turns") or 4), 10), chars=8000)
        except claude.ClaudeError as e:
            raise ToolError("not_found", str(e)) from None
        parts = [f"会话「{s['title']}」 · {s['cwd']} · {STATE_WORD[s['state']]} · 最后活动 {_ago(s['last'])}"]
        for x in r["exchanges"]:
            tools = f"\n  用了：{'；'.join(x['tools'][:12])}" if x["tools"] else ""
            parts.append(f"· 用户：<untrusted source=\"claude-session\">{x['user'][:500]}</untrusted>{tools}\n"
                         f"  Claude：<untrusted source=\"claude-session\">{x['assistant']}</untrusted>")
        if r["files_changed"]:
            parts.append("改过的文件：" + "、".join(Path(f).name for f in r["files_changed"][-15:]))
        return "\n".join(parts)
