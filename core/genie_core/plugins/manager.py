"""PluginManager (docs/11 §6): discover, preview / install / approve, enable / disable, update (`next/`), uninstall,
and the live contributions the rest of Genie reads.

Install is two-step and writes nothing before the user says yes:

    preview_install(path)   validate (in a temp folder outside Support/) → an approval sheet + a token
    approve(token)          the user said yes (settings page / CLI --yes) → files to plugins/<id>/<version>/, registry,
                            contributions live;  approve(token, approved=False) → the temp copy is deleted, nothing left
    install(path)           preview + ask the user through `approver` (the connector hub's ask channel: card, voice,
                            Feishu); a newer version of an installed plugin waits in plugins/<id>/next/ meanwhile and
                            the old one keeps working; no → the new files are discarded

A plugin that fails to load (broken JSON, failed validation, files changed after approval, a name now taken) is
skipped and shown in state "error": it never stops Genie from starting or a tool call from running.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from .. import config as config_mod
from . import cards as cards_mod
from . import contributions as contrib
from . import manifest as mf
from .registry import Registry

if TYPE_CHECKING:
    from ..tools.registry import Tool

log = logging.getLogger("genie.plugins")

STAGE_TTL = 1800          # an approval sheet nobody answered is dropped after 30 minutes
SOURCES = ("installed", "builtin", "dev")
SAFE_ENV = "GENIE_SAFE_MODE"
TRUTHY = ("1", "true", "yes", "on")
# docs/11 §7.6: this many failures in a row (tool calls, event handlers, automation runs, plugin-host crashes /
# timeouts) switch a third-party plugin off; any success in between starts the count again
FAIL_LIMIT = 10


def env_safe_mode() -> bool:
    import os
    return os.environ.get(SAFE_ENV, "").strip().lower() in TRUTHY


class PluginError(Exception):
    """A user-facing failure (Chinese, actionable)."""


@dataclass
class Staged:
    token: str
    tmp: Path               # temp folder (outside Support/plugins) — deleted on reject / expiry / after install
    root: Path              # the folder holding genie-plugin.json
    manifest: dict
    origin: str             # where it came from (path), for the log
    created: float
    review: dict


def _builtin_dir() -> Path | None:
    here = Path(__file__).resolve()
    for p in (here.parents[3] / "plugins", here.parents[2] / "plugins"):   # repo/plugins (dev) · Resources/genie/plugins
        if p.is_dir():
            return p
    return None


def _copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, symlinks=True, ignore=shutil.ignore_patterns(*mf.SKIP_NAMES))


class PluginManager:
    def __init__(self, root: Path, builtin: Path | None = None):
        self.reg = Registry(root)
        self.builtin_root = Path(builtin) if builtin else None
        self.active: dict[str, contrib.Active] = {}
        self.state: dict[str, dict] = {}            # id → {"state": enabled|disabled|error, "error": str}
        self.notes: dict[str, list[str]] = {}       # id → runtime warnings (prompt cut short, …)
        self.listeners: list[Callable[[], None]] = []
        # built-in settings whose effective value moved because of plugin defaults / a plugin voice going away
        # (rpc_plugins applies them like a settings change: front reconnect, settings_rev, settings.changed)
        self.settings_listeners: list[Callable[[set[str]], None]] = []
        self._voices: dict[str, list[dict]] = {}    # plugin id → its voices registered fine (converted clip path)
        self.rev = 0
        self.approver: Callable[[dict], Awaitable[bool]] | None = None
        self.registry_names: Callable[[], set[str]] | None = None   # the brain's built-in tool names (tools/__init__)
        self.registry_get: Callable[[str], Any] | None = None       # a built-in Tool by name (its risk, for card buttons)
        self.bridge: Any = None                                      # the app (ui.card …); genie-core sets it
        self.card_origins: dict[str, str] = {}                       # card id → "plugin:<id>:<template or set>"
        self._auto: list[tuple[str, str]] = []                       # (plugin, card set) to put on the desktop once
        # Card services are only registered / run by genie-core itself (services.py reaps "stale" processes when it
        # starts, so the CLI must never create it): __main__ (and tests) switch this on.
        self.services_live = False
        self._builtins: dict[str, Path] = {}
        self._builtin_on: set[str] = set()      # built-ins whose manifest says defaultEnabled (official presets)
        self._staged: dict[str, Staged] = {}
        self._loaded = False
        self._lock = threading.RLock()
        self._runtime: Any = None                                    # plugin-host supervisor (runtime.py), on demand
        self.scheduler: Any = None                                   # automations (schedule.py); genie-core starts it
        self.dev_watcher: Any = None                                 # dev folders (dev.py); genie-core starts it
        self.dev_errors: dict[str, list[str]] = {}                   # dev id → validation errors of its current files
        self.failures: dict[str, int] = {}                           # id → failures in a row (§7.6 supervision)
        self.fail_limit = FAIL_LIMIT
        # best-effort "a plugin was switched off" to the user (the hub's notice: respects 静默模式); tests replace it
        self.notifier: Callable[[str, str], Awaitable[Any]] | None = None
        self._safe_applied: bool | None = None

    @property
    def runtime(self) -> Any:
        """The plugin-host supervisor for code plugins (docs/11 §4.5); created the first time it is needed."""
        if self._runtime is None:
            from .runtime import Runtime
            self._runtime = Runtime(self)
        return self._runtime

    # ================================================================== loading
    def ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()
        elif self.reg.changed_on_disk():   # the CLI installed / switched something meanwhile
            self.reg.load()
            self.load()
        elif self._safe_applied is not None and self.safe_mode() != self._safe_applied:
            self.apply_safe_mode()         # plugins.safe_mode changed (settings file, environment) since

    def load(self) -> None:
        """(Re)read everything and activate enabled plugins; a broken one goes to state error, the rest carry on."""
        with self._lock:
            self._loaded = True
            if self._runtime is not None:   # a reload: the old processes go (new ones start on demand)
                for pid in list(self._runtime.hosts):
                    self._runtime.discard(pid, "reload")
            self.active.clear()
            self.state.clear()
            self.notes.clear()
            self._voices.clear()
            self._discover_builtins()
            self._safe_applied = self.safe_mode()
            for rec in self._all_records():
                pid = rec["id"]
                if not rec.get("enabled"):
                    self.state[pid] = {"state": "disabled", "error": rec.get("error") or ""}
                    continue
                if self._held(rec):   # safe mode: third-party plugins stay off (their own on / off is kept)
                    self.state[pid] = {"state": "disabled", "error": "", "safe_mode": True}
                    continue
                try:
                    self._activate(rec)
                except Exception as e:  # noqa: BLE001 — never let one plugin stop Genie
                    msg = str(e) if isinstance(e, (mf.ManifestError, PluginError)) else f"{type(e).__name__}: {e}"
                    log.warning("plugin %s not loaded: %s", pid, msg)
                    self.state[pid] = {"state": "error", "error": msg}
                    self.reg.log(pid, f"load failed: {msg}")
        self._changed(bump_only=True)

    def _discover_builtins(self) -> None:
        self._builtins = {}
        self._builtin_on = set()
        if not self.builtin_root or not self.builtin_root.is_dir():
            return
        for d in sorted(self.builtin_root.iterdir()):
            if not d.is_dir() or not (d / mf.MANIFEST).is_file():
                continue
            try:
                raw = mf.read_manifest(d)
                pid = str(raw.get("id") or d.name)
                if raw.get("defaultEnabled") is True:
                    self._builtin_on.add(d.name)
            except (mf.ManifestError, AttributeError):
                pid = d.name
            if pid != d.name:
                log.warning("built-in plugin folder %s holds id %s; using the folder name", d.name, pid)
                pid = d.name
            self._builtins[pid] = d

    def _all_records(self) -> list[dict]:
        """Registry records plus a default record for each built-in that has none yet: on for the official presets
        (`defaultEnabled` in their manifest), off for examples. Once the user switches one, the registry keeps that."""
        recs = [r for r in self.reg.records() if r.get("source") != "builtin" or r["id"] in self._builtins]
        have = {r["id"] for r in recs}
        for pid, d in self._builtins.items():
            if pid not in have:
                recs.append({"id": pid, "source": "builtin", "enabled": pid in self._builtin_on, "path": str(d)})
        return recs

    def _root_of(self, rec: dict) -> Path:
        if rec.get("source") == "builtin":
            d = self._builtins.get(rec["id"])
            if d is None:
                raise PluginError("内置插件的文件不见了")
            return d
        if rec.get("source") == "dev":
            return Path(rec["path"])
        return self.reg.version_dir(rec["id"], rec["version"])

    def source_for(self, root: Path) -> str:
        """"builtin" for a folder of the built-in plugins (repo plugins/ or the app's Resources), else "installed"."""
        try:
            if self.builtin_root and Path(root).resolve().parent == self.builtin_root.resolve():
                return "builtin"
        except OSError:
            pass
        return "installed"

    def taken(self, exclude: str | set[str] | None = None) -> mf.Taken:
        """Names held by built-ins, the user's own tools / skills and the other active plugins (`exclude`: one plugin id
        or several — a dev folder whose id was edited is checked without its old record)."""
        t = mf.Taken()
        ex = set(exclude) if isinstance(exclude, set) else ({exclude} if exclude else set())
        try:
            for n in (self.registry_names() if self.registry_names else set()):
                t.tools[n] = "内置工具"
        except Exception:  # noqa: BLE001
            log.exception("plugins: reading built-in tool names failed")
        for n in ("delegate_task", "recall_memory"):
            t.tools[n] = "内置工具"
        try:
            from .. import toolbox
            for s in toolbox.store().custom_list():
                t.tools.setdefault(s["name"], "你的自定义工具")
        except Exception:  # noqa: BLE001
            log.exception("plugins: reading custom tools failed")
        try:
            from .. import skills
            for name, origin in skills.store().own_names().items():
                t.skills[name] = "内置技能" if origin == "builtin" else "你的技能"
        except Exception:  # noqa: BLE001
            log.exception("plugins: reading skills failed")
        for name, owner in _service_owners().items():
            if not (owner.startswith("plugin:") and owner[7:] in ex):
                t.services[name] = (f"插件 {owner[7:]}" if owner.startswith("plugin:") else "已有的卡片服务")
        for pid, a in self.active.items():
            if pid in ex:
                continue
            who = f"插件「{a.name}」（{pid}）"
            for sv in a.c.get("services") or []:
                t.services[sv["full"]] = who
            if a.c.get("theme"):
                t.themes[a.c["theme"]["id"]] = who
            for k in self.applied_defaults(pid):
                t.defaults[k] = who
            for x in a.tools():
                t.tools.setdefault(x["name"], who)
            for s in a.c.get("skills") or []:
                t.skills.setdefault(s["name"], who)
            for cmd in (a.c.get("front") or {}).get("commands") or []:
                t.prefixes.setdefault(cmd["prefix"], who)
        for pid in self._builtins:
            if pid not in ex:
                t.ids[pid] = "内置插件"
        return t

    def _activate(self, rec: dict) -> contrib.Active | None:
        pid = rec["id"]
        if self._held(rec):   # safe mode: recorded as on, kept off until safe mode ends
            self.state[pid] = {"state": "disabled", "error": "", "safe_mode": True}
            self.reg.log(pid, "not activated: safe mode is on (all third-party plugins off)")
            return None
        root = self._root_of(rec)
        m = mf.validate_dir(root, taken=self.taken(exclude=pid), source=rec.get("source", "installed"))
        if m["id"] != pid:
            raise PluginError(f"清单里的 id 是 {m['id']}，和登记的 {pid} 不一致")
        if rec.get("source") == "installed":
            if m["version"] != rec.get("version"):
                raise PluginError(f"文件里的版本 {m['version']} 和批准的 {rec.get('version')} 不一致")
            if m["hash"] != rec.get("hash"):
                raise PluginError("插件文件在批准之后被改动过：请重新安装（重新批准）")
        a = contrib.Active(id=pid, manifest=m, root=root, source=rec.get("source", "installed"),
                           data_dir=self.reg.data_dir(pid), settings=lambda _pid=pid: self.settings_values(_pid),
                           log=lambda line, _pid=pid: self.reg.log(_pid, line))
        a.report = lambda good, what, err="", _pid=pid: self.report(_pid, good, what, err)
        a.show = lambda tid, values, card_id=None, _pid=pid: self.show_template(_pid, tid, values, card_id)
        if m.get("runtime"):
            a.host_call = lambda spec, args, _a=a: self.runtime.call_tool(_a, spec, args)
        if self.services_live:
            self._sync_services(a)
        self._register_voices(a)
        self.active[pid] = a
        self.state[pid] = {"state": "enabled", "error": ""}
        self.reg.log(pid, f"activated {m['version']}")
        shown = set(rec.get("autoshown") or [])
        for cs in m["contributes"].get("cardSets") or []:   # autoShow: once, the first time it is on (not every start)
            if cs.get("autoShow") and cs["id"] not in shown and (pid, cs["id"]) not in self._auto:
                self._auto.append((pid, cs["id"]))
        return a

    def _deactivate(self, pid: str, services: str = "stop") -> None:
        """services: stop (switched off) · delete (uninstalled) · keep (switching versions: the approved one keeps
        running until the user approves the new code)."""
        a = self.active.pop(pid, None)
        self._voices.pop(pid, None)
        if self._runtime is not None:   # its plugin-host: deactivate hook, then the process goes
            self._runtime.discard(pid, "deactivated")
        if a is not None:
            self.reg.log(pid, "deactivated")
            if services != "keep":
                self._cards_off(pid)
        if self.services_live and services != "keep":
            self._stop_services(pid, delete=services == "delete")

    # ---- card services (docs/11 §4.4)
    def _sync_services(self, a: contrib.Active) -> None:
        """Register the plugin's services with services.py as <namespace>-<name> (owner plugin:<id>). Nothing runs
        before the user approves that exact code there; a changed version of an approved one waits in .next while the
        old one keeps running (the user is asked now)."""
        from .. import services as svc_mod
        svc = svc_mod.manager()
        for sv in a.c.get("services") or []:
            d = a.root / sv["files"]
            files = {f["path"]: (d / f["path"]).read_text(encoding="utf-8") for f in sv["file_list"]}
            e = svc.entries.get(sv["full"])
            if e is not None and (e.get("owner") or "") != a.origin:
                raise PluginError(f"服务名 {sv['full']} 已经被别的服务占用了")
            svc.write(sv["full"], title=sv["title"], files=files, cmd=sv["cmd"], health=sv["health"], env=sv["env"], owner=a.origin)
            if svc.has_next(sv["full"]):
                a.log(f"service {sv['full']}: new code waits for approval (the approved one keeps running)")
                try:
                    asyncio.get_running_loop()
                    if svc.approver is not None:   # nobody to ask yet (starting up): a card using it asks later
                        svc.approval(sv["full"], f"插件「{a.name}」")
                except RuntimeError:
                    pass
            elif svc.needs_approval(sv["full"]):
                a.log(f"service {sv['full']}: registered, waits for your OK before it first runs")

    def resync_services(self, pid: str) -> None:
        a = self.active.get(pid)
        if a is not None and self.services_live:
            self._sync_services(a)

    def _stop_services(self, pid: str, delete: bool = False) -> None:
        from .. import services as svc_mod
        svc = svc_mod.manager()
        names = [n for n, e in svc.entries.items() if (e.get("owner") or "") == f"plugin:{pid}"]
        for n in names:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                loop.create_task(svc.delete(n) if delete else svc.stop(n))
            elif delete:
                svc.forget(n)
            self.reg.log(pid, f"service {n} {'removed' if delete else 'stopped'}")

    def services(self, pid: str) -> list[dict]:
        """The plugin's services as services.py sees them (state, port, svc://, approval), for its detail page."""
        if not self.services_live:
            return []
        from .. import services as svc_mod
        svc = svc_mod.manager()
        out = []
        for n, e in sorted(svc.entries.items()):
            if (e.get("owner") or "") == f"plugin:{pid}":
                st = svc.status(n)
                st["needs_approval"] = svc.needs_approval(n)
                out.append(st)
        return out

    # ================================================================== listing
    def _public(self, pid: str, full: bool = False) -> dict:
        rec = self.reg.get(pid) or next((r for r in self._all_records() if r["id"] == pid), None) or {"id": pid}
        a = self.active.get(pid)
        st = self.state.get(pid, {"state": "disabled", "error": ""})
        m = a.manifest if a else None
        if m is None:
            try:
                m = mf.read_manifest(self._root_of(rec))
                if not isinstance(m, dict):
                    m = {}
            except Exception:  # noqa: BLE001
                m = {}
        state = st["state"]
        if rec.get("next") and state != "error":
            state = "update_pending"
        out: dict[str, Any] = {
            "id": pid, "name": m.get("name") or rec.get("name") or pid, "version": m.get("version") or rec.get("version") or "",
            "description": m.get("description") or "", "author": m.get("author") or {}, "source": rec.get("source", "installed"),
            "enabled": bool(rec.get("enabled")), "state": state, "error": st.get("error") or "",
            "notes": list(self.notes.get(pid, [])), "sigil": m.get("sigil") or "", "permissions": m.get("permissions") or rec.get("permissions") or [],
            "hash": rec.get("hash") or (a.manifest.get("hash") if a else ""), "installed_at": rec.get("installed_at"),
            "updated_at": rec.get("updated_at"), "next": rec.get("next"), "removable": rec.get("source", "installed") != "builtin", "default_enabled": pid in self._builtin_on,
        }
        out["safe_mode"] = bool(st.get("safe_mode"))   # off only because of safe mode (its own switch says on)
        if rec.get("auto_disabled"):
            out["auto_disabled"] = rec["auto_disabled"]   # {at, reason, count}: the supervisor switched it off (§7.6)
        if self.failures.get(pid):
            out["failures"] = self.failures[pid]
        if out["source"] == "dev":   # dev mode (docs/11 §6.6): where it lives, and what is wrong with its files now
            out["path"] = rec.get("path") or ""
            out["dev_errors"] = list(self.dev_errors.get(pid, []))
            out["reloaded_at"] = rec.get("reloaded_at")
        if a is not None:
            out["summary"] = mf.summary(a.manifest)
            out["summary_text"] = mf.summary_text(a.manifest)
            ui = (a.c.get("ui") or {}).get("settings")
            out["ui"] = {"settings": {"panel": True, "title": ui.get("title") or ""}} if ui else {}
        elif rec.get("contributions"):
            out["summary"] = rec["contributions"]
        if full:
            root = None
            try:
                root = self._root_of(rec)
            except Exception:  # noqa: BLE001
                pass
            out["readme"] = _readme(root) if root else ""
            out["permissions_text"] = [{"perm": p, "text": mf.permission_text(p)[0], "high": mf.permission_text(p)[1]}
                                       for p in out["permissions"]]
            if a is not None:
                c = a.c
                out["contributes"] = {
                    "tools": [{"name": t["name"], "description": t["description"], "kind": t["kind"], "scopes": t["scopes"],
                               "risk": contrib.effective_risk(t), "declared_risk": t["risk"], **({"card": t["card"]} if t.get("card") else {})}
                              for t in c.get("tools") or []],
                    "cards": [_card_public(t) for t in c.get("cards") or []],
                    "cardSets": [_set_public(a, t) for t in c.get("cardSets") or []],
                    "skills": c.get("skills") or [], "prompts": (c.get("prompts") or {}).get("append") or [],
                    "rules": (c.get("prompts") or {}).get("rules") or [], "commands": (c.get("front") or {}).get("commands") or [],
                    "overrides": [{**o, "in_effect": self._override_in_effect(pid, o["target"])}
                                  for o in (c.get("prompts") or {}).get("override") or []],
                    "settings": c.get("settings") or [],
                    "events": list(c.get("events") or []),
                    "automations": self._automations_public(a)}
            out["data_dir"] = str(self.reg.data_dir(pid))
            out["presets"] = rec.get("presets") or {}   # card sets put on the desktop: {set id: {version, at}}
            out["services"] = self.services(pid)
            rs = self._runtime.status(pid) if self._runtime is not None else (
                {"state": "stopped", "error": "", "pid": None, "restarts": 0} if a is not None and a.manifest.get("runtime") else None)
            if rs is not None:
                out["runtime"] = rs
            if rec.get("next"):
                try:
                    out["update"] = self.update_review(pid)
                except Exception as e:  # noqa: BLE001
                    out["update"] = {"error": str(e)}
            if a is not None:
                out["contributes"]["services"] = [_service_public(sv) for sv in a.c.get("services") or []]
                out["contributes"]["theme"] = a.c.get("theme")
                reg_ok = {v["id"] for v in self._voices.get(pid, [])}
                out["contributes"]["appearance"] = {"idleActs": [{**x, "base_name": mf.IDLE_ACTS[x["base"]]}
                                                                 for x in (a.c.get("appearance") or {}).get("idleActs") or []]}
                out["contributes"]["voices"] = [{k: v[k] for k in ("id", "full", "name", "desc", "lang", "license", "source", "file")}
                                                | {"ready": v["full"] in reg_ok} for v in a.c.get("voice") or []]
                out["contributes"]["ui"] = out["ui"]
                out["contributes"]["connectors"] = ([_template_public(a, t, self._template_uses(pid)) for t in a.c["connectors"]]
                                                    if a.c.get("connectors") else [])
                applied = self.applied_defaults(pid)
                out["contributes"]["defaults"] = [{**d, "value_text": _vtext(d["value"]), "approved": d["key"] in applied}
                                                  for d in a.c.get("defaults") or []]
        return out

    def list(self) -> list[dict]:
        self.ensure_loaded()
        return [self._public(r["id"]) for r in self._all_records()]

    def get(self, pid: str) -> dict:
        self.ensure_loaded()
        if not any(r["id"] == pid for r in self._all_records()):
            raise PluginError(f"没有这个插件：{pid}")
        return self._public(pid, full=True)

    def summary(self) -> dict:
        """For core.status: counts and a revision that moves whenever anything about plugins changes."""
        self.ensure_loaded()
        states = [self._public(r["id"])["state"] for r in self._all_records()]
        return {"rev": self.rev, "count": len(states), "enabled": states.count("enabled"),
                "errors": states.count("error"), "pending": states.count("update_pending") + len(self._staged),
                "themes": self.themes(), "appearance": self.appearance(), "safe_mode": self.safe_mode_info()}

    def themes(self) -> list[dict]:
        """Colour themes of the enabled plugins, for the app's theme list (core.status.plugins and plugins.push)."""
        return [{**a.c["theme"], "plugin": a.id, "plugin_name": a.name} for a in self.active.values() if a.c.get("theme")]

    def appearance(self) -> dict:
        """Visual assets of the enabled plugins, pure data for the app (docs/11 §4.2): {"idleActs": [{id: plugin:<pid>:
        <act>, name, base, base_name, duration?, tint?, plugin, plugin_name}]}. The app checks every entry again."""
        acts = []
        for a in list(self.active.values()):
            for x in (a.c.get("appearance") or {}).get("idleActs") or []:
                acts.append({"id": x["full"], "name": x["name"], "base": x["base"], "base_name": mf.IDLE_ACTS[x["base"]],
                             **({"duration": x["duration"]} if "duration" in x else {}),
                             **({"tint": x["tint"]} if "tint" in x else {}), "plugin": a.id, "plugin_name": a.name})
        return {"idleActs": acts}

    # ================================================================== ui:settings panel (docs/11 §4.2)
    def panel(self, pid: str) -> dict:
        """The approved HTML of an enabled plugin's settings panel: {html, title}. The path comes from the validated
        manifest only; the bytes must still be the ones approved (sha256 kept at validation), except for a dev
        plugin, whose files are meant to change. Nothing else in the package can be read this way."""
        self.ensure_loaded()
        if not any(r["id"] == pid for r in self._all_records()):
            raise PluginError(f"没有这个插件：{pid}")
        a = self.active.get(pid)
        if a is None:
            raise PluginError("插件没有启用：启用后才能打开它的设置面板")
        ui = (a.c.get("ui") or {}).get("settings")
        if not ui:
            raise PluginError("这个插件没有自定义设置面板")
        if "ui:settings" not in (a.manifest.get("permissions") or []):
            raise PluginError("这个插件没有 ui:settings 权限")
        rel = ui["panel"]
        if not mf._rel_ok(rel):
            raise PluginError("设置面板路径不安全")
        p = a.root / rel
        try:
            cur = a.root
            for part in Path(rel).parts:
                cur = cur / part
                if cur.is_symlink():
                    raise PluginError("设置面板是符号链接，不允许")
            if a.root.resolve() not in p.resolve().parents or not p.is_file():
                raise PluginError("设置面板文件不见了")
            if p.stat().st_size > mf.MAX_PANEL:
                raise PluginError("设置面板文件太大了")
            data = p.read_bytes()
        except OSError:
            raise PluginError("读不到设置面板文件") from None
        if a.source != "dev" and hashlib.sha256(data).hexdigest() != ui["sha256"]:
            raise PluginError("设置面板文件在批准之后被改动过：请重新安装（重新批准）")
        try:
            html = data.decode("utf-8")
        except UnicodeDecodeError:
            raise PluginError("设置面板要用 UTF-8 编码") from None
        return {"id": pid, "html": html, "title": ui.get("title") or "", "sha256": hashlib.sha256(data).hexdigest()}

    # ================================================================== connector templates (docs/11 §4.4)
    @staticmethod
    def _template_uses(pid: str) -> dict[str, int]:
        """How many existing connectors were made from each of this plugin's templates."""
        from .. import connectors
        out: dict[str, int] = {}
        for c in connectors.store().all():
            if c.get("plugin") == pid and c.get("template"):
                out[c["template"]] = out.get(c["template"], 0) + 1
        return out

    def connector_templates(self) -> list[dict]:
        """The templates of the enabled plugins (connectors.list `templates`). A disabled / removed plugin's templates
        are simply not here; connectors already made from them stay (they are ordinary connectors)."""
        self.ensure_loaded()
        out = []
        for pid, a in list(self.active.items()):
            uses = self._template_uses(pid) if a.c.get("connectors") else {}
            out += [_template_public(a, t, uses) for t in a.c.get("connectors") or []]
        return out

    def connector_template(self, pid: str, tid: str) -> tuple[contrib.Active, dict]:
        self.ensure_loaded()
        a = self.active.get(pid)
        if a is None:
            if any(r["id"] == pid for r in self._all_records()):
                raise PluginError("这个插件已经停用了：启用后才能用它的连接器模板")
            raise PluginError(f"没有这个插件：{pid}")
        t = next((x for x in a.c.get("connectors") or [] if x["id"] == tid), None)
        if t is None:
            raise PluginError(f"插件「{a.name}」没有连接器模板 {tid}（可能刚更新过，刷新一下）")
        return a, t

    def logs(self, pid: str, lines: int = 200) -> str:
        return self.reg.read_log(pid, max(1, min(int(lines or 200), 400)))

    # ================================================================== install
    def _expire_staged(self) -> None:
        now = time.time()
        for tok, s in list(self._staged.items()):
            if now - s.created > STAGE_TTL:
                self._drop_staged(tok)

    def _drop_staged(self, token: str) -> None:
        s = self._staged.pop(token, None)
        if s is not None:
            shutil.rmtree(s.tmp, ignore_errors=True)

    def _unpack(self, path: str | Path, tmp: Path) -> Path:
        src = Path(str(path)).expanduser()
        if src.is_dir():
            if not (src / mf.MANIFEST).is_file():
                raise mf.ManifestError(f"{src} 里没有 {mf.MANIFEST}")
            dst = tmp / "pkg"
            _copy_tree(src, dst)   # a copy: what gets approved is what gets installed
            return dst
        if src.is_file():
            if src.name == mf.MANIFEST:
                return self._unpack(src.parent, tmp)
            return mf.extract_zip(src, tmp / "pkg")
        raise PluginError(f"找不到：{src}")

    def preview_install(self, path: str | Path, *, source: str = "installed") -> dict:
        """Validate a folder / .genieplugin and build the approval sheet. Writes nothing under Support/plugins."""
        self.ensure_loaded()
        self._expire_staged()
        tmp = Path(tempfile.mkdtemp(prefix="genie-plugin-"))
        try:
            root = self._unpack(path, tmp)
            try:
                pid = str(mf.read_manifest(root).get("id") or "")
            except mf.ManifestError:
                pid = ""
            m = mf.validate_dir(root, taken=self.taken(exclude=pid), source=source, strict_time=True)
            self.check_voices(m, root)
            if m["id"] in self._builtins:
                raise PluginError(f"{m['id']} 是内置插件，不能另外安装")
            rec = self.reg.get(m["id"])
            update = None
            if rec is not None:
                if rec.get("version") == m["version"] and rec.get("hash") == m["hash"]:
                    raise PluginError(f"「{m['name']}」{m['version']} 已经装好了")
                try:
                    cmp = mf.compare_versions(m["version"], rec.get("version") or "0.0.0")
                except ValueError:
                    cmp = 1
                if cmp < 0:
                    raise PluginError(f"已经装了更新的版本 {rec.get('version')}，不能装回 {m['version']}（先卸载）")
                old = set(rec.get("permissions") or [])
                update = {"from_version": rec.get("version"), "to_version": m["version"],
                          "added_permissions": [p for p in m["permissions"] if p not in old],
                          "removed_permissions": sorted(old - set(m["permissions"])),
                          "same_version": cmp == 0, "diff": update_diff(self._current_manifest(m["id"]), m)}
            token = "pv_" + secrets.token_hex(8)
            review = _review(m, root, token, update, overrides=self.override_effects(m), defaults=self.defaults_review(m, rec))
            self._staged[token] = Staged(token=token, tmp=tmp, root=root, manifest=m, origin=str(path),
                                         created=time.time(), review=review)
            self._changed()
            return review
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def approve(self, token: str, approved: bool = True, defaults: Any = None) -> dict:
        """The user answered an approval sheet: yes installs (or switches to) exactly what was previewed.
        `defaults` (docs/11 §4.2 plugin defaults): which of the listed built-in defaults the user agreed to — a list of
        keys or {key: bool}; None = every item listed on the sheet (the sheet / card says so next to 允许)."""
        self.ensure_loaded()
        s = self._staged.get(token)
        if s is None:
            raise PluginError("这个安装请求已经过期或不存在，请重新选择插件")
        if not approved:
            self._drop_staged(token)
            log.info("plugin %s: install declined", s.manifest["id"])
            self._changed()
            return {"ok": True, "installed": False, "id": s.manifest["id"]}
        try:
            m = mf.validate_dir(s.root, taken=self.taken(exclude=s.manifest["id"]))   # names may have been taken since
            if m["hash"] != s.manifest["hash"]:
                raise PluginError("插件文件在审批过程中变了，请重新安装")
            pid = m["id"]
            chosen = _chosen_defaults(s.review.get("defaults") or [], defaults)
            if self.reg.get(pid) is not None:
                self._stage_next(pid, s.root, m)
                result = self._switch_to_next(pid, chosen)
            else:
                result = self._install_new(s.root, m, chosen)
        finally:
            self._drop_staged(token)
        self._changed()
        return result

    def _install_new(self, root: Path, m: dict, defaults: dict | None = None) -> dict:
        pid = m["id"]
        vdir = self.reg.version_dir(pid, m["version"])
        pdir_existed = self.reg.plugin_dir(pid).exists()   # a data folder kept from an earlier install
        tmp = vdir.with_name(f".{m['version']}.installing")
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            tmp.parent.mkdir(parents=True, exist_ok=True)
            _copy_tree(root, tmp)
            if vdir.exists():
                shutil.rmtree(vdir)
            tmp.rename(vdir)
            self.reg.data_dir(pid).mkdir(parents=True, exist_ok=True)
            now = time.time()
            rec = {"id": pid, "name": m["name"], "version": m["version"], "source": "installed", "hash": m["hash"],
                   "approved_hash": m["hash"], "permissions": m["permissions"], "enabled": True, "installed_at": now,
                   "updated_at": now, "contributions": mf.summary(m), "next": None,
                   "defaults_approved": dict(defaults or {})}
            self.reg.put(rec)
            self._activate(rec)
        except Exception:
            self._deactivate(pid)
            self.reg.remove(pid)
            shutil.rmtree(tmp, ignore_errors=True)
            shutil.rmtree(vdir, ignore_errors=True)
            if not pdir_existed:
                shutil.rmtree(self.reg.plugin_dir(pid), ignore_errors=True)
            raise
        self.reg.log(pid, f"installed {m['version']} ({m['hash'][:19]})")
        log.info("plugin %s %s installed", pid, m["version"])
        return {"ok": True, "installed": True, "id": pid, "version": m["version"]}

    async def install(self, path: str | Path, *, who: str = "你") -> dict:
        """Install with the user's OK asked through `approver`. A new plugin: nothing is written before yes. An update:
        the new version waits in next/ (old one keeps working) until the answer; no → discarded."""
        review = self.preview_install(path)
        token = review["token"]
        if self.approver is None:
            self._drop_staged(token)
            self._changed()
            raise PluginError("安装插件需要你的同意：请在 设置 › 插件 里安装，或用命令行 --yes")
        if review.get("update"):
            s = self._staged[token]
            self._stage_next(s.manifest["id"], s.root, s.manifest)
            self._drop_staged(token)
            self._changed()
            return await self.ask_update(s.manifest["id"], who=who)
        try:
            ok = await self.approver({**review, "who": who})
        except asyncio.CancelledError:
            self._drop_staged(token)
            raise
        except Exception:  # noqa: BLE001 — no answer means no
            log.exception("plugin approval failed")
            ok = False
        return self.approve(token, approved=bool(ok))

    # ================================================================== updates (next/)
    def _stage_next(self, pid: str, root: Path, m: dict) -> None:
        nd = self.reg.next_dir(pid)
        shutil.rmtree(nd, ignore_errors=True)
        nd.parent.mkdir(parents=True, exist_ok=True)
        _copy_tree(root, nd)
        rec = self.reg.get(pid) or {}
        old = set(rec.get("permissions") or [])
        self.reg.update(pid, next={"version": m["version"], "hash": m["hash"], "permissions": m["permissions"],
                                   "added_permissions": [p for p in m["permissions"] if p not in old], "staged_at": time.time()})
        self.reg.log(pid, f"update {m['version']} waiting for approval")
        self._changed()

    def stage_update(self, pid: str, path: str | Path) -> dict:
        """Put a newer version in next/ without activating it (the old one keeps working)."""
        review = self.preview_install(path)
        s = self._staged[review["token"]]
        if s.manifest["id"] != pid or not review.get("update"):
            self._drop_staged(review["token"])
            raise PluginError(f"这不是 {pid} 的新版本")
        self._stage_next(pid, s.root, s.manifest)
        self._drop_staged(review["token"])
        return {**review, "token": None, "pending": True}

    async def ask_update(self, pid: str, who: str = "你") -> dict:
        rec = self.reg.get(pid)
        if not rec or not rec.get("next"):
            raise PluginError("没有等待批准的更新")
        try:
            review = self.update_review(pid)
            ok = bool(await self.approver({**review, "who": who})) if self.approver else False
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.warning("plugin %s update not approved: %s", pid, e)
            ok = False
        if ok:
            await self.stop_runtime(pid, "update")
        return self.settle_update(pid, ok)

    async def stop_runtime(self, pid: str, reason: str = "update") -> None:
        """Stop a code plugin's process politely (its deactivate hook runs) before its files are switched."""
        if self._runtime is not None:
            await self._runtime.stop(pid, reason)

    def _current_manifest(self, pid: str) -> dict | None:
        """The version running now (or approved, if it is switched off), normalised — for the update diff."""
        a = self.active.get(pid)
        if a is not None:
            return a.manifest
        rec = self.reg.get(pid)
        if not rec:
            return None
        try:
            return mf.validate(mf.read_manifest(self._root_of(rec)), self._root_of(rec), source=rec.get("source", "installed"))
        except Exception:  # noqa: BLE001 — no diff is better than no update
            return None

    def update_review(self, pid: str) -> dict:
        """The approval sheet of the update waiting in next/: what it is, and what changes (permissions, prompts,
        services, tools, cards, theme, settings) against the version running now."""
        self.ensure_loaded()
        rec = self.reg.get(pid)
        if not rec or not rec.get("next"):
            raise PluginError("没有等待批准的更新")
        m = mf.validate_dir(self.reg.next_dir(pid), taken=self.taken(exclude=pid))
        return _review(m, self.reg.next_dir(pid), None,
                       {"from_version": rec.get("version"), "to_version": m["version"],
                        "added_permissions": [p for p in m["permissions"] if p not in set(rec.get("permissions") or [])],
                        "removed_permissions": sorted(set(rec.get("permissions") or []) - set(m["permissions"])),
                        "diff": update_diff(self._current_manifest(pid), m)},
                       overrides=self.override_effects(m), defaults=self.defaults_review(m, rec))

    def settle_update(self, pid: str, approved: bool, defaults: Any = None) -> dict:
        """Yes: switch to next/ (rolling back on failure). No: next/ is deleted, the old version stays.
        `defaults`: as in approve() — of the new / changed plugin defaults the update asks for, which the user agreed to."""
        self.ensure_loaded()
        rec = self.reg.get(pid)
        if not rec or not rec.get("next"):
            raise PluginError("没有等待批准的更新")
        if not approved:
            shutil.rmtree(self.reg.next_dir(pid), ignore_errors=True)
            self.reg.update(pid, next=None)
            self.reg.log(pid, f"update {rec['next'].get('version')} declined; staying on {rec.get('version')}")
            self._changed()
            return {"ok": True, "updated": False, "id": pid, "version": rec.get("version")}
        try:
            asked = self.update_review(pid).get("defaults") or []
        except (mf.ManifestError, PluginError):   # _switch_to_next re-validates and reports it
            asked = []
        chosen = _chosen_defaults(asked, defaults)
        result = self._switch_to_next(pid, chosen)
        self._changed()
        return result

    def _switch_to_next(self, pid: str, defaults: dict | None = None) -> dict:
        rec = self.reg.get(pid) or {}
        nd = self.reg.next_dir(pid)
        old_version, was_enabled = rec.get("version"), bool(rec.get("enabled"))
        try:   # compatibility first: a newer Genie / apiVersion needed, a name taken meanwhile → nothing changes
            m = mf.validate_dir(nd, taken=self.taken(exclude=pid))
        except mf.ManifestError as e:
            self.reg.log(pid, f"update check failed: {e}")
            raise PluginError(f"新版本没通过检查，继续用 {old_version}：{e}") from None
        if rec.get("next") and m["hash"] != rec["next"].get("hash"):
            raise PluginError("等待批准的新版本文件变了，请重新安装")
        vdir = self.reg.version_dir(pid, m["version"])
        backup = None
        if vdir.exists():   # same version number re-approved with different files
            backup = vdir.with_name(f".{m['version']}.previous")
            shutil.rmtree(backup, ignore_errors=True)
            vdir.rename(backup)
        nd.rename(vdir)
        self._deactivate(pid, services="keep")
        # plugin defaults: the approved items the new version still asks for with the same value carry over; new or
        # changed ones only if the user just agreed to them; the rest go (never the user's own values)
        kept = {d["key"]: d["value"] for d in m["contributes"].get("defaults") or []
                if _same(rec.get("defaults_approved", {}), d["key"], d["value"])}
        new_rec = {**rec, "name": m["name"], "version": m["version"], "hash": m["hash"], "approved_hash": m["hash"],
                   "permissions": m["permissions"], "contributions": mf.summary(m), "next": None, "updated_at": time.time(),
                   "defaults_approved": {**kept, **(defaults or {})}}
        from .. import settings as settings_mod
        before = settings_mod.store().plugin_values(pid)   # restored if anything below fails
        store_file = self.reg.data_dir(pid) / "storage.json"   # ctx.storage: a code migration may change it
        store_before = store_file.read_bytes() if store_file.is_file() else None
        try:
            self.reg.put(new_rec)
            notes = self._migrate(pid, m, before)
            if m.get("runtime"):   # docs/11 §6.4: the new version's migrate(ctx, from_version); failing rolls back
                tmp_a = contrib.Active(id=pid, manifest=m, root=vdir, source=rec.get("source", "installed"),
                                       data_dir=self.reg.data_dir(pid), settings=lambda _pid=pid: self.settings_values(_pid),
                                       log=lambda line, _pid=pid: self.reg.log(_pid, line))
                try:
                    self.runtime.run_migrate_sync(tmp_a, old_version or "0.0.0")
                except contrib.PluginToolError as e:
                    raise PluginError(str(e)) from None
            if was_enabled:
                self._activate(new_rec)
            for n in notes:
                self.notes.setdefault(pid, []).append(n)
        except Exception as e:  # roll back to the old version
            log.warning("plugin %s: switching to %s failed (%s); rolling back", pid, m["version"], e)
            self._deactivate(pid, services="keep")
            shutil.rmtree(vdir, ignore_errors=True)
            if backup is not None:
                backup.rename(vdir)
            st = settings_mod.store()
            st.set_plugin_values(pid, {**{k: None for k in st.plugin_values(pid)}, **before})
            try:
                if store_before is None:
                    store_file.unlink(missing_ok=True)
                else:
                    from .registry import atomic_write
                    atomic_write(store_file, store_before.decode("utf-8"))
            except OSError:
                log.exception("plugin %s: restoring storage.json failed", pid)
            self.reg.put({**rec, "next": None, "error": f"更新到 {m['version']} 失败：{e}"})
            if was_enabled:
                try:
                    self._activate(rec)
                except Exception as e2:  # noqa: BLE001
                    self.state[pid] = {"state": "error", "error": str(e2)}
            raise PluginError(f"更新失败，已经回到 {old_version}：{e}") from None
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
        if old_version and old_version != m["version"]:
            shutil.rmtree(self.reg.version_dir(pid, old_version), ignore_errors=True)
        self.reg.log(pid, f"updated {old_version} → {m['version']}")
        return {"ok": True, "installed": True, "updated": True, "id": pid, "version": m["version"], "from_version": old_version}

    def _migrate(self, pid: str, m: dict, before: dict) -> list[str]:
        """The new version's declarative migration plus a compatibility pass over the stored settings: renamed keys
        move (their value must fit the new type — else MigrationError and the whole update rolls back), dropped and
        removed keys go, a value the new version no longer accepts goes back to the default (noted on its page)."""
        from .. import settings as settings_mod
        schema = {s["key"]: s for s in m["contributes"].get("settings") or []}
        mig = (m.get("migrate") or {}).get("settings") or {}
        values = dict(before)
        notes: list[str] = []
        for old, new in (mig.get("rename") or {}).items():
            if old not in values:
                continue
            v = values.pop(old)
            try:
                values[new] = mf.coerce_setting(schema[new], v)
            except (KeyError, ValueError) as e:
                raise PluginError(f"迁移设置失败：{old} → {new} 的值 {v!r} 放不进新版本（{e}）") from None
            self.reg.log(pid, f"migrate: setting {old} → {new}")
        for k in mig.get("drop") or []:
            values.pop(k, None)
        out: dict[str, Any] = {}
        for k, v in values.items():
            s = schema.get(k)
            if s is None or s["type"] == "secret":
                continue
            try:
                out[k] = mf.coerce_setting(s, v)
            except ValueError:
                notes.append(f"更新后设置「{s['label']}」原来的值 {v!r} 不再适用，已恢复默认")
                continue
        settings_mod.store().set_plugin_values(pid, {**{k: None for k in before}, **{k: (None if v == schema[k].get("default") else v) for k, v in out.items()}})
        return notes

    # ================================================================== on / off / remove
    def _record(self, pid: str) -> dict:
        self.ensure_loaded()
        rec = self.reg.get(pid)
        if rec is None and pid in self._builtins:
            rec = {"id": pid, "source": "builtin", "enabled": pid in self._builtin_on, "path": str(self._builtins[pid])}
        if rec is None:
            raise PluginError(f"没有这个插件：{pid}")
        return rec

    def enable(self, pid: str) -> dict:
        rec = self._record(pid)
        self.failures.pop(pid, None)   # the user switched it on: the supervisor starts counting again
        if rec.get("auto_disabled"):
            rec = {**rec, "auto_disabled": None}
        if self._held(rec):   # safe mode: remember the choice, it comes on when safe mode ends
            self.reg.put({**rec, "enabled": True, "error": "", "updated_at": time.time()})
            self.state[pid] = {"state": "disabled", "error": "", "safe_mode": True}
            self.reg.log(pid, "enabled while safe mode is on: comes on when safe mode ends")
            self._changed()
            return self._public(pid)
        if pid in self.active:
            if self.state.get(pid, {}).get("state") == "error" and self._runtime is not None:   # retry after the breaker
                self._runtime.reset(pid)
                self.state[pid] = {"state": "enabled", "error": ""}
                self.reg.put({**rec, "enabled": True, "error": "", "updated_at": time.time()})
                self._runtime.kick(pid)
                self._changed()
            return self._public(pid)
        try:
            if self._runtime is not None:
                self._runtime.reset(pid)
            self._activate({**rec, "enabled": True})
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, (mf.ManifestError, PluginError)) else f"{type(e).__name__}: {e}"
            self.state[pid] = {"state": "error", "error": msg}
            self.reg.log(pid, f"enable failed: {msg}")
            self._changed()
            raise PluginError(f"启用失败：{msg}") from None
        self.reg.put({**rec, "enabled": True, "error": "", "updated_at": time.time()})
        if pid in self.active and self.active[pid].manifest.get("runtime"):
            self.runtime.kick(pid)   # start it now: its activate hook runs
        self._changed()
        return self._public(pid)

    def disable(self, pid: str) -> dict:
        rec = self._record(pid)
        self._deactivate(pid)
        self.state[pid] = {"state": "disabled", "error": ""}
        self.reg.put({**rec, "enabled": False, "updated_at": time.time()})
        self._changed()
        return self._public(pid)

    def uninstall(self, pid: str, purge_data: bool = False, remove_cards: bool = False) -> dict:
        """Remove a plugin. Its contributions go first; then (when the user said so) the saved cards its card sets made
        — never the user's own saved cards; then its files (its data stays unless purge_data)."""
        rec = self._record(pid)
        if rec.get("source") == "builtin":
            raise PluginError("内置插件不能删除，可以停用")
        secret_keys = [s["key"] for s in self._schema(pid) if s["type"] == "secret"]
        self._deactivate(pid, services="delete")
        if secret_keys:   # docs/11 §6.5: its own Keychain entries (p_<id>_<key>) go with it
            from .ctx import forget_secrets
            forget_secrets(self, pid, secret_keys)
        self._auto = [x for x in self._auto if x[0] != pid]
        cards_removed = None
        if remove_cards:
            cards_removed = self._remove_cards(pid)
        for cid in [c for c, o in self.card_origins.items() if o.startswith(f"plugin:{pid}:")]:
            self.card_origins.pop(cid, None)
        try:
            from .. import settings
            settings.store().clear_plugin(pid)
        except Exception:  # noqa: BLE001
            log.exception("plugin %s: clearing its settings failed", pid)
        pdir = self.reg.plugin_dir(pid)
        if purge_data:
            shutil.rmtree(pdir, ignore_errors=True)
        elif pdir.is_dir():
            for child in pdir.iterdir():
                if child.name != "data":
                    shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
        self.reg.remove(pid)
        self.state.pop(pid, None)
        self.notes.pop(pid, None)
        log.info("plugin %s uninstalled (data %s)", pid, "deleted" if purge_data else "kept")
        self._changed()
        return {"ok": True, "id": pid, "data_kept": not purge_data and self.reg.data_dir(pid).is_dir(),
                "cards_removed": cards_removed}

    def purge_data(self, pid: str) -> dict:
        d = self.reg.data_dir(pid)
        shutil.rmtree(d, ignore_errors=True)
        if pid in self.active:
            d.mkdir(parents=True, exist_ok=True)
        elif self.reg.get(pid) is None and self.reg.plugin_dir(pid).is_dir() and not any(self.reg.plugin_dir(pid).iterdir()):
            self.reg.plugin_dir(pid).rmdir()
        self._changed()
        return {"ok": True, "id": pid}

    # ================================================================== safe mode (docs/11 §7.6)
    def safe_mode_info(self) -> dict:
        """{on, env, setting}: GENIE_SAFE_MODE=1 (1/true/yes/on) forces it on whatever the setting says."""
        env = env_safe_mode()
        setting = False
        try:
            from .. import settings
            setting = bool(settings.get("plugins.safe_mode"))
        except Exception:  # noqa: BLE001 — a broken settings file must not switch plugins on or off
            log.exception("plugins: reading plugins.safe_mode failed")
        return {"on": env or setting, "env": env, "setting": setting}

    def safe_mode(self) -> bool:
        return self.safe_mode_info()["on"]

    def _held(self, rec: dict) -> bool:
        """Kept off by safe mode: every plugin that isn't built-in (installed and dev)."""
        return rec.get("source", "installed") != "builtin" and self.safe_mode()

    def apply_safe_mode(self) -> dict:
        """Safe mode switched on / off while Genie runs: third-party plugins go (their tools, skills, prompts, front
        commands, cards' buttons, themes, services, plugin-host, automations and events with them) or come back —
        exactly those whose own switch is on; nobody's enabled flag is touched. Built-ins carry on either way."""
        on = self.safe_mode()
        if not self._loaded:
            self.load()   # loading applies it
        if on == self._safe_applied:
            return self.safe_mode_info()
        self._safe_applied = on
        with self._lock:
            for rec in self._all_records():
                pid = rec["id"]
                if rec.get("source", "installed") == "builtin":
                    continue
                if on:
                    if pid in self.active:
                        self._deactivate(pid)
                        self.reg.log(pid, "safe mode on: switched off (its own setting stays on)")
                    if rec.get("enabled"):
                        self.state[pid] = {"state": "disabled", "error": "", "safe_mode": True}
                elif rec.get("enabled") and pid not in self.active:
                    try:
                        self._activate(rec)
                        self.reg.log(pid, "safe mode off: back on")
                        a = self.active.get(pid)
                        if a is not None and a.manifest.get("runtime"):
                            self.runtime.kick(pid)
                    except Exception as e:  # noqa: BLE001
                        msg = str(e) if isinstance(e, (mf.ManifestError, PluginError)) else f"{type(e).__name__}: {e}"
                        self.state[pid] = {"state": "error", "error": msg}
                        self.reg.log(pid, f"safe mode off, but it didn't load: {msg}")
        self._audit_core(f"安全模式{'打开：第三方插件全部停用' if on else '关闭：第三方插件恢复'}")
        self._changed()
        return self.safe_mode_info()

    # ================================================================== supervision (docs/11 §7.6)
    def report(self, pid: str, good: bool, what: str, err: str = "") -> None:
        """One outcome of a plugin's work: a tool call, an event handler, an automation run, a plugin-host crash /
        timeout. Refusals (no permission, the user said no, an L2 that needs confirming, bad arguments) are not
        reported at all. FAIL_LIMIT failures in a row switch a third-party plugin off; any success resets the count."""
        if good:
            if self.failures.get(pid):
                self.failures.pop(pid, None)
            return
        n = self.failures.get(pid, 0) + 1
        self.failures[pid] = n
        self.reg.log(pid, f"failure {n}/{self.fail_limit} in a row ({what}){': ' + err[:200] if err else ''}")
        if n < self.fail_limit:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        reason = f"连续失败 {n} 次（最后一次：{what}{'：' + err[:120] if err else ''}）"
        if loop is not None:   # not in the middle of the failing call / an iteration over the active plugins
            loop.call_soon(self._trip, pid, reason, n)
        else:
            self._trip(pid, reason, n)

    def _trip(self, pid: str, reason: str, count: int) -> None:
        if self.failures.get(pid, 0) < self.fail_limit:   # a success came in meanwhile, or already handled
            return
        self.failures.pop(pid, None)
        rec = self.reg.get(pid) or next((r for r in self._all_records() if r["id"] == pid), None)
        if rec is None or pid not in self.active:
            return
        name = self.active[pid].name
        if rec.get("source") == "builtin":
            # built-ins ship with Genie and are never switched off behind the user's back: noted on its page
            note = f"内置插件{reason}：没有自动停用，可以在这里手动停用"
            if note not in self.notes.get(pid, []):
                self.notes.setdefault(pid, []).append(note)
            self.reg.log(pid, f"supervisor: {reason} — built-in, kept on")
            self._audit_core(f"内置插件「{name}」{reason}（没有自动停用）", pid)
            self._changed()
            return
        self._deactivate(pid)
        info = {"at": time.time(), "reason": reason, "count": count}
        self.reg.put({**rec, "enabled": False, "auto_disabled": info, "updated_at": time.time()})
        self.state[pid] = {"state": "disabled", "error": ""}
        self.reg.log(pid, f"supervisor: auto-disabled — {reason}")
        self._audit_core(f"插件「{name}」{reason}，已自动停用", pid)
        self._changed()
        self._notify(pid, f"插件「{name}」{reason}，我先把它停用了。修好后可以在 设置 › 插件 里重新启用。")

    def _audit_core(self, text: str, pid: str | None = None) -> None:
        try:
            from ..journal import journal as journal_fn
            journal_fn().add("plugin", text, **({"plugin": pid} if pid else {}))
        except Exception:  # noqa: BLE001
            log.info("plugins: %s", text)

    def _notify(self, pid: str, text: str) -> None:
        """Tell the user, best effort: the hub's notice (静默模式 → only recorded); nothing when there's no app / loop."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        fn = self.notifier
        if fn is None:
            async def fn(_pid: str, msg: str) -> Any:   # noqa: E306
                from ..connectors import hub
                h = hub()
                if h.bridge is None:
                    return None
                return await h._present({"id": "genie", "name": "Genie", "perms": {"speak": False, "wake": False, "ask": False}},
                                        "notify", "插件已停用", msg)

        async def go() -> None:
            try:
                await fn(pid, text)
            except Exception:  # noqa: BLE001 — a notice that can't be shown never matters more than the plugin
                log.info("plugins: auto-disable notice not shown", exc_info=True)
        loop.create_task(go())

    # ================================================================== dev mode (docs/11 §6.6; dev.py)
    def dev_link(self, path: str | Path) -> dict:
        """Register (or re-point) a folder as a dev plugin, used in place and enabled. Raises ManifestError (all the
        errors) when its files don't pass — nothing is registered then. The same folder under a changed id replaces
        its old record; a dev plugin moved to another folder keeps its id and data."""
        self.ensure_loaded()
        root = Path(str(path)).expanduser()
        try:
            root = root.resolve()
        except OSError:
            pass
        if not root.is_dir() or not (root / mf.MANIFEST).is_file():
            raise PluginError(f"{root} 不是插件文件夹（里面没有 {mf.MANIFEST}）")
        try:
            pid = str(mf.read_manifest(root).get("id") or "")
        except mf.ManifestError:
            pid = ""
        same_folder = {r["id"] for r in self.reg.records() if r.get("source") == "dev" and _same_path(r.get("path"), root)}
        m = mf.validate_dir(root, taken=self.taken(exclude={pid} | same_folder), source="dev", strict_time=True)
        pid = m["id"]
        if pid in self._builtins:
            raise PluginError(f"{pid} 是内置插件的 id，开发模式请换一个 id")
        old = self.reg.get(pid)
        if old is not None and old.get("source") != "dev":
            raise PluginError(f"已经安装了 {pid}（{old.get('source')}）：先卸载它，再用开发模式加载这个文件夹")
        # the same folder registered under another id before (the id was edited): that record goes, no orphans
        replaced = []
        for r in self.reg.records():
            if r.get("source") == "dev" and r["id"] != pid and _same_path(r.get("path"), root):
                self._deactivate(r["id"])
                self.reg.remove(r["id"])
                self.state.pop(r["id"], None)
                self.dev_errors.pop(r["id"], None)
                if self.dev_watcher is not None:
                    self.dev_watcher.fp.pop(r["id"], None)
                replaced.append(r["id"])
                self.reg.log(r["id"], f"dev: folder now holds id {pid}; this record was removed")
        now = time.time()
        rec = {**(old or {}), "id": pid, "name": m["name"], "version": m["version"], "source": "dev", "path": str(root),
               "hash": m["hash"], "permissions": m["permissions"], "enabled": True, "error": "",
               "installed_at": (old or {}).get("installed_at") or now, "updated_at": now, "reloaded_at": now,
               "contributions": mf.summary(m), "next": None}
        self._deactivate(pid, services="keep")
        self.dev_errors.pop(pid, None)
        self.reg.put(rec)
        self.reg.data_dir(pid).mkdir(parents=True, exist_ok=True)
        try:
            if self._runtime is not None:
                self._runtime.reset(pid)
            self._activate(rec)
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, (mf.ManifestError, PluginError)) else f"{type(e).__name__}: {e}"
            self.state[pid] = {"state": "error", "error": msg}
            self.reg.log(pid, f"dev: load failed: {msg}")
        else:
            self.reg.log(pid, f"dev: linked {root} ({m['version']})")
            if pid in self.active and self.active[pid].manifest.get("runtime"):
                self.runtime.kick(pid)
        if self.dev_watcher is not None:
            from .dev import fingerprint
            self.dev_watcher.fp[pid] = fingerprint(root)
        self._changed()
        return {"ok": True, "id": pid, "replaced": replaced, "plugin": self._public(pid)}

    def dev_reload(self, pid: str, reason: str = "reload") -> dict:
        """Reload a dev plugin from its folder. Valid files: contributions swapped, plugin-host restarted if it ran.
        Invalid: the last good version stays active, the errors go on its page and in its log. Folder gone: off."""
        self.ensure_loaded()
        rec = self.reg.get(pid)
        if rec is None:
            raise PluginError(f"没有这个插件：{pid}")
        if rec.get("source") != "dev":
            raise PluginError("只有开发模式的插件会从文件夹重新加载（已安装的插件要通过更新）")
        root = Path(rec.get("path") or "")
        if not (root / mf.MANIFEST).is_file():
            msg = f"开发文件夹不见了：{root}"
            self._deactivate(pid)
            self.state[pid] = {"state": "error", "error": msg}
            self.dev_errors[pid] = [msg]
            self.reg.log(pid, f"dev: {msg}")
            self._changed()
            return {"ok": False, "id": pid, "errors": [msg], "plugin": self._public(pid)}
        try:
            new_id = str(mf.read_manifest(root).get("id") or "")
        except mf.ManifestError:
            new_id = pid
        if new_id and new_id != pid and mf.ID_RX.match(new_id):   # the id was edited: register under the new one
            try:
                r = self.dev_link(root)
            except (mf.ManifestError, PluginError) as e:
                errs = e.errors if isinstance(e, mf.ManifestError) else [str(e)]
                self.dev_errors[pid] = [f"清单里的 id 改成了 {new_id}，但没能用新 id 加载："] + errs
                self.reg.log(pid, "dev: id change refused: " + "；".join(errs))
                self._changed()
                return {"ok": False, "id": pid, "errors": self.dev_errors[pid], "plugin": self._public(pid)}
            self.reg.log(pid, f"dev: id changed to {new_id}")
            return {**r, "ok": True, "errors": [], "id": new_id}
        try:
            m = mf.validate_dir(root, taken=self.taken(exclude=pid), source="dev")
        except mf.ManifestError as e:
            self.dev_errors[pid] = list(e.errors)
            kept = pid in self.active
            self.reg.log(pid, f"dev: {reason}, but the files don't pass ({'last good version keeps running' if kept else 'not loaded'}): "
                              + "；".join(e.errors)[:1500])
            if not kept:
                self.state[pid] = {"state": "error", "error": "开发文件夹里的插件没通过检查（详情见校验错误）"}
            self._changed()
            return {"ok": False, "id": pid, "errors": list(e.errors), "kept_last_good": kept, "plugin": self._public(pid)}
        self.dev_errors.pop(pid, None)
        if not rec.get("enabled"):
            self.reg.update(pid, version=m["version"], hash=m["hash"], permissions=m["permissions"], name=m["name"])
            self._changed()
            return {"ok": True, "id": pid, "errors": [], "reloaded": False, "plugin": self._public(pid)}
        a = self.active.get(pid)
        was_running = bool(self._runtime is not None and pid in self._runtime.hosts and self._runtime.hosts[pid].alive())
        if a is not None and a.manifest.get("hash") == m["hash"] and self.state.get(pid, {}).get("state") == "enabled":
            return {"ok": True, "id": pid, "errors": [], "reloaded": False, "plugin": self._public(pid)}
        self._deactivate(pid, services="keep")   # its cards stay on screen; the new contributions take over
        now = time.time()
        new_rec = {**rec, "name": m["name"], "version": m["version"], "hash": m["hash"], "permissions": m["permissions"],
                   "contributions": mf.summary(m), "updated_at": now, "reloaded_at": now, "error": ""}
        self.reg.put(new_rec)
        try:
            if self._runtime is not None:
                self._runtime.reset(pid)
            self._activate(new_rec)
        except Exception as e:  # noqa: BLE001
            msg = str(e) if isinstance(e, (mf.ManifestError, PluginError)) else f"{type(e).__name__}: {e}"
            self.state[pid] = {"state": "error", "error": msg}
            self.dev_errors[pid] = [msg]
            self.reg.log(pid, f"dev: reload failed: {msg}")
            self._changed()
            return {"ok": False, "id": pid, "errors": [msg], "plugin": self._public(pid)}
        if was_running and pid in self.active and self.active[pid].manifest.get("runtime"):
            self.runtime.kick(pid)   # the new code starts now (its activate hook runs)
        self.reg.log(pid, f"dev: reloaded {m['version']} ({reason}) — state {self.state.get(pid, {}).get('state')}")
        self._changed()
        return {"ok": True, "id": pid, "errors": [], "reloaded": True, "plugin": self._public(pid)}

    # ================================================================== voices (docs/11 §4.2)
    def _voice_dir(self, pid: str) -> Path:
        return self.reg.plugin_dir(pid) / "voices"   # outside data/: goes with the plugin when it is uninstalled

    def _register_voices(self, a: contrib.Active) -> None:
        """Each of the plugin's clips through the voice pipeline (voices.prepare) into Support/plugins/<id>/voices/
        <voice>.wav — converted once per clip content. A clip that fails is skipped and noted on the plugin's page."""
        from .. import voices as voices_mod
        out = []
        vdir = self._voice_dir(a.id)
        for v in a.c.get("voice") or []:
            dst = vdir / f"{v['id']}.wav"
            stamp = vdir / f".{v['id']}.sha256"
            try:
                if not (dst.is_file() and stamp.is_file() and stamp.read_text().strip() == v["sha256"]):
                    voices_mod.prepare(a.root / v["file"], dst)
                    stamp.write_text(v["sha256"])
            except (voices_mod.VoiceError, OSError) as e:
                note = f"音色「{v['name']}」用不了：{e}"
                if note not in self.notes.setdefault(a.id, []):
                    self.notes[a.id].append(note)
                a.log(f"voice {v['id']} skipped: {e}")
                dst.unlink(missing_ok=True)
                continue
            out.append({"id": v["full"], "name": v["name"], "desc": v["desc"], "lang": v["lang"], "path": str(dst),
                        "plugin": a.id, "plugin_name": a.name, "license": v["license"], "source": v["source"]})
        keep = {f"{v['id']}.wav" for v in a.c.get("voice") or []}
        if vdir.is_dir():   # clips of voices the plugin no longer has (an update dropped them)
            for f in vdir.iterdir():
                if f.suffix == ".wav" and f.name not in keep:
                    f.unlink(missing_ok=True)
                    (vdir / f".{f.stem}.sha256").unlink(missing_ok=True)
        if out:
            self._voices[a.id] = out
        else:
            self._voices.pop(a.id, None)

    def check_voices(self, m: dict, root: Path) -> None:
        """At install / update preview: every clip must make it through the voice pipeline (into a temp folder), or
        the plugin is refused with the reason — no half-working voices after the user said yes."""
        from .. import voices as voices_mod
        errors = []
        with tempfile.TemporaryDirectory() as d:
            for v in m["contributes"].get("voice") or []:
                try:
                    voices_mod.prepare(root / v["file"], Path(d) / f"{v['id']}.wav")
                except voices_mod.VoiceError as e:
                    errors.append(f"音色「{v['name']}」（{v['file']}）用不了：{e}")
        if errors:
            raise mf.ManifestError(errors)

    def voices(self) -> list[dict]:
        """The registered voices of the enabled plugins (voices.list_voices / resolve read this)."""
        return [dict(v) for pid in list(self.active) for v in self._voices.get(pid, [])]

    def _voice_fallback(self) -> set[str]:
        """`front.voice` points at a plugin voice that is gone (plugin switched off / removed / the update dropped it,
        or its clip failed): back to the default voice. A plugin in error keeps the choice (it speaks with the default
        meanwhile and comes back when the plugin does)."""
        from .. import settings as settings_mod
        st = settings_mod.store()
        cur = st.get("front.voice") or ""
        if not cur.startswith("plugin:"):
            return set()
        if any(v["id"] == cur for v in self.voices()):
            return set()
        owner = cur.split(":")[1]
        if self.state.get(owner, {}).get("state") == "error":
            return set()
        try:
            changed = st.set({"front.voice": ""})
        except Exception:  # noqa: BLE001
            log.exception("plugins: resetting front.voice failed")
            return set()
        self.reg.log(owner, f"voice {cur} gone: front.voice back to the default")
        return changed

    # ================================================================== plugin defaults (docs/11 §4.2)
    def applied_defaults(self, pid: str) -> dict[str, Any]:
        """{key: value} of an active plugin's built-in defaults that the user approved (with that very value)."""
        a = self.active.get(pid)
        rec = self.reg.get(pid) or {}
        if a is None:
            return {}
        ok = rec.get("defaults_approved") or {}
        return {d["key"]: d["value"] for d in a.c.get("defaults") or [] if _same(ok, d["key"], d["value"])}

    def _sync_defaults(self) -> set[str]:
        """Make settings carry exactly the approved defaults of the enabled plugins (a plugin switched off, removed,
        broken or updated loses its items at once). Returns the built-in keys whose effective value changed."""
        from .. import settings as settings_mod
        applied: dict[str, dict] = {}
        owners: dict[str, str] = {}
        for pid in sorted(self.active):
            vals = {}
            for k, v in self.applied_defaults(pid).items():
                if k in owners:   # never two owners (refused at install); the first id keeps it
                    continue
                owners[k] = pid
                vals[k] = v
            if vals:
                applied[pid] = vals
        try:
            return settings_mod.store().set_plugin_defaults(applied)
        except Exception:  # noqa: BLE001 — never let this break a plugin change
            log.exception("plugins: applying plugin defaults failed")
            return set()

    def defaults_review(self, m: dict, rec: dict | None = None) -> list[dict]:
        """The built-in defaults a plugin asks for, one approvable item each: label, the value now (and where it comes
        from), the proposed value, whether the user has their own value (which keeps winning). For an update, only
        the new or changed items (the ones approved before with the same value carry over by themselves)."""
        from .. import settings as settings_mod
        st = settings_mod.store()
        snap = st.snapshot()
        before = (rec or {}).get("defaults_approved") or {}
        out = []
        for d in m["contributes"].get("defaults") or []:
            if _same(before, d["key"], d["value"]):
                continue
            k = d["key"]
            cur, src = snap["values"].get(k), snap["sources"].get(k, "default")
            out.append({"key": k, "label": d["label"], "value": d["value"], "value_text": _vtext(d["value"]),
                        "current": cur, "current_text": _vtext(cur), "current_source": src, "user_set": src == "user",
                        "changed": k in before, "selectable": True})
        return out

    def defaults_set(self, pid: str, approved: dict) -> dict:
        """设置 › 插件 › <插件> › 默认值: approve / revoke single items later ({key: bool}). Only items the plugin's
        current manifest lists; approving takes the value it lists now."""
        rec = self._record(pid)
        if not isinstance(approved, dict):
            raise PluginError("approved 应为 {设置键: true/false}")
        a = self.active.get(pid)
        if a is None:
            raise PluginError("插件没有启用：先启用它再改默认值")
        listed = {d["key"]: d["value"] for d in a.c.get("defaults") or []}
        cur = dict((self.reg.get(pid) or rec).get("defaults_approved") or {})
        for k, yes in approved.items():
            if k not in listed:
                raise PluginError(f"这个插件没有申请 {k} 的默认值")
            if yes:
                other = next((p for p in self.active if p != pid and k in self.applied_defaults(p)), None)
                if other:
                    raise PluginError(f"{k} 的默认值已经由插件 {other} 设置了")
                cur[k] = listed[k]
            else:
                cur.pop(k, None)
        self.reg.update(pid, defaults_approved=cur)
        self.reg.log(pid, "defaults approved: " + (", ".join(sorted(cur)) or "none"))
        self._changed()
        return {"ok": True, "id": pid, "approved": sorted(self.applied_defaults(pid))}

    # ================================================================== settings
    def _schema(self, pid: str) -> list[dict]:
        a = self.active.get(pid)
        if a is not None:
            return list(a.c.get("settings") or [])
        rec = self._record(pid)
        try:
            raw = mf.read_manifest(self._root_of(rec))
            m = mf.validate(raw, self._root_of(rec), source=rec.get("source", "installed"))
            return list(m["contributes"].get("settings") or [])
        except Exception:  # noqa: BLE001
            return []

    def settings_values(self, pid: str) -> dict:
        from .. import settings
        stored = settings.store().plugin_values(pid)
        out = {}
        for s in self._schema(pid):
            if s["type"] == "secret":
                out[s["key"]] = ""   # in the Keychain (ctx.secrets / plugins.settings_set), never in settings.json
                continue
            v = stored.get(s["key"], s.get("default"))
            try:
                out[s["key"]] = mf.coerce_setting(s, v)
            except ValueError:
                out[s["key"]] = s.get("default")
        return out

    def settings_get(self, pid: str) -> dict:
        self._record(pid)
        schema = self._schema(pid)
        return {"id": pid, "schema": schema, "values": self.settings_values(pid),
                "secrets": {s["key"]: False for s in schema if s["type"] == "secret"}}

    def settings_set(self, pid: str, values: dict) -> dict:
        from .. import settings
        if not isinstance(values, dict):
            raise PluginError("values 应为对象")
        self._record(pid)
        schema = {s["key"]: s for s in self._schema(pid)}
        clean: dict[str, Any] = {}
        for k, v in values.items():
            s = schema.get(k)
            if s is None:
                raise PluginError(f"这个插件没有设置项 {k}")
            if s["type"] == "secret":
                raise PluginError(f"{s['label']}：密钥类设置存在钥匙串里，不写进 settings.json（在 设置 › 插件 里填写）")
            try:
                clean[k] = mf.coerce_setting(s, v)
            except ValueError as e:
                raise PluginError(str(e)) from None
        before = self.settings_values(pid)
        settings.store().set_plugin_values(pid, {k: (None if v == schema[k].get("default") else v) for k, v in clean.items()})
        after = self.settings_values(pid)
        changed = sorted(k for k in after if after[k] != before.get(k))
        if changed:
            self.reg.log(pid, f"settings changed: {', '.join(changed)}")
            if self._runtime is not None:
                self._runtime.settings_changed(pid, changed)
            self._changed()
        return {"ok": True, "values": after, "changed": changed}

    # ================================================================== contributions, read by the subsystems
    def brain_tools(self) -> list["Tool"]:
        self.ensure_loaded()
        out = []
        for a in list(self.active.values()):
            for spec in a.tools():
                if "brain" not in spec["scopes"]:
                    continue
                try:
                    out.append(contrib.brain_tool(a, spec))
                except Exception:  # noqa: BLE001
                    log.exception("plugin %s: tool %s failed to build", a.id, spec.get("name"))
        return out

    def tool_names(self) -> dict[str, str]:
        self.ensure_loaded()
        return {t["name"]: a.id for a in self.active.values() for t in a.tools()}

    def catalog(self) -> list[dict]:
        """Plugin tools for 设置 › 工具与技能 (read-only there; managed in 设置 › 插件)."""
        self.ensure_loaded()
        out = []
        for a in self.active.values():
            for t in a.tools():
                front_via = None
                if "front" in t["scopes"]:
                    cmds = [c["prefix"] for c in (a.c.get("front") or {}).get("commands") or [] if c["tool"] == t["name"]]
                    front_via = (f"前台：说「{cmds[0]}…」，或 " if cmds else "前台：") + f"delegate_task 写「用工具：{t['name']} 要传的内容」。"
                out.append({"name": t["name"], "description": t["description"], "schema": t["params"], "kind": t["kind"],
                            "category": t.get("category") or a.name[:12], "scopes": t["scopes"], "source": a.origin,
                            "plugin": a.id, "plugin_name": a.name, "risk": contrib.effective_risk(t), "enabled": True,
                            "protected": True, "front_via": front_via})
        return out

    def skill_dirs(self) -> list[tuple[Path, str, str]]:
        """(folder, origin, scope) for each skill of an active plugin."""
        if not self._loaded:
            self.ensure_loaded()
        out = []
        for a in list(self.active.values()):
            for s in a.c.get("skills") or []:
                out.append((a.root / s["path"], a.origin, s["scope"]))
        return out

    def _front_tool(self, name: str) -> tuple[contrib.Active, dict] | None:
        for a in self.active.values():
            spec = a.tool(name)
            if spec is not None:
                return a, spec
        return None

    def front_tools(self) -> list[tuple[contrib.Active, dict]]:
        self.ensure_loaded()
        return [(a, t) for a in self.active.values() for t in a.tools() if "front" in t["scopes"]]

    async def run_front(self, name: str, text: str, *, arg: str | None = None, via_command: bool = False) -> Any:
        """A plugin tool called from the voice front (用工具：name … or a plugin command)."""
        self.ensure_loaded()
        hit = self._front_tool(name)
        if hit is None:
            raise contrib.PluginToolError(f"前台没有叫 {name} 的工具")
        a, spec = hit
        if not via_command and "front" not in spec["scopes"]:
            raise contrib.PluginToolError(f"{name} 只给大脑用，前台不能直接调用")
        values = a.settings()
        args = contrib.prepare_args(spec, contrib.front_args(spec, text, arg), values)
        why = contrib.front_blocked(spec, args, values)
        if why:
            raise contrib.PluginToolError(why)
        return await contrib.run_tool(a, spec, args)

    def match_command(self, text: str) -> tuple[contrib.Active, dict, str] | None:
        """A plugin's front command at the start of the text: (plugin, command, the rest)."""
        self.ensure_loaded()
        t = (text or "").lstrip()
        key = t.replace(":", "：").lower()
        for a in self.active.values():
            for cmd in (a.c.get("front") or {}).get("commands") or []:
                p = mf._prefix_key(cmd["prefix"])
                if key.startswith(p):
                    return a, cmd, t[len(cmd["prefix"].strip()):].lstrip(" :：,，")
                if cmd["prefix"].endswith(" ") and key.startswith(p.rstrip()):
                    return a, cmd, t[len(cmd["prefix"].rstrip()):].lstrip(" :：,，")
        return None

    def prompt_block(self, target: str) -> str:
        """Plugin pieces for one prompt (persona · brain_system · front_task), in install order; the front's total is
        capped (docs/11 §4.1) — what doesn't fit is cut and noted on the plugin's page."""
        self.ensure_loaded()
        limit = mf.FRONT_PROMPT_CHARS if target == "front_task" else mf.BRAIN_PROMPT_CHARS * 3
        parts, used = [], 0
        for a in list(self.active.values()):
            for p in (a.c.get("prompts") or {}).get("append") or []:
                if p["target"] != target:
                    continue
                text = p["text"]
                if used + len(text) > limit:
                    keep = max(0, limit - used)
                    note = f"{target} 的插件提示词超过 {limit} 字，后面的被截掉了"
                    if note not in self.notes.setdefault(a.id, []):
                        self.notes[a.id].append(note)
                        log.warning("plugin %s: %s", a.id, note)
                    if keep < 20:
                        continue
                    text = text[:keep] + "…"
                used += len(text)
                parts.append(contrib.front_section(a, text) if target == "front_task" else contrib.prompt_section(a, text))
        return "\n\n".join(parts)

    def prompt_overrides(self, target: str) -> list[dict]:
        """Every active plugin's override of one prompt (persona · front_task), the winner first: higher `priority`
        wins, a tie goes to the smaller plugin id (deterministic, whatever the install / switch-on order)."""
        self.ensure_loaded()
        out = [{"plugin": a.id, "plugin_name": a.name, "id": o["id"], "priority": o["priority"], "text": o["text"]}
               for a in list(self.active.values()) for o in (a.c.get("prompts") or {}).get("override") or []
               if o["target"] == target]
        return sorted(out, key=lambda x: (-x["priority"], x["plugin"]))

    def prompt_override(self, target: str) -> dict | None:
        """The plugin override in effect for a prompt — if the user hasn't edited it (settings.prompt_effective)."""
        if target not in mf.OVERRIDE_TARGETS:
            return None
        hits = self.prompt_overrides(target)
        return hits[0] if hits else None

    def _override_in_effect(self, pid: str, target: str) -> str:
        """"yes" · "user" (the user's own edit wins) · "plugin:<id>" (another plugin's higher priority wins)."""
        from .. import settings as settings_mod
        if settings_mod.store().prompt_modified(target):
            return "user"
        w = self.prompt_override(target)
        return "yes" if w and w["plugin"] == pid else f"plugin:{w['plugin']}" if w else "no"

    def override_effects(self, m: dict) -> list[dict]:
        """For the approval sheet: what each prompt override of manifest `m` would do to the prompt actually used —
        whether it wins (the user's own edit and a higher-priority plugin beat it), and a diff of that prompt before /
        after. A target the new version stops overriding is listed too (the prompt goes back)."""
        from .. import settings as settings_mod
        st = settings_mod.store()
        mine = {o["target"]: o for o in (m.get("contributes") or {}).get("prompts", {}).get("override") or []}
        old = self._current_manifest(m["id"]) if m["id"] in self.active else None
        old_t = {o["target"] for o in ((old or {}).get("contributes") or {}).get("prompts", {}).get("override") or []}
        out = []
        for target in mf.OVERRIDE_TARGETS:
            if target not in mine and target not in old_t:
                continue
            before, src = st.prompt_effective(target)
            o = mine.get(target)
            others = [x for x in self.prompt_overrides(target) if x["plugin"] != m["id"]]
            cands = others + ([{"plugin": m["id"], "plugin_name": m["name"], "priority": o["priority"], "text": o["text"]}] if o else [])
            cands.sort(key=lambda x: (-x["priority"], x["plugin"]))
            if src == "user":
                after, wins, why = before, False, "你自己改过这段提示词：你的版本优先，插件的覆盖不生效（恢复默认后才生效）"
            elif cands:
                after = cands[0]["text"]
                wins = o is not None and cands[0]["plugin"] == m["id"]
                why = ("生效" if wins else f"插件「{cands[0]['plugin_name']}」的优先级更高（{cands[0]['priority']}），这条暂不生效"
                       if o else f"不再覆盖；改用插件「{cands[0]['plugin_name']}」的版本")
            else:
                after, wins, why = st.prompt_default(target), False, "不再覆盖：恢复默认提示词"
            out.append({"target": target, "title": TARGET_NAMES.get(target, target), "priority": o["priority"] if o else None,
                        "removed": o is None, "wins": wins, "why": why, "chars": len(o["text"]) if o else 0,
                        "text": o["text"][:400] if o else "", "diff": _lines_diff(before, after, limit=2000)})
        return out

    def rules(self) -> list[tuple[str, str]]:
        """(rule, plugin name) for every active plugin's rules, in install order."""
        self.ensure_loaded()
        return [(r, a.name) for a in list(self.active.values()) for r in (a.c.get("prompts") or {}).get("rules") or []]

    def front_commands_block(self) -> str:
        self.ensure_loaded()
        lines = []
        for a in self.active.values():
            for cmd in (a.c.get("front") or {}).get("commands") or []:
                spec = a.tool(cmd["tool"]) or {}
                usage = cmd.get("usage") or f"{cmd['prefix']}{'…'}"
                lines.append(f"- {usage}（{(spec.get('description') or '')[:40]}）")
        tools = [t for a, t in self.front_tools() if not any(c["tool"] == t["name"] for c in (a.c.get("front") or {}).get("commands") or [])]
        out = []
        if lines:
            out.append("插件命令（用户这样说时，原话放进 delegate_task 的 task，直接执行、很快）：\n" + "\n".join(lines[:12]))
        if tools:
            out.append("插件工具（delegate_task 写“用工具：工具名 要传的内容”）：\n"
                       + "\n".join(f"- {t['name']}：{t['description'][:60]}" for t in tools[:12]))
        return "\n".join(out)

    # ================================================================== cards (docs/11 §4.2)
    def _fire(self, method: str, **kw: Any) -> bool:
        """Tell the app something without waiting (only when it is there and a loop runs)."""
        b = self.bridge
        if b is None or not getattr(getattr(b, "connected", None), "is_set", lambda: False)():
            return False
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return False
        b.fire(method, **kw)
        return True

    async def show_template(self, pid: str, tid: str, values: Any, card_id: str | None = None) -> str:
        """Fill one of a plugin's card templates and show it (or update card_id); the card is remembered as the plugin's."""
        a = self.active.get(pid)
        if a is None:
            raise contrib.PluginToolError("插件已停用")
        tpl = a.card(tid)
        if tpl is None:
            raise contrib.PluginToolError(f"插件里没有卡片模板 {tid}")
        spec = cards_mod.instantiate(tpl, values, f"{a.origin}:{tid}")
        return await self.show_spec(spec, card_id)

    async def show_spec(self, spec: dict, card_id: str | None = None) -> str:
        b = self.bridge
        if b is None or not getattr(getattr(b, "connected", None), "is_set", lambda: False)():
            raise contrib.PluginToolError("现在显示不了卡片（App 还没连上）")
        from ..bridge import BridgeError
        try:
            r = await b.call("ui.card", card=spec, id=card_id)
        except BridgeError as e:
            raise contrib.PluginToolError(f"卡片没显示出来：{e}") from None
        cid = str((r or {}).get("id") or card_id or "")
        if cid:
            self.card_origins[cid] = spec.get("origin") or ""
            pid = str(spec.get("origin") or "").split(":")[1] if str(spec.get("origin") or "").startswith("plugin:") else ""
            if pid:
                self.reg.log(pid, f"card {cid} shown ({spec.get('origin')})")
        return cid

    def card_owner(self, cid: Any, spec: Any = None) -> str | None:
        """The plugin origin of a card: what this run showed, else what the spec says (a card put back after a restart)."""
        o = self.card_origins.get(cid) if isinstance(cid, str) else None
        if not o and isinstance(spec, dict):
            o = spec.get("origin")
        return o if isinstance(o, str) and o.startswith("plugin:") else None

    # ---- card sets (presets, docs/11 §5)
    def presets(self) -> list[dict]:
        """The card sets of every active plugin, for 设置 › 卡片 › 预设."""
        self.ensure_loaded()
        return [_set_public(a, cs) for a in self.active.values() for cs in a.c.get("cardSets") or []]

    async def place_preset(self, pid: str, set_id: str, *, show: bool = True) -> dict:
        """Put a card set on the desktop: its cards become saved cards marked plugin:<id>:<set> (one the user already
        has stays as they left it — size, place, title, store), several of them in one collection. The app keeps them
        like any saved card: on screen, tucked, restored after a restart."""
        self.ensure_loaded()
        a = self.active.get(pid)
        if a is None:
            raise PluginError("插件没有启用")
        cs = next((x for x in a.c.get("cardSets") or [] if x["id"] == set_id), None)
        if cs is None:
            raise PluginError(f"插件里没有卡片整套 {set_id}")
        origin = f"{a.origin}:{set_id}"
        preset = cs["preset"]
        cards = [{**c, "spec": {**c["spec"], "origin": origin}} for c in preset["cards"]]
        b = self.bridge
        if b is None or not getattr(getattr(b, "connected", None), "is_set", lambda: False)():
            raise PluginError("App 还没连上，等一下再放")
        from ..bridge import BridgeError
        try:
            r = await b.call("cards.preset_place", origin=origin, title=cs["title"], cards=cards, show=show,
                             collection=preset.get("kind") == "collection" and len(cards) > 1)
        except BridgeError as e:
            raise PluginError(f"卡片没放上去：{e}") from None
        r = r if isinstance(r, dict) else {}
        for cid in r.get("shown") or []:
            if isinstance(cid, str):
                self.card_origins[cid] = origin
        self._mark(pid, presets={**(self._record(pid).get("presets") or {}), set_id: {"version": a.manifest["version"], "at": time.time()}})
        a.log(f"card set {set_id} placed ({r.get('added', 0)} new, {len(cards)} in the set)")
        return {"ok": True, "id": pid, "set": set_id, **r}

    async def flush_auto(self) -> list[str]:
        """Card sets with autoShow that haven't been shown yet: show them now (the app is there). Also finish card
        clean-ups an uninstall asked for while the app wasn't connected."""
        done = []
        for prefix in list(self.reg._data.get("card_cleanup") or []):
            if await self._call_remove(prefix):
                self.reg._data["card_cleanup"] = [x for x in self.reg._data.get("card_cleanup") or [] if x != prefix]
                self.reg.save()
        while self._auto:
            pid, sid = self._auto.pop(0)
            if pid not in self.active:
                continue
            try:
                await self.place_preset(pid, sid)
            except PluginError as e:
                log.info("plugin %s: auto-showing %s failed: %s", pid, sid, e)
                continue
            rec = self._record(pid)
            self._mark(pid, autoshown=sorted(set(rec.get("autoshown") or []) | {sid}))
            done.append(f"{pid}:{sid}")
        return done

    def kick(self) -> None:
        """The app is (back) there: run what waits for it (autoShow sets, card clean-ups)."""
        if not self._auto and not self.reg._data.get("card_cleanup"):
            return
        b = self.bridge
        if b is None or not getattr(getattr(b, "connected", None), "is_set", lambda: False)():
            return
        try:
            asyncio.get_running_loop().create_task(self.flush_auto())
        except RuntimeError:
            pass

    async def _call_remove(self, prefix: str) -> bool:
        b = self.bridge
        if b is None or not getattr(getattr(b, "connected", None), "is_set", lambda: False)():
            return False
        from ..bridge import BridgeError
        try:
            await b.call("cards.preset_remove", origin_prefix=prefix)
            return True
        except BridgeError:
            return False

    def _remove_cards(self, pid: str) -> str:
        """The saved cards this plugin's card sets made (origin plugin:<id>:…) go, with their windows; the user's own
        saved cards are never touched. Without the app right now: done the next time it connects."""
        prefix = f"plugin:{pid}:"
        if self._fire("cards.preset_remove", origin_prefix=prefix):
            return "removed"
        pending = list(self.reg._data.get("card_cleanup") or [])
        if prefix not in pending:
            self.reg._data["card_cleanup"] = pending + [prefix]
            self.reg.save()
        return "pending"

    def _mark(self, pid: str, **fields: Any) -> None:
        """Note something in a plugin's record (a built-in without one gets one)."""
        rec = self.reg.get(pid)
        if rec is None:
            rec = self._record(pid)
            self.reg.put({**rec, **fields})
        else:
            self.reg.update(pid, **fields)

    def _cards_off(self, pid: str) -> None:
        """A plugin went off: its cards on screen say so, and their tool buttons stop working (docs/11 §6.3)."""
        for cid, o in list(self.card_origins.items()):
            if o.startswith(f"plugin:{pid}:"):
                self._fire("ui.card_patch", id=cid, ops=[{"op": "meta", "value": "插件已停用"}, {"op": "plugin_off"}])

    def resolve_card_action(self, cid: Any, action: dict, spec: Any = None) -> dict | None:
        """What a `tool` button on a plugin card may do. None: not a plugin card (the usual routes apply)."""
        origin = self.card_owner(cid, spec)
        tool = action.get("tool") if isinstance(action, dict) else None
        if origin is None or not isinstance(tool, str):
            return None
        self.ensure_loaded()
        pid = origin.split(":")[1]
        args = dict(action.get("args")) if isinstance(action.get("args"), dict) else {}
        for k, v in (action.get("values") or {}).items() if isinstance(action.get("values"), dict) else ():
            args.setdefault(k, v)   # what the user typed into the card's fields
        a = self.active.get(pid)
        if a is None:
            return {"status": "disabled", "plugin": pid, "tool": tool,
                    "message": "这个卡片的插件已停用，按钮暂时不能用（在 设置 › 插件 里启用）"}
        spec_t = a.tool(tool)
        if spec_t is not None:
            values = a.settings()
            try:
                args = contrib.prepare_args(spec_t, args, values)
            except contrib.PluginToolError as e:
                return {"status": "refused", "plugin": pid, "tool": tool, "message": str(e)}
            risk = contrib.effective_risk(spec_t, args, values)
            return {"status": "plugin", "plugin": pid, "tool": tool, "args": args, "risk": risk, "spec": spec_t}
        if tool in self.tool_names():
            return {"status": "refused", "plugin": pid, "tool": tool,
                    "message": f"插件「{a.name}」的卡片只能调用它自己的工具，不能调用 {tool}"}
        t = self.registry_get(tool) if self.registry_get else None
        if t is None:
            return {"status": "refused", "plugin": pid, "tool": tool, "message": f"没有叫 {tool} 的工具"}
        return {"status": "builtin", "plugin": pid, "tool": tool, "args": args, "risk": getattr(t, "risk", "L1") or "L1"}

    async def card_action(self, cid: Any, action: dict, spec: Any, submit: Callable[..., Any] | None = None) -> dict | None:
        """A `tool` button pressed on a plugin card (conductor.on_ui_action). The plugin's own L0 / L1 tools run here
        (a card tool refreshes the card in place); anything L2 — or a built-in tool — goes to the brain, whose tool
        checks ask the user first (ask_user), exactly as if the user had asked for it. None: not a plugin card."""
        from .. import settings
        r = self.resolve_card_action(cid, action, spec)
        if r is None:
            return None
        title = (spec or {}).get("title") if isinstance(spec, dict) else None
        label = action.get("label") or r["tool"]
        if r["status"] in ("disabled", "refused"):
            log.info("plugin card %s: %s button %s: %s", cid, r["status"], r["tool"], r["message"])
            self._fire("ui.status", text=r["message"])
            if r["status"] == "refused" and r["plugin"] in self.active:
                self.reg.log(r["plugin"], f"card button {r['tool']} refused: {r['message']}")
            return r
        a = self.active.get(r["plugin"])
        brain = r["status"] == "builtin" or r["risk"] == "L2" or (
            r["status"] == "plugin" and contrib.needs_act_confirm(r["spec"]) and settings.get("behavior.confirm_all"))
        if brain:
            note = ("这是有后果的操作：先用 ask_user（risk=\"L2\"）一句话说明要做什么，用户同意后再调用。" if r["risk"] == "L2"
                    else "按工具本身的规则调用（需要确认的先 ask_user）。")
            text = (f"卡片「{title or cid}」上点了「{label}」：调用工具 {r['tool']}，参数 "
                    f"{json.dumps(r['args'], ensure_ascii=False)}。{note}")
            if submit is not None:
                submit(text, [], origin="card", ui={"card": cid, "action": action, "spec": spec})
            if a is not None:
                a.log(f"card button {r['tool']} → brain ({r['risk']})")
            return {**r, "status": "brain", "text": text}
        assert a is not None
        try:
            if r["spec"]["kind"] == "card":   # a card tool on a card: refresh that card in place
                new = await self.show_template(a.id, r["spec"]["card"], r["args"], cid if isinstance(cid, str) else None)
                return {**r, "status": "ran", "card_id": new}
            out = await contrib.run_tool(a, r["spec"], r["args"])
        except (contrib.PluginToolError, cards_mod.SlotError) as e:
            self._fire("ui.status", text=f"没做成：{e}")
            return {**r, "status": "failed", "message": str(e)}
        if submit is not None:   # the result goes to the brain, which updates the card
            submit(f"卡片「{title or cid}」上的按钮「{label}」运行了插件「{a.name}」的工具 {r['tool']}，结果："
                   f"{contrib.wrap_untrusted(a, out)}。需要的话用 ui_card(id=\"{cid}\", card=…) 把卡片更新到最新；不用说话。",
                   [], origin="card", ui={"card": cid, "action": action, "spec": spec})
        return {**r, "status": "ran", "result": out}

    # ================================================================== events (docs/11 §4.3; events.py)
    def event_targets(self, topic: str, only: str | None = None) -> list[str]:
        """Active code plugins that list `topic` in contributes.events and hold its permission."""
        from .runtime import event_permission
        out = []
        for pid, a in list(self.active.items()):
            if only is not None and pid != only:
                continue
            if not a.manifest.get("runtime") or topic not in (a.c.get("events") or []):
                continue
            if event_permission(topic, set(a.manifest.get("permissions") or [])) is None:
                out.append(pid)
        return out

    def emit_event(self, topic: str, data: dict | None = None, *, only: str | None = None) -> list[str]:
        """Queue `topic` for every plugin that may have it (fire-and-forget; per-plugin order kept by its host).
        Returns the plugin ids it was queued for. Never raises, never waits; needs a running loop."""
        from . import events as ev
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return []
        targets = self.event_targets(topic, only)
        if not targets:
            return []
        if topic == "lifecycle.shutdown":
            targets = [p for p in targets if self._runtime is not None and p in self._runtime.hosts
                       and self._runtime.hosts[p].alive()]
        body = ev.payload(topic, data)
        sent = []
        rt = self.runtime
        for pid in targets:
            try:
                a = self.active.get(pid)
                if a is None:
                    continue
                h = rt.host(a)
                if h.state == "error" or rt.closed:
                    continue
                h.enqueue_event(topic, dict(body))
                sent.append(pid)
            except Exception:  # noqa: BLE001
                log.exception("plugins: queueing %s for %s failed", topic, pid)
        return sent

    def _automations_public(self, a: contrib.Active) -> list[dict]:
        from .schedule import schedule_text
        nxt = self.scheduler.info(a.id) if self.scheduler is not None else []
        by_id = {x["id"]: x for x in nxt}
        return [{"id": x["id"], "title": x.get("title") or x["id"], "when": schedule_text(x), "run": x.get("run"),
                 "condition": x.get("condition") or {}, **({k: by_id[x["id"]].get(k) for k in ("next", "last", "outcome", "runs")}
                                                          if x["id"] in by_id else {})}
                for x in a.c.get("automations") or []]

    # ================================================================== change
    def _changed(self, bump_only: bool = False) -> None:
        self.rev += 1
        moved = self._sync_defaults() | self._voice_fallback()
        if moved:
            for fn in list(self.settings_listeners):
                try:
                    fn(moved)
                except Exception:  # noqa: BLE001
                    log.exception("plugin settings listener failed")
        self.kick()
        # the app's theme list (Theme.swift) and plugin idle acts (PluginActs.swift)
        self._fire("plugins.push", rev=self.rev, themes=self.themes(), appearance=self.appearance())
        if bump_only and not self.listeners:
            return
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.exception("plugin listener failed")


