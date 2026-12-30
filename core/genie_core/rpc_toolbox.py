"""Settings methods for 工具与技能 (docs/07): the tool catalog, custom tools and skills.

Mounted on SettingsRPC (rpc.py): `tools.list / save / delete / toggle / test`, `skills.list / get / save / delete / toggle`.
Any change — from the settings page or from the brain's own tool_* / skill_* tools — bumps `toolbox.rev` in
`sys.core_status` so an open settings page reloads, and reconnects the voice front when its prompt changed
(front skills and front-scoped tools live there).
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from . import settings, skills, toolbox

if TYPE_CHECKING:
    from .rpc import SettingsRPC

log = logging.getLogger("genie.rpc")


class ToolboxRPC:
    def __init__(self, rpc: "SettingsRPC", error: type[Exception]):
        self.rpc = rpc
        self.Error = error                  # rpc.RPCError(code, message)
        self._front_text: str | None = None
        self._registry = None
        self._rev = 0

    def methods(self) -> dict[str, Callable[[dict], Awaitable[Any]]]:
        return {
            "tools.list": self.tools_list,
            "tools.save": self.tools_save,
            "tools.delete": self.tools_delete,
            "tools.toggle": self.tools_toggle,
            "tools.test": self.tools_test,
            "skills.list": self.skills_list,
            "skills.get": self.skills_get,
            "skills.save": self.skills_save,
            "skills.delete": self.skills_delete,
            "skills.toggle": self.skills_toggle,
        }

    def attach(self) -> None:
        toolbox.store().listeners.append(self._changed)
        skills.store().listeners.append(self._changed)
        try:
            self._front_text = settings.front_prompt()
        except Exception:  # noqa: BLE001
            self._front_text = None

    def status(self) -> dict:
        box = toolbox.store()
        return {"rev": self._rev, "custom": len(box.custom_list()), "skills": skills.store().count}

    # ------------------------------------------------------------------ change → settings page + voice front
    def _changed(self) -> None:
        self._rev += 1
        try:
            now = settings.front_prompt()
            if self._front_text is not None and now != self._front_text and self.rpc._front_live():
                self.rpc.front.request_restart(2.0)
            self._front_text = now
        except Exception:  # noqa: BLE001
            log.exception("front prompt check after a toolbox change failed")
        try:
            self.rpc.push_status(force=True)
        except RuntimeError:   # no running loop (tests)
            pass

    # ------------------------------------------------------------------ helpers
    def registry(self):
        c = self.rpc.conductor
        reg = getattr(getattr(c, "brain", None), "registry", None) if c is not None else None
        if reg is None:
            if self._registry is None:
                from .tools import build_registry
                self._registry = build_registry()
            reg = self._registry
        return reg

    def _builtin_names(self) -> set[str]:
        return {t.name for t in self.registry()} | {"delegate_task", "recall_memory"}

    # ------------------------------------------------------------------ tools.*
    async def tools_list(self, p: dict) -> dict:
        box = toolbox.store()
        items = box.catalog(self.registry())
        cats = list(toolbox.CATEGORIES)
        for e in items:
            if e.get("category") and e["category"] not in cats:
                cats.append(e["category"])
        return {"tools": items, "categories": cats, "templates": toolbox.TEMPLATES,
                "self_manage": bool(settings.get("tools.self_manage"))}

    async def tools_save(self, p: dict) -> dict:
        spec = p.get("tool")
        original = p.get("original") or None
        box = toolbox.store()
        if original and original in self._builtin_names():
            raise self.Error("invalid", "内置工具不能修改，只能停用")
        try:
            saved = box.save(spec if isinstance(spec, dict) else {}, taken=box.taken_names(self.registry()),
                             original=original, by="user")
        except toolbox.ToolboxError as e:
            raise self.Error("invalid", str(e)) from None
        return {"ok": True, "tool": saved}

    async def tools_delete(self, p: dict) -> dict:
        try:
            toolbox.store().delete(str(p.get("name") or ""))
        except toolbox.ToolboxError as e:
            raise self.Error("invalid", str(e)) from None
        return {"ok": True}

    async def tools_toggle(self, p: dict) -> dict:
        try:
            toolbox.store().set_enabled(str(p.get("name") or ""), bool(p.get("enabled")), builtin_names=self._builtin_names())
        except toolbox.ToolboxError as e:
            raise self.Error("invalid", str(e)) from None
        return {"ok": True}

    async def tools_test(self, p: dict) -> dict:
        """Run a custom tool (possibly unsaved, straight from the editor) with the given args."""
        box = toolbox.store()
        spec = p.get("tool")
        if not isinstance(spec, dict):
            name = str(p.get("name") or "")
            spec = box.custom_get(name)
            if spec is None:
                raise self.Error("invalid", "只能试运行自定义工具")
        args = p.get("args") if isinstance(p.get("args"), dict) else {}
        # a draft in the editor may not have a proper name or description yet: that's for saving, not for trying
        spec = {**spec}
        if not toolbox.NAME_RX.match(str(spec.get("name") or "")):
            spec["name"] = "draft_tool"
        if len(str(spec.get("description") or "").strip()) < 4:
            spec["description"] = "（试运行中的工具）"
        try:
            clean = box.validate(spec, taken=set(), original=spec.get("name"))
            out = await box.run(clean, args)
        except toolbox.ToolboxError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "result": out}

    # ------------------------------------------------------------------ skills.*
    async def skills_list(self, p: dict) -> dict:
        return {"skills": skills.store().list()}

    async def skills_get(self, p: dict) -> dict:
        s = skills.store().get(str(p.get("name") or ""))
        if s is None:
            raise self.Error("not_found", f"没有这个技能：{p.get('name')}")
        return {"skill": s}

    async def skills_save(self, p: dict) -> dict:
        st = skills.store()
        original = p.get("original") or None
        try:
            if p.get("raw"):
                s = st.save_raw(str(p["raw"]), original=original, by="user", scope=p.get("scope"))
            else:
                s = st.save(str(p.get("name") or ""), str(p.get("description") or ""), str(p.get("body") or ""),
                            str(p.get("scope") or "brain"), original=original, by="user")
        except skills.SkillError as e:
            raise self.Error("invalid", str(e)) from None
        return {"ok": True, "skill": s}

    async def skills_delete(self, p: dict) -> dict:
        try:
            skills.store().delete(str(p.get("name") or ""))
        except skills.SkillError as e:
            raise self.Error("invalid", str(e)) from None
        return {"ok": True}

    async def skills_toggle(self, p: dict) -> dict:
        try:
            skills.store().set_enabled(str(p.get("name") or ""), bool(p.get("enabled")))
        except skills.SkillError as e:
            raise self.Error("invalid", str(e)) from None
        return {"ok": True}
