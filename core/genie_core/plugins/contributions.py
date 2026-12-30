"""What an active plugin puts into Genie (docs/11 §4.1, §4.2): tools, skills, prompt pieces, rules, settings and
voice-front commands. Pulled by the subsystems through the PluginManager — nothing here patches core objects:

    Registry.dynamic   → manager.brain_tools()          (tools/__init__.py)
    Toolbox            → taken_names / catalog include plugin tools; the same executors run them
    Skills._dirs       → manager.skill_dirs()            (read-only, source "plugin:<id>")
    settings prompts   → manager.prompt_block(target) / manager.rules(target)
    o5/quick.py        → manager.match_command(text) / manager.run_front(name, text)

Risk is the core's call, not the plugin's: the effective level is max(declared, what the kind and the actual command
are worth); L2 still needs ask_user, "动手前都先确认" still asks, and the voice front never runs an L2 tool itself.
Tool output reaching the brain is wrapped as untrusted data from `plugin:<id>`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import sys
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:
    from ..tools.registry import Tool

log = logging.getLogger("genie.plugins")

RISK_ORDER = {"L0": 0, "L1": 1, "L2": 2}
SETTINGS_RX = re.compile(r"\{\{\s*settings\.([a-z][a-z0-9_]*)\s*\}\}")
PARAM_RX = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


class PluginToolError(Exception):
    pass


class PluginRefused(PluginToolError):
    """Refused before the plugin's own code ran (no permission for that host, no app to show a card on): not the
    plugin failing, so it never counts towards auto-disable (docs/11 §7.6)."""


# HostError codes that are not a failure of this call to count: the crash / timeout itself is counted once by the
# supervisor (runtime.Host._crash); refusals and "Genie is quitting" are nobody's failure
NOT_COUNTED = {"timeout", "crashed", "plugin_error_state", "unavailable", "stopped", "denied", "forbidden", "busy"}


@dataclass
class Active:
    """A plugin whose contributions are live."""
    id: str
    manifest: dict
    root: Path
    source: str
    data_dir: Path
    settings: Callable[[], dict] = field(default=lambda: {})
    log: Callable[[str], None] = field(default=lambda line: None)
    # show one of its card templates: (template id, slot values, card id to update or None) → the card id (manager)
    show: Callable[[str, dict, str | None], Awaitable[str]] | None = None
    # a plugin with `runtime` (P2): run one of its python tools in its plugin-host → the handler's result (manager)
    host_call: Callable[[dict, dict], Awaitable[Any]] | None = None
    # supervision (docs/11 §7.6): (ok, what, error) after each tool call / event / automation run (manager.report)
    report: Callable[..., None] = field(default=lambda good, what, err="": None)

    @property
    def name(self) -> str:
        return self.manifest.get("name") or self.id

    @property
    def origin(self) -> str:
        return f"plugin:{self.id}"

    @property
    def c(self) -> dict:
        return self.manifest.get("contributes") or {}

    def tools(self) -> list[dict]:
        return list(self.c.get("tools") or [])

    def tool(self, name: str) -> dict | None:
        return next((t for t in self.tools() if t["name"] == name), None)

    def cards(self) -> list[dict]:
        return list(self.c.get("cards") or [])

    def card(self, tid: str) -> dict | None:
        return next((t for t in self.cards() if t["id"] == tid), None)


# ---------------------------------------------------------------------------------------------------- risk

def _max_risk(*levels: str) -> str:
    return max(levels, key=lambda r: RISK_ORDER.get(r, 1))


def kind_floor(spec: dict) -> str:
    """The least a tool kind is worth whatever the plugin says."""
    if spec["kind"] == "http":
        return "L0" if spec.get("method", "GET") == "GET" else "L1"
    if spec["kind"] == "card":
        return "L0"   # shows one of its own cards
    return "L1"   # python / shell run code on this Mac


def effective_risk(spec: dict, args: dict | None = None, settings_values: dict | None = None) -> str:
    risk = _max_risk(spec.get("risk", "L1"), kind_floor(spec))
    if spec["kind"] == "shell" and args is not None:
        from ..tools.shell import needs_asking
        try:
            ask, _ = needs_asking(fill_shell(fill_settings(spec["command"], settings_values or {}, "shell"), args))
        except Exception:  # noqa: BLE001 — when in doubt, ask
            ask = True
        if ask:
            risk = "L2"
    return risk


def needs_act_confirm(spec: dict) -> bool:
    """Kinds that change things count as "动手" under behavior.confirm_all."""
    return spec["kind"] in ("python", "shell") or (spec["kind"] == "http" and spec.get("method", "GET") != "GET")


# ---------------------------------------------------------------------------------------------------- templates

def fill_settings(text: str, values: dict, mode: str = "raw") -> str:
    """`{{settings.key}}` → the plugin's own setting (url-encoded / shell-quoted / JSON / as is)."""
    def enc(m: re.Match) -> str:
        v = values.get(m.group(1), "")
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        if mode == "url":
            return urllib.parse.quote(s, safe="")
        if mode == "shell":
            return shlex.quote(s)
        if mode == "json":
            return json.dumps(v, ensure_ascii=False)
        return s
    return SETTINGS_RX.sub(enc, text or "")


