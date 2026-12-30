"""Settings methods for 设置 › 插件 (docs/11 §6.7).

Mounted on SettingsRPC (rpc.py): `plugins.list / get / validate / preview_install / install / approve / enable / disable /
uninstall / purge_data / settings_get / settings_set / logs / panel / dev_link / dev_reload`. Any change bumps `plugins.rev` in `sys.core_status` (and
`toolbox.rev`: plugin tools and skills show in 工具与技能) so an open settings page reloads in place, and reconnects
the voice front when its prompt changed (`effect: front`); brain-only changes apply from the next task (`hot`).

Approving from the settings page is the user's own click on the approval sheet the page showed (preview_install →
approve with the token). `plugins.install` without a token asks through the connector hub (card · voice · Feishu).
"""
from __future__ import annotations

import logging
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from . import settings
from .plugins import manager as plugins_mod
from .plugins import manifest as mf
from .plugins.manager import PluginError

if TYPE_CHECKING:
    from .rpc import SettingsRPC

log = logging.getLogger("genie.rpc")


class PluginsRPC:
    def __init__(self, rpc: "SettingsRPC", error: type[Exception]):
        self.rpc = rpc
        self.Error = error

    def methods(self) -> dict[str, Callable[[dict], Awaitable[Any]]]:
        return {
            "plugins.list": self.list,
            "plugins.get": self.get,
            "plugins.validate": self.validate,
            "plugins.preview_install": self.preview_install,
            "plugins.install": self.install,
            "plugins.approve": self.approve,
            "plugins.enable": self.enable,
            "plugins.disable": self.disable,
            "plugins.uninstall": self.uninstall,
            "plugins.purge_data": self.purge_data,
            "plugins.settings_get": self.settings_get,
            "plugins.settings_set": self.settings_set,
            "plugins.logs": self.logs,
            "plugins.presets": self.presets,
            "plugins.preset_place": self.preset_place,
            "plugins.card_show": self.card_show,
            "plugins.service": self.service,
            "plugins.defaults": self.defaults,
            "plugins.panel": self.panel,
            "plugins.dev_link": self.dev_link,
            "plugins.dev_reload": self.dev_reload,
            "plugins.pack": self.pack,
            "plugins.export": self.export,
            "plugins.safe_mode": self.safe_mode,
        }

    @staticmethod
    def pm() -> plugins_mod.PluginManager:
        return plugins_mod.manager()

    def attach(self) -> None:
        pm = plugins_mod.peek()   # genie-core creates it at startup; tests without plugins never touch the real folder
        if pm is None:
            return
        reg = self.rpc.toolbox.registry()
        if pm.registry_names is None:
            pm.registry_names = lambda: {t.name for t in reg}
        if pm.registry_get is None:
            pm.registry_get = reg.get
        if pm.bridge is None:
            pm.bridge = self.rpc.bridge
        pm.listeners.append(self.rpc.toolbox._changed)   # rev bump, front prompt check, push status
        pm.settings_listeners.append(self._settings_moved)

    def _settings_moved(self, changed: set[str]) -> None:
        """Built-in settings changed because of a plugin (its approved defaults came or went, its voice went away):
        applied like any settings change — the settings page reloads, the front reconnects if it needs to."""
        self.rpc.settings_rev += 1
        try:
            self.rpc._apply(changed, False, source="plugin")
        except RuntimeError:   # no running loop (CLI / tests)
            log.info("plugin settings change applied without a loop: %s", sorted(changed))

    def status(self) -> dict:
        pm = plugins_mod.peek()
        if pm is None:
            return {"rev": 0, "count": 0, "enabled": 0, "errors": 0, "pending": 0}
        try:
            return pm.summary()
        except Exception as e:  # noqa: BLE001 — the status must always answer
            log.exception("plugins summary failed")
            return {"rev": -1, "count": 0, "enabled": 0, "errors": 0, "pending": 0, "error": str(e)}

    # ------------------------------------------------------------------ helpers
    def _run(self, fn: Callable[[], Any]) -> tuple[Any, str]:
        """Run a change and say how it took effect (none · hot · front)."""
        before = settings.front_prompt()
        try:
            out = fn()
        except (PluginError, mf.ManifestError) as e:
            raise self.Error("invalid", str(e)) from None
        effect = "front" if settings.front_prompt() != before and self.rpc._front_live() else "hot"
        return out, effect

    def _id(self, p: dict) -> str:
        pid = str(p.get("id") or "").strip()
        if not pid:
            raise self.Error("invalid", "需要插件 id")
        return pid

    # ------------------------------------------------------------------ methods
    async def list(self, p: dict) -> dict:
        return {"plugins": self.pm().list(), **self.status()}

    async def get(self, p: dict) -> dict:
        try:
            return {"plugin": self.pm().get(self._id(p))}
        except PluginError as e:
            raise self.Error("not_found", str(e)) from None

    async def validate(self, p: dict) -> dict:
        path = Path(str(p.get("path") or "")).expanduser()
        tmp = None
        try:
            root = path
            if path.is_file() and path.name != mf.MANIFEST:
                tmp = Path(tempfile.mkdtemp(prefix="genie-validate-"))
                root = mf.extract_zip(path, tmp)
            elif path.is_file():
                root = path.parent
            try:
                pid = str(mf.read_manifest(root).get("id") or "")
            except mf.ManifestError:
                pid = ""
            m = mf.validate_dir(root, taken=self.pm().taken(exclude=pid), source=self.pm().source_for(root), strict_time=True)
        except mf.ManifestError as e:
            return {"ok": False, "errors": e.errors}
        finally:
            if tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)
        return {"ok": True, "id": m["id"], "name": m["name"], "version": m["version"], "summary": mf.summary(m),
                "summary_text": mf.summary_text(m), "hash": m["hash"]}

    async def preview_install(self, p: dict) -> dict:
        try:
            return {"review": self.pm().preview_install(str(p.get("path") or ""))}
        except mf.ManifestError as e:
            raise self.Error("invalid", str(e)) from None
        except PluginError as e:
            raise self.Error("invalid", str(e)) from None

    async def install(self, p: dict) -> dict:
        """Install asking the user through the hub (desktop card / voice / Feishu)."""
        before = settings.front_prompt()
        try:
            r = await self.pm().install(str(p.get("path") or ""), who=str(p.get("who") or "你"))
        except (PluginError, mf.ManifestError) as e:
            raise self.Error("invalid", str(e)) from None
        effect = "front" if settings.front_prompt() != before and self.rpc._front_live() else ("hot" if r.get("installed") else "none")
        return {**self.rpc._result(effect), **r}

    async def approve(self, p: dict) -> dict:
        """{token, approved} answers an approval sheet; {id, approved} settles an update waiting in next/."""
        approved = p.get("approved", True) is not False
        if approved:   # an update of a code plugin: its process stops politely (deactivate) before the switch
            st = self.pm()._staged.get(str(p.get("token") or ""))
            upd = st.manifest["id"] if st is not None else (None if p.get("token") else str(p.get("id") or ""))
            if upd and self.pm().reg.get(upd) is not None:
                await self.pm().stop_runtime(upd, "update")
        # docs/11 §4.2 plugin defaults: `defaults` {key: bool} or `approved_defaults` [keys] — which listed items the
        # user agreed to (the settings page's checkboxes); absent = every listed item (the sheet says so)
        chosen = p.get("defaults") if p.get("defaults") is not None else p.get("approved_defaults")
        if chosen is not None and not isinstance(chosen, (dict, list)):
            raise self.Error("invalid", "defaults 应为 {设置键: true/false} 或设置键列表")
        if p.get("token"):
            r, effect = self._run(lambda: self.pm().approve(str(p["token"]), approved=approved, defaults=chosen))
        else:
            pid = self._id(p)
            r, effect = self._run(lambda: self.pm().settle_update(pid, approved, defaults=chosen))
        if not (r.get("installed") or r.get("updated")):
            effect = "none"
        return {**self.rpc._result(effect), **r}

    async def enable(self, p: dict) -> dict:
        pid = self._id(p)
        r, effect = self._run(lambda: self.pm().enable(pid))
        return {**self.rpc._result(effect), "plugin": r}

    async def disable(self, p: dict) -> dict:
        pid = self._id(p)
        r, effect = self._run(lambda: self.pm().disable(pid))
        return {**self.rpc._result(effect), "plugin": r}

    async def uninstall(self, p: dict) -> dict:
        pid = self._id(p)
        r, effect = self._run(lambda: self.pm().uninstall(pid, purge_data=bool(p.get("purge_data")),
                                                          remove_cards=bool(p.get("remove_cards"))))
        return {**self.rpc._result(effect), **r}

    async def purge_data(self, p: dict) -> dict:
        pid = self._id(p)
        r, _ = self._run(lambda: self.pm().purge_data(pid))
        return r

    async def settings_get(self, p: dict) -> dict:
        from .plugins import ctx as ctx_mod
        pid = self._id(p)
        try:
            out = self.pm().settings_get(pid)
        except PluginError as e:
            raise self.Error("invalid", str(e)) from None
        if out.get("secrets"):   # whether each secret is filled in (never its value)
            out["secrets"] = await ctx_mod.secret_status(self.pm(), pid)
        return out

    async def settings_set(self, p: dict) -> dict:
        pid = self._id(p)
        values = p.get("values")
        if not isinstance(values, dict):
            raise self.Error("invalid", "values 应为对象")
        from .plugins import ctx as ctx_mod
        from .plugins.runtime import CtxError
        try:
            schema = {s["key"]: s for s in self.pm().settings_get(pid)["schema"]}
        except PluginError as e:
            raise self.Error("invalid", str(e)) from None
        secrets = {k: v for k, v in values.items() if schema.get(k, {}).get("type") == "secret"}
        values = {k: v for k, v in values.items() if k not in secrets}
        for k, v in secrets.items():   # docs/11 §7.5: straight into the Keychain, never settings.json or a log
            if not isinstance(v, str):
                raise self.Error("invalid", f"{schema[k]['label']} 应该是文字")
            try:
                await ctx_mod.set_secret(self.pm(), pid, k, v)
            except CtxError as e:
                raise self.Error("invalid", e.message) from None
        r, effect = self._run(lambda: self.pm().settings_set(pid, values))
        if secrets:
            r = {**r, "secrets_saved": sorted(secrets)}
        return {**self.rpc._result(effect if r.get("changed") else "none"), **r}

    async def defaults(self, p: dict) -> dict:
        """设置 › 插件 › <插件> › 内置设置默认值: approve / revoke single items later ({id, approved: {key: bool}})."""
        pid = self._id(p)
        r, effect = self._run(lambda: self.pm().defaults_set(pid, p.get("approved")))
        return {**self.rpc._result(effect), **r}

    async def presets(self, p: dict) -> dict:
        """设置 › 卡片 › 预设: the card sets of the enabled plugins."""
        return {"presets": self.pm().presets()}

    async def preset_place(self, p: dict) -> dict:
        """放到桌面: one plugin card set becomes saved cards on the desktop (the user's copies are kept as they are)."""
        try:
            return await self.pm().place_preset(self._id(p), str(p.get("set") or ""))
        except PluginError as e:
            raise self.Error("invalid", str(e)) from None

    async def card_show(self, p: dict) -> dict:
        """Preview one of a plugin's card templates on the desktop (slot values from `values`, else the defaults)."""
        from .plugins import cards as cards_mod
        from .plugins import contributions as contrib
        pid = self._id(p)
        try:
            cid = await self.pm().show_template(pid, str(p.get("card") or ""), p.get("values") or {})
        except cards_mod.SlotError as e:
            raise self.Error("invalid", f"这张模板要先填：{e}") from None
        except contrib.PluginToolError as e:
            raise self.Error("invalid", str(e)) from None
        return {"ok": True, "card_id": cid}

    async def service(self, p: dict) -> dict:
        """A plugin's card service from its detail page: status · logs · start (asks for approval first if its code
        hasn't been approved) · stop · restart."""
        from . import services
        pid = self._id(p)
        action = str(p.get("action") or "status")
        if action not in ("status", "logs", "start", "stop", "restart"):
            raise self.Error("invalid", "action 只能是 status / logs / start / stop / restart")
        name = str(p.get("name") or "")
        if not any(s["name"] == name for s in self.pm().services(pid)):
            raise self.Error("not_found", f"插件 {pid} 没有服务 {name}")
        if action in ("start", "restart"):
            self.pm().resync_services(pid)   # the plugin's current code (a newer version waits in .next for the OK)
        try:
            out = await services.handle(action, {"name": name, "lines": p.get("lines")}, who="你", owner=f"plugin:{pid}")
        except services.ServiceError as e:
            raise self.Error("invalid", str(e)) from None
        self.rpc.push_status(force=True)
        return out

    async def panel(self, p: dict) -> dict:
        """设置 › 插件 › <插件>: the approved HTML of its settings panel (`contributes.ui.settings`, docs/11 §4.2) —
        enabled plugins only, path from the validated manifest, never a path from the caller."""
        try:
            return self.pm().panel(self._id(p))
        except PluginError as e:
            raise self.Error("invalid", str(e)) from None

    async def logs(self, p: dict) -> dict:
        pid = self._id(p)
        return {"id": pid, "logs": self.pm().logs(pid, int(p.get("lines") or 200))}

    # ------------------------------------------------------------------ dev mode (docs/11 §6.6)
    async def dev_link(self, p: dict) -> dict:
        """设置 › 插件 › 开发者 · 从文件夹加载: {path} → {ok, plugin, errors}. Files that don't pass are an answer
        ({ok: false, errors: [...]}, nothing registered), not an RPC error, so the page can list them."""
        path = str(p.get("path") or "").strip()
        if not path:
            raise self.Error("invalid", "需要插件文件夹的路径")
        out: dict = {}

        def link() -> dict:
            try:
                out.update(self.pm().dev_link(path))
            except mf.ManifestError as e:   # the page lists every error
                out.update(ok=False, errors=list(e.errors))
            except PluginError as e:
                out.update(ok=False, errors=[str(e)])
            return out
        _, effect = self._run(link)
        if not out.get("ok"):
            return {"ok": False, "errors": out.get("errors") or []}
        return {**self.rpc._result(effect), **out, "errors": []}

    async def dev_reload(self, p: dict) -> dict:
        """重载: {id} → {ok, errors, plugin} (invalid files: the last good version keeps running)."""
        pid = self._id(p)
        r, effect = self._run(lambda: self.pm().dev_reload(pid, reason="reload from 设置"))
        return {**self.rpc._result(effect if r.get("ok") else "none"), **r}

    async def pack(self, p: dict) -> dict:
        """打包: {id (a dev plugin) | path, out?} → {ok, path, size, sha256, …} or {ok: false, errors}. Without `out`
        the package goes next to the plugin folder (<parent>/<id>-<version>.genieplugin, replacing an older pack of
        the same version — the settings page's button is the explicit request)."""
        from .plugins.pack import PackError, pack
        path = str(p.get("path") or "").strip()
        if not path and p.get("id"):
            rec = self.pm().reg.get(str(p["id"]))
            if rec is None or rec.get("source") != "dev":
                raise self.Error("invalid", "只能从文件夹打包：开发模式的插件，或给出插件文件夹的路径")
            path = rec["path"]
        if not path:
            raise self.Error("invalid", "需要插件文件夹的路径")
        src = Path(path).expanduser()
        out = p.get("out") or None
        if out is None:
            try:
                out = src.resolve().parent / f"{mf.read_manifest(src)['id']}-{mf.read_manifest(src)['version']}.genieplugin"
            except (mf.ManifestError, KeyError, OSError, TypeError):
                out = None
        try:
            return pack(src, out, force=True, source=self.pm().source_for(src))
        except mf.ManifestError as e:
            return {"ok": False, "errors": list(e.errors)}
        except PackError as e:
            return {"ok": False, "errors": [str(e)]}

    async def export(self, p: dict) -> dict:
        """设置 › 工具与技能 · 导出为插件: {id, name, tools: [...], skills: [...], theme?, dir?, pack?} → the folder written
        (and the .genieplugin next to it with pack). Default folder ~/Documents/OpenGenie 插件/<id>. Never secrets."""
        from .plugins.export import ExportError, export_plugin
        pid = str(p.get("id") or "").strip()
        out = str(p.get("dir") or "").strip() or str(Path.home() / "Documents" / "OpenGenie 插件" / (pid or "plugin"))
        try:
            r = export_plugin(out, pid=pid, name=str(p.get("name") or ""), namespace=p.get("namespace") or None,
                              description=str(p.get("description") or ""), tools=list(p.get("tools") or []),
                              skills=list(p.get("skills") or []), theme=p.get("theme") or None, force=bool(p.get("force")))
            if p.get("pack"):
                from .plugins.pack import pack
                r["pack"] = pack(r["path"], Path(r["path"]).parent, force=True)
        except mf.ManifestError as e:
            raise self.Error("invalid", str(e)) from None
        except ExportError as e:
            raise self.Error("invalid", str(e)) from None
        return r

    # ------------------------------------------------------------------ safe mode (docs/11 §7.6)
    async def safe_mode(self, p: dict) -> dict:
        """{} → {safe_mode: {on, env, setting}}; {on: bool} saves plugins.safe_mode and applies it live (every
        third-party plugin off / exactly the ones switched on back; built-ins untouched). GENIE_SAFE_MODE=1 keeps it on
        whatever the setting says (the page shows why)."""
        if "on" in p:
            before = settings.front_prompt()
            changed = settings.store().set({"plugins.safe_mode": bool(p.get("on"))})
            if changed:
                self.rpc.settings_rev += 1
            self.pm().apply_safe_mode()
            effect = self.rpc._apply(changed, settings.front_prompt() != before) if changed else "none"
            info = self.pm().safe_mode_info()
            return {**self.rpc._result(effect), "safe_mode": info}
        return {"safe_mode": self.pm().safe_mode_info()}
