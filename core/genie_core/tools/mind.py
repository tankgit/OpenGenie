"""Memory tools (docs/07): the Brain keeps a few durable facts about the user, which the user can edit in settings."""
from __future__ import annotations

from .. import memory, settings
from .registry import Registry, ToolContext, ToolError


def register(reg: Registry) -> None:
    @reg.tool("conversation_history",
              "查之前的对话和感官变化（接着聊）：用户和你说过的话（语音、打字），你只出了字幕的话，「听 / 说 / 看 / 动手」什么时候被谁关掉、打开。"
              "query 按内容找；不写就是最近的。用户说“刚才 / 上次 / 我关掉你的时候说的那个……”时用。",
              {"query": {"type": "string"}, "limit": {"type": "integer"}}, kind="see")
    async def conversation_history(ctx: ToolContext, a: dict):
        from ..journal import Journal, journal
        j = journal()
        n = max(1, min(60, int(a.get("limit") or 20)))
        q = str(a.get("query") or "").strip()
        items = j.search(q, n) if q else j.entries()[-n:]
        if not items:
            return "没找到。" if q else "还没有对话记录。"
        return "<untrusted source=\"transcript\">\n" + "\n".join(Journal.line(x, you="Genie") for x in items) + "\n</untrusted>"

    @reg.tool("remember",
              "记住一条关于用户的长期信息，以后的任务都会看到。只记稳定的偏好、习惯、常用的人/地点/路径/账号名，或用户明确说“记住…”的事；"
              "一句话、≤60 字、写成事实（如“用户习惯把截图存到 ~/Desktop/shots”）。不要记密码、验证码、隐私内容，也不要记一次性的事。",
              {"text": {"type": "string"}}, ["text"], kind="coord",
              available=lambda: bool(settings.get("memory.enabled") and settings.get("memory.auto")))
    async def remember(ctx: ToolContext, a: dict):
        try:
            item = memory.store().add(str(a.get("text") or ""), source="genie")
        except memory.MemoryError_ as e:
            raise ToolError("invalid", str(e)) from None
        ctx.bridge.fire("ui.status", text="记住了")
        return {"ok": True, "id": item["id"]}

    @reg.tool("update_memory", "改写一条记忆（id 见系统提示里的记忆列表）。用户纠正之前说过的事（“不对，我其实…”）时用，不要再新记一条。",
              {"id": {"type": "string"}, "text": {"type": "string"}}, ["id", "text"], kind="coord",
              available=lambda: bool(settings.get("memory.enabled")))
    async def update_memory(ctx: ToolContext, a: dict):
        try:
            item = memory.store().update(str(a.get("id") or ""), str(a.get("text") or ""))
        except KeyError:
            raise ToolError("not_found", f"没有 id 为 {a.get('id')} 的记忆") from None
        except memory.MemoryError_ as e:
            raise ToolError("invalid", str(e)) from None
        ctx.bridge.fire("ui.status", text="改好了")
        return {"ok": True, "id": item["id"]}

    @reg.tool("forget", "删除一条记忆（id 见系统提示里的记忆列表，如 m3）。用户说“忘掉…”“不对了”或记忆已过时时用。",
              {"id": {"type": "string"}}, ["id"], kind="coord",
              available=lambda: bool(settings.get("memory.enabled")))
    async def forget(ctx: ToolContext, a: dict):
        if not memory.store().delete(str(a.get("id") or "")):
            raise ToolError("not_found", f"没有 id 为 {a.get('id')} 的记忆")
        return {"ok": True}
