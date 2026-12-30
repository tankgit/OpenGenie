"""Connector tools (docs/08): the brain talks back to the other AIs and services connected to Genie."""
from __future__ import annotations

from .. import settings
from ..connectors import ConnectorError, hub, store
from .registry import Registry, ToolContext, ToolError


def _available() -> bool:
    return bool(settings.get("connectors.enabled")) and bool(store().all())


def _who(name: str) -> dict:
    c = store().find(str(name or ""))
    if c is None:
        names = "、".join(x["name"] for x in store().all()) or "（还没有连接器）"
        raise ToolError("not_found", f"没有叫「{name}」的连接器；现有：{names}")
    if not c.get("enabled", True):
        raise ToolError("disabled", f"「{c['name']}」在设置里被停用了")
    return c


def register(reg: Registry) -> None:
    @reg.tool("connector_list", "列出连接到 Genie 的 AI / 服务：是否在线、它们声明的动作（action 触发器）、待用户回答的问题。",
              {}, [], kind="coord", available=_available)
    async def connector_list(ctx: ToolContext, a: dict):
        h = hub()
        out = []
        for c in store().all():
            out.append({"id": c["id"], "name": c["name"], "online": h.online(c), "enabled": c.get("enabled", True),
                        "actions": [{"name": t["name"], "description": t["description"], "params": t.get("params")}
                                    for t in c["triggers"] if t["kind"] == "action" and t.get("enabled", True)]})
        asks = [{"ask_id": x.id, "from": (store().get(x.cid) or {}).get("name"), "question": x.question,
                 "options": x.options} for x in h.pending_asks()]
        return {"connectors": out, "pending_asks": asks}

    @reg.tool("connector_send", "把用户的话转告给某个连接器（脚本、CI 等别的程序），如“告诉 CI 重新跑一下”。"
              "to 写连接器名字；text 写要转告的话（写完整）。返回 delivered 告诉你对方有没有收到。"
              "要 Claude Code 做事不用这个，用 claude_task。",
              {"to": {"type": "string"}, "text": {"type": "string"}, "data": {"type": "object", "description": "可选的结构化数据"},
               "wait_s": {"type": "integer"}},
              ["to", "text"], kind="coord", available=_available)
    async def connector_send(ctx: ToolContext, a: dict):
        import asyncio
        import time as _time
        h = hub()
        c = _who(a.get("to"))
        text = str(a.get("text") or "").strip()
        if not text:
            raise ToolError("invalid", "text 不能为空")
        how = h.reach(c["id"])
        msg = h.send(c["id"], text, a.get("data"))
        deadline = _time.time() + max(0, min(int(a.get("wait_s") or 5), 30))
        while _time.time() < deadline and how == "live":
            d = h.delivery(c["id"], msg["id"])
            if d and d.get("delivered"):
                break
            await asyncio.sleep(0.25)
        d = h.delivery(c["id"], msg["id"]) or {}
        notes = {"live": "已经推送过去了。", "callback": "已经发到它的回调地址。",
                 "queued": f"{c['name']} 现在没有在听：消息排着队，它下次来取时才会看到。"
                           "如果是要 Claude Code 做事，改用 claude_task（Genie 自己开会话交给它）。"}
        return {"ok": True, "to": c["name"], "delivered": bool(d.get("delivered")) or how in ("live", "callback"),
                "how": how, "note": notes[how]}

    @reg.tool("connector_reply", "把用户对某个连接器问题的回答传回去（问题见上下文“等用户回答的问题”）。"
              "ask_id 不写时回答唯一的那个待回答问题；choice 写选项 id（用户选了某个选项时），text 写自由回答。",
              {"ask_id": {"type": "string"}, "choice": {"type": "string"}, "text": {"type": "string"}},
              [], kind="coord", available=_available)
    async def connector_reply(ctx: ToolContext, a: dict):
        h = hub()
        ask_id = a.get("ask_id")
        if not ask_id:
            pending = h.pending_asks()
            if len(pending) != 1:
                raise ToolError("ambiguous", f"有 {len(pending)} 个待回答的问题，请给 ask_id")
            ask_id = pending[0].id
        r = h.reply(str(ask_id), choice=a.get("choice"), text=a.get("text"))
        if r is None:
            raise ToolError("not_found", "这个问题已经回答过或过期了")
        return {"ok": True, **r}

    @reg.tool("connector_invoke", "调用某个连接器声明的动作（action 触发器），并等它回结果。用户说“让 X 去做 Y”且 X 声明了对应动作时用；"
              "没有对应动作就用 connector_send 转告。",
              {"to": {"type": "string"}, "trigger": {"type": "string"}, "args": {"type": "object"},
               "wait_s": {"type": "integer", "description": "最多等几秒，默认 60"}},
              ["to", "trigger"], kind="coord", available=_available)
    async def connector_invoke(ctx: ToolContext, a: dict):
        c = _who(a.get("to"))
        ctx.bridge.fire("ui.status", text=f"让 {c['name']} 去做…")
        try:
            return await hub().invoke(c["id"], str(a.get("trigger") or ""), a.get("args") or {}, float(a.get("wait_s") or 60))
        except ConnectorError as e:
            raise ToolError("invalid", str(e)) from None
