"""plugin-host: one process per enabled code plugin (docs/11 §4.5, §7.4). Standard library only.

    python -I -B host.py <sdk dir> <plugin root> <entry> <info json>

genie-core starts it (runtime.py) with the plugin's data folder as the working directory, a scrubbed environment and
`-I` (no PYTHON* variables, no user site-packages, the script's folder not on sys.path). Only the `genie_plugin` SDK
folder and the plugin's own package folder are put on sys.path — never genie-core's — and `main.py` is loaded from
the package. It talks JSON-RPC 2.0 over stdio, one JSON object per line:

    core → host   activate · deactivate · call_tool · dispatch_event · migrate · settings_changed · shutdown
    host → core   ctx.* requests (storage.get, net.request, …) · notifications: ready, log

The real stdout is kept for the protocol; whatever the plugin prints (print, warnings, tracebacks) goes to stderr,
which genie-core copies into the plugin's log — with the secrets this process holds masked.
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import io
import itertools
import json
import os
import sys
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any

PROTOCOL = 1
MAX_LINE = 4 * 1024 * 1024          # one message either way
MAX_RESULT = 200 * 1024             # a handler's result (JSON) — bigger is an error
WORKERS = 8                         # tool calls (≤ 4, the core enforces it) + events + lifecycle + spare
CORE_METHODS = ("activate", "deactivate", "call_tool", "dispatch_event", "migrate", "settings_changed", "shutdown")


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class Redacting(io.TextIOBase):
    """sys.stdout / sys.stderr for plugin code: everything to the real stderr, secrets masked."""

    def __init__(self, raw: Any, redact: Any):
        self.raw, self.redact = raw, redact

    def writable(self) -> bool:
        return True

    def write(self, s: str) -> int:
        try:
            self.raw.write(self.redact(s))
            self.raw.flush()
        except Exception:  # noqa: BLE001 — logging must never break the plugin
            pass
        return len(s)

    def flush(self) -> None:
        try:
            self.raw.flush()
        except Exception:  # noqa: BLE001
            pass


class Host:
    def __init__(self, out: Any, root: str, entry: str, info: dict):
        self.out = out
        self.root, self.entry, self.info = root, entry, info
        self.lock = threading.Lock()
        self.ids = itertools.count(1)
        self.pending: dict[str, list] = {}           # our request id → [event, response]
        self.pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="plugin")
        self.secret_cache: dict[str, Any] = {}
        self.plugin: Any = None
        self.module: Any = None
        self.lifecycle = info.get("lifecycle") or {}
        self.closing = False

    # ------------------------------------------------------------------ wire
    def send(self, msg: dict) -> None:
        from genie_plugin.context import dumps
        line = dumps(msg)
        with self.lock:
            self.out.write(line + "\n")
            self.out.flush()

    def call(self, method: str, params: dict, timeout: float | None = None) -> Any:
        """A ctx.* request to genie-core; blocks this worker thread until the answer."""
        from genie_plugin.context import GenieError, PermissionDenied
        rid = f"h{next(self.ids)}"
        ev = threading.Event()
        slot: list = [ev, None]
        self.pending[rid] = slot
        try:
            self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        except (OSError, ValueError) as e:
            self.pending.pop(rid, None)
            raise GenieError("unavailable", f"和 Genie 的连接断了：{e}") from None
        if not ev.wait(timeout):
            self.pending.pop(rid, None)
            raise GenieError("timeout", f"{method} 没有及时回应")
        msg = slot[1] or {}
        if "error" in msg:
            err = msg["error"] if isinstance(msg["error"], dict) else {}
            code = str((err.get("data") or {}).get("code") or "error") if isinstance(err.get("data"), dict) else "error"
            cls = PermissionDenied if code in ("forbidden", "permission") else GenieError
            raise cls(code, str(err.get("message") or "出错了"))
        return msg.get("result")

    def notify(self, method: str, params: dict) -> None:
        try:
            self.send({"jsonrpc": "2.0", "method": method, "params": params})
        except (OSError, ValueError):
            pass

    # ------------------------------------------------------------------ loading main.py
    def load(self) -> dict:
        import genie_plugin
        self.plugin = genie_plugin.plugin
        path = os.path.join(self.root, self.entry)
        spec = importlib.util.spec_from_file_location("genie_plugin_main", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"读不了 {self.entry}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["genie_plugin_main"] = mod
        spec.loader.exec_module(mod)
        self.module = mod
        return self.plugin.describe()

    def ctx(self, args: dict | None = None) -> Any:
        from genie_plugin.context import Context
        return Context(self, self.info, self.plugin, self.secret_cache, args)

    def run(self, fn: Any, *args: Any) -> Any:
        """Run a handler (sync, or async in its own event loop on this worker thread)."""
        from genie_plugin import call_flex
        r = call_flex(fn, *args)
        if inspect.isawaitable(r):
            async def wait() -> Any:
                return await r
            r = asyncio.run(wait())
        return r

    def run_entry(self, entry: str, function: str, args: dict) -> Any:
        """A tool's own `entry` file (P1 style): run(args), or run(ctx, args) when it takes two."""
        mods = self.__dict__.setdefault("_entries", {})
        mod = mods.get(entry)
        if mod is None:
            path = os.path.realpath(os.path.join(self.root, entry))
            if not path.startswith(os.path.realpath(self.root) + os.sep):
                raise RpcError(-32602, "entry 在插件文件夹外面")
            spec = importlib.util.spec_from_file_location(f"genie_plugin_tool_{len(mods)}", path)
            if spec is None or spec.loader is None:
                raise RpcError(-32004, f"读不了 {entry}")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mods[entry] = mod
        fn = getattr(mod, function, None)
        if not callable(fn):
            raise RpcError(-32004, f"{entry} 里没有函数 {function}")
        try:
            n = len([p for p in inspect.signature(fn).parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])
        except (TypeError, ValueError):
            n = 1
        return self.run(fn, self.ctx(args), args) if n >= 2 else self.run(fn, args)

    def _hooks(self, topic: str) -> list:
        """Decorated handlers, then the manifest's lifecycle function (default on_<name>) if it isn't one of them."""
        hs = list(self.plugin.events.get(topic) or [])
        if topic in ("activate", "deactivate"):
            name = self.lifecycle.get(topic) or f"on_{topic}"
            fn = getattr(self.module, name, None)
            if callable(fn) and fn not in hs:
                hs.append(fn)
        return hs

    # ------------------------------------------------------------------ core → host
    def handle(self, method: str, params: dict) -> Any:
        from genie_plugin import Version
        from genie_plugin.context import redact
        if method == "call_tool":
            name = params.get("name")
            fn = self.plugin.tools.get(name) if isinstance(name, str) else None
            args = params.get("args") if isinstance(params.get("args"), dict) else {}
            if fn is None and isinstance(params.get("entry"), str):
                return redact(self.run_entry(params["entry"], str(params.get("function") or "run"), args))
            if fn is None:
                raise RpcError(-32004, f"插件代码里没有用 @plugin.tool(\"{name}\") 注册这个工具")
            return redact(self.run(fn, self.ctx(args), args))
        if method in ("activate", "deactivate"):
            for fn in self._hooks(method):
                self.run(fn, self.ctx())
            return {"ok": True}
        if method == "dispatch_event":
            topic = str(params.get("topic") or "")
            data = params.get("data") if isinstance(params.get("data"), dict) else {}
            hs = self._hooks(topic)
            for fn in hs:
                self.run(fn, self.ctx(), data)
            return {"ok": True, "handled": len(hs)}
        if method == "settings_changed":
            for fn in self._hooks("settings.changed"):
                self.run(fn, self.ctx(), {"keys": params.get("keys") or [], "scope": "plugin"})
            return {"ok": True}
        if method == "migrate":
            fns = list(self.plugin.migrations)
            name = self.lifecycle.get("migrate") or "on_migrate"
            fn = getattr(self.module, name, None)
            if callable(fn) and fn not in fns:
                fns.append(fn)
            frm = Version(str(params.get("from_version") or "0.0.0"))
            for f in fns:
                self.run(f, self.ctx(), frm)
            return {"ok": True, "ran": len(fns)}
        raise RpcError(-32601, f"unknown method {method}")

    def serve(self, msg: dict) -> None:
        from genie_plugin.context import dumps, redact
        rid, method = msg.get("id"), msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        try:
            result = self.handle(method, params)
            text = dumps(result)
            if len(text.encode("utf-8")) > MAX_RESULT:
                raise RpcError(-32005, f"结果太大了（{len(text.encode('utf-8')) // 1024} KB，上限 {MAX_RESULT // 1024} KB）")
            reply = {"jsonrpc": "2.0", "id": rid, "result": json.loads(text)}
        except RpcError as e:
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": e.code, "message": redact(e.message)}}
        except BaseException as e:  # noqa: BLE001 — a plugin bug is an error reply, never a dead host
            tb = redact("".join(traceback.format_exception(type(e), e, e.__traceback__))[-3000:])
            sys.stderr.write(tb)
            code = getattr(e, "code", None) if e.__class__.__name__ in ("GenieError", "PermissionDenied") else None
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32000, "message": redact(f"{type(e).__name__}: {e}")[:2000],
                                                             "data": {"code": code or "plugin_error", "trace": tb[-1200:]}}}
        try:
            self.send(reply)
        except (OSError, ValueError):
            pass
        if method == "shutdown":
            self.bye()

    def bye(self) -> None:
        self.closing = True
        try:
            self.out.flush()
        except Exception:  # noqa: BLE001
            pass
        os._exit(0)

    # ------------------------------------------------------------------ the loop
    def loop(self, stdin: Any) -> None:
        while True:
            line = stdin.readline(MAX_LINE + 1)
            if not line:
                os._exit(0)                     # genie-core went away
            if len(line) > MAX_LINE:
                sys.stderr.write("plugin-host: message too long, dropped\n")
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                sys.stderr.write("plugin-host: bad JSON from core, dropped\n")
                continue
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                continue
            if "method" in msg:
                method = msg.get("method")
                rid = msg.get("id")
                if not isinstance(rid, (str, int)) or isinstance(rid, bool):
                    continue                    # the core sends no notifications to the host
                if method not in CORE_METHODS:
                    self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown method {method!r}"}})
                    continue
                if msg.get("params") is not None and not isinstance(msg.get("params"), dict):
                    self.send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "params must be an object"}})
                    continue
                if method == "shutdown":
                    self.serve(msg)
                    continue
                self.pool.submit(self.serve, msg)
                continue
            slot = self.pending.pop(str(msg.get("id")), None)
            if slot is not None:
                slot[1] = msg
                slot[0].set()