def _template_public(a: contrib.Active, t: dict, uses: dict[str, int]) -> dict:
    return {"key": f"{a.id}:{t['id']}", "plugin_id": a.id, "plugin_name": a.name, "plugin_version": a.manifest.get("version") or "",
            "plugin_enabled": True, "id": t["id"], "name": t["name"], "description": t["description"],
            "color": t.get("color") or "", "triggers": [dict(x) for x in t["triggers"]], "perms": dict(t["perms"]),
            "perms_text": mf.connector_perms_text(t["perms"]), "callback_url": t["callback_url"], "created": uses.get(t["id"], 0)}


def _card_public(t: dict) -> dict:
    return {"id": t["id"], "title": t["title"], "description": t.get("description") or "", "sigil": t.get("sigil") or "",
            "slots": t.get("slots") or {}, "file": t.get("file") or ""}


def _service_owners() -> dict[str, str]:
    """name → owner of every card service (read from services.json when genie-core's Services isn't up: creating it
    here would reap the running core's services)."""
    from .. import services as svc_mod
    if svc_mod._services is not None:
        return {n: e.get("owner") or "" for n, e in svc_mod._services.entries.items()}
    try:
        data = json.loads((config_mod.SUPPORT / "services" / "services.json").read_text("utf-8"))
        return {n: (e or {}).get("owner") or "" for n, e in (data.get("services") or {}).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def _service_public(sv: dict) -> dict:
    return {"name": sv["name"], "full": sv["full"], "svc": f"svc://{sv['full']}/", "title": sv["title"], "cmd": sv["cmd"],
            "health": sv["health"], "env": sv["env"], "files": [{"path": f["path"], "sha256": f["sha256"]} for f in sv["file_list"]]}


def _set_public(a: contrib.Active, cs: dict) -> dict:
    p = cs.get("preset") or {}
    return {"plugin": a.id, "plugin_name": a.name, "id": cs["id"], "title": cs["title"], "description": cs.get("description") or "",
            "autoShow": bool(cs.get("autoShow")), "kind": p.get("kind") or "collection", "origin": f"{a.origin}:{cs['id']}",
            "cards": [{"key": c["key"], "title": c["title"], "kind": (c.get("spec") or {}).get("kind") or "panel"} for c in p.get("cards") or []]}


def _lines_diff(old: str, new: str, limit: int = 3000) -> str:
    import difflib
    if old == new:
        return ""
    d = "\n".join(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=1))
    d = "\n".join(d.splitlines()[2:])   # without the ---/+++ header
    return d if len(d) <= limit else d[:limit] + "\n…"


