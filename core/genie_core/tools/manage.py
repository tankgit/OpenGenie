"""Tools for managing tools and skills (docs/07 · 工具与技能). Brain only — the voice front never sees these.

Creating or changing a tool that runs code on this Mac (python / shell, or an HTTP call that writes) and deleting any
tool or skill are consequential: they need a user confirmation first (ask_user with risk="L2"), enforced here.
"""
from __future__ import annotations

from typing import Any

from .. import settings, skills, toolbox
from .desktop import require_l2
from .registry import Registry, ToolContext, ToolError

SCOPE_LABEL = {("brain",): "后台", ("front",): "前台", ("brain", "front"): "前后台"}
TOOL_SPEC = {
    "name": {"type": "string", "description": "小写字母开头，只含小写字母/数字/下划线，如 weather_now"},
    "description": {"type": "string", "description": "做什么、什么时候用、返回什么。模型靠它决定要不要调用"},
    "kind": {"type": "string", "enum": ["python", "shell", "http"]},
    "params": {"type": "object", "description": '参数的 JSON Schema：{"type":"object","properties":{…},"required":[…]}'},
    "code": {"type": "string", "description": "kind=python：定义 def run(args): … 并 return 结果（可 import 标准库，在独立进程里运行）"},
    "command": {"type": "string", "description": "kind=shell：zsh 命令，{{参数名}} 会替换成转义后的值"},
    "url": {"type": "string", "description": "kind=http：网址，可含 {{参数名}}"},
    "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
    "headers": {"type": "object"},
    "body": {"type": "string", "description": "kind=http：请求体模板，{{参数名}} 替换成该值的 JSON；不写时 POST 发送全部参数"},
    "scopes": {"type": "array", "items": {"type": "string", "enum": ["brain", "front"]},
               "description": "谁能用：brain 后台（默认）、front 前台语音模型（只能传一句文字）"},
    "category": {"type": "string", "description": "分类，默认“自定义”"},
    "risk": {"type": "string", "enum": ["L0", "L1", "L2"], "description": "L0 只读，L1 可撤回（默认），L2 有后果（每次运行前都要用户确认）"},
    "timeout": {"type": "integer", "description": "秒，默认 30，最多 120"},
}


def _allowed() -> bool:
    return bool(settings.get("tools.self_manage"))


def _registry(ctx: ToolContext):
    brain = getattr(ctx.conductor, "brain", None)
    return getattr(brain, "registry", None)


def _tags(e: dict) -> str:
    t = [SCOPE_LABEL.get(tuple(s for s in ("brain", "front") if s in e.get("scopes", [])), "后台"),
         "内置" if e["source"] == "builtin" else "自定义", e.get("category") or "", e.get("risk") or ""]
    if not e.get("enabled", True):
        t.append("已停用")
    return " · ".join(x for x in t if x)