def main(argv: list[str]) -> int:
    if len(argv) != 5:
        sys.stderr.write("usage: host.py <sdk dir> <plugin root> <entry> <info json>\n")
        return 2
    sdk_dir, root, entry, info_json = argv[1:]
    try:
        info = json.loads(info_json)
    except ValueError:
        sys.stderr.write("plugin-host: bad info\n")
        return 2
    # keep the real stdout for the protocol; fd 1 (print, child processes) goes to stderr from now on
    rpc_fd = os.dup(1)
    os.dup2(2, 1)
    out = os.fdopen(rpc_fd, "w", encoding="utf-8", newline="\n")
    sys.path[:0] = [sdk_dir, root]
    from genie_plugin.context import redact
    err = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)
    stdin = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace")
    sys.stdout = Redacting(err, redact)
    sys.stderr = Redacting(err, redact)
    host = Host(out, root, entry, info)
    try:
        desc = host.load()
        host.notify("ready", {"protocol": PROTOCOL, "pid": os.getpid(), **desc})
    except BaseException as e:  # noqa: BLE001
        tb = "".join(traceback.format_exception(type(e), e, e.__traceback__))
        sys.stderr.write(tb)
        last = tb.strip().splitlines()[-1] if tb.strip() else repr(e)
        host.notify("ready", {"protocol": PROTOCOL, "error": redact(last)[:500]})
        out.flush()
        return 3
    host.loop(stdin)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
