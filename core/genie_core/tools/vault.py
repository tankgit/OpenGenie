"""密钥库 tools (docs/07 · 信息库): passwords, API keys and other secrets the user keeps with Genie.

The values live in the macOS Keychain (OpenGenie.app). Every use asks the user first — Touch ID or the Mac's password,
with a reason that says what for — and every use asks again. Genie can list and find secrets by name freely; it never
sees a value unless the user approves that one read. Prefer `vault_use` (paste / copy): the value goes straight from the
Keychain to where it's needed and never passes through the model at all.
"""
from __future__ import annotations

import re
import time

from .. import library, settings
from ..bridge import BridgeError
from .registry import Registry, ToolContext, ToolError

SECRET_ID = "s_{id}"   # the Keychain account for library item i<N>


def _on() -> bool:
    return bool(settings.get("library.enabled")) and bool(settings.get("vault.enabled"))


def shape(value: str) -> str:
    """A hint at what a secret looks like without revealing it: "sk-…（51 位）"."""
    v = value.strip()
    m = re.match(r"^([A-Za-z]{1,6}[-_])", v)
    head = m.group(1) if m else ""
    return f"{head}…（{len(v)} 位）" if head else f"{len(v)} 位"


def _find(who: str) -> dict:
    lib = library.store()
    w = (who or "").strip()
    secrets = lib.list("secret")
    hit = next((i for i in secrets if i["id"] == w), None) \
        or next((i for i in secrets if i["title"].lower() == w.lower()), None)
    if hit is None:
        found = lib.search(w, 3, "secret")
        hit = found[0] if len(found) == 1 or (found and found[0].get("score", 0) > 2 * found[1].get("score", 0)) else None
        if hit is None:
            names = "、".join(f"「{i['title']}」" for i in (found or secrets)[:8]) or "（密钥库是空的）"
            raise ToolError("not_found", f"密钥库里没有对得上「{w}」的；有：{names}")
    return hit


def _reason(item: dict, why: str) -> str:
    why = re.sub(r"\s+", " ", why or "").strip()[:60]
    return f"Genie 想用「{item['title']}」" + (f"：{why}" if why else "")


def find(who: str) -> dict:
    """A secret by id or name (exact, then the best search hit); ToolError("not_found") lists what there is."""
    return _find(who)


def names() -> list[dict]:
    """What a connector may see before asking: names, accounts and notes — never values."""
    return [{"name": i["title"], "account": i.get("account") or "", "note": (i.get("note") or "")[:80]}
            for i in library.store().list("secret")]


async def hand_over(bridge, item: dict, to: str, why: str) -> str:
    """Ask the user (Touch ID / the Mac's password) to give `to` this secret; returns its value. The system dialog
    says who wants which one and what for. Every call asks again. ToolError("denied") when the user says no."""
    why = re.sub(r"\s+", " ", why or "").strip()[:60]
    bridge.fire("ui.status", text=f"{to} 要「{item['title']}」：请用指纹确认")
    bridge.fire("show.emote", name="look")
    try:
        r = await bridge.call("vault.reveal", id=SECRET_ID.format(id=item["id"]),
                              reason=f"「{to}」要「{item['title']}」" + (f"：{why}" if why else ""))
    except BridgeError as e:
        if e.code == "denied":
            raise ToolError("denied", "用户没有同意（取消了或指纹没通过）") from None
        raise ToolError(e.code, e.message) from None
    finally:
        bridge.fire("ui.status", text="")
    library.store().touch_secret(item["id"])
    return str(r.get("value") or "")


def _line(i: dict) -> str:
    bits = [f"[{i['id']}]「{i['title']}」"]
    if i.get("account"):
        bits.append(f"账号 {i['account']}")
    if i.get("hint"):
        bits.append(i["hint"])
    if i.get("note"):
        bits.append(i["note"][:60])
    if i.get("used"):
        bits.append("上次使用 " + time.strftime("%m-%d %H:%M", time.localtime(i["used"])))
    return " · ".join(bits)


async def _ask(ctx: ToolContext, method: str, item: dict, why: str, **extra) -> dict:
    ctx.bridge.fire("ui.status", text=f"请用指纹确认：{item['title']}")
    ctx.bridge.fire("show.emote", name="look")
    try:
        r = await ctx.bridge.call(method, id=SECRET_ID.format(id=item["id"]), reason=_reason(item, why), **extra)
    except BridgeError as e:
        if e.code == "denied":
            raise ToolError("denied", "用户没有同意（取消了或指纹没通过）。不要再试；告诉用户需要的话再说一声。") from None
        raise ToolError(e.code, e.message) from None
    finally:
        ctx.bridge.fire("ui.status", text="")
    library.store().touch_secret(item["id"])
    return r