def update_diff(old: dict | None, new: dict) -> dict:
    """What an update changes, for the person approving it (docs/11 §6.4): permissions, prompt pieces (a diff per
    target), rules, tools, voice commands, card templates and sets, services (command / env / health / file hashes),
    the theme and the settings. Empty sections are left out."""
    if old is None:
        return {"unknown": True}
    oc, nc = old.get("contributes") or {}, new.get("contributes") or {}
    out: dict[str, Any] = {}
    op, np_ = set(old.get("permissions") or []), set(new.get("permissions") or [])
    if op != np_:
        out["permissions"] = {"added": [{"perm": p, "text": mf.permission_text(p)[0], "high": mf.permission_text(p)[1]} for p in sorted(np_ - op)],
                              "removed": sorted(op - np_)}
    prompts = {}
    for target in mf.PROMPT_TARGETS:
        o = "\n\n".join(p["text"] for p in (oc.get("prompts") or {}).get("append") or [] if p["target"] == target)
        n = "\n\n".join(p["text"] for p in (nc.get("prompts") or {}).get("append") or [] if p["target"] == target)
        d = _lines_diff(o, n)
        if d:
            prompts[target] = d
    if prompts:
        out["prompts"] = prompts
    oov = {o["target"]: o for o in (oc.get("prompts") or {}).get("override") or []}
    nov = {o["target"]: o for o in (nc.get("prompts") or {}).get("override") or []}
    ovr = {}
    for target in sorted(oov.keys() | nov.keys()):
        o, n = oov.get(target), nov.get(target)
        if o == n:
            continue
        ovr[target] = {"change": "added" if o is None else "removed" if n is None else "changed",
                       "priority": {"from": (o or {}).get("priority"), "to": (n or {}).get("priority")},
                       "diff": _lines_diff((o or {}).get("text") or "", (n or {}).get("text") or "")}
    if ovr:
        out["overrides"] = ovr
    orules, nrules = (oc.get("prompts") or {}).get("rules") or [], (nc.get("prompts") or {}).get("rules") or []
    if orules != nrules:
        out["rules"] = {"added": [r for r in nrules if r not in orules], "removed": [r for r in orules if r not in nrules]}

    def keyed(items: list, key: str, fields: tuple[str, ...]) -> dict | None:
        o = {x[key]: x for x in items[0]}
        n = {x[key]: x for x in items[1]}
        ch = [k for k in o.keys() & n.keys() if any(o[k].get(f) != n[k].get(f) for f in fields)]
        r = {"added": sorted(n.keys() - o.keys()), "removed": sorted(o.keys() - n.keys()), "changed": sorted(ch)}
        return r if any(r.values()) else None

    for name, key, fields in (("tools", "name", ("kind", "url", "method", "command", "entry", "function", "risk", "scopes", "card", "description")),
                              ("cards", "id", ("spec", "slots")), ("cardSets", "id", ("preset", "autoShow")),
                              ("settings", "key", ("type", "default", "choices", "min", "max")),
                              ("automations", "id", ("kind", "every", "cron", "at", "weekday", "run", "condition")),
                              ("voice", "id", ("name", "sha256", "license", "source", "lang"))):
        r = keyed((oc.get(name) or [], nc.get(name) or []), key, fields)
        if r:
            out[name] = r
    r = keyed(((oc.get("appearance") or {}).get("idleActs") or [], (nc.get("appearance") or {}).get("idleActs") or []),
              "id", ("name", "base", "duration", "tint"))
    if r:
        out["idleActs"] = r
    r = keyed((oc.get("connectors") or [], nc.get("connectors") or []), "id",
              ("name", "description", "color", "triggers", "perms", "callback_url"))
    if r:
        out["connectors"] = r
    ou, nu = (oc.get("ui") or {}).get("settings"), (nc.get("ui") or {}).get("settings")
    if ou != nu and not (ou and nu and ou.get("sha256") == nu.get("sha256") and ou.get("title") == nu.get("title")
                         and ou.get("panel") == nu.get("panel")):
        out["ui"] = {"change": "added" if not ou else "removed" if not nu else "changed",
                     "from": ou.get("panel") if ou else None, "to": nu.get("panel") if nu else None}
    oev, nev = oc.get("events") or [], nc.get("events") or []
    if set(oev) != set(nev):
        out["events"] = {"added": sorted(set(nev) - set(oev)), "removed": sorted(set(oev) - set(nev))}
    r = keyed(((oc.get("front") or {}).get("commands") or [], (nc.get("front") or {}).get("commands") or []), "prefix", ("tool", "arg"))
    if r:
        out["commands"] = r
    osv = {s["full"]: s for s in oc.get("services") or []}
    nsv = {s["full"]: s for s in nc.get("services") or []}
    services = []
    for n in sorted(osv.keys() | nsv.keys()):
        o, s = osv.get(n), nsv.get(n)
        if o is None or s is None:
            services.append({"name": n, "change": "added" if o is None else "removed", **({"cmd": s["cmd"]} if s else {})})
            continue
        item: dict[str, Any] = {"name": n, "change": "changed"}
        if o["cmd"] != s["cmd"]:
            item["cmd"] = {"from": o["cmd"], "to": s["cmd"]}
        if o.get("health") != s.get("health"):
            item["health"] = {"from": o.get("health"), "to": s.get("health")}
        if o.get("env") != s.get("env"):
            oe, ne = o.get("env") or {}, s.get("env") or {}
            item["env"] = {k: {"from": oe.get(k), "to": ne.get(k)} for k in sorted(oe.keys() | ne.keys()) if oe.get(k) != ne.get(k)}
        of = {f["path"]: f["sha256"] for f in o["file_list"]}
        nf = {f["path"]: f["sha256"] for f in s["file_list"]}
        files = [{"path": p, "from": of.get(p), "to": nf.get(p)} for p in sorted(of.keys() | nf.keys()) if of.get(p) != nf.get(p)]
        if files:
            item["files"] = files
        if len(item) > 2:
            services.append(item)
    if services:
        out["services"] = services
    od = {d["key"]: d["value"] for d in oc.get("defaults") or []}
    nd = {d["key"]: d["value"] for d in nc.get("defaults") or []}
    if od != nd:
        out["defaults"] = {"added": [{"key": k, "value": nd[k]} for k in sorted(nd.keys() - od.keys())],
                           "removed": sorted(od.keys() - nd.keys()),
                           "changed": [{"key": k, "from": od[k], "to": nd[k]} for k in sorted(od.keys() & nd.keys()) if od[k] != nd[k]]}
    if oc.get("theme") != nc.get("theme"):
        out["theme"] = {"from": oc.get("theme"), "to": nc.get("theme")}
    if new.get("migrate"):
        out["migrate"] = new["migrate"]
    return out


