"""Settings window ⇄ genie-core (docs/07).

The app forwards each request as the event `settings.rpc` {id, method, params}; we answer with the app method
`settings.reply` {id, result} or {id, error: {code, message}}, and push `sys.core_status` whenever the status changes.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from . import connectors, feishu, library, memory, settings, voices
from .bridge import Bridge, BridgeError
from .config import Config
from .rpc_plugins import PluginsRPC
from .rpc_toolbox import ToolboxRPC

if TYPE_CHECKING:
    from .conductor import Conductor
    from .o5.front import O5Front

log = logging.getLogger("genie.rpc")

TEST_TIMEOUT = 12.0

CORE_KEYS = {"front.enabled", "front.cua_mode"}
CONNECTOR_KEYS = {"connectors.enabled", "connectors.port", "connectors.lan"}
FEISHU_KEYS = {"feishu.enabled"}
# Read live by the running front (no reconnect needed).
FRONT_LIVE_KEYS = {"front.vad_db", "front.end_silence", "front.max_backlog", "front.sleep_when_deaf"}
FRONT_KEYS = {k for k in settings.SCHEMA if k.startswith(("front.", "asr."))} - CORE_KEYS - FRONT_LIVE_KEYS

MESSAGES = {
    "none": "没有变化",
    "hot": "已保存，下一个任务起生效",
    "front": "已保存，语音会话正在重连",
    "core": "已保存，genie-core 正在重启",
}


class RPCError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _settings_event(changed: set[str], source: str) -> None:
    """docs/11 §4.3: settings.changed to plugins with events:settings — built-in keys only (a plugin's own keys have
    its settings.changed hook), secret keys never: neither their names' values nor the keys themselves."""
    keys = sorted(k for k in changed if not k.startswith("plugin.") and k in settings.SCHEMA and not settings.SCHEMA[k].secret)
    if not keys:
        return
    from .plugins import events as plugin_events
    plugin_events.emit("settings.changed", {"keys": keys, "values": {k: settings.get(k) for k in keys},
                                            "source": source, "scope": "genie"})