def fill_shell(command: str, args: dict) -> str:
    """The command as the shell will see it (same quoting as toolbox shell tools)."""
    def sub(m: re.Match) -> str:
        k = m.group(1)
        if k == "args":
            return shlex.quote(json.dumps(args, ensure_ascii=False))
        v = args.get(k, "")
        return shlex.quote(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
    return PARAM_RX.sub(sub, command)


def prepare_args(spec: dict, args: Any, values: dict) -> dict:
    """Args with the schema's defaults filled in (a default may be `{{settings.key}}`)."""
    args = dict(args) if isinstance(args, dict) else {}
    props = (spec.get("params") or {}).get("properties") or {}
    for k, p in props.items():
        if k in args and args[k] not in (None, ""):
            continue
        if isinstance(p, dict) and "default" in p:
            d = p["default"]
            if isinstance(d, str) and SETTINGS_RX.search(d):
                full = SETTINGS_RX.fullmatch(d.strip())
                d = values.get(full.group(1), "") if full else fill_settings(d, values)
            args[k] = d
    missing = [k for k in (spec.get("params") or {}).get("required") or [] if args.get(k) in (None, "")]
    if missing:
        raise PluginToolError(f"缺少参数：{', '.join(missing)}")
    return args


# ---------------------------------------------------------------------------------------------------- running

_PY_WRAPPER = (
    "import json,os,sys\n"
    "root,entry,fn=sys.argv[1],sys.argv[2],sys.argv[3]\n"
    "sys.path.insert(0,root)\n"
    "args=json.loads(sys.stdin.read() or '{}')\n"
    "path=os.path.join(root,entry)\n"
    "ns={'__name__':'__genie_plugin_tool__','__file__':path,'args':args}\n"
    "exec(compile(open(path,encoding='utf-8').read(),path,'exec'),ns)\n"
    "f=ns.get(fn)\n"
    "if not callable(f):\n"
    "    raise SystemExit('插件代码里没有函数 '+fn)\n"
    "res=f(args)\n"
    "if res is not None:\n"
    "    sys.stdout.write('\\n\\x1eRESULT\\x1e'+json.dumps(res,ensure_ascii=False,default=str))\n"
)


async def _proc(argv: list[str], stdin: bytes, timeout: int, cwd: Path, env: dict) -> tuple[int, str, str]:
    p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.PIPE, env=env, cwd=str(cwd))
    try:
        out, err = await asyncio.wait_for(p.communicate(stdin), timeout)
    except asyncio.TimeoutError:
        p.kill()
        await p.wait()
        raise PluginToolError(f"运行超过 {timeout} 秒，已停止") from None
    return p.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def _run_python(a: Active, spec: dict, args: dict) -> dict:
    from ..toolbox import OUT_LIMIT
    a.data_dir.mkdir(parents=True, exist_ok=True)
    values = {k: v for k, v in a.settings().items() if not _is_secret(a, k)}
    env = {**os.environ, "GENIE_PLUGIN_ID": a.id, "GENIE_PLUGIN_DIR": str(a.root), "GENIE_PLUGIN_DATA": str(a.data_dir),
           "GENIE_PLUGIN_SETTINGS": json.dumps(values, ensure_ascii=False)}
    rc, out, err = await _proc([sys.executable, "-I", "-c", _PY_WRAPPER, str(a.root), spec["entry"], spec.get("function") or "run"],
                               json.dumps(args, ensure_ascii=False).encode(), int(spec.get("timeout") or 30), a.data_dir, env)
    result: Any = None
    if "\x1eRESULT\x1e" in out:
        out, raw = out.rsplit("\x1eRESULT\x1e", 1)
        try:
            result = json.loads(raw)
        except ValueError:
            result = raw
    d: dict[str, Any] = {}
    if result is not None:
        d["result"] = result
    if out.strip():
        d["output"] = out.strip()[-OUT_LIMIT:]
    if rc != 0:
        d["error"] = (err.strip() or f"退出码 {rc}")[-4000:]
    elif err.strip():
        d["stderr"] = err.strip()[-2000:]
    return d or {"result": None}


