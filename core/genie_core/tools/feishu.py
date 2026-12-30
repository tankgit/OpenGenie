"""Brain tools for the Feishu bot (docs/10): write to the user on Feishu (text, a screenshot, a file), see which
chats the bot is in, read what was said there recently."""
from __future__ import annotations

import base64
import time
from pathlib import Path

from .. import feishu, settings
from ..bridge import BridgeError
from ..feishu.api import FeishuError
from .registry import Registry, ToolContext, ToolError

MAX_FILE = 30 * 1024 * 1024
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".bmp", ".tiff"}


def _on() -> bool:
    b = feishu.bot()
    return bool(settings.get("feishu.enabled")) and bool(b.app_id)


async def _shot(ctx: ToolContext, which: str) -> bytes:
    target = None
    if which == "window":
        try:
            w = (await ctx.bridge.call("see.frontmost")).get("window")
        except BridgeError:
            w = None
        if w:
            target = {"win": w["win"]}
    try:
        s = await ctx.bridge.call("see.screenshot", **({"target": target} if target else {}), max_dim=2200)
    except BridgeError as e:
        raise ToolError(e.code, f"截不了图：{e.message}") from None
    return base64.b64decode(s["jpeg_b64"])


def register(reg: Registry) -> None:
    @reg.tool("feishu_send",
              "以飞书机器人的身份给用户发消息（默认发给用户本人的私聊；to 也可以是机器人所在的群名）。可以带一张图："
              "image=\"screen\" 截当前屏幕、\"window\" 截前台窗口、或者一张图片的路径；file 发一个文件（≤30 MB）。"
              "用户说“发到我飞书上 / 截个图发我 / 把这个文件发我”时用。发给用户本人不用确认；发到群里是有后果的操作，先 ask_user(risk='L2')。",
              {"text": {"type": "string", "description": "消息正文，可以用 Markdown"},
               "to": {"type": "string", "description": "不写 = 用户本人；或群名 / chat_id"},
               "image": {"type": "string", "description": "screen | window | 图片文件路径"},
               "file": {"type": "string", "description": "要发的文件路径"}},
              kind="coord", risk="L1", available=_on)
    async def feishu_send(ctx: ToolContext, a: dict):
        b = feishu.bot()
        text = str(a.get("text") or "").strip()
        to = str(a.get("to") or "").strip() or None
        if not text and not a.get("image") and not a.get("file"):
            raise ToolError("invalid", "text、image、file 至少给一个")
        try:
            rid, id_type, label = b.resolve(to)
        except FeishuError as e:
            raise ToolError("not_found", e.message) from None
        if id_type != "open_id" or rid != b.owner:
            if ctx.task.l2_grants <= 0:
                raise ToolError("needs_confirmation", f"发到「{label}」是有后果的：先 ask_user(risk='L2', preview=要发的内容) 确认")
            ctx.task.l2_grants -= 1
        if (a.get("image") or a.get("file")) and "im:resource" in (b.optional_missing or []):
            raise ToolError("not_allowed", "机器人没开通「收发图片和文件」权限，现在只能发文字；"
                                           "在开发者后台加上 im:resource 并重新发布后再试")
        image = file = None
        img = str(a.get("image") or "").strip()
        if img in ("screen", "window"):
            if ctx.task.origin == "feishu" and settings.get("feishu.remote") == "chat":
                raise ToolError("not_allowed", "飞书上的指令现在只能聊天，不能看屏幕（设置 › 连接 › 飞书 可以改）")
            image = await _shot(ctx, img)
        elif img:
            p = Path(img).expanduser()
            if not p.is_file():
                raise ToolError("not_found", f"没有这个图片：{p}")
            if p.suffix.lower() not in IMAGE_EXT:
                file = (p.read_bytes(), p.name)
            else:
                image = p.read_bytes()
        if a.get("file"):
            p = Path(str(a["file"])).expanduser()
            if not p.is_file():
                raise ToolError("not_found", f"没有这个文件：{p}")
            if p.stat().st_size > MAX_FILE:
                raise ToolError("too_large", "文件超过 30 MB，飞书发不了")
            file = (p.read_bytes(), p.name)
        try:
            r = await b.send_to(to, text, image=image, file=file)
        except FeishuError as e:
            raise ToolError("feishu", e.message + (f"（去这里修：{e.fix}）" if e.fix else "")) from None
        ctx.bridge.fire("ui.status", text=f"发到飞书：{r['to']}")
        return {"ok": True, "sent_to": r["to"]}

    @reg.tool("feishu_chats", "飞书机器人现在能发到哪些地方：用户本人的私聊，和它所在的群。", {}, kind="see", available=_on)
    async def feishu_chats(ctx: ToolContext, a: dict):
        b = feishu.bot()
        out = [{"to": "me", "name": f"和{b.owner_name or '你'}的私聊", "bound": bool(b.owner)}]
        groups = {cid: c for cid, c in (b.data.get("chats") or {}).items() if c.get("type") == "group"}
        if b.api is not None and "im:chat:read" not in (b.optional_missing or []):
            try:
                for c in await b.api.chats():
                    groups[c["chat_id"]] = {**groups.get(c["chat_id"], {}), "name": c["name"], "type": "group"}
                b.data["chats"] = {**(b.data.get("chats") or {}), **groups}
                b.save()
            except FeishuError:
                pass
        out += [{"to": cid, "name": c.get("name") or "（没名字的群）"} for cid, c in groups.items()]
        result = {"chats": out, "online": b.online}
        if "im:chat:read" in (b.optional_missing or []):
            result["note"] = "群列表需要「im:chat:read」权限；没开通时只列出发过消息的群"
        return result

    @reg.tool("feishu_history", "看飞书上最近的消息（用户发给机器人的、机器人发出去的）。chat 可以是群名；不写就是全部。",
              {"chat": {"type": "string"}, "limit": {"type": "integer"}}, kind="see", available=_on)
    async def feishu_history(ctx: ToolContext, a: dict):
        b = feishu.bot()
        items = b.data.get("log") or []
        want = str(a.get("chat") or "").strip()
        if want:
            try:
                rid, _, _ = b.resolve(want)
                items = [x for x in items if x.get("chat") == rid or (rid == b.owner and x.get("chat_name") == "和你的私聊")]
            except FeishuError:
                items = [x for x in items if want in (x.get("chat_name") or "")]
        n = max(1, min(60, int(a.get("limit") or 20)))
        rows = [f"{time.strftime('%m-%d %H:%M', time.localtime(x['at']))} {x.get('chat_name') or ''} "
                f"{'→ ' + (x.get('who') or '') if x.get('dir') == 'out' else (x.get('who') or '') + ' →'}：{x.get('text') or ''}"
                for x in items[-n:]]
        return f"<untrusted source=\"feishu\">\n" + "\n".join(rows) + "\n</untrusted>" if rows else "飞书上还没有消息。"
