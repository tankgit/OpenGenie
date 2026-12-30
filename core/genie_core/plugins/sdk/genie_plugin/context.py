"""`ctx` — the plugin's only way into Genie (docs/11 §4.5). Every member is a JSON-RPC request to genie-core, which
checks the plugin's permissions and limits; nothing here touches Genie's files or code.

Quick members return values directly: ctx.plugin · ctx.storage · ctx.files · ctx.settings · ctx.secrets · ctx.log ·
ctx.events. Members that wait on the network or the user (ctx.net · ctx.ask · ctx.notify · ctx.cards · ctx.tools ·
ctx.connectors) return the value in a plain (sync) handler and an awaitable in an `async def` handler:

    def run(ctx, args):            data = ctx.net.get(url)
    async def run(ctx, args):      data = await ctx.net.get(url)

Secrets: `ctx.secrets.get(key)` fetches this plugin's own secrets once per process (the user confirms with Touch ID /
the Mac's password) and keeps them only in this process's memory. Anything this process logs or returns has those
values masked (`***`); use `ctx.log.redact(x)` for your own strings too.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
from typing import Any, Callable

_SECRETS: set[str] = set()          # secret values this process holds: masked in logs and results
_SECRETS_LOCK = threading.Lock()


class GenieError(Exception):
    """A ctx call genie-core refused or that failed: `.code` (denied · forbidden · invalid · unavailable · …) and a
    readable `.message`."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def __str__(self) -> str:
        return self.message


class PermissionDenied(GenieError):
    pass


def _remember_secret(v: Any) -> None:
    if isinstance(v, str) and len(v) >= 4:
        with _SECRETS_LOCK:
            _SECRETS.add(v)