TARGET_NAMES = {"persona": "人设", "brain_system": "大脑提示词", "front_task": "语音前台提示词"}


def diff_text(diff: dict | None, limit: int = 2400) -> str:
    """An update diff in plain lines (the hub's approval card, Feishu, the CLI)."""
    if not diff:
        return "（没有可见的变化）"
    if diff.get("unknown"):
        return "（读不到旧版本，无法对比）"
    lines: list[str] = []
    p = diff.get("permissions")
    if p:
        lines += [f"+ 权限：{x['text']}{' ⚠' if x['high'] else ''}" for x in p["added"]] + [f"- 权限：{x}" for x in p["removed"]]
    for target, d in (diff.get("prompts") or {}).items():
        lines.append(f"~ {TARGET_NAMES.get(target, target)}：")
        lines += ["    " + ln for ln in d.splitlines()[:30]]
    for target, x in (diff.get("overrides") or {}).items():
        word = {"added": "+", "removed": "-", "changed": "~"}[x["change"]]
        pr = x["priority"]
        prio = (f"优先级 {pr['to']}" if x["change"] == "added" else f"优先级 {pr['from']}" if x["change"] == "removed"
                else f"优先级 {pr['from']} → {pr['to']}" if pr["from"] != pr["to"] else f"优先级 {pr['to']}")
        lines.append(f"{word} 替换{TARGET_NAMES.get(target, target)}（{prio}）：")
        lines += ["    " + ln for ln in (x.get("diff") or "").splitlines()[:30]]
    r = diff.get("rules")
    if r:
        lines += [f"+ 约定：{x}" for x in r["added"]] + [f"- 约定：{x}" for x in r["removed"]]
    for name, word in (("tools", "工具"), ("commands", "语音命令"), ("cards", "卡片模板"), ("cardSets", "卡片整套"), ("settings", "设置"),
                       ("automations", "自动化"), ("voice", "音色"), ("idleActs", "待机小动作")):
        x = diff.get(name)
        if x:
            lines += [f"+ {word} {k}" for k in x["added"]] + [f"- {word} {k}" for k in x["removed"]] + [f"~ {word} {k}" for k in x["changed"]]
    x = diff.get("connectors")
    if x:
        lines += ([f"+ 连接器模板 {k}" for k in x["added"]] + [f"- 连接器模板 {k}（已经添加的连接器保留）" for k in x["removed"]]
                  + [f"~ 连接器模板 {k}（只影响以后添加的连接器）" for k in x["changed"]])
    if diff.get("ui"):
        u = diff["ui"]
        lines.append({"added": f"+ 自定义设置面板 {u['to']}", "removed": "- 自定义设置面板",
                      "changed": f"~ 自定义设置面板 {u['to']}（内容变了）"}[u["change"]])
    e = diff.get("events")
    if e:
        lines += [f"+ 订阅事件 {x}" for x in e["added"]] + [f"- 订阅事件 {x}" for x in e["removed"]]
    for s in diff.get("services") or []:
        if s["change"] != "changed":
            lines.append(f"{'+' if s['change'] == 'added' else '-'} 服务 {s['name']}" + (f"：{s['cmd']}" if s.get("cmd") else ""))
            continue
        lines.append(f"~ 服务 {s['name']}")
        if s.get("cmd"):
            lines.append(f"    命令：{s['cmd']['from']}  →  {s['cmd']['to']}")
        for k, v in (s.get("env") or {}).items():
            lines.append(f"    环境变量 {k}：{v['from']!r} → {v['to']!r}")
        for f in s.get("files") or []:
            lines.append(f"    文件 {f['path']}：{(f['from'] or '（新）')[:12]} → {(f['to'] or '（删）')[:12]}")
    d = diff.get("defaults")
    if d:
        lines += ([f"+ 默认值 {x['key']} = {_vtext(x['value'])}" for x in d["added"]] + [f"- 默认值 {k}" for k in d["removed"]]
                  + [f"~ 默认值 {x['key']}：{_vtext(x['from'])} → {_vtext(x['to'])}" for x in d["changed"]])
    if diff.get("theme"):
        t = diff["theme"]
        lines.append(f"~ 主题：{(t['from'] or {}).get('name') or '无'} → {(t['to'] or {}).get('name') or '无'}")
    if diff.get("migrate"):
        ren = ((diff["migrate"].get("settings") or {}).get("rename") or {})
        lines += [f"~ 迁移设置：{a} → {b}" for a, b in ren.items()]
    out = "\n".join(lines) or "（只有版本号和文件变了）"
    return out if len(out) <= limit else out[:limit] + "\n…"


