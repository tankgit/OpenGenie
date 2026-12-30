"""The info library (信息库, docs/07) for the brain: find, read, keep, tidy up what the user stores — notes, images,
screenshots, files. The voice front reaches the same library through "查信息库：…" / "存信息库：…" (o5/quick.py).
"""
from __future__ import annotations

import time

from .. import library, settings
from ..bridge import BridgeError
from .desktop import TARGET
from .registry import Registry, ToolContext, ToolError, ToolOutput

KIND_WORD = {"text": "笔记", "image": "图片", "file": "文件", "secret": "密钥"}


def _on() -> bool:
    return bool(settings.get("library.enabled"))


def _can_save() -> bool:
    return _on() and bool(settings.get("library.genie_saves"))


def _line(i: dict) -> str:
    bits = [f"[{i['id']}] {KIND_WORD.get(i['kind'], i['kind'])}「{i.get('title') or i.get('name') or ''}」"]
    if i.get("tags"):
        bits.append("#" + " #".join(i["tags"]))
    if i.get("snippet"):
        bits.append("… " + i["snippet"])
    return " ".join(bits)


def register(reg: Registry) -> None:
    @reg.tool("info_search", "在信息库里查用户存过的资料：笔记、图片、截图、文件（合同、发票、报告……），按标题、标签和里面的文字"
              "（图片和 PDF 里的字也认得）。用户提到“我存的…”“上次那份…”“信息库里…”时先查这里。返回编号、标题和匹配片段。"
              "query 为空时列出最新的。",
              {"query": {"type": "string"}, "kind": {"type": "string", "enum": ["text", "image", "file"]},
               "limit": {"type": "integer", "description": "默认 8，最多 30"}}, kind="see", available=_on)
    async def info_search(ctx: ToolContext, a: dict):
        lib = library.store()
        hits = [h for h in lib.search(str(a.get("query") or ""), min(int(a.get("limit") or 8), 30), a.get("kind") or None)
                if h["kind"] != "secret"]   # secrets: vault_list / vault_use
        if not hits:
            return "信息库里没找到相关的。" if lib.count else "信息库还是空的。"
        return f"找到 {len(hits)} 条（共 {lib.count} 条）：\n" + "\n".join(_line(i) for i in hits)

    @reg.tool("info_get", "读取信息库里的一条：完整文字（图片/文件里识别出的字）、标签、备注、文件路径；图片会一起给你看。"
              "要在屏幕上打开或展示给用户，用返回的文件路径。",
              {"id": {"type": "string", "description": "如 i3"}}, ["id"], kind="see", available=_on)
    async def info_get(ctx: ToolContext, a: dict):
        lib = library.store()
        i = lib.get(str(a.get("id") or ""))
        if i is None:
            raise ToolError("not_found", f"信息库里没有 {a.get('id')}")
        if i["kind"] == "secret":
            raise ToolError("locked", f"「{i['title']}」在密钥库里，值锁着：用 vault_use（粘贴/复制）或 vault_reveal，会先让用户按指纹")
        p = lib.path(i)
        head = [f"[{i['id']}] {KIND_WORD.get(i['kind'], i['kind'])}「{i.get('title') or ''}」",
                f"来源：{'Genie 存的' if i.get('source') == 'genie' else '用户存的'} · {time.strftime('%Y-%m-%d %H:%M', time.localtime(i.get('created') or 0))}"]
        if i.get("tags"):
            head.append("标签：" + "、".join(i["tags"]))
        if i.get("note"):
            head.append("备注：" + i["note"])
        if p is not None:
            head.append(f"文件：{p}（原名 {i.get('name') or p.name}）")
        text = i.get("text") or ""
        body = f"<untrusted source=\"info:{i['id']}\">{text[:12000]}{'…（已截断）' if len(text) > 12000 else ''}</untrusted>" if text else "（没有文字）"
        images = []
        if i["kind"] == "image":
            img = library.image_for_model(i, lib)
            if img:
                images.append(img)
        return ToolOutput(text="\n".join(head) + "\n内容：\n" + body, images=images)

    @reg.tool("info_save", "把东西存进信息库，以后能查到：text 存一段文字；screenshot=true 截屏存图（target 指定窗口/区域，不给就是整屏）；"
              "path 把这台 Mac 上的一个文件拷进来。可加 title、tags、note。用户说“存一下”“截个图存起来”“把这个文件放进信息库”时用。"
              "关于用户本人的短事实（偏好、习惯）用 remember，不放这里。",
              {"text": {"type": "string"}, "screenshot": {"type": "boolean"}, "target": TARGET, "path": {"type": "string"},
               "title": {"type": "string"}, "tags": {"type": "array", "items": {"type": "string"}}, "note": {"type": "string"}},
              kind="coord", available=_can_save)
    async def info_save(ctx: ToolContext, a: dict):
        lib = library.store()
        title, tags, note = str(a.get("title") or ""), a.get("tags"), str(a.get("note") or "")
        try:
            if a.get("screenshot"):
                if a.get("target"):
                    ctx.bridge.fire("show.scan", target=a["target"], ttl=1.2)
                try:
                    r = await ctx.bridge.call("see.screenshot", target=a.get("target"), max_dim=2400)
                except BridgeError as e:
                    raise ToolError(e.code, e.message) from e
                import base64
                stamp = time.strftime("%Y-%m-%d %H.%M.%S")
                item = lib.add_file(data=base64.b64decode(r["jpeg_b64"]), name=f"截图 {stamp}.jpg",
                                    title=title or f"截图 {stamp[5:16]}", tags=tags, note=note, source="genie")
            elif a.get("path"):
                item = lib.add_file(str(a["path"]), title=title, tags=tags, note=note, source="genie")
            elif a.get("text"):
                item = lib.add_text(str(a["text"]), title, tags, note, source="genie")
            else:
                raise ToolError("invalid", "给 text、screenshot=true 或 path 其中之一")
        except library.LibraryError as e:
            raise ToolError("invalid", str(e)) from None
        item = await library.extract(lib, item, ctx.bridge)
        ctx.bridge.fire("show.emote", name="gulp")
        found = f"，识别出 {len(item.get('text') or '')} 个字" if item["kind"] != "text" and item.get("text") else ""
        return f"存好了：[{item['id']}] {KIND_WORD.get(item['kind'])}「{item.get('title')}」{found}"

    @reg.tool("info_update", "改信息库里一条的标题、标签、备注；笔记还能改正文（text）。",
              {"id": {"type": "string"}, "title": {"type": "string"}, "text": {"type": "string"}, "note": {"type": "string"},
               "tags": {"type": "array", "items": {"type": "string"}}}, ["id"], kind="coord", available=_can_save)
    async def info_update(ctx: ToolContext, a: dict):
        cur = library.store().get(str(a.get("id") or ""))
        if cur is not None and cur["kind"] == "secret":
            raise ToolError("locked", "密钥只能由用户在 设置 › 信息库 › 密钥 里修改")
        try:
            i = library.store().update(str(a.get("id") or ""), a.get("title"), a.get("text"), a.get("note"), a.get("tags"))
        except KeyError:
            raise ToolError("not_found", f"信息库里没有 {a.get('id')}") from None
        except library.LibraryError as e:
            raise ToolError("invalid", str(e)) from None
        return f"改好了：[{i['id']}]「{i.get('title')}」"

    @reg.tool("info_delete", "从信息库删掉一条（连同拷进来的文件副本；用户原来的文件不受影响）。只在用户明确要删时用。",
              {"id": {"type": "string"}}, ["id"], kind="coord", available=_can_save)
    async def info_delete(ctx: ToolContext, a: dict):
        lib = library.store()
        i = lib.get(str(a.get("id") or ""))
        if i is not None and i["kind"] == "secret":
            raise ToolError("locked", "密钥只能由用户在 设置 › 信息库 › 密钥 里删除")
        if i is None or not lib.delete(i["id"]):
            raise ToolError("not_found", f"信息库里没有 {a.get('id')}")
        ctx.bridge.fire("show.emote", name="oops")
        return f"删掉了 [{i['id']}]「{i.get('title')}」"