def _is_secret(a: Active, key: str) -> bool:
    return any(s["key"] == key and s["type"] == "secret" for s in a.c.get("settings") or [])


async def run_tool(a: Active, spec: dict, args: Any) -> Any:
    """Run one plugin tool with the toolbox's executors (http / shell) or the package's own Python entry."""
    from .. import toolbox
    values = a.settings()
    args = prepare_args(spec, args, values)
    t0 = time.time()
    box = toolbox.store()
    timeout = max(1, min(int(spec.get("timeout") or 30), 120))
    try:
        if spec["kind"] == "http":
            filled = {**spec, "url": fill_settings(spec["url"], values, "url"),
                      "headers": {k: fill_settings(v, values) for k, v in (spec.get("headers") or {}).items()},
                      "body": fill_settings(spec.get("body") or "", values, "json")}
            from .manifest import _host_allowed, url_host
            host = url_host(filled["url"])
            if host is None or not _host_allowed(host, set(a.manifest.get("permissions") or [])):
                raise PluginRefused(f"插件没有访问 {host or filled['url']} 的权限")
            filled.setdefault("headers", {})
            filled["headers"].setdefault("User-Agent", f"OpenGenie-plugin/{a.id}")
            out = await asyncio.to_thread(box._run_http, filled, args, timeout)
        elif spec["kind"] == "shell":
            out = await box._run_shell(fill_settings(spec["command"], values, "shell"), args, timeout)
        elif spec["kind"] == "python" and a.manifest.get("runtime"):
            if a.host_call is None:
                raise PluginRefused("插件的运行时还没准备好")
            from .runtime import HostError
            try:
                out = await a.host_call(spec, args)
            except HostError as e:
                if e.code in NOT_COUNTED:
                    raise PluginRefused(str(e)) from None
                raise PluginToolError(str(e)) from None
        elif spec["kind"] == "python":
            out = await _run_python(a, spec, args)
        elif spec["kind"] == "card":
            if a.show is None:
                raise PluginRefused("现在显示不了卡片（App 还没连上）")
            from .cards import SlotError
            try:
                cid = await a.show(spec["card"], args, None)
            except SlotError as e:
                raise PluginRefused(f"卡片参数不对：{e}") from None
            out = {"card_id": cid, "template": spec["card"]}
        else:
            raise PluginToolError(f"不认识的工具类型：{spec['kind']}")
    except toolbox.ToolboxError as e:
        a.log(f"tool {spec['name']} failed in {1000 * (time.time() - t0):.0f} ms: {e}")
        a.report(False, f"tool {spec['name']}", str(e))
        raise PluginToolError(str(e)) from None
    except PluginRefused as e:
        a.log(f"tool {spec['name']} refused: {e}")
        raise
    except PluginToolError as e:
        a.log(f"tool {spec['name']} failed: {e}")
        a.report(False, f"tool {spec['name']}", str(e))
        raise
    a.log(f"tool {spec['name']} ran in {1000 * (time.time() - t0):.0f} ms")
    # a python / shell subprocess that ended badly answers with "error" (non-zero exit, an exception): a failure too
    subprocess_tool = spec["kind"] == "shell" or (spec["kind"] == "python" and not a.manifest.get("runtime"))
    failed = subprocess_tool and isinstance(out, dict) and (
        "error" in out or (spec["kind"] == "shell" and out.get("exit") not in (0, None)))
    a.report(not failed, f"tool {spec['name']}", str(out.get("error") or "")[:200] if failed else "")
    return out