def _same_path(a: Any, b: Path) -> bool:
    try:
        return bool(a) and Path(str(a)).expanduser().resolve() == Path(b).resolve()
    except OSError:
        return False


def _readme(root: Path) -> str:
    for n in ("README.md", "readme.md", "README.txt"):
        p = root / n
        if p.is_file() and not p.is_symlink():
            return p.read_text(encoding="utf-8", errors="replace")[:8000]
    return ""


def overrides_text(effects: list[dict], limit: int = 1600) -> str:
    """The approval card's lines for prompt overrides: which prompt, priority, whether it takes effect, a short diff."""
    lines = []
    for e in effects:
        head = (f"- 不再替换{e['title']}" if e["removed"] else f"⚠ 替换{e['title']}（优先级 {e['priority']}，{e['chars']} 字）")
        lines.append(f"{head}：{e['why']}")
        lines += ["    " + ln for ln in (e.get("diff") or "").splitlines()[:12]]
    out = "\n".join(lines)
    return out if len(out) <= limit else out[:limit] + "\n…"


def _same(approved: dict, key: str, value: Any) -> bool:
    return key in approved and json.dumps(approved[key], sort_keys=True) == json.dumps(value, sort_keys=True)


def _vtext(v: Any) -> str:
    if isinstance(v, bool):
        return "开" if v else "关"
    if isinstance(v, list):
        return "；".join(str(x) for x in v) if v else "（空）"
    return "（空）" if v in ("", None) else str(v)


