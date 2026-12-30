"""The tool catalog and custom tools (docs/07 · 工具与技能).

Built-in tools are code in `genie_core/tools/` (the brain's 40-odd see / show / act / ui / coord tools) plus the voice
front's single `delegate_task` and the memory prefixes it carries. Custom tools are JSON files the user (or the brain,
with the user's OK) writes:

    ~/Library/Application Support/OpenGenie/tools/<name>.json
    {"name", "description", "kind": "python" | "shell" | "http", "params": <JSON Schema object>,
     "code" | "command" | ("url", "method", "headers", "body"), "scopes": ["brain"] | ["front"] | both,
     "category", "risk": "L0" | "L1" | "L2", "timeout", "enabled", "author", "created", "updated"}

    python  `def run(args): …` (or set `result`); runs in a separate, isolated interpreter (`python -I`); stdout is kept.
    shell   a zsh command; `{{param}}` is replaced by the shell-quoted value; args also in $GENIE_ARGS (JSON) and stdin.
    http    url / headers with `{{param}}` (URL-encoded in the url); body is a template where `{{param}}` becomes the
            value's JSON, or — when empty — the args object itself for POST / PUT / PATCH.

The brain gets enabled brain-scoped custom tools as real tools right away (definitions are re-read every step).
The voice front only has `delegate_task`, so front-scoped tools are listed in its prompt and called as
`delegate_task(task="用工具：<name> <输入>")`, executed here without the brain.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import config as config_mod

if TYPE_CHECKING:
    from .tools.registry import Registry, Tool

log = logging.getLogger("genie.toolbox")

NAME_RX = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
KINDS = ("python", "shell", "http")
SCOPES = ("brain", "front")
RISKS = ("L0", "L1", "L2")
OUT_LIMIT = 12_000

# The built-in categories, in the order the settings page lists them.
CATEGORIES = ["看", "指", "动", "界面", "记忆", "感官", "协作", "工具管理", "技能管理", "自定义"]
KIND_CATEGORY = {"see": "看", "show": "指", "act": "动", "ui": "界面", "coord": "协作"}
NAME_CATEGORY = {"remember": "记忆", "update_memory": "记忆", "forget": "记忆", "quiet": "感官",
                 "voice_list": "声音", "voice_set": "声音", "rule_list": "约定", "rule_add": "约定", "rule_update": "约定",
                 "rule_delete": "约定", "info_search": "信息库", "info_get": "信息库", "info_save": "信息库",
                 "info_update": "信息库", "info_delete": "信息库", "claude_task": "Claude Code",
                 "claude_task_status": "Claude Code", "claude_task_reply": "Claude Code", "claude_task_stop": "Claude Code",
                 "claude_sessions": "Claude Code", "claude_session_read": "Claude Code",
                 "vault_list": "密钥库", "vault_use": "密钥库", "vault_reveal": "密钥库", "vault_save": "密钥库"}

# Never switched off: without them a task can't ask, report, finish or repair the toolbox itself.
PROTECTED = {"finish", "report", "ask_user", "tool_list", "tool_get", "tool_create", "tool_update", "tool_delete",
             "skill_list", "skill_read", "skill_create", "skill_update", "skill_delete"}

# Brain tools the voice front can also reach, through a delegate_task prefix (o5/quick.py).
FRONT_ALIASES = {
    "remember": "前台：delegate_task 写「记住：要记的内容」，直接写进记忆，不经过大脑。",
    "update_memory": "前台：delegate_task 写「改记忆：改正后的完整说法」，直接改，不经过大脑。",
    "forget": "前台：delegate_task 写「忘掉：要忘的事」，直接删，不经过大脑。",
    "quiet": "前台：delegate_task 写「静默：用户的原话」，由大脑调用这个工具。",
    "info_search": "前台：delegate_task 写「查信息库：要找的东西」，直接查，不经过大脑。",
    "info_save": "前台：delegate_task 写「存信息库：要存的文字」，直接存；截图和文件交给大脑。",
}

TEMPLATES = {
    "python": 'def run(args):\n    """args 是调用时传入的参数（dict）。返回值会交给模型；print 的内容也会保留。"""\n'
              '    name = args.get("name", "世界")\n    return {"greeting": f"你好，{name}！"}\n',
    "shell": 'echo "你好，{{name}}"   # {{参数}} 会被替换成转义好的值；全部参数也在 $GENIE_ARGS（JSON）里',
    "http": "https://api.example.com/search?q={{query}}",
}


class ToolboxError(Exception):
    pass


def _category(t: "Tool") -> str:
    if t.name.startswith("tool_"):
        return "工具管理"
    if t.name.startswith("skill_"):
        return "技能管理"
    return NAME_CATEGORY.get(t.name) or KIND_CATEGORY.get(t.kind, "其他")


def _schema(params: Any) -> dict:
    """A JSON Schema object from what was given: a full schema, a bare `properties` map, or nothing."""
    if params in (None, "", {}):
        return {"type": "object", "properties": {}}
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except ValueError as e:
            raise ToolboxError(f"参数 Schema 不是合法的 JSON：{e}") from None
    if not isinstance(params, dict):
        raise ToolboxError("参数 Schema 应该是一个 JSON 对象")
    if params.get("type") != "object" or "properties" not in params:
        if all(isinstance(v, dict) for v in params.values()):
            params = {"type": "object", "properties": params}
        else:
            raise ToolboxError('参数 Schema 要写成 {"type": "object", "properties": {...}, "required": [...]}')
    props = params.get("properties")
    if not isinstance(props, dict):
        raise ToolboxError("参数 Schema 的 properties 应该是对象")
    req = params.get("required") or []
    if not isinstance(req, list) or any(r not in props for r in req):
        raise ToolboxError("required 里的参数都要在 properties 里定义")
    return params


class Toolbox:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.Lock()
        self.listeners: list[Callable[[], None]] = []
        self.rev = 0

    # ------------------------------------------------------------------ custom store
    def _path(self, name: str) -> Path:
        return self.root / f"{name}.json"

    def custom_list(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        out = []
        for p in sorted(self.root.glob("*.json")):
            if p.name.startswith("."):
                continue
            try:
                d = json.loads(p.read_text())
                if isinstance(d, dict) and d.get("name") == p.stem:
                    out.append(d)
            except (OSError, ValueError) as e:
                log.info("custom tool %s unreadable: %s", p.name, e)
        return out

    def custom_get(self, name: str) -> dict | None:
        try:
            d = json.loads(self._path(name).read_text())
            return d if isinstance(d, dict) else None
        except (OSError, ValueError):
            return None

    def _builtin_state(self) -> dict:
        try:
            return json.loads((self.root / ".builtin.json").read_text())
        except (OSError, ValueError):
            return {}

    def disabled_builtins(self) -> set[str]:
        return set(self._builtin_state().get("disabled") or []) - PROTECTED

    def validate(self, spec: dict, *, taken: set[str], original: str | None = None) -> dict:
        """A clean custom-tool spec, or ToolboxError with a message a person (or the model) can act on."""
        if not isinstance(spec, dict):
            raise ToolboxError("工具定义应该是一个对象")
        name = str(spec.get("name") or "").strip()
        if not NAME_RX.match(name):
            raise ToolboxError("工具名用小写字母开头，只含小写字母、数字、下划线，2–48 个字符（如 weather_now）")
        if name != original and (name in taken or self._path(name).exists()):
            raise ToolboxError(f"已经有叫 {name} 的工具了，换个名字")
        desc = str(spec.get("description") or "").strip()
        if len(desc) < 4:
            raise ToolboxError("要写清楚描述：做什么、什么时候用、返回什么（模型靠它决定要不要调用）")
        kind = spec.get("kind")
        if kind not in KINDS:
            raise ToolboxError("kind 只能是 python / shell / http")
        scopes = spec.get("scopes") or ["brain"]
        if isinstance(scopes, str):
            scopes = ["brain", "front"] if scopes == "both" else [scopes]
        scopes = [s for s in SCOPES if s in scopes]
        if not scopes:
            raise ToolboxError("scopes 至少选一个：brain（后台）或 front（前台）")
        out: dict[str, Any] = {
            "name": name, "description": desc[:2000], "kind": kind, "params": _schema(spec.get("params")),
            "scopes": scopes, "category": (str(spec.get("category") or "").strip() or "自定义")[:12],
            "risk": spec.get("risk") if spec.get("risk") in RISKS else "L1",
            "timeout": max(1, min(int(spec.get("timeout") or 30), 120)),
            "enabled": bool(spec.get("enabled", True)),
        }
        if kind == "python":
            code = str(spec.get("code") or "")
            if not code.strip():
                raise ToolboxError("python 工具要写代码：定义 def run(args): … 并返回结果")
            try:
                compile(code, f"<{name}>", "exec")
            except SyntaxError as e:
                raise ToolboxError(f"代码有语法错误（第 {e.lineno} 行）：{e.msg}") from None
            out["code"] = code
        elif kind == "shell":
            cmd = str(spec.get("command") or "").strip()
            if not cmd:
                raise ToolboxError("shell 工具要写命令")
            out["command"] = cmd
        else:
            url = str(spec.get("url") or "").strip()
            if not re.match(r"^https?://", url):
                raise ToolboxError("http 工具要写以 http:// 或 https:// 开头的网址")
            method = str(spec.get("method") or "GET").upper()
            if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                raise ToolboxError("method 只能是 GET / POST / PUT / PATCH / DELETE")
            headers = spec.get("headers") or {}
            if isinstance(headers, str):
                try:
                    headers = json.loads(headers) if headers.strip() else {}
                except ValueError:
                    raise ToolboxError("headers 应该是 JSON 对象") from None
            if not isinstance(headers, dict):
                raise ToolboxError("headers 应该是 JSON 对象")
            out.update(url=url, method=method, headers={str(k): str(v) for k, v in headers.items()},
                       body=str(spec.get("body") or ""))
        return out

    def needs_confirmation(self, spec: dict) -> bool:
        """Creating or changing a tool that runs code (or writes over HTTP) needs the user's OK when the brain does it."""
        return spec.get("kind") in ("python", "shell") or (spec.get("kind") == "http" and spec.get("method", "GET") != "GET")

    def save(self, spec: dict, *, taken: set[str], original: str | None = None, by: str = "user") -> dict:
        clean = self.validate(spec, taken=taken, original=original)
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            prev = self.custom_get(original or clean["name"]) or {}
            now = time.time()
            clean["author"] = prev.get("author") or by
            clean["created"] = prev.get("created") or now
            clean["updated"] = now
            if original and original != clean["name"]:
                if not self._path(original).exists():
                    raise ToolboxError(f"没有这个工具：{original}")
                self._path(original).unlink()
            tmp = self._path(clean["name"]).with_suffix(".tmp")
            tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2))
            tmp.replace(self._path(clean["name"]))
        self._changed()
        return clean

    def delete(self, name: str) -> None:
        p = self._path(name)
        if not p.exists():
            raise ToolboxError(f"没有这个自定义工具：{name}（内置工具不能删除，可以停用）")
        with self._lock:
            trash = self.root / ".trash"
            trash.mkdir(exist_ok=True)
            p.replace(trash / f"{name}-{int(time.time())}.json")    # recoverable by hand
        self._changed()

    def set_enabled(self, name: str, on: bool, *, builtin_names: set[str]) -> None:
        if name in PROTECTED and not on:
            raise ToolboxError(f"{name} 是必需的工具，不能停用")
        with self._lock:
            if name in builtin_names:
                st = self._builtin_state()
                dis = set(st.get("disabled") or [])
                (dis.discard if on else dis.add)(name)
                st["disabled"] = sorted(dis)
                self.root.mkdir(parents=True, exist_ok=True)
                (self.root / ".builtin.json").write_text(json.dumps(st, ensure_ascii=False, indent=1))
            else:
                d = self.custom_get(name)
                if d is None:
                    raise ToolboxError(f"没有这个工具：{name}")
                d["enabled"] = on
                d["updated"] = time.time()
                self._path(name).write_text(json.dumps(d, ensure_ascii=False, indent=2))
        self._changed()

    def _changed(self) -> None:
        self.rev += 1
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.exception("toolbox listener failed")

    # ------------------------------------------------------------------ execution
    async def run(self, spec: dict, args: dict) -> Any:
        args = args if isinstance(args, dict) else {}
        kind, timeout = spec.get("kind"), max(1, min(int(spec.get("timeout") or 30), 120))
        t0 = time.time()
        if kind == "python":
            out = await self._run_python(spec["code"], args, timeout)
        elif kind == "shell":
            out = await self._run_shell(spec["command"], args, timeout)
        elif kind == "http":
            out = await asyncio.to_thread(self._run_http, spec, args, timeout)
        else:
            raise ToolboxError(f"不认识的工具类型：{kind}")
        log.info("custom tool %s ran in %.0f ms", spec.get("name"), 1000 * (time.time() - t0))
        return out

    async def _proc(self, argv: list[str], stdin: bytes, timeout: int, env: dict | None = None) -> tuple[int, str, str]:
        p = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.PIPE, env=env, cwd=str(Path.home()))
        try:
            out, err = await asyncio.wait_for(p.communicate(stdin), timeout)
        except asyncio.TimeoutError:
            p.kill()
            await p.wait()
            raise ToolboxError(f"运行超过 {timeout} 秒，已停止") from None
        return p.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")

    _PY_WRAPPER = (
        "import json,sys\n"
        "args=json.loads(sys.stdin.read() or '{}')\n"
        "ns={'__name__':'__genie_tool__','args':args}\n"
        "exec(compile(open(sys.argv[1],encoding='utf-8').read(),'<tool>','exec'),ns)\n"
        "fn=ns.get('run') or ns.get('main')\n"
        "res=fn(args) if callable(fn) else ns.get('result')\n"
        "if res is not None:\n"
        "    sys.stdout.write('\\n\\x1eRESULT\\x1e'+json.dumps(res,ensure_ascii=False,default=str))\n"
    )

    async def _run_python(self, code: str, args: dict, timeout: int) -> dict:
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
            f.write(code)
            path = f.name
        try:
            rc, out, err = await self._proc([sys.executable, "-I", "-c", self._PY_WRAPPER, path],
                                            json.dumps(args, ensure_ascii=False).encode(), timeout)
        finally:
            os.unlink(path)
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

    async def _run_shell(self, command: str, args: dict, timeout: int) -> dict:
        def sub(m: re.Match) -> str:
            k = m.group(1)
            if k == "args":
                return shlex.quote(json.dumps(args, ensure_ascii=False))
            v = args.get(k, "")
            return shlex.quote(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
        cmd = re.sub(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", sub, command)
        env = {**os.environ, "GENIE_ARGS": json.dumps(args, ensure_ascii=False)}
        for k, v in args.items():
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k):
                env[f"GENIE_ARG_{k.upper()}"] = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        rc, out, err = await self._proc(["/bin/zsh", "-c", cmd], json.dumps(args, ensure_ascii=False).encode(), timeout, env)
        d: dict[str, Any] = {"exit": rc}
        if out.strip():
            d["output"] = out.strip()[-OUT_LIMIT:]
        if err.strip():
            d["stderr" if rc == 0 else "error"] = err.strip()[-4000:]
        return d

    def _run_http(self, spec: dict, args: dict, timeout: int) -> dict:
        def fill(text: str, enc: Callable[[Any], str]) -> str:
            return re.sub(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}",
                          lambda m: enc(args if m.group(1) == "args" else args.get(m.group(1), "")), text)
        url = fill(spec["url"], lambda v: urllib.parse.quote(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False), safe=""))
        method = spec.get("method") or "GET"
        headers = {k: fill(v, lambda x: x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)) for k, v in (spec.get("headers") or {}).items()}
        headers.setdefault("User-Agent", "OpenGenie-tool/1.0")
        data = None
        if spec.get("body"):
            data = fill(spec["body"], lambda v: json.dumps(v, ensure_ascii=False)).encode()
        elif method in ("POST", "PUT", "PATCH"):
            data = json.dumps(args, ensure_ascii=False).encode()
            headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, ctype, raw = r.status, r.headers.get("Content-Type", ""), r.read(400_000)
        except urllib.error.HTTPError as e:
            status, ctype, raw = e.code, e.headers.get("Content-Type", ""), e.read(20_000)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ToolboxError(f"请求失败：{getattr(e, 'reason', e)}") from None
        text = raw.decode("utf-8", "replace")
        body: Any = text[:OUT_LIMIT]
        if "json" in ctype:
            try:
                body = json.loads(text)
            except ValueError:
                pass
        return {"status": status, "body": body}

    # ------------------------------------------------------------------ what each model sees
    def brain_tools(self) -> list["Tool"]:
        """Enabled custom tools for the brain, as registry Tools."""
        from .tools.registry import Tool, ToolError
        out: list[Tool] = []
        for spec in self.custom_list():
            if not spec.get("enabled", True) or "brain" not in (spec.get("scopes") or ["brain"]):
                continue

            async def handler(ctx, a, _spec=spec):
                if _spec.get("risk") == "L2":
                    from .tools.desktop import require_l2
                    await require_l2(ctx, f"运行工具 {_spec['name']}")
                try:
                    return await self.run(_spec, a)
                except ToolboxError as e:
                    raise ToolError("tool_failed", str(e)) from None

            out.append(Tool(name=spec["name"], description=f"{spec['description']}（自定义工具）",
                            schema=spec.get("params") or {"type": "object", "properties": {}}, handler=handler,
                            risk=spec.get("risk", "L1"), kind="custom"))
        return out

    def front_tools(self) -> list[dict]:
        return [s for s in self.custom_list() if s.get("enabled", True) and "front" in (s.get("scopes") or [])]

    async def run_front(self, name: str, text: str) -> Any:
        """A front-scoped tool called through delegate_task: the free text goes to the first string parameter."""
        spec = next((s for s in self.front_tools() if s["name"] == name), None)
        if spec is None:
            raise ToolboxError(f"前台没有叫 {name} 的工具")
        if spec.get("risk") == "L2":
            raise ToolboxError("这个工具有后果，只能交给大脑在确认后运行")
        props = (spec.get("params") or {}).get("properties") or {}
        args: dict[str, Any] = {}
        text = (text or "").strip()
        if text.startswith("{"):
            try:
                args = json.loads(text)
            except ValueError:
                args = {}
        if not args and text and props:
            req = (spec.get("params") or {}).get("required") or []
            key = next((k for k in req if props.get(k, {}).get("type", "string") == "string"), None) \
                or next((k for k, v in props.items() if v.get("type", "string") == "string"), None)
            if key:
                args = {key: text}
        return await self.run(spec, args)

    def front_block(self) -> str:
        tools = self.front_tools()
        if not tools:
            return ""
        lines = [f"- {t['name']}：{t['description'][:80]}" for t in tools[:12]]
        return ("你还可以直接用这些工具（很快，不经过大脑）：调用 delegate_task，task 写“用工具：工具名 要传的内容”，"
                "例如“用工具：" + tools[0]["name"] + " …”。\n" + "\n".join(lines))

    # ------------------------------------------------------------------ the catalog
    def catalog(self, registry: "Registry | None") -> list[dict]:
        """Every tool, built-in and custom, with its tags (scopes, source, category, risk) for the settings page."""
        out: list[dict] = []
        disabled = self.disabled_builtins()
        builtin_names: set[str] = set()
        if registry is not None:
            for t in registry:
                builtin_names.add(t.name)
                scopes = ["brain", "front"] if t.name in FRONT_ALIASES else ["brain"]
                out.append({"name": t.name, "description": t.description, "schema": t.schema, "category": _category(t),
                            "scopes": scopes, "source": "builtin", "kind": t.kind, "risk": t.risk,
                            "enabled": t.name not in disabled, "protected": t.name in PROTECTED,
                            "front_via": FRONT_ALIASES.get(t.name)})
        try:
            from .o5.client import DELEGATE_TOOL
            fn = DELEGATE_TOOL["function"]
            out.append({"name": fn["name"], "description": fn["description"], "schema": fn["parameters"], "category": "协作",
                        "scopes": ["front"], "source": "builtin", "kind": "front", "risk": "L0", "enabled": True,
                        "protected": True, "front_via": "前台模型唯一的原生工具（O5 网关只放行这一个名字）；其他前台能力都借它的 task 前缀。"})
        except Exception:  # noqa: BLE001 — the catalog must not depend on the front's module loading
            pass
        out.append({"name": "recall_memory", "description": "查记忆：在 Genie 的记忆里按关键词检索，把最相关的几条直接交回前台（毫秒级，不经过大脑）。",
                    "schema": {"type": "object", "properties": {"task": {"type": "string", "description": "“查记忆：要查的事”"}}, "required": ["task"]},
                    "category": "记忆", "scopes": ["front"], "source": "builtin", "kind": "front", "risk": "L0", "enabled": True,
                    "protected": True, "front_via": "前台：delegate_task 写「查记忆：要查的事」。大脑不需要它：记忆直接写在大脑的系统提示里。"})
        for spec in self.custom_list():
            entry = {k: v for k, v in spec.items() if k != "params"}
            entry.update(schema=spec.get("params") or {"type": "object", "properties": {}}, source="custom",
                         protected=False, front_via="前台：delegate_task 写「用工具：" + spec["name"] + " 要传的内容」。" if "front" in spec.get("scopes", []) else None)
            out.append(entry)
        pm = _plugins()
        if pm is not None:   # docs/11: plugin tools, read-only here (managed in 设置 › 插件)
            try:
                out.extend(pm.catalog())
            except Exception:  # noqa: BLE001
                log.exception("plugin tools in the catalog failed")
        return out

    def taken_names(self, registry: "Registry | None") -> set[str]:
        names = {"delegate_task", "recall_memory"}
        if registry is not None:
            names |= {t.name for t in registry}
        pm = _plugins()
        if pm is not None:   # a custom tool can't take a plugin tool's name either (docs/11 §4.6)
            try:
                names |= set(pm.tool_names())
            except Exception:  # noqa: BLE001
                log.exception("plugin tool names failed")
        return names


def _plugins():
    try:
        from .plugins import manager as plugins_mod
        return plugins_mod.peek()
    except Exception:  # noqa: BLE001
        log.exception("plugins unavailable")
        return None


_store: Toolbox | None = None
_store_lock = threading.Lock()


def store() -> Toolbox:
    global _store
    with _store_lock:
        if _store is None:
            _store = Toolbox(config_mod.SUPPORT / "tools")
        return _store


def use_dir(root: Path) -> Toolbox:
    """Point the store at another directory (tests)."""
    global _store
    with _store_lock:
        _store = Toolbox(root)
    return _store
