"""Coordination tools: report progress, ask the user, finish (04 §7.5)."""
from __future__ import annotations

import asyncio
import re

from ..tasks import Result
from .registry import Registry, ToolContext, ToolError

SHELL_WINDOW = 300   # 放行 5 分钟

YES = re.compile(r"(好|可以|行|确认|确定|同意|发吧|发送|是的|对|没问题|继续|嗯|\bok\b|okay|\byes\b|\bgo\b|sure)", re.I)
WINDOW = re.compile(r"(放行|都放行|全部放行|全放行|都允许|5\s*分钟内都|这几分钟都|别再问|不用再问|allow all)", re.I)
NO = re.compile(r"(不要|不用|别|取消|算了|拒绝|^不|^否|\bno\b|cancel|stop)", re.I)


def interpret(answer, options: list[str]) -> dict:
    """Normalise a card action or typed reply into {answer, confirmed, choice}."""
    if isinstance(answer, dict):  # from a card button
        if answer.get("window"):
            return {"answer": "放行 5 分钟", "confirmed": True, "window": True}
        if "confirm" in answer:
            return {"answer": "确认" if answer["confirm"] else "取消", "confirmed": bool(answer["confirm"])}
        if "choice" in answer:
            return {"answer": str(answer["choice"]), "choice": answer["choice"], "index": answer.get("index"), "confirmed": True}
        if answer.get("say"):
            answer = answer["say"]
        else:
            return {"answer": str(answer)}
    text = str(answer).strip()
    out: dict = {"answer": text}
    if WINDOW.search(text):
        out.update(confirmed=True, window=True)
        return out
    m = re.search(r"第?\s*([1-9])\s*(个|项|号)?", text)
    if options:
        if m and int(m.group(1)) <= len(options):
            i = int(m.group(1))
            out.update(choice=options[i - 1], index=i, confirmed=True)
            return out
        for i, o in enumerate(options, 1):
            if o and o in text:
                out.update(choice=o, index=i, confirmed=True)
                return out
    if NO.search(text):
        out["confirmed"] = False
    elif YES.search(text):
        out["confirmed"] = True
    return out


def register(reg: Registry) -> None:
    @reg.tool("report", "报告关键进度（≤15 字），会显示在任务卡上。任务超过 5 秒才需要，别每步都报。",
              {"text": {"type": "string"}}, ["text"], lane="free", kind="coord")
    async def report(ctx: ToolContext, a: dict):
        await ctx.conductor.report(ctx.task, a["text"])
        return {"ok": True}

    @reg.tool("ask_user", "向用户提问并等待回答。L2 操作前必须用它确认（risk='L2'，preview 写清楚将发生什么：收件人、正文、文件列表…）。"
              "有选项时给 options（用户可以说“第二个”）。返回 {answer, confirmed?, choice?}。",
              {"question": {"type": "string", "description": "一句口语化的问题，会被说出来"},
               "options": {"type": "array", "items": {"type": "string"}},
               "risk": {"type": "string", "enum": ["L1", "L2"]},
               "preview": {"type": "string", "description": "确认卡里展示的详情"},
               "summary": {"type": "string", "description": "确认卡的标题句，如“把回复发给 张三”"}},
              ["question"], kind="coord")
    async def ask_user(ctx: ToolContext, a: dict):
        options = [str(o) for o in (a.get("options") or [])][:6]
        fut = ctx.task.begin_question()
        ctx.task.question_options = options
        await ctx.conductor.show_question(ctx.task, a["question"], options, a.get("risk"), a.get("preview"), a.get("summary"),
                                          window=ctx.task.shell_ask and a.get("risk") == "L2" and not options)
        try:
            # from Feishu the user answers on the phone: give them longer
            raw = await asyncio.wait_for(fut, timeout=900 if ctx.task.origin == "feishu" else 180)
        except asyncio.TimeoutError:
            await ctx.conductor.close_question(ctx.task)
            raise ToolError("timeout", f"用户 {15 if ctx.task.origin == 'feishu' else 3} 分钟没有回答，按取消处理。")
        await ctx.conductor.close_question(ctx.task)
        ans = interpret(raw, options)
        shell_q, ctx.task.shell_ask = ctx.task.shell_ask, False
        if ans.get("window") and shell_q:
            from . import shell
            shell.grant_window(SHELL_WINDOW)
            ans["note"] = "用户放行了 5 分钟：这段时间里的终端命令直接执行，不用再问。"
            ctx.conductor.bridge.fire("show.emote", name="nod")
        if a.get("risk") == "L2" and ans.get("confirmed"):
            ctx.task.l2_grants += 1
        if ans.get("confirmed") and (a.get("risk") == "L2" or not options):
            ctx.task.acts_confirmed = True     # a yes to "shall I do it like this?" (behavior.confirm_all)
        return ans

    @reg.tool("finish", "结束任务。say 是给用户说的一句口语（≤30 字，先说结论；有卡片就带上位置，如“放在右边了”）。"
              "任务来自飞书时，reply 写发回飞书的完整回答（可以用 Markdown）。",
              {"status": {"type": "string", "enum": ["done", "failed", "cancelled"]},
               "say": {"type": "string"}, "facts": {"type": "string", "description": "被追问时可能用到的关键事实（≤60 字）"},
               "reply": {"type": "string", "description": "只在任务来自飞书时用：发回飞书的完整回答（Markdown，≤1500 字）"}},
              ["status", "say"], kind="coord")
    async def finish(ctx: ToolContext, a: dict):
        ctx.task.result = Result(status=a.get("status", "done"), say=a.get("say", ""), facts=a.get("facts", ""),
                                 reply=str(a.get("reply") or ""))
        return {"ok": True}