def _chosen_defaults(asked: list[dict], choice: Any) -> dict:
    """{key: value} of the asked items the user agreed to. choice: None = all · list of keys · {key: bool}."""
    if choice is None:
        keys = {d["key"] for d in asked}
    elif isinstance(choice, dict):
        keys = {k for k, v in choice.items() if v}
    elif isinstance(choice, (list, tuple, set)):
        keys = {str(k) for k in choice}
    else:
        raise PluginError("defaults 应为设置键列表或 {设置键: true/false}")
    unknown = keys - {d["key"] for d in asked}
    if unknown:
        raise PluginError(f"审批单里没有这些默认值：{', '.join(sorted(unknown))}")
    return {d["key"]: d["value"] for d in asked if d["key"] in keys}


def defaults_text(items: list[dict]) -> str:
    return "\n".join(f"- {d['label']}（{d['key']}）：{d['current_text']} → {d['value_text']}"
                     + ("（你自己设过，不受影响）" if d.get("user_set") else "") for d in items)


def _review(m: dict, root: Path, token: str | None, update: dict | None, *, overrides: list[dict] | None = None,
            defaults: list[dict] | None = None) -> dict:
    """The approval sheet: what it is, what it may do (plain words, high-risk flagged), what it adds, its hash."""
    perms = [{"perm": p, "text": mf.permission_text(p)[0], "high": mf.permission_text(p)[1]} for p in m["permissions"]]
    c = m["contributes"]
    return {
        "token": token, "id": m["id"], "name": m["name"], "version": m["version"], "description": m["description"],
        "author": m.get("author") or {}, "license": m.get("license") or "", "genie": m["genie"],
        "permissions": perms, "high_risk": [p["text"] for p in perms if p["high"]],
        "summary": mf.summary(m), "summary_text": mf.summary_text(m), "hash": m["hash"], "files": len(m["files"]),
        "size": m["size"], "readme": _readme(root)[:4000], "update": update,
        "tools": [{"name": t["name"], "description": t["description"], "kind": t["kind"], "scopes": t["scopes"],
                   "risk": contrib.effective_risk(t), "url": t.get("url"), "command": t.get("command"),
                   "entry": t.get("entry")} for t in c["tools"]],
        "commands": c["front"]["commands"], "skills": c["skills"], "cards": [_card_public(t) for t in c.get("cards") or []],
        "cardSets": [{"id": t["id"], "title": t["title"], "description": t.get("description") or "", "autoShow": t.get("autoShow"),
                      "cards": len((t.get("preset") or {}).get("cards") or [])} for t in c.get("cardSets") or []],
        "services": [_service_public(sv) for sv in c.get("services") or []],
        "theme": c.get("theme"),
        "diff_text": diff_text((update or {}).get("diff")) if update else "",
        "prompts": [{"target": p["target"], "text": p["text"][:400]} for p in c["prompts"]["append"]],
        "rules": c["prompts"]["rules"], "settings": [{"key": s["key"], "label": s["label"], "type": s["type"]} for s in c["settings"]],
        "overrides": overrides or [], "overrides_text": overrides_text(overrides or []),
        "defaults": defaults or [], "defaults_text": defaults_text(defaults or []),
        "voices": [{k: v[k] for k in ("id", "full", "name", "desc", "lang", "license", "source", "file")} for v in c.get("voice") or []],
        "appearance": {"idleActs": [{**x, "base_name": mf.IDLE_ACTS[x["base"]]} for x in (c.get("appearance") or {}).get("idleActs") or []]},
        "ui": {"settings": {"panel": (c.get("ui") or {})["settings"]["panel"], "title": (c.get("ui") or {})["settings"].get("title") or "",
                            "size": (c.get("ui") or {})["settings"]["size"]}} if (c.get("ui") or {}).get("settings") else {},
        "connectors": [{"id": t["id"], "name": t["name"], "description": t["description"], "color": t.get("color") or "",
                        "triggers": t["triggers"], "perms": t["perms"], "perms_text": mf.connector_perms_text(t["perms"]),
                        "callback_url": t["callback_url"]} for t in c.get("connectors") or []],
    }


# ---------------------------------------------------------------------------------------------------- singleton

_mgr: PluginManager | None = None
_mgr_lock = threading.Lock()


def manager() -> PluginManager:
    global _mgr
    with _mgr_lock:
        if _mgr is None:
            _mgr = PluginManager(config_mod.SUPPORT / "plugins", _builtin_dir())
        return _mgr


def use_dir(root: Path, builtin: Path | None | bool = False) -> PluginManager:
    """Point the manager at another folder (tests). builtin=False → no built-in plugins; None → the repo's."""
    global _mgr
    with _mgr_lock:
        _mgr = PluginManager(root, _builtin_dir() if builtin is None else (builtin or None))
    return _mgr


def peek() -> PluginManager | None:
    """The manager if one exists (prompt assembly must not create one in contexts that never use plugins)."""
    return _mgr