def redact(value: Any) -> Any:
    """`value` with every secret this process holds replaced by ***; dicts / lists are walked."""
    with _SECRETS_LOCK:
        secrets = sorted(_SECRETS, key=len, reverse=True)
    if not secrets:
        return value

    def walk(x: Any) -> Any:
        if isinstance(x, str):
            for s in secrets:
                if s in x:
                    x = x.replace(s, "***")
            return x
        if isinstance(x, dict):
            return {walk(k) if isinstance(k, str) else k: walk(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [walk(v) for v in x]
        return x
    return walk(value)


def _slow(rpc: Any, method: str, params: dict, timeout: float | None = None, post: Callable[[Any], Any] | None = None) -> Any:
    """Blocking in a sync handler; an awaitable inside a running event loop (async handlers)."""
    def run() -> Any:
        r = rpc.call(method, params, timeout)
        return post(r) if post else r
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return run()
    return loop.run_in_executor(None, run)


class _Info:
    """ctx.plugin: who this is (read-only)."""
    __slots__ = ("id", "namespace", "version", "name", "data_dir")

    def __init__(self, info: dict):
        for k in self.__slots__:
            object.__setattr__(self, k, str(info.get(k) or ""))

    def __setattr__(self, k: str, v: Any) -> None:
        raise AttributeError("ctx.plugin is read-only")

    def __repr__(self) -> str:
        return f"<plugin {self.id} {self.version}>"


class _Storage:
    """ctx.storage: this plugin's key-value store (data/storage.json, ≤ 1 MB, kept across updates)."""

    def __init__(self, rpc: Any, data_dir: str):
        self._rpc, self._dir = rpc, data_dir

    def get(self, key: str, default: Any = None) -> Any:
        r = self._rpc.call("storage.get", {"key": key})
        return r.get("value") if r.get("found") else default

    def set(self, key: str, value: Any) -> None:
        self._rpc.call("storage.set", {"key": key, "value": value})

    def delete(self, key: str) -> bool:
        return bool(self._rpc.call("storage.delete", {"key": key}).get("deleted"))

    def list(self, prefix: str = "") -> list[str]:
        return list(self._rpc.call("storage.list", {"prefix": prefix}).get("keys") or [])

    def clear(self) -> None:
        self._rpc.call("storage.clear", {})

    def rename(self, old: str, new: str) -> bool:
        return bool(self._rpc.call("storage.rename", {"old": old, "new": new}).get("renamed"))

    def path(self, name: str) -> str:
        """A file in this plugin's own data folder (the process's working directory) for bigger data."""
        name = str(name or "").strip()
        parts = name.replace("\\", "/").split("/")
        if not name or name.startswith(("/", "~")) or any(p in ("", ".", "..") for p in parts):
            raise GenieError("invalid", f"文件名不对：{name!r}（写相对路径，不能有 ..）")
        return os.path.join(self._dir, *parts)


class _Files:
    """ctx.files: read-only access to this plugin's own package files (templates, data)."""

    def __init__(self, rpc: Any):
        self._rpc = rpc

    def read(self, path: str) -> str:
        return str(self._rpc.call("files.read", {"path": path}).get("text") or "")

    def list(self, folder: str = "") -> list[str]:
        return list(self._rpc.call("files.list", {"dir": folder}).get("files") or [])


class _Settings:
    """ctx.settings: this plugin's own settings (plugin.<id>.*), and a few of Genie's (read-only)."""

    def __init__(self, rpc: Any):
        self._rpc = rpc

    def get(self, key: str | None = None, default: Any = None) -> Any:
        r = self._rpc.call("settings.get", {"key": key} if key else {})
        if key is None:
            return r.get("values") or {}
        return r.get("value", default) if r.get("found", True) else default

    def set(self, key: str, value: Any) -> Any:
        return self._rpc.call("settings.set", {"key": key, "value": value}).get("value")

    def get_system(self, key: str) -> Any:
        return self._rpc.call("settings.get_system", {"key": key}).get("value")


class _Secrets:
    """ctx.secrets: this plugin's own secrets (settings of type "secret", kept in the macOS Keychain)."""

    def __init__(self, rpc: Any, cache: dict):
        self._rpc, self._cache = rpc, cache

    def get(self, key: str) -> str | None:
        if key in self._cache:
            return self._cache[key]
        r = self._rpc.call("secrets.get", {"key": key})
        for k, v in (r.get("values") or {}).items():
            self._cache[k] = v
            _remember_secret(v)
        return self._cache.get(key)

    def shared(self, name: str, why: str = "") -> Any:
        """A secret from the user's own 密钥库 (needs the `secrets:<name>` permission; the user confirms every time)."""
        def keep(r: Any) -> str:
            v = str((r or {}).get("value") or "")
            _remember_secret(v)
            return v
        return _slow(self._rpc, "secrets.shared", {"name": name, "why": why}, None, keep)


class _Cards:
    """ctx.cards: show / update / close this plugin's own cards (they carry origin plugin:<id>)."""

    def __init__(self, rpc: Any):
        self._rpc = rpc

    def show(self, spec: dict, id: str | None = None) -> Any:  # noqa: A002
        return _slow(self._rpc, "cards.show", {"spec": redact(spec), **({"id": id} if id else {})}, None,
                     lambda r: (r or {}).get("id"))

    def patch(self, id: str, ops: list) -> Any:  # noqa: A002
        return _slow(self._rpc, "cards.patch", {"id": id, "ops": redact(ops)})

    def close(self, id: str) -> Any:  # noqa: A002
        return _slow(self._rpc, "cards.close", {"id": id})


class _Tools:
    def __init__(self, rpc: Any):
        self._rpc = rpc

    def call(self, name: str, args: dict | None = None) -> Any:
        """One of this plugin's own tools, or an allowed built-in one (L2 ones are refused: ask the user first)."""
        return _slow(self._rpc, "tools.call", {"name": name, "args": args or {}}, None, lambda r: (r or {}).get("result"))


class _Connectors:
    def __init__(self, rpc: Any):
        self._rpc = rpc

    def send(self, to: str, text: str) -> Any:
        return _slow(self._rpc, "connectors.send", {"to": to, "text": redact(text)})

    def invoke(self, to: str, trigger: str, args: dict | None = None, wait: float = 60) -> Any:
        return _slow(self._rpc, "connectors.invoke", {"to": to, "trigger": trigger, "args": redact(args or {}), "wait": wait})


class _Net:
    """ctx.net: HTTP to the hosts in the manifest's `network:` permissions only (10 s, response ≤ 200 KB)."""

    def __init__(self, rpc: Any):
        self._rpc = rpc

    def request(self, method: str, url: str, *, params: dict | None = None, headers: dict | None = None,
                json: Any = None, data: str | None = None, timeout: float | None = None) -> Any:  # noqa: A002
        """The whole response: {status, url, headers, text, json?}."""
        p: dict[str, Any] = {"method": method, "url": url}
        if params:
            p["params"] = params
        if headers:
            p["headers"] = headers
        if json is not None:
            p["json"] = json
        if data is not None:
            p["data"] = data
        if timeout:
            p["timeout"] = timeout
        return _slow(self._rpc, "net.request", p)

    @staticmethod
    def _body(r: dict) -> Any:
        if int(r.get("status") or 0) >= 400:
            raise GenieError("http_status", f"HTTP {r.get('status')}：{str(r.get('text') or '')[:200]}")
        return r["json"] if "json" in r else r.get("text")

    def _simple(self, method: str, url: str, **kw: Any) -> Any:
        p: dict[str, Any] = {"method": method, "url": url, **{k: v for k, v in kw.items() if v is not None}}
        return _slow(self._rpc, "net.request", p, None, self._body)

    def get(self, url: str, *, params: dict | None = None, headers: dict | None = None, timeout: float | None = None) -> Any:
        """The response body: parsed JSON when it is JSON, else text. HTTP errors raise GenieError."""
        return self._simple("GET", url, params=params, headers=headers, timeout=timeout)

    def post(self, url: str, *, json: Any = None, data: str | None = None, params: dict | None = None,  # noqa: A002
             headers: dict | None = None, timeout: float | None = None) -> Any:
        return self._simple("POST", url, json=json, data=data, params=params, headers=headers, timeout=timeout)


class _Log:
    """ctx.log: the plugin's own log (设置 › 插件 › 日志). Secrets this process holds are masked."""

    def __init__(self, rpc: Any):
        self._rpc = rpc

    def _write(self, level: str, msg: Any, args: tuple) -> None:
        try:
            text = str(msg) % args if args else str(msg)
        except (TypeError, ValueError):
            text = " ".join([str(msg), *map(str, args)])
        self._rpc.notify("log", {"level": level, "msg": redact(text)[:2000]})

    def info(self, msg: Any, *args: Any) -> None:
        self._write("info", msg, args)

    def warning(self, msg: Any, *args: Any) -> None:
        self._write("warning", msg, args)

    warn = warning

    def error(self, msg: Any, *args: Any) -> None:
        self._write("error", msg, args)

    def debug(self, msg: Any, *args: Any) -> None:
        self._write("debug", msg, args)

    @staticmethod
    def redact(value: Any) -> Any:
        return redact(value)


class _Notify:
    """ctx.notify(text, level="notify") · ctx.notify.say(text): through Genie's notices (quiet mode: only recorded)."""

    def __init__(self, rpc: Any):
        self._rpc = rpc

    def __call__(self, text: str, level: str = "notify", title: str = "") -> Any:
        return _slow(self._rpc, "notify", {"text": redact(text), "level": level, "title": redact(title)})

    def notify(self, text: str, level: str = "notify", title: str = "") -> Any:
        return self(text, level, title)

    def say(self, text: str) -> Any:
        return self(text, "speak")


class _Events:
    def __init__(self, rpc: Any, plugin: Any):
        self._rpc, self._plugin = rpc, plugin

    def on(self, topic: str, handler: Callable | None = None) -> Callable:
        """ctx.events.on(topic, handler) — or as a decorator. Genie checks the `events:<topic>` permission now."""
        self._rpc.call("events.on", {"topic": topic})

        def deco(fn: Callable) -> Callable:
            return self._plugin.on(topic)(fn)
        return deco(handler) if handler is not None else deco


class Context:
    """What a handler gets as `ctx`. One per call (ctx.args is that call's input); all share the connection."""

    def __init__(self, rpc: Any, info: dict, plugin: Any, secret_cache: dict, args: dict | None = None):
        self._rpc = rpc
        self.plugin = _Info(info)
        self.args = dict(args or {})
        self.storage = _Storage(rpc, self.plugin.data_dir)
        self.files = _Files(rpc)
        self.settings = _Settings(rpc)
        self.secrets = _Secrets(rpc, secret_cache)
        self.cards = _Cards(rpc)
        self.tools = _Tools(rpc)
        self.connectors = _Connectors(rpc)
        self.net = _Net(rpc)
        self.log = _Log(rpc)
        self.notify = _Notify(rpc)
        self.events = _Events(rpc, plugin)

    def ask(self, question: str, options: list | None = None, risk: str | None = None, timeout: float | None = None) -> Any:
        """Ask the user (card, voice, Feishu) and wait: {"choice", "label", "text"}; None if unanswered / declined."""
        p: dict[str, Any] = {"question": redact(question)}
        if options:
            p["options"] = options
        if risk:
            p["risk"] = risk
        if timeout:
            p["timeout"] = timeout

        def post(r: Any) -> Any:
            return r if isinstance(r, dict) and r.get("answered") else None
        return _slow(self._rpc, "ask", p, None, post)

    def say(self, text: str) -> Any:
        return self.notify.say(text)


def dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, default=str, separators=(",", ":"))