def register(reg: Registry) -> None:
    # ------------------------------------------------------------------ tools
    @reg.tool("tool_list", "列出所有工具（内置 + 自定义），带标签：前台/后台、内置/自定义、分类、风险。"
              "可以按 scope（brain/front）、source（builtin/custom）、category 或关键词 query 过滤。",
              {"scope": {"type": "string", "enum": ["brain", "front"]}, "source": {"type": "string", "enum": ["builtin", "custom"]},
               "category": {"type": "string"}, "query": {"type": "string"}}, kind="coord", available=_allowed)
    async def tool_list(ctx: ToolContext, a: dict):
        items = toolbox.store().catalog(_registry(ctx))
        q = str(a.get("query") or "").lower()
        out = []
        for e in items:
            if a.get("scope") and a["scope"] not in e.get("scopes", []):
                continue
            if a.get("source") and e["source"] != a["source"]:
                continue
            if a.get("category") and e.get("category") != a["category"]:
                continue
            if q and q not in e["name"].lower() and q not in (e.get("description") or "").lower():
                continue
            out.append(f"{e['name']}  [{_tags(e)}]  {(e.get('description') or '')[:70]}")
        return f"共 {len(out)} 个\n" + "\n".join(out)

    @reg.tool("tool_get", "读取一个工具的完整定义：描述、参数 Schema；自定义工具还有实现（代码/命令/网址）。",
              {"name": {"type": "string"}}, ["name"], kind="coord", available=_allowed)
    async def tool_get(ctx: ToolContext, a: dict):
        name = str(a.get("name") or "")
        e = next((x for x in toolbox.store().catalog(_registry(ctx)) if x["name"] == name), None)
        if e is None:
            raise ToolError("not_found", f"没有这个工具：{name}")
        return e

    @reg.tool("tool_create",
              "创造一个新工具，创建后下一步就能直接调用。kind=python（def run(args) 返回结果）/ shell（zsh 命令）/ http（调接口）。"
              "python / shell 和会写数据的 http 工具要先用 ask_user(risk='L2') 把代码给用户看、得到同意，再调用本工具。"
              "先想清楚：现有工具组合不了才造新的；描述写清楚用途和返回值；参数用 JSON Schema。",
              TOOL_SPEC, ["name", "description", "kind"], kind="coord", available=_allowed)
    async def tool_create(ctx: ToolContext, a: dict):
        box = toolbox.store()
        reg_ = _registry(ctx)
        try:
            clean = box.validate(a, taken=box.taken_names(reg_))
        except toolbox.ToolboxError as e:
            raise ToolError("invalid", str(e)) from None
        if box.needs_confirmation(clean):
            await require_l2(ctx, f"创建会在电脑上运行的工具 {clean['name']}")
        try:
            box.save(clean, taken=box.taken_names(reg_), by="genie")
        except toolbox.ToolboxError as e:
            raise ToolError("invalid", str(e)) from None
        ctx.bridge.fire("ui.status", text=f"造好了：{clean['name']}")
        return {"ok": True, "name": clean["name"], "scopes": clean["scopes"],
                "note": "已加入工具列表，下一步就能直接调用；用户可以在 设置 › 工具与技能 里查看和修改。"}

    @reg.tool("tool_update",
              "修改工具。自定义工具：changes 里写要改的字段（同 tool_create，可含 name 改名、enabled 启停）；"
              "改了代码/命令/网址要先 ask_user(risk='L2') 确认。内置工具只能改 enabled（停用 / 重新启用）。",
              {"name": {"type": "string"}, "changes": {"type": "object", "description": "要改的字段"}},
              ["name", "changes"], kind="coord", available=_allowed)
    async def tool_update(ctx: ToolContext, a: dict):
        box, reg_ = toolbox.store(), _registry(ctx)
        name = str(a.get("name") or "")
        changes: dict[str, Any] = a.get("changes") if isinstance(a.get("changes"), dict) else {}
        builtin = {t.name for t in reg_} if reg_ is not None else set()
        if name in builtin or name in ("delegate_task", "recall_memory"):
            if set(changes) - {"enabled"}:
                raise ToolError("invalid", "内置工具只能停用或重新启用（changes 只写 enabled）")
            try:
                box.set_enabled(name, bool(changes.get("enabled", True)), builtin_names=builtin)
            except toolbox.ToolboxError as e:
                raise ToolError("invalid", str(e)) from None
            return {"ok": True, "name": name, "enabled": bool(changes.get("enabled", True))}
        old = box.custom_get(name)
        if old is None:
            raise ToolError("not_found", f"没有这个工具：{name}")
        merged = {**old, **changes}
        try:
            clean = box.validate(merged, taken=box.taken_names(reg_), original=name)
        except toolbox.ToolboxError as e:
            raise ToolError("invalid", str(e)) from None
        impl = ("kind", "code", "command", "url", "method", "headers", "body")
        if any(clean.get(k) != old.get(k) for k in impl) and box.needs_confirmation(clean):
            await require_l2(ctx, f"修改会在电脑上运行的工具 {name}")
        try:
            box.save(clean, taken=box.taken_names(reg_), original=name, by="genie")
        except toolbox.ToolboxError as e:
            raise ToolError("invalid", str(e)) from None
        return {"ok": True, "name": clean["name"]}

    @reg.tool("tool_delete", "删除一个自定义工具（内置工具不能删，可用 tool_update 停用）。删除前先 ask_user(risk='L2') 确认。",
              {"name": {"type": "string"}}, ["name"], kind="coord", available=_allowed)
    async def tool_delete(ctx: ToolContext, a: dict):
        box = toolbox.store()
        name = str(a.get("name") or "")
        if box.custom_get(name) is None:
            raise ToolError("not_found", f"没有这个自定义工具：{name}（内置工具不能删除，可以停用）")
        await require_l2(ctx, f"删除工具 {name}")
        box.delete(name)
        return {"ok": True, "name": name}

    # ------------------------------------------------------------------ skills
    @reg.tool("skill_list", "列出所有技能（名字、用途、前台/后台、是否启用）。", {}, kind="coord", available=_allowed)
    async def skill_list(ctx: ToolContext, a: dict):
        items = skills.store().list()
        if not items:
            return "还没有技能。"
        label = {"brain": "后台", "front": "前台", "both": "前后台"}
        return "\n".join(f"{s['name']}  [{label[s['scope']]}{'' if s['enabled'] else ' · 已停用'}"
                         f"{' · 内置' if s['source'] == 'builtin' else ''}]  {s['description'][:80]}" for s in items)

    @reg.tool("skill_read", "读取技能的完整说明（SKILL.md 正文）。任务和某个技能相关时先读它再做；file 读技能附带的其他文件（脚本、参考资料）。",
              {"name": {"type": "string"}, "file": {"type": "string", "description": "技能文件夹里的相对路径（可选）"}},
              ["name"], kind="coord")
    async def skill_read(ctx: ToolContext, a: dict):
        st, name = skills.store(), str(a.get("name") or "")
        try:
            if a.get("file"):
                return st.read_file(name, str(a["file"]))
        except skills.SkillError as e:
            raise ToolError("not_found", str(e)) from None
        s = st.get(name)
        if s is None:
            raise ToolError("not_found", f"没有这个技能：{name}")
        files = f"\n\n（附带文件：{', '.join(s['files'])}；用 skill_read(name, file) 读）" if s["files"] else ""
        return f"# {s['name']}\n{s['description']}\n\n{s['body']}{files}"

    @reg.tool("skill_create",
              "写一个新技能（Agent Skills 标准：name + description + Markdown 正文）。用户教了一套做法、或同类事做过几次且有固定步骤时用。"
              "description 写清楚做什么、什么时候用；正文写步骤、规范、例子。scope：brain 后台（默认）、front 前台语音模型（正文会写进它的提示词，要短）、both。",
              {"name": {"type": "string", "description": "小写字母、数字、连字符，如 weekly-report"},
               "description": {"type": "string"}, "body": {"type": "string", "description": "Markdown 正文"},
               "scope": {"type": "string", "enum": ["brain", "front", "both"]}},
              ["name", "description", "body"], kind="coord", available=_allowed)
    async def skill_create(ctx: ToolContext, a: dict):
        try:
            s = skills.store().save(str(a.get("name") or ""), str(a.get("description") or ""), str(a.get("body") or ""),
                                    str(a.get("scope") or "brain"), by="genie")
        except skills.SkillError as e:
            raise ToolError("invalid", str(e)) from None
        ctx.bridge.fire("ui.status", text=f"学会了：{s['name']}")
        return {"ok": True, "name": s["name"], "scope": s["scope"]}

    @reg.tool("skill_update", "修改技能：可改 description、body、scope、enabled，或用 new_name 改名。只写要改的字段。",
              {"name": {"type": "string"}, "new_name": {"type": "string"}, "description": {"type": "string"},
               "body": {"type": "string"}, "scope": {"type": "string", "enum": ["brain", "front", "both"]},
               "enabled": {"type": "boolean"}},
              ["name"], kind="coord", available=_allowed)
    async def skill_update(ctx: ToolContext, a: dict):
        st, name = skills.store(), str(a.get("name") or "")
        cur = st.get(name)
        if cur is None:
            raise ToolError("not_found", f"没有这个技能：{name}")
        try:
            if any(k in a for k in ("new_name", "description", "body", "scope")):
                if cur["source"] == "builtin":
                    raise ToolError("invalid", "内置技能不能修改，可以停用，或者写一个新的")
                cur = st.save(str(a.get("new_name") or name), str(a.get("description") or cur["description"]),
                              str(a.get("body") or cur["body"]), str(a.get("scope") or cur["scope"]), original=name, by="genie")
            if "enabled" in a:
                st.set_enabled(cur["name"], bool(a["enabled"]))
        except skills.SkillError as e:
            raise ToolError("invalid", str(e)) from None
        return {"ok": True, "name": cur["name"]}

    @reg.tool("skill_delete", "删除一个技能（内置技能不能删，可停用）。删除前先 ask_user(risk='L2') 确认。",
              {"name": {"type": "string"}}, ["name"], kind="coord", available=_allowed)
    async def skill_delete(ctx: ToolContext, a: dict):
        st, name = skills.store(), str(a.get("name") or "")
        s = st.get(name)
        if s is None:
            raise ToolError("not_found", f"没有这个技能：{name}")
        if s["source"] == "builtin":
            raise ToolError("invalid", "内置技能不能删除，可以用 skill_update 停用")
        await require_l2(ctx, f"删除技能 {name}")
        try:
            st.delete(name)
        except skills.SkillError as e:
            raise ToolError("invalid", str(e)) from None
        return {"ok": True, "name": name}