class SettingsRPC:
    def __init__(self, bridge: Bridge, cfg: Config, conductor: "Conductor | None" = None, front: "O5Front | None" = None):
        self.bridge = bridge
        self.cfg = cfg
        self.conductor = conductor
        self.front = front
        self._last_status: str | None = None
        self.methods: dict[str, Callable[[dict], Awaitable[Any]]] = {
            "settings.get": self.settings_get,
            "settings.set": self.settings_set,
            "settings.reset": self.settings_reset,
            "settings.test": self.settings_test,
            "settings.models": self.settings_models,
            "prompts.list": self.prompts_list,
            "prompts.set": self.prompts_set,
            "prompts.reset": self.prompts_reset,
            "prompts.preview": self.prompts_preview,
            "memory.list": self.memory_list,
            "memory.add": self.memory_add,
            "memory.update": self.memory_update,
            "memory.delete": self.memory_delete,
            "memory.clear": self.memory_clear,
            "core.status": self.core_status,
            "voices.list": self.voices_list,
            "voices.sample": self.voices_sample,
            "voices.add": self.voices_add,
            "voices.remove": self.voices_remove,
            "library.list": self.library_list,
            "library.search": self.library_search,
            "library.get": self.library_get,
            "library.add": self.library_add,
            "library.update": self.library_update,
            "library.delete": self.library_delete,
            "library.thumb": self.library_thumb,
            "vault.add": self.vault_add,
            "vault.set": self.vault_set,
            "vault.delete": self.vault_delete,
            "vault.info": self.vault_info,
            "connectors.list": self.connectors_list,
            "connectors.create": self.connectors_create,
            "connectors.create_from_template": self.connectors_create_from_template,
            "connectors.update": self.connectors_update,
            "connectors.delete": self.connectors_delete,
            "connectors.rotate": self.connectors_rotate,
            "connectors.snippets": self.connectors_snippets,
            "connectors.pair": self.connectors_pair,
            "connectors.reply": self.connectors_reply,
            "connectors.test": self.connectors_test,
            "integrations.list": self.integrations_list,
            "services.list": self.services_list,
            "services.logs": self.services_logs,
            "services.action": self.services_action,
            "integrations.install": self.integrations_install,
            "integrations.remove": self.integrations_remove,
            "shell.window": self.shell_window,
            "claude.status": self.claude_status,
            "claude.check": self.claude_check,
            "claude.stop": self.claude_stop,
            "feishu.status": self.feishu_status,
            "feishu.begin": self.feishu_begin,
            "feishu.cancel": self.feishu_cancel,
            "feishu.manual": self.feishu_manual,
            "feishu.check": self.feishu_check,
            "feishu.test": self.feishu_test,
            "feishu.unbind": self.feishu_unbind,
            "feishu.bind": self.feishu_bind,
            "feishu.dismiss": self.feishu_dismiss,
        }
        self.toolbox = ToolboxRPC(self, RPCError)          # docs/07 · 工具与技能
        self.methods.update(self.toolbox.methods())
        self.plugins = PluginsRPC(self, RPCError)          # docs/11 · 设置 › 插件
        self.methods.update(self.plugins.methods())
        self._restart_pending = False
        self._cx_rev = 0
        self.settings_rev = 0   # bumped when Genie itself changes a setting (voice, 约定): the settings page reloads

    def attach(self) -> None:
        self.bridge.on("settings.rpc", self.on_rpc)
        memory.store().listeners.append(self._memory_changed)
        library.store().listeners.append(self._memory_changed)
        from . import claude
        claude.runs().listeners.append(self._memory_changed)
        feishu.bot().listeners.append(self._memory_changed)
        if self.conductor is not None:
            self.conductor.settings_rpc = self   # tools change settings through apply_values (voice_set, rule_*)
        self.toolbox.attach()
        self.plugins.attach()
        connectors.hub().listeners.append(self._connectors_changed)
        if self.front is not None:
            self.front.on_state = self.push_status

    # ------------------------------------------------------------------ transport
    async def on_rpc(self, d: dict) -> None:
        rid, method, params = d.get("id"), d.get("method") or "", d.get("params") or {}
        reply: dict[str, Any] = {"id": rid}
        try:
            fn = self.methods.get(method)
            if fn is None:
                raise RPCError("unknown_method", f"未知方法：{method}")
            if not isinstance(params, dict):
                raise RPCError("invalid", "params 应为对象")
            reply["result"] = await self.dispatch(method, params)
        except RPCError as e:
            reply["error"] = {"code": e.code, "message": e.message}
        except Exception as e:  # noqa: BLE001
            log.exception("settings rpc %s failed", method)
            reply["error"] = {"code": "internal", "message": f"{type(e).__name__}: {str(e)[:200]}"}
        try:
            await self.bridge.call("settings.reply", **reply)
        except BridgeError as e:
            log.info("settings.reply failed: %s", e)
        if self._restart_pending:
            await self._reexec()

    async def dispatch(self, method: str, params: dict) -> Any:
        """Run one method, mapping user-facing errors to RPC errors (also used directly by tests)."""
        try:
            return await self.methods[method](params)
        except settings.Invalid as e:
            raise RPCError("invalid", str(e)) from None
        except memory.MemoryError_ as e:
            raise RPCError("invalid", str(e)) from None
        except connectors.ConnectorError as e:
            raise RPCError("invalid", str(e)) from None

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        st = settings.store()
        f = self.front
        if not st.get("front.enabled"):
            front = {"enabled": False, "state": "off", "detail": "前台语音模型已关闭", "model": None}
        elif f is None:   # enabled in settings, but this process started without it (restart pending)
            front = {"enabled": True, "state": "connecting", "detail": "正在启动", "model": None}
        else:
            front = {"enabled": True, "state": f.state, "detail": f.detail, "model": f.model,
                     "voice_check": getattr(f, "voice_check", "none") if f.state == "live" else "none"}
        return {
            "name": settings.name(),
            "front": front,
            "brain": {"configured": self.cfg.has_llm, "model": self.cfg.model,
                      "protocol": self.cfg.llm_protocol, "base_url": self.cfg.llm_base_url},
            "memory": {"count": memory.store().count, "enabled": bool(st.get("memory.enabled"))},
            "toolbox": self.toolbox.status(),
            "plugins": self.plugins.status(),
            "connectors": {**connectors.hub().summary(), "rev": self._cx_rev},
            "library": {"count": library.store().count, "rev": library.store().rev, "enabled": bool(st.get("library.enabled"))},
            "settings_rev": self.settings_rev,
            "shell": {"allow": st.get("shell.allow"), "window_until": _shell_window_until()},
            "claude": _claude_summary(),
            "services": _services_summary(),
            "feishu": feishu.bot().summary(),
        }

    def push_status(self, force: bool = False) -> None:
        s = self.status()
        key = json.dumps(s, sort_keys=True, ensure_ascii=False)
        if not force and key == self._last_status:
            return
        self._last_status = key
        if self.bridge.connected.is_set():
            self.bridge.fire("sys.core_status", **s)

    def _connectors_changed(self) -> None:
        self._cx_rev += 1   # the list, live dots or activity changed: the settings page reloads its panel
        try:
            self.push_status()
        except RuntimeError:
            pass

    def _memory_changed(self) -> None:
        try:
            self.push_status(force=True)   # an edit keeps the count: push anyway so the settings page reloads
        except RuntimeError:   # no running loop (tests)
            pass

    async def core_status(self, p: dict) -> dict:
        lane = getattr(self.conductor, 'skydive', None)
        return {**self.status(), 'runtime': {
            'pid': os.getpid(), 'parent_pid': os.getppid(),
            'cua_mode': settings.cua_mode(),
            'planner': bool(getattr(lane, 'planner', False)),
            'livepilot': getattr(lane, 'livepilot_engine', None) is not None,
            'dry_run': bool(getattr(lane, 'dry_run', False)),
        }}

    # ------------------------------------------------------------------ applying changes
    def _front_live(self) -> bool:
        return self.front is not None and bool(settings.get("front.enabled"))

    def _apply(self, changed: set[str], front_prompt_changed: bool, delay: float = 0.3, source: str = "settings") -> str:
        """Hot-apply what changed and say how it took effect: none | hot | front | core."""
        if not changed and not front_prompt_changed:
            return "none"
        _settings_event(changed, source)
        if 'memory.enabled' in changed and (recent := self._recent_work()):
            recent.configure(settings.store().dir / 'livepilot-recent.json', settings.get('memory.enabled'))
        self.cfg.reload()
        if "plugins.safe_mode" in changed:   # docs/11 §7.6: third-party plugins off / back, live
            from .plugins import manager as plugins_mod
            pm = plugins_mod.peek()
            if pm is not None:
                before = settings.front_prompt()
                pm.apply_safe_mode()
                front_prompt_changed = front_prompt_changed or settings.front_prompt() != before
        if self.conductor is not None:
            self.conductor.brain.max_steps = self.cfg.max_steps
            if actions := getattr(self.conductor, 'action_brain', None):
                actions.max_steps = self.cfg.max_steps
        if changed & CONNECTOR_KEYS:
            asyncio.get_running_loop().create_task(connectors.hub().restart())
        if changed & FEISHU_KEYS:
            asyncio.get_running_loop().create_task(feishu.bot().restart())
        lane = getattr(self.conductor, 'skydive', None)
        if lane and 'front.cua_mode' in changed and settings.chat_only():
            self.conductor.stop_lane()
        if lane and (engine := getattr(lane, 'livepilot_engine', None)):
            if (changed & {'brain.protocol', 'brain.base_url', 'brain.api_key', 'brain.model', 'brain.timeout'}
                    or ('brain.max_tokens' in changed and self.cfg.llm_protocol in ('openai', 'responses'))):
                engine.reconfigure(self.cfg)
            if 'front.cua_screenshot' in changed:
                engine.planner_cfg.screenshot = settings.cua_screenshot()
        if changed & CORE_KEYS:
            self._restart_pending = True
            effect = "core"
        elif self._front_live() and (changed & FRONT_KEYS or front_prompt_changed):
            self.front.reconfigure(restart=True, delay=delay)
            effect = "front"
        else:
            if self.front is not None and changed & (FRONT_KEYS | FRONT_LIVE_KEYS):
                self.front.reconfigure(restart=False)
            effect = "hot"
        self.push_status()
        return effect

    def apply_values(self, values: dict, delay: float = 5.0) -> str:
        """A setting changed from a conversation (voice_set, rule_*): saved and applied like the settings page does,
        except that the voice session reconnects after `delay` — long enough for Genie to say it's done first."""
        before = settings.front_prompt()
        changed = settings.store().set(values)
        if changed:
            self.settings_rev += 1
        return self._apply(changed, settings.front_prompt() != before, delay=delay, source="conversation")

    def _result(self, effect: str, **extra: Any) -> dict:
        return {"ok": True, "effect": effect, "message": MESSAGES[effect], **extra}

    async def _reexec(self) -> None:
        """Replace this process with a fresh genie-core (same pid, so the app keeps supervising it)."""
        self._restart_pending = False
        log.info("restarting genie-core (runtime mode changed)")
        await asyncio.sleep(0.3)   # let the reply reach the app
        for h in logging.getLogger().handlers:
            try:
                h.flush()
            except Exception:  # noqa: BLE001
                pass
        sys.stdout.flush()
        sys.stderr.flush()
        args = [a for a in sys.argv[1:]] or ["run"]
        os.execv(sys.executable, [sys.executable, "-m", "genie_core", *args])

    # ------------------------------------------------------------------ connectors.* (docs/08)
    async def connectors_list(self, p: dict) -> dict:
        return {**connectors.hub().listing(), "templates": self._connector_templates()}

    @staticmethod
    def _connector_templates() -> list[dict]:
        """Connector templates of the enabled plugins (docs/11 §4.4) — declarations only, nothing is created."""
        from .plugins import manager as plugins_mod
        pm = plugins_mod.peek()
        if pm is None:
            return []
        try:
            return pm.connector_templates()
        except Exception:  # noqa: BLE001 — the connectors page must always load
            log.exception("plugin connector templates failed")
            return []

    async def connectors_create_from_template(self, p: dict) -> dict:
        """The user clicked 「添加连接器」 on a plugin's template (设置 › 连接, or the CLI). Plugin code can't call this:
        it has no settings RPC. The result is an ordinary connector (own token, permissions, rate limits, audit) that
        remembers which plugin / template it came from and stays when the plugin is disabled or uninstalled."""
        from .plugins import manager as plugins_mod
        from .plugins.manager import PluginError
        pid, tid = str(p.get("plugin") or "").strip(), str(p.get("template") or "").strip()
        if not pid or not tid:
            raise RPCError("invalid", "需要 plugin 和 template")
        pm = plugins_mod.peek()
        if pm is None:
            raise RPCError("invalid", "插件系统没有启动")
        try:
            a, t = pm.connector_template(pid, tid)
        except PluginError as e:
            raise RPCError("invalid", str(e)) from None
        c = connectors.store().create(t["name"], t["description"], t.get("color") or None, dict(t["perms"]),
                                      [dict(x) for x in t["triggers"]], origin="plugin", callback_url=t["callback_url"],
                                      provenance={"plugin": a.id, "template": t["id"], "plugin_version": a.manifest.get("version")})
        connectors.store().note(c["id"], "in", "created", f"用插件「{a.name}」的模板新建")
        try:
            pm.reg.log(a.id, f"connector {c['id']} created from template {t['id']} by the user")
        except Exception:  # noqa: BLE001
            pass
        return {"connector": connectors.Store.public(c), **self._snippets(c)}

    async def connectors_create(self, p: dict) -> dict:
        c = connectors.store().create(str(p.get("name") or ""), str(p.get("description") or ""), p.get("color"),
                                      p.get("perms") if isinstance(p.get("perms"), dict) else None,
                                      p.get("triggers") if isinstance(p.get("triggers"), list) else None,
                                      callback_url=str(p.get("callback_url") or ""))
        connectors.store().note(c["id"], "in", "created", "在设置里新建")
        return {"connector": connectors.Store.public(c), **self._snippets(c)}

    async def connectors_update(self, p: dict) -> dict:
        cid = str(p.get("id") or "")
        patch = {k: v for k, v in p.items() if k != "id"}
        c = connectors.store().update(cid, patch)
        return {"connector": connectors.Store.public(c)}

    async def connectors_delete(self, p: dict) -> dict:
        cid = str(p.get("id") or "")
        connectors.store().delete(cid)
        hub = connectors.hub()
        for s in list(hub.sessions.get(cid, ())):
            hub.drop_session(s)
        return {"ok": True}

    async def connectors_rotate(self, p: dict) -> dict:
        c = connectors.store().rotate(str(p.get("id") or ""))
        hub = connectors.hub()
        for s in list(hub.sessions.get(c["id"], ())):   # old token: its live sessions end
            hub.drop_session(s)
        return {"connector": connectors.Store.public(c), **self._snippets(c)}

    # ------------------------------------------------------------------ 卡片服务 (docs/02 §7.13)
    async def services_list(self, p: dict) -> dict:
        from . import services
        return {"services": services.manager().list(), "idle_stop": settings.get("services.idle_stop")}

    async def services_logs(self, p: dict) -> dict:
        from . import services
        name = str(p.get("name") or "")
        if name not in services.manager().entries:
            raise RPCError("not_found", "没有这个服务")
        return {"name": name, "logs": services.manager().logs(name, int(p.get("lines") or 200))}

    async def services_action(self, p: dict) -> dict:
        """设置 › 卡片 › 服务: start · stop · restart · delete (starting again after a change asks for approval)."""
        from . import services
        action = str(p.get("action") or "")
        if action not in ("start", "stop", "restart", "delete"):
            raise RPCError("invalid", "action 只能是 start / stop / restart / delete")
        try:
            out = await services.handle(action, {"name": p.get("name")}, who="你")
        except services.ServiceError as e:
            raise RPCError("invalid", str(e)) from None
        self.push_status(force=True)
        return out

    # ------------------------------------------------------------------ 一键接入 (docs/08)
    async def integrations_list(self, p: dict) -> dict:
        from .connectors import integrations
        return {"tools": integrations.all_status()}

    async def integrations_install(self, p: dict) -> dict:
        from .connectors import integrations
        try:
            r = await integrations.install(str(p.get("key") or ""))
        except integrations.IntegrationError as e:
            raise RPCError("invalid", str(e)) from None
        except OSError as e:
            raise RPCError("invalid", f"写配置失败：{e}") from None
        return {"ok": True, "tool": r}

    async def integrations_remove(self, p: dict) -> dict:
        from .connectors import integrations
        try:
            r = await integrations.uninstall(str(p.get("key") or ""))
        except integrations.IntegrationError as e:
            raise RPCError("invalid", str(e)) from None
        except OSError as e:
            raise RPCError("invalid", f"改配置失败：{e}") from None
        return {"ok": True, "tool": r}

    async def connectors_snippets(self, p: dict) -> dict:
        c = connectors.store().get(str(p.get("id") or ""))
        if c is None:
            raise RPCError("invalid", "没有这个连接器")
        return self._snippets(c)

    def _snippets(self, c: dict) -> dict:
        """Ready-to-paste ways to connect, with this connector's token in them."""
        hub, tok = connectors.hub(), c["token"]
        url = hub.url
        ws = url.replace("http://", "ws://", 1)
        mcp = hub.mcp_command(tok)
        return {
            "token": tok,
            "url": url,
            "snippets": {
                "claude_mcp": f"claude mcp add genie -- {mcp}",
                "claude_hook": (
                    '{"hooks": {"Stop": [{"hooks": [{"type": "command", "command": '
                    f'"curl -s {url}/v1/notify -H \'Authorization: Bearer {tok}\' '
                    '-d \'{\\"text\\":\\"Claude Code 完成了一轮任务\\",\\"trigger\\":\\"task.done\\"}\' >/dev/null"'
                    '}]}]}}'),
                "curl": f"curl -s {url}/v1/notify -H 'Authorization: Bearer {tok}' -d '{{\"text\":\"你好，Genie\"}}'",
                "python": (
                    "import json, urllib.request\n"
                    f"URL, TOKEN = '{url}', '{tok}'\n"
                    "def genie(kind, **body):\n"
                    "    req = urllib.request.Request(f'{URL}/v1/{kind}', json.dumps(body).encode(),\n"
                    "        {'Authorization': f'Bearer {TOKEN}', 'Content-Type': 'application/json'})\n"
                    "    return json.load(urllib.request.urlopen(req, timeout=max(15, body.get('wait', 0) + 15)))\n\n"
                    "genie('notify', text='备份完成', trigger='backup.done')\n"
                    "print(genie('ask', question='要清理旧备份吗？', options=['清理', '保留'], wait=120))"),
                "websocket": (
                    f"const ws = new WebSocket('{ws}/v1/ws?token={tok}');\n"
                    "ws.onmessage = (e) => console.log(JSON.parse(e.data));   // hello · ack · reply · message · invoke …\n"
                    "ws.onopen = () => ws.send(JSON.stringify({type: 'notify', text: '已连接', trigger: 'hello'}));"),
            },
        }

    async def connectors_pair(self, p: dict) -> dict:
        if not connectors.hub().decide_pair(str(p.get("id") or ""), bool(p.get("ok"))):
            raise RPCError("invalid", "这个连接请求已经处理过或过期了")
        return {"ok": True}

    async def connectors_reply(self, p: dict) -> dict:
        r = connectors.hub().reply(str(p.get("ask") or ""), choice=p.get("choice"), text=p.get("text"))
        if r is None:
            raise RPCError("invalid", "这个问题已经回答过或过期了")
        return {"ok": True, **r}

    async def connectors_test(self, p: dict) -> dict:
        """Send a message as if this connector did — the user presses the button, so it may speak."""
        c = connectors.store().get(str(p.get("id") or ""))
        if c is None:
            raise RPCError("invalid", "没有这个连接器")
        kind = p.get("kind") if p.get("kind") in ("notify", "speak", "ask") else "notify"
        hub = connectors.hub()
        if kind == "ask":
            status, body = await hub.receive(c, {"type": "ask", "question": "这是一条测试提问，收到了吗？",
                                                 "options": [{"id": "yes", "label": "收到"}, {"id": "no", "label": "没收到"}],
                                                 "trigger": "test", "ttl": 120})
        else:
            status, body = await hub.receive(c, {"type": "notify", "text": "这是一条测试通知。", "trigger": "test",
                                                 "level": "speak" if kind == "speak" else "notify"})
        if status >= 400:
            raise RPCError("invalid", (body.get("error") or {}).get("message") or "发送失败")
        return {"ok": True, **body}

    # ------------------------------------------------------------------ settings.*
    async def settings_get(self, p: dict) -> dict:
        snap = settings.store().snapshot()
        pm = settings._plugins()
        if pm is not None and snap.get("plugin_defaults"):   # "此项默认值由插件 X 设置" needs X's name
            for d in snap["plugin_defaults"].values():
                a = pm.active.get(d["plugin"])
                d["plugin_name"] = a.name if a is not None else d["plugin"]
        return snap

    async def settings_set(self, p: dict) -> dict:
        values = p.get("values")
        if not isinstance(values, dict):
            raise RPCError("invalid", "values 应为对象")
        before = settings.front_prompt()
        changed = settings.store().set(values)
        return self._result(self._apply(changed, settings.front_prompt() != before))

    async def settings_reset(self, p: dict) -> dict:
        keys = p.get("keys")
        if not isinstance(keys, list):
            raise RPCError("invalid", "keys 应为列表")
        before = settings.front_prompt()
        changed = settings.store().reset(keys)
        return self._result(self._apply(changed, settings.front_prompt() != before, source="reset"))

    async def settings_test(self, p: dict) -> dict:
        target = p.get("target")
        if target not in ("brain", "front", "asr"):
            raise RPCError("invalid", "target 只能是 brain / front / asr")
        vals = settings.store().overlay(p.get("values") if isinstance(p.get("values"), dict) else None)
        t0 = time.monotonic()
        try:
            out = await asyncio.wait_for(getattr(self, f"_test_{target}")(vals), TEST_TIMEOUT + 3)
        except asyncio.TimeoutError:
            out = {"ok": False, "detail": f"超时（{TEST_TIMEOUT:.0f} 秒没有响应）"}
        except Exception as e:  # noqa: BLE001
            out = {"ok": False, "detail": _describe(e)}
        out["ms"] = round((time.monotonic() - t0) * 1000)
        return out

    async def _test_brain(self, v: dict) -> dict:
        from .brain import BrainLLM
        cfg = Config().apply(v)
        if not cfg.has_llm:
            return {"ok": False, "detail": "请填写后台接口地址、模型 ID 和 API Key"}
        cfg.request_timeout, cfg.max_retries = TEST_TIMEOUT, 0
        brain = BrainLLM(cfg)
        try:
            reply = await brain.ping()
        finally:
            await brain.close()
        if not reply.strip():
            return {"ok": False, "detail": "未收到文本回复，请检查模型和接口协议"}
        return {"ok": True, "detail": f"{cfg.model} 文本请求已通过"}

    async def _test_front(self, v: dict) -> dict:
        from .o5.client import O5Client, O5Config, O5Error, connection_hint, endpoint_label
        from .skydive.addendum import livepilot_front_on
        cfg = O5Config.from_values(v)
        if cfg is None:
            if v.get('front.url') and v.get('front.realtime_protocol') in ('map', 'hosted'):
                from urllib.parse import parse_qs, urlsplit
                if not parse_qs(urlsplit(v['front.url']).query).get('model'):
                    return {"ok": False, "detail": "请在实时接口地址后添加 ?model=实际模型ID"}
            return {"ok": False, "detail": "还没填写接口地址或 API Key"}
        # A save schedules a reconnect. Let the actual front finish its handshake
        # instead of racing it for the last available worker on a private pool.
        front = getattr(self, 'front', None)
        until = time.monotonic() + TEST_TIMEOUT
        while front and front.cfg == cfg and front.state == 'connecting':
            if time.monotonic() >= until:
                return {'ok': False, 'detail': '语音会话仍在连接，暂未确认可用'}
            await asyncio.sleep(.1)
            if front.cfg != cfg:
                return {'ok': False, 'detail': '连接设置已变更，请重新测试'}
        live = front.client if front and front.state == 'live' and front.cfg == cfg else None
        if live and live.cfg.url == cfg.url and live.cfg.token == cfg.token:
            info = live.info
            checked = '当前实时会话已连接'
        else:
            # /info may be public. Require session.created with the form's own
            # credentials. Never send the user's voice sample, prompts, tools or media.
            client = O5Client(replace(cfg, mode='audio' if livepilot_front_on() else cfg.mode,
                                      layout='task_only', voice=None, ref_audio=None))
            try:
                await client.open('连接测试', [], timeout=TEST_TIMEOUT)
                info = client.info
                checked = '实时会话验证通过'
            except (OSError, O5Error) as exc:
                hint = connection_hint(exc)
                if not hint and isinstance(exc, O5Error):
                    hint = '实时会话未建立，请检查接口地址、API Key 和服务状态'
                if hint:
                    return {'ok': False, 'detail': hint}
                raise
            finally:
                await client.close()
        models = info.get("models") or []
        m0 = (models[0] or {}) if models else {}
        model = m0.get("model") or {}
        summary = {
            "protocol_version": info.get("protocol_version"),
            "profile_id": model.get("profile_id"),
            "model_family": model.get("model_family"),
            "sdk_version": model.get("sdk_version"),
            "queue_length": info.get("queue_length"),
            "available_workers": info.get("available_workers"),
            "endpoint": info.get("endpoint"),
            "modes": sorted((info.get("realtime_paths") or {}).keys()),
        }
        q = info.get("queue_length")
        avail = info.get("available_workers")
        label = summary['profile_id'] or endpoint_label(cfg, info) or '未知模型'
        protocol = summary['protocol_version']
        protocol_label = {'MAP': '自部署 MAP', 'hosted': '托管'}.get(protocol, f'协议 v{protocol}')
        detail = f"{checked} · {protocol_label} · {label}"
        if avail is not None and not live:
            detail += f" · 空闲 {avail}"
        if q and not live:
            detail += f" · 排队 {q}"
        return {"ok": True, "detail": detail, "info": summary}

    async def _test_asr(self, v: dict) -> dict:
        from .asr import ASR
        asr = ASR.from_values(v)
        if not asr:
            return {"ok": False, "detail": "请填写 ASR 接口、密钥和对应的模型 ID 或服务编号"}
        try:
            ok, detail = await asr.check(TEST_TIMEOUT)
        finally:
            await asr.close()
        return {"ok": ok, "detail": detail}

    async def settings_models(self, p: dict) -> dict:
        vals = settings.store().overlay(p.get("values") if isinstance(p.get("values"), dict) else None)
        base = vals["brain.base_url"]
        key = vals["brain.api_key"] or ""

        if not base or not key:
            return {"models": [], "error": "请先填写后台接口地址和 API Key"}

        def fetch() -> list[str]:
            req = urllib.request.Request(f"{base}/v1/models")
            req.add_unredirected_header('Authorization', f'Bearer {key}')
            if vals['brain.protocol'] == 'anthropic':
                req.add_unredirected_header('anthropic-version', '2023-06-01')
                req.add_unredirected_header('x-api-key', key)
            with urllib.request.urlopen(req, timeout=TEST_TIMEOUT) as r:  # noqa: S310 — the user's own endpoint
                d = json.loads(r.read())
            items = d.get("data") if isinstance(d, dict) else d
            ids = [str(i.get("id")) for i in items or [] if isinstance(i, dict) and i.get("id")]
            return sorted(set(ids))

        try:
            return {"models": await asyncio.to_thread(fetch)}
        except Exception as e:  # noqa: BLE001
            return {"models": [], "error": _describe(e)}

    # ------------------------------------------------------------------ prompts.*
    def _prompt_name(self, p: dict) -> str:
        name = p.get("name")
        if name not in settings.PROMPTS:
            raise RPCError("invalid", f"未知提示词：{name}")
        return name

    def _prompt_effect(self, name: str, before_front: str) -> str:
        changed = settings.front_prompt() != before_front
        if self._front_live() and changed:
            self.front.request_restart(0.3)
            return "front"
        return "hot"

    async def prompts_list(self, p: dict) -> dict:
        st = settings.store()
        out = []
        pm = settings._plugins()
        for name, (_, title) in settings.PROMPTS.items():
            eff_text, eff_from = st.prompt_effective(name)
            overrides = []
            if pm is not None:   # docs/11 §4.1: plugin overrides of this prompt, the winner first (for the diff / UI)
                try:
                    overrides = [{k: o[k] for k in ("plugin", "plugin_name", "id", "priority")} | {"text": o["text"]}
                                 for o in pm.prompt_overrides(name)]
                except Exception:  # noqa: BLE001
                    log.exception("plugin prompt overrides failed")
            out.append({"name": name, "title": title, "text": st.prompt_text(name), "default_text": st.prompt_default(name),
                        "modified": st.prompt_modified(name), "vars": list(settings.PROMPT_VARS),
                        "effective_text": eff_text, "effective_from": eff_from, "plugin_overrides": overrides,
                        "overridable": name in settings.OVERRIDABLE_PROMPTS})
        return {"prompts": out}

    async def prompts_set(self, p: dict) -> dict:
        name = self._prompt_name(p)
        st = settings.store()
        before, before_front = (st.prompt_effective(name), st.prompt_modified(name)), settings.front_prompt()
        st.set_prompt(name, p.get("text"))
        if (st.prompt_effective(name), st.prompt_modified(name)) == before:
            return self._result("none")
        return self._result(self._prompt_effect(name, before_front))

    async def prompts_reset(self, p: dict) -> dict:
        name = self._prompt_name(p)
        st = settings.store()
        was_modified, before_front = st.prompt_modified(name), settings.front_prompt()
        st.reset_prompt(name)
        effect = self._prompt_effect(name, before_front) if was_modified else "none"
        # back to the plugin override in effect for it (if any), else the default
        eff_text, eff_from = st.prompt_effective(name)
        return self._result(effect, text=st.prompt_text(name), effective_text=eff_text, effective_from=eff_from)

    async def prompts_preview(self, p: dict) -> dict:
        target = p.get("target")
        if target not in ("front", "brain"):
            raise RPCError("invalid", "target 只能是 front / brain")
        text = settings.front_prompt() if target == "front" else settings.brain_prompt()
        return {"text": text, "chars": len(text)}

    # ------------------------------------------------------------------ voices.*
    async def voices_list(self, p: dict) -> dict:
        return voices.list_voices(settings.store().get("front.voice") or "")

    async def voices_sample(self, p: dict) -> dict:
        try:
            return voices.sample(str(p.get("id") or ""))
        except voices.VoiceError as e:
            raise RPCError("invalid", str(e)) from e

    async def voices_add(self, p: dict) -> dict:
        try:
            return {"voice": await asyncio.to_thread(voices.add, str(p.get("path") or ""), p.get("name"), bool(p.get("recorded")))}
        except voices.VoiceError as e:
            raise RPCError("invalid", str(e)) from e

    async def voices_remove(self, p: dict) -> dict:
        vid = str(p.get("id") or "")
        try:
            voices.remove(vid)
        except voices.VoiceError as e:
            raise RPCError("invalid", str(e)) from e
        if (settings.store().get("front.voice") or "") == vid:   # it was the one in use: back to the default
            await self.settings_set({"values": {"front.voice": ""}})
        return {"ok": True}

    # ------------------------------------------------------------------ Claude Code (docs/09)
    async def claude_status(self, p: dict) -> dict:
        from . import claude
        return {"cli": claude.find_claude(), "tasks": claude.runs().list()[:12],
                "sessions": [{k: x[k] for k in ("title", "folder", "state", "last")} for x in claude.sessions(8)]
                if settings.get("claude.read_sessions") else []}

    async def claude_check(self, p: dict) -> dict:
        """Can Genie run Claude Code here? One tiny real turn (a few seconds, a few cents)."""
        from . import claude
        exe = claude.find_claude()
        if exe is None:
            return {"ok": False, "detail": "找不到 claude 命令"}
        t0 = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(exe, "-p", "Reply with exactly: OK", "--output-format", "json",
                                                        cwd=str(Path.home()), env=claude._env(), stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, _ = await asyncio.wait_for(proc.communicate(), 90)
            d = json.loads(out.decode() or "{}")
        except (OSError, ValueError, asyncio.TimeoutError) as e:
            return {"ok": False, "detail": f"没跑起来：{type(e).__name__}"}
        ms = int((time.monotonic() - t0) * 1000)
        text = str(d.get("result") or "")
        if d.get("is_error") or "OK" not in text:
            hint = "Claude Code 在桌面 App 之外没有登录：在终端运行一次 claude 登录" if "login" in text.lower() else text[:120]
            return {"ok": False, "ms": ms, "detail": hint}
        return {"ok": True, "ms": ms, "detail": f"{Path(exe).name} 可以用（{ms / 1000:.1f} 秒）"}

    async def claude_stop(self, p: dict) -> dict:
        from . import claude
        try:
            r = await claude.runs().stop(str(p.get("id") or ""))
        except claude.ClaudeError as e:
            raise RPCError("invalid", str(e)) from None
        return {"task": r.public()}

    # ------------------------------------------------------------------ 飞书 (docs/10)
    async def feishu_status(self, p: dict) -> dict:
        return feishu.bot().status()

    async def feishu_begin(self, p: dict) -> dict:
        """一键创建: a confirmation link (shown as a QR code); the rest happens when the user confirms in Feishu."""
        from .feishu.register import RegistrationError
        try:
            return {"ok": True, **await feishu.bot().begin()}
        except RegistrationError as e:
            return {"ok": False, "error": str(e)}

    async def feishu_cancel(self, p: dict) -> dict:
        feishu.bot().cancel()
        return {"ok": True}

    async def feishu_manual(self, p: dict) -> dict:
        try:
            st = await feishu.bot().bind(str(p.get("app_id") or ""), str(p.get("app_secret") or ""),
                                         str(p.get("brand") or "feishu"), via="manual")
        except feishu.FeishuError as e:
            return {"ok": False, "error": e.message, "fix": e.fix}
        return {"ok": True, "status": st}

    async def feishu_check(self, p: dict) -> dict:
        return await feishu.bot().check()

    async def feishu_test(self, p: dict) -> dict:
        b = feishu.bot()
        text = str(p.get("text") or "").strip() or f"这是一条测试消息：{settings.name()} 在飞书上能找到你了。"
        try:
            await b.send_to(None, text)
        except feishu.FeishuError as e:
            return {"ok": False, "error": e.message, "fix": e.fix}
        return {"ok": True}

    async def feishu_unbind(self, p: dict) -> dict:
        await feishu.bot().unbind()
        return {"ok": True}

    async def feishu_bind(self, p: dict) -> dict:
        try:
            return feishu.bot().bind_owner(str(p.get("open_id") or ""))
        except feishu.FeishuError as e:
            raise RPCError("invalid", e.message) from None

    async def feishu_dismiss(self, p: dict) -> dict:
        feishu.bot().dismiss(str(p.get("open_id") or ""))
        return {"ok": True}

    # ------------------------------------------------------------------ shell (终端)
    async def shell_window(self, p: dict) -> dict:
        """{seconds: 300} opens a 放行 window (every command runs without asking); {seconds: 0} closes it."""
        from .tools import shell
        secs = float(p.get("seconds") or 0)
        if secs > 0:
            shell.grant_window(min(secs, 3600))
        else:
            shell.close_window()
        self.push_status(force=True)
        return {"window_until": _shell_window_until()}

    # ------------------------------------------------------------------ library.* (信息库)
    def _lib_public(self, i: dict, text_limit: int | None = 280) -> dict:
        out = library.Library.public(i, text_limit)
        lib = library.store()
        p = lib.path(i)
        out["path"] = str(p) if p else None
        out["thumb"] = lib.thumb(i) is not None
        return out

    async def library_list(self, p: dict) -> dict:
        lib = library.store()
        return {"items": [self._lib_public(i, 220) for i in lib.list(p.get("kind") or None)], "rev": lib.rev}

    async def library_search(self, p: dict) -> dict:
        hits = library.store().search(str(p.get("query") or ""), int(p.get("limit") or 30), p.get("kind") or None)
        return {"items": [{**self._lib_public(i, 220), "snippet": i.get("snippet", "")} for i in hits]}

    async def library_get(self, p: dict) -> dict:
        i = library.store().get(str(p.get("id") or ""))
        if i is None:
            raise RPCError("not_found", f"信息库里没有 {p.get('id')}")
        return {"item": self._lib_public(i, None)}

    async def library_add(self, p: dict) -> dict:
        """{text, title?, tags?, note?} for a note · {path} or {data (base64), name} for a file or image."""
        lib = library.store()
        try:
            if p.get("path") or p.get("data"):
                data = base64.b64decode(p["data"]) if p.get("data") else None
                item = await asyncio.to_thread(lib.add_file, p.get("path"), data, str(p.get("name") or ""),
                                               str(p.get("title") or ""), p.get("tags"), str(p.get("note") or ""))
                item = await library.extract(lib, item, self.bridge)   # OCR / PDF text before answering: search works at once
            else:
                item = lib.add_text(str(p.get("text") or ""), str(p.get("title") or ""), p.get("tags"), str(p.get("note") or ""))
        except (library.LibraryError, ValueError) as e:
            raise RPCError("invalid", str(e)) from None
        return {"item": self._lib_public(item)}

    async def library_update(self, p: dict) -> dict:
        try:
            item = library.store().update(str(p.get("id") or ""), p.get("title"), p.get("text"), p.get("note"), p.get("tags"))
        except KeyError:
            raise RPCError("not_found", f"信息库里没有 {p.get('id')}") from None
        except library.LibraryError as e:
            raise RPCError("invalid", str(e)) from None
        return {"item": self._lib_public(item)}

    async def library_delete(self, p: dict) -> dict:
        if not library.store().delete(str(p.get("id") or "")):
            raise RPCError("not_found", f"信息库里没有 {p.get('id')}")
        return {"ok": True}

    # ------------------------------------------------------------------ vault.* (密钥库): values go straight to the Keychain
    async def vault_info(self, p: dict) -> dict:
        try:
            m = (await self.bridge.call("vault.method")).get("method") or ""
        except BridgeError:
            m = ""
        return {"method": m, "enabled": bool(settings.get("vault.enabled"))}

    async def vault_add(self, p: dict) -> dict:
        """{name, value, account?, note?, tags?}: the entry in the library, the value in the Keychain."""
        from .tools.vault import SECRET_ID, shape
        value = str(p.get("value") or "")
        if not value.strip():
            raise RPCError("invalid", "值是空的")
        lib = library.store()
        try:
            item = lib.add_secret(str(p.get("name") or ""), str(p.get("note") or ""), p.get("tags"), str(p.get("account") or ""), shape(value))
        except library.LibraryError as e:
            raise RPCError("invalid", str(e)) from None
        try:
            await self.bridge.call("vault.store", id=SECRET_ID.format(id=item["id"]), value=value, label=item["title"])
        except BridgeError as e:
            lib.delete(item["id"])
            raise RPCError("keychain", f"存进钥匙串失败：{e.message}") from None
        return {"item": self._lib_public(item)}

    async def vault_set(self, p: dict) -> dict:
        """Replace a secret's value (no unlock needed to overwrite; the old value is gone)."""
        from .tools.vault import SECRET_ID, shape
        lib = library.store()
        i = lib.get(str(p.get("id") or ""))
        if i is None or i["kind"] != "secret":
            raise RPCError("not_found", "没有这条密钥")
        value = str(p.get("value") or "")
        if not value.strip():
            raise RPCError("invalid", "值是空的")
        try:
            await self.bridge.call("vault.store", id=SECRET_ID.format(id=i["id"]), value=value, label=i["title"])
        except BridgeError as e:
            raise RPCError("keychain", f"存进钥匙串失败：{e.message}") from None
        return {"item": self._lib_public(lib.update(i["id"], hint=shape(value)))}

    async def vault_delete(self, p: dict) -> dict:
        from .tools.vault import SECRET_ID
        lib = library.store()
        i = lib.get(str(p.get("id") or ""))
        if i is None or i["kind"] != "secret":
            raise RPCError("not_found", "没有这条密钥")
        try:
            await self.bridge.call("vault.delete", id=SECRET_ID.format(id=i["id"]))
        except BridgeError as e:
            raise RPCError("keychain", f"从钥匙串删除失败：{e.message}") from None
        lib.delete(i["id"])
        return {"ok": True}

    async def library_thumb(self, p: dict) -> dict:
        lib = library.store()
        i = lib.get(str(p.get("id") or ""))
        t = lib.thumb(i) if i else None
        if t is None:
            return {"data": None}
        return {"data": base64.b64encode(t.read_bytes()).decode(), "mime": "image/jpeg"}

    # ------------------------------------------------------------------ memory.*
    def _memory_effect(self, before_front: str) -> None:
        """Edits from the settings window reach the voice session too when memories are shared with it (debounced)."""
        if self._front_live() and settings.front_prompt() != before_front:
            self.front.request_restart(2.0)

    async def memory_list(self, p: dict) -> dict:
        return {"items": memory.store().list()}

    async def memory_add(self, p: dict) -> dict:
        before = settings.front_prompt()
        item = memory.store().add(p.get("text"), source="user")
        self._memory_effect(before)
        return {"item": item}

    async def memory_update(self, p: dict) -> dict:
        before = settings.front_prompt()
        try:
            item = memory.store().update(str(p.get("id") or ""), p.get("text"))
        except KeyError:
            raise RPCError("not_found", f"没有这条记忆：{p.get('id')}") from None
        self._memory_effect(before)
        return {"item": item}

    async def memory_delete(self, p: dict) -> dict:
        before = settings.front_prompt()
        if not memory.store().delete(str(p.get("id") or "")):
            raise RPCError("not_found", f"没有这条记忆：{p.get('id')}")
        self._memory_effect(before)
        return {"ok": True}

    def _recent_work(self):
        engine = getattr(getattr(self.conductor, 'skydive', None), 'livepilot_engine', None)
        return getattr(engine, 'memory', None)

    async def memory_clear(self, p: dict) -> dict:
        if recent := self._recent_work():
            recent.clear()
        before = settings.front_prompt()
        memory.store().clear()
        self._memory_effect(before)
        return {"ok": True}


def _claude_summary() -> dict:
    from . import claude
    rs = claude.runs().runs.values()
    return {"running": sum(1 for r in rs if r.status in ("starting", "running")), "tasks": len(claude.runs().runs),
            "rev": max((r.updated for r in rs), default=0)}


def _services_summary() -> dict:
    from . import services
    m = services.manager()
    return {"count": len(m.entries), "running": sum(1 for p in m.procs.values() if p.state == "running"),
            "rev": hash(json.dumps([(s["name"], s["state"], s["port"], s["restarts"]) for s in m.list()]))}


def _shell_window_until() -> float:
    from .tools import shell
    left = shell.window_left()
    return round(time.time() + left) if left > 0 else 0


def _describe(e: BaseException) -> str:
    """A short, key-free description of a connection test failure."""
    import anthropic
    if isinstance(e, anthropic.AuthenticationError):
        return "API Key 不对（401）"
    if isinstance(e, anthropic.PermissionDeniedError):
        return "没有权限（403）"
    if isinstance(e, anthropic.NotFoundError):
        return "找不到这个模型或接口（404）"
    if isinstance(e, anthropic.APIStatusError):
        return f"HTTP {e.status_code}，请检查接口、模型 ID 和权限"
    if isinstance(e, anthropic.APITimeoutError):
        return "超时"
    if isinstance(e, anthropic.APIConnectionError):
        return "无法连接后台服务，请检查服务地址"
    import httpx
    if isinstance(e, httpx.TimeoutException):
        return "超时"
    if isinstance(e, httpx.HTTPError):
        return f"连不上：{type(e).__name__}"
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}：{e.reason}"
    if isinstance(e, urllib.error.URLError):
        return f"连不上：{e.reason}"
    if isinstance(e, (TimeoutError, asyncio.TimeoutError)):
        return "超时"
    return f"{type(e).__name__}: {str(e)[:160]}"