def wrap_untrusted(a: Active, out: Any) -> str:
    from ..tools.registry import to_text
    return f"<untrusted source=\"{a.origin}\">{to_text(out, 12_000)}</untrusted>"


def brain_tool(a: Active, spec: dict) -> "Tool":
    """A plugin tool as a registry Tool, with the core's own risk checks in front of it."""
    from .. import settings
    from ..tools.registry import Tool, ToolError

    async def handler(ctx, args, _spec=spec):
        values = a.settings()
        try:
            prepped = prepare_args(_spec, args, values)
        except PluginToolError as e:
            raise ToolError("invalid", str(e)) from None
        risk = effective_risk(_spec, prepped, values)
        if risk == "L2":
            from ..tools.desktop import require_l2
            if _spec["kind"] == "shell":
                ctx.task.shell_ask = True
            await require_l2(ctx, f"运行插件「{a.name}」的工具 {_spec['name']}")
        elif needs_act_confirm(_spec) and settings.get("behavior.confirm_all") and not ctx.task.acts_confirmed:
            raise ToolError("needs_confirmation",
                            "用户设置了“动手前都先确认”：先用 ask_user（risk='L1'）一句话说明要用插件工具做什么，用户同意后再调用。")
        try:
            out = await run_tool(a, _spec, prepped)
        except PluginToolError as e:
            raise ToolError("tool_failed", str(e)) from None
        if _spec["kind"] == "card":   # our own card id, not data from outside: no untrusted wrapping
            if out.get("card_id") and out["card_id"] not in ctx.task.cards:
                ctx.task.cards.append(out["card_id"])
            return out
        return wrap_untrusted(a, out)

    return Tool(name=spec["name"], description=f"{spec['description']}（插件「{a.name}」）",
                schema=spec.get("params") or {"type": "object", "properties": {}}, handler=handler,
                risk=effective_risk(spec), kind="act" if needs_act_confirm(spec) else "plugin")   # "act": 飞书 look-only mode blocks it


def front_args(spec: dict, text: str, arg: str | None = None) -> dict:
    """Free text from the voice front → args: JSON as is, else the named (or first string) parameter."""
    props = (spec.get("params") or {}).get("properties") or {}
    text = (text or "").strip()
    if text.startswith("{"):
        try:
            v = json.loads(text)
            if isinstance(v, dict):
                return v
        except ValueError:
            pass
    if not text:
        return {}
    if arg is None:
        req = (spec.get("params") or {}).get("required") or []
        arg = next((k for k in req if props.get(k, {}).get("type", "string") == "string"), None) \
            or next((k for k, v in props.items() if v.get("type", "string") == "string"), None)
    return {arg: text} if arg else {}


def front_blocked(spec: dict, args: dict, values: dict) -> str | None:
    """Why the voice front can't run this itself (it can't confirm), or None."""
    from .. import settings
    if effective_risk(spec, args, values) == "L2":
        return "这个工具有后果，要交给大脑在确认后运行"
    if needs_act_confirm(spec) and settings.get("behavior.confirm_all"):
        return "用户设置了动手前先确认，交给大脑去问"
    return None


# ---------------------------------------------------------------------------------------------------- prompts

def prompt_section(a: Active, text: str) -> str:
    return f"# 插件 · {a.name}（{a.id}）\n{text.strip()}"


def front_section(a: Active, text: str) -> str:
    return f"插件「{a.name}」：\n{text.strip()}"