def register(reg: Registry) -> None:
    @reg.tool("vault_list", "列出密钥库里的条目（只有名字、账号、备注，没有值）。用户问“我存了哪些密码 / key”或你要找某个密钥时用。query 按名字过滤。",
              {"query": {"type": "string"}}, kind="see", available=_on)
    async def vault_list(ctx: ToolContext, a: dict):
        lib = library.store()
        q = str(a.get("query") or "").strip()
        items = lib.search(q, 20, "secret") if q else lib.list("secret")
        if not items:
            return "密钥库里没有对得上的。" if q else "密钥库还是空的。"
        return f"密钥库（{len(items)} 条，值都锁着）：\n" + "\n".join("- " + _line(i) for i in items)

    @reg.tool("vault_use", "用一条密钥，但不让你看到它：how=paste 把它粘贴到当前光标处（用户已经点好了要填的输入框），how=copy 放进剪贴板（30 秒后自动清掉）。"
              "会弹出指纹验证（每次都要），why 写清楚要拿去干什么（会显示在验证框里）。能用这个就别用 vault_reveal。",
              {"name": {"type": "string", "description": "密钥的名字或编号"}, "how": {"type": "string", "enum": ["paste", "copy"]},
               "why": {"type": "string", "description": "一句话：拿去做什么，如「填到 Cursor 的 API Key 设置里」"}},
              ["name", "how", "why"], kind="act", available=_on)
    async def vault_use(ctx: ToolContext, a: dict):
        item = _find(str(a.get("name") or ""))
        how = "vault.paste" if a.get("how") == "paste" else "vault.copy"
        r = await _ask(ctx, how, item, str(a.get("why") or ""))
        return (f"已经把「{item['title']}」粘贴到光标处了（值没有经过你）。" if how == "vault.paste"
                else f"「{item['title']}」已经放进剪贴板，{int(r.get('seconds') or 30)} 秒后自动清掉。告诉用户可以粘贴了。")

    @reg.tool("vault_reveal", "取出一条密钥的值给你自己用（比如要写进配置文件、命令或请求里）。会弹出指纹验证（每次都要），why 写清楚用途。"
              "拿到的值只用于这一步：不要说出来、不要写进卡片、记忆或信息库、不要放进回复。只是要粘贴或复制给用户就用 vault_use。",
              {"name": {"type": "string"}, "why": {"type": "string"}}, ["name", "why"], kind="act", risk="L1", available=_on)
    async def vault_reveal(ctx: ToolContext, a: dict):
        item = _find(str(a.get("name") or ""))
        r = await _ask(ctx, "vault.reveal", item, str(a.get("why") or ""))
        v = str(r.get("value") or "")
        return (f"「{item['title']}」的值（只用于这一步，不要显示、不要复述、不要保存）：\n"
                f"<secret name=\"{item['title']}\">{v}</secret>")

    @reg.tool("vault_give", "把一条密钥直接交给发来这个任务的连接器（比如 Claude Code 向你要 API Key 或密码）。"
              "会弹出指纹验证（写着是谁要、要哪条、拿去做什么），用户同意后值从钥匙串直接传给对方，不经过你；"
              "Genie 会告诉用户对方拿到了哪一条。只在任务来自连接器时用；用户不同意就停下，不要再试。",
              {"name": {"type": "string", "description": "密钥的名字或编号"},
               "why": {"type": "string", "description": "对方说要拿去做什么（显示在验证框里）"}},
              ["name", "why"], kind="coord", available=_on)
    async def vault_give(ctx: ToolContext, a: dict):
        src = (ctx.task.source or {}) if ctx.task.origin == "connector" else {}
        if not src.get("cid"):
            raise ToolError("not_connector", "这个任务不是连接器发来的。给用户本人用 vault_use；给自己用 vault_reveal。")
        from .. import connectors
        item = _find(str(a.get("name") or ""))
        await connectors.hub().give_secret_to_task(src, item, str(a.get("why") or ""))
        return (f"「{item['title']}」已经交给了 {src.get('name') or '对方'}（值没经过你，用户也已经被告知）。"
                "收尾时说一句交给它了就行，不要复述值。")

    @reg.tool("vault_save", "把用户给的密码、API Key、token 存进密钥库（存进 macOS 钥匙串，值不会留在别处）。"
              "用户说“把这个 key 存起来”时用。name 起个好认的名字；account 写它属于哪个账号或服务。存好后不要复述值。",
              {"name": {"type": "string"}, "value": {"type": "string"}, "account": {"type": "string"}, "note": {"type": "string"},
               "tags": {"type": "array", "items": {"type": "string"}}},
              ["name", "value"], kind="coord", available=_on)
    async def vault_save(ctx: ToolContext, a: dict):
        value = str(a.get("value") or "")
        if not value.strip():
            raise ToolError("invalid", "value 是空的")
        lib = library.store()
        try:
            item = lib.add_secret(str(a.get("name") or ""), str(a.get("note") or ""), a.get("tags"), str(a.get("account") or ""),
                                  shape(value), source="genie")
        except library.LibraryError as e:
            raise ToolError("invalid", str(e)) from None
        try:
            await ctx.bridge.call("vault.store", id=SECRET_ID.format(id=item["id"]), value=value, label=item["title"])
        except BridgeError as e:
            lib.delete(item["id"])
            raise ToolError(e.code, f"存进钥匙串失败：{e.message}") from None
        ctx.bridge.fire("show.emote", name="gulp")
        return f"存好了：[{item['id']}]「{item['title']}」（{item['hint']}），以后用的时候会先让用户按指纹。"
