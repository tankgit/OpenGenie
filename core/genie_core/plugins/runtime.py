"""plugin-host supervision: one process per enabled code plugin, JSON-RPC over stdio (docs/11 §4.5, §7.4).

    Runtime.call_tool(a, spec, args)       a `kind: "python"` tool of a plugin with `runtime` → its @plugin.tool handler
    Runtime.dispatch_event(pid, topic, …)  events, in order, never blocking tool calls
    Runtime.kick(pid)                      start it now (enable): its `activate` hook runs
    Runtime.discard(pid) / stop(pid)       disable / uninstall / update / Genie quits: `deactivate`, then the process goes
    Runtime.run_migrate_sync(a, from)      the new version's `migrate(ctx, from_version)` when an update is approved

Started on demand and stopped after 5 idle minutes. A call that runs past its `timeout` (≤ 120 s) kills the process;
a process that dies is started again after 1, 2, 4 … 30 s; 5 crashes / kills within 120 s put the plugin in state
`error` with the reason on its page (enabling it again clears that). At most 4 tool calls run at once (more wait);
events are delivered one after another on their own queue. A broken plugin never stops Genie or another plugin.

`activate` runs every time the process starts (each start is a fresh process), `deactivate` before a deliberate stop
(idle, switched off, uninstalled, updated, Genie quitting) — never after a crash.

The host sends `ctx.*` requests; the core answers them (ctx.py) after checking the plugin's permissions — the host is
not trusted with anything. Only the SDK folder and the plugin's package are on its sys.path; its environment is
scrubbed (no API keys or tokens of Genie's), its working directory is its own data folder.
"""
from __future__ import annotations

import asyncio
import collections
import itertools
import json
import logging
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .contributions import PluginToolError
from .manifest import EVENT_TOPICS

if TYPE_CHECKING:
    from .contributions import Active
    from .manager import PluginManager

log = logging.getLogger("genie.plugins")

HERE = Path(__file__).resolve().parent
HOST_PY = HERE / "host.py"
SDK_DIR = HERE / "sdk"
MAX_LINE = 4 * 1024 * 1024 + 4096
ENV_KEEP = ("PATH", "HOME", "USER", "LOGNAME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "SHELL")

# events a plugin may subscribe to and the permission each needs (docs/11 §4.3; the bus: plugins/events.py)
EVENT_PERMS: dict[str, str | None] = {**EVENT_TOPICS, "activate": None, "deactivate": None}
LIFECYCLE_TOPICS = ("activate", "deactivate")


@dataclass
class Limits:
    """docs/11 §4.5 defaults; tests pass shorter ones."""
    calls: int = 4                       # tool calls running at once per plugin
    idle: float = 300                    # seconds without work → the process exits
    backoff: tuple = (1, 2, 4, 8, 16, 30)
    crash_window: float = 120
    crash_limit: int = 5
    ready: float = 20                    # loading main.py
    lifecycle: float = 30                # activate / deactivate / settings_changed
    event: float = 30
    stop_grace: float = 3
    ctx_parallel: int = 16               # ctx requests in flight per plugin
    log_per_min: int = 240               # stderr / ctx.log lines per minute into plugin.log
    bad_messages: int = 20               # protocol violations before the process is killed


class CtxError(Exception):
    """A ctx request refused or failed: `code` for the SDK (forbidden · invalid · denied · …), a readable message."""

    def __init__(self, code: str, message: str, rpc_code: int = -32001):
        super().__init__(message)
        self.code, self.message, self.rpc_code = code, message, rpc_code


class HostError(PluginToolError):
    """A call into the plugin's process failed (its exception, a timeout, a crash)."""

    def __init__(self, message: str, code: str = "plugin_error"):
        super().__init__(message)
        self.code = code


def declared_events(a: "Active") -> list[str]:
    return list((a.manifest.get("contributes") or {}).get("events") or [])


def event_permission(topic: str, perms: set[str]) -> str | None:
    """None if the plugin may receive `topic`, else the permission it lacks."""
    if topic not in EVENT_PERMS:
        return f"（没有这个事件：{topic}）"
    need = EVENT_PERMS[topic]
    return None if need is None or need in perms or (need.startswith("events:") and "events:*" in perms) else need


class Peer:
    """What ctx handlers know about the caller: the plugin, and per-process grants (secrets unlocked, refusals)."""

    def __init__(self, rt: "Runtime", a: "Active"):
        self.rt, self.a = rt, a
        self.pid = a.id
        self.secrets_unlocked = False
        self.secret_denied_at = 0.0
        self.shared_denied: dict[str, float] = {}
        self.migrating = False

    @property
    def perms(self) -> set[str]:
        return set(self.a.manifest.get("permissions") or [])


class Host(Peer):
    def __init__(self, rt: "Runtime", a: "Active"):
        super().__init__(rt, a)
        self.lim = rt.limits
        self.proc: asyncio.subprocess.Process | None = None
        self.state = "stopped"             # stopped · starting · running · backoff · error
        self.error = ""
        self.last_error = ""
        self.ready: dict = {}
        self.ids = itertools.count(1)
        self.pending: dict[str, asyncio.Future] = {}
        self.crashes: list[float] = []
        self.restarts = 0
        self.starts = 0
        self.next_start = 0.0
        self.started_at = 0.0
        self.last_used = time.monotonic()
        self.busy = 0
        self.ctx_inflight = 0
        self.bad = 0
        self.stderr_tail: collections.deque[str] = collections.deque(maxlen=20)
        self._log_window = (0.0, 0)
        self._killing = ""                 # why we are killing it (counts as a crash); "" for a deliberate stop
        self._stopping = False
        self._start_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()
        self._calls = asyncio.Semaphore(self.lim.calls)
        self._events: asyncio.Queue = asyncio.Queue()
        self._event_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()
        self._idle: asyncio.TimerHandle | None = None
        self._ready_fut: asyncio.Future | None = None
        self._exited: asyncio.Event = asyncio.Event()
        self._exited.set()

    # ------------------------------------------------------------------ status
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def status(self) -> dict:
        now = time.monotonic()
        return {"state": self.state, "error": self.error, "last_error": self.last_error, "pid": self.proc.pid if self.alive() else None,
                "restarts": self.restarts, "starts": self.starts,
                "crashes_recent": len([t for t in self.crashes if now - t < self.lim.crash_window]),
                "retry_in": round(max(0.0, self.next_start - now), 1) if self.state == "backoff" else 0,
                "busy": self.busy, "tools": self.ready.get("tools") or [], "events": self.ready.get("events") or [],
                "uptime": round(now - self.started_at) if self.alive() else 0}

    # ------------------------------------------------------------------ start
    async def start(self) -> None:
        if self.state == "running" and self.alive():
            return
        async with self._start_lock:
            if self.state == "running" and self.alive():
                return
            if self.state == "error":
                raise HostError(self.error or "插件出错停下了", "plugin_error_state")
            if self.rt.closed:
                raise HostError("Genie 正在退出", "unavailable")
            wait = self.next_start - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            if self.state == "error":
                raise HostError(self.error, "plugin_error_state")
            await self._spawn()

    async def _spawn(self) -> None:
        a = self.a
        rt = a.manifest.get("runtime") or {}
        a.data_dir.mkdir(parents=True, exist_ok=True)
        info = {"id": a.id, "namespace": a.manifest.get("namespace"), "version": a.manifest.get("version"), "name": a.name,
                "data_dir": str(a.data_dir), "lifecycle": a.manifest.get("lifecycle") or {}}
        argv = [self.rt.python, "-I", "-B", str(HOST_PY), str(SDK_DIR), str(a.root), rt.get("entry") or "main.py",
                json.dumps(info, ensure_ascii=False)]
        if self.proc is not None:   # the last process is still being reaped: let its exit be handled first
            try:
                await asyncio.wait_for(self._exited.wait(), 5)
            except asyncio.TimeoutError:
                pass
        self.state = "starting"
        self.secrets_unlocked = False
        self._killing = ""
        self._stopping = False
        self.bad = 0
        loop = asyncio.get_running_loop()
        self._ready_fut = loop.create_future()
        try:
            proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.PIPE, cwd=str(a.data_dir),
                                                        env=self.rt.env(a), limit=MAX_LINE, start_new_session=True)
        except OSError as e:
            self._crash(f"起不来：{e}")
            raise HostError(f"插件进程起不来：{e}") from None
        self.proc = proc
        self._exited = asyncio.Event()
        self.starts += 1
        self.started_at = time.monotonic()
        self._spawn_task(self._read(proc))
        self._spawn_task(self._read_err(proc))
        try:
            ready = await asyncio.wait_for(asyncio.shield(self._ready_fut), self.lim.ready)
        except asyncio.TimeoutError:
            await self._kill(f"{self.lim.ready:.0f} 秒内没有准备好")
            raise HostError("插件代码加载太慢，已停止") from None
        except HostError:
            raise
        if ready.get("error"):
            msg = f"插件代码加载失败：{ready['error']}"
            self._fail(msg)        # not worth retrying: the code itself is broken (enabling again clears it)
            await self._kill("")
            raise HostError(msg, "plugin_error_state")
        self.ready = ready
        self.state = "running"
        self.rt.audit(a.id, f"plugin-host started (pid {proc.pid}, tools: {', '.join(ready.get('tools') or []) or '—'})",
                      journal=False)
        self._check_events()
        try:
            self.busy += 1
            await self.request("activate", {}, self.lim.lifecycle)
        except HostError as e:
            if not self.alive():
                raise
            self.rt.plugin_log(a.id, f"activate failed: {e}")
        finally:
            self.busy -= 1
            self._touch()

    def _check_events(self) -> None:
        perms = self.perms
        declared = declared_events(self.a)
        for topic in self.ready.get("events") or []:
            miss = event_permission(topic, perms)
            if miss:
                self.rt.plugin_log(self.pid, f"event {topic} won't be delivered: needs {miss}")
            elif topic in EVENT_TOPICS and topic not in declared:
                self.rt.plugin_log(self.pid, f"event {topic} won't be delivered: not listed in contributes.events")

    def _spawn_task(self, coro: Any) -> asyncio.Task:
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    # ------------------------------------------------------------------ wire
    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                try:
                    line = await proc.stdout.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    self._violation("消息太长")
                    await self._kill("插件发来的消息太长（协议错误）")
                    break
                if not line:
                    break
                self._on_line(line)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("plugin %s: reader failed", self.pid)
        finally:
            try:
                await proc.wait()
            except Exception:  # noqa: BLE001
                pass
            if self.proc is proc:
                self._on_exit(proc)

    async def _read_err(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stderr is not None
        try:
            while True:
                try:
                    line = await proc.stderr.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    continue
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip()
                if text:
                    self.stderr_tail.append(text[:400])
                    self._log(f"[stderr] {text[:1000]}")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            pass

    def _log(self, line: str) -> None:
        start, n = self._log_window
        now = time.monotonic()
        if now - start > 60:
            start, n = now, 0
        n += 1
        self._log_window = (start, n)
        if n <= self.lim.log_per_min:
            self.rt.plugin_log(self.pid, line)
        elif n == self.lim.log_per_min + 1:
            self.rt.plugin_log(self.pid, "（日志太多了，这一分钟后面的先不记）")

    def _violation(self, what: str) -> None:
        self.bad += 1
        self._log(f"protocol: {what}")

    def _on_line(self, raw: bytes) -> None:
        try:
            msg = json.loads(raw)
        except ValueError:
            self._violation("不是 JSON")
            if self.bad > self.lim.bad_messages:
                self._spawn_task(self._kill("插件进程发来太多坏消息（协议错误）"))
            return
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            self._violation("不是 JSON-RPC 2.0")
            return
        method = msg.get("method")
        if isinstance(method, str):
            params = msg.get("params")
            if params is not None and not isinstance(params, dict):
                params = None
                if "id" in msg:
                    self._spawn_task(self._reply_error(msg.get("id"), -32602, "params 应该是对象"))
                    return
            if "id" not in msg:                                   # notifications
                if method == "ready":
                    if self._ready_fut is not None and not self._ready_fut.done():
                        self._ready_fut.set_result(params or {})
                elif method == "log":
                    p = params or {}
                    level = str(p.get("level") or "info")[:8]
                    self._log(f"[{level}] {str(p.get('msg') or '')[:2000]}")
                else:
                    self._violation(f"不认识的通知 {method[:40]}")
                return
            rid = msg.get("id")
            if not isinstance(rid, (str, int)) or isinstance(rid, bool):
                self._violation("请求 id 不对")
                return
            if self.ctx_inflight >= self.lim.ctx_parallel:
                self._spawn_task(self._reply_error(rid, -32003, f"同时进行的请求太多（最多 {self.lim.ctx_parallel} 个）", "busy"))
                return
            self._spawn_task(self._serve_ctx(rid, method, params or {}))
            return
        rid = msg.get("id")
        fut = self.pending.pop(str(rid), None) if rid is not None else None
        if fut is None:
            self._violation("回复了不存在的请求")
            return
        if not fut.done():
            fut.set_result(msg)

    async def _send(self, msg: dict) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise HostError("插件进程不在了", "unavailable")
        data = (json.dumps(msg, ensure_ascii=False, default=str, separators=(",", ":")) + "\n").encode("utf-8")
        async with self._write_lock:
            try:
                proc.stdin.write(data)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, RuntimeError) as e:
                raise HostError(f"插件进程不在了：{e}", "unavailable") from None

    async def _reply_error(self, rid: Any, code: int, message: str, ecode: str = "error") -> None:
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message, "data": {"code": ecode}}})
        except HostError:
            pass

    async def _serve_ctx(self, rid: Any, method: str, params: dict) -> None:
        self.ctx_inflight += 1
        try:
            caps = self.rt.get_caps()
            if caps is None:
                raise CtxError("unavailable", "这个版本的 Genie 还没有 ctx 能力", -32601)
            result = await caps.handle(self, method, params)
            reply = {"jsonrpc": "2.0", "id": rid, "result": result}
        except CtxError as e:
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": e.rpc_code, "message": e.message, "data": {"code": e.code}}}
        except Exception as e:  # noqa: BLE001 — a failing capability is an error reply, never a dead core
            log.exception("plugin %s: ctx %s failed", self.pid, method)
            reply = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": f"Genie 内部出错：{type(e).__name__}",
                                                             "data": {"code": "internal"}}}
        finally:
            self.ctx_inflight -= 1
        try:
            await self._send(reply)
        except HostError:
            pass

    async def request(self, method: str, params: dict, timeout: float, *, kill_on_timeout: bool = True) -> Any:
        rid = f"c{next(self.ids)}"
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            msg = await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            self.pending.pop(rid, None)
            if kill_on_timeout:
                await self._kill(f"{method} 超过 {timeout:g} 秒")
            raise HostError(f"运行超过 {timeout:g} 秒，已停止", "timeout") from None
        finally:
            self.pending.pop(rid, None)
        if "error" in msg:
            err = msg.get("error") if isinstance(msg.get("error"), dict) else {}
            data = err.get("data") if isinstance(err.get("data"), dict) else {}
            raise HostError(str(err.get("message") or "插件出错了")[:2000], str(data.get("code") or "plugin_error"))
        return msg.get("result")

    # ------------------------------------------------------------------ work
    def _touch(self) -> None:
        self.last_used = time.monotonic()
        if self._idle is not None:
            self._idle.cancel()
        try:
            self._idle = asyncio.get_running_loop().call_later(self.lim.idle, self._idle_fire)
        except RuntimeError:
            self._idle = None

    def _idle_fire(self) -> None:
        self._idle = None
        if not self.alive() or self.state != "running":
            return
        if self.busy or self.pending or not self._events.empty() or self.ctx_inflight:
            self._touch()
            return
        self._spawn_task(self.stop("idle"))

    async def call_tool(self, spec: dict, args: dict, *, nested: bool = False) -> Any:
        timeout = max(1, min(int(spec.get("timeout") or (self.a.manifest.get("runtime") or {}).get("timeout") or 30), 120))
        params: dict[str, Any] = {"name": spec["name"], "args": args, "timeout": timeout}
        if spec.get("entry"):
            params.update(entry=spec["entry"], function=spec.get("function") or "run")
        sem = None if nested else self._calls
        if sem is not None:
            await sem.acquire()
        self.busy += 1
        try:
            await self.start()
            return await self.request("call_tool", params, timeout)
        finally:
            self.busy -= 1
            if sem is not None:
                sem.release()
            self._touch()

    def enqueue_event(self, topic: str, data: dict) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self._events.put_nowait((topic, data, fut))
        if self._event_task is None or self._event_task.done():
            self._event_task = self._spawn_task(self._event_loop())
        return fut

    async def _event_loop(self) -> None:
        while True:
            topic, data, fut = await self._events.get()
            self.busy += 1
            try:
                await self.start()
                r = await self.request("dispatch_event", {"topic": topic, "data": data}, self.lim.event)
                if not fut.done():
                    fut.set_result(r)
                self.rt.report(self.pid, True, f"event {topic}")
            except asyncio.CancelledError:
                if not fut.done():
                    fut.cancel()
                raise
            except Exception as e:  # noqa: BLE001 — a failing handler is logged, never fatal
                self.rt.plugin_log(self.pid, f"event {topic} failed: {e}")
                if not fut.done():
                    fut.set_result({"ok": False, "error": str(e)})
                from .contributions import NOT_COUNTED
                if not (isinstance(e, HostError) and e.code in NOT_COUNTED):   # a crash / timeout is counted once, below
                    self.rt.report(self.pid, False, f"event {topic}", str(e))
            finally:
                self.busy -= 1
                self._touch()

    async def notify_settings(self, keys: list[str]) -> None:
        if not (self.alive() and self.state == "running"):
            return
        try:
            await self.request("settings_changed", {"keys": keys}, self.lim.lifecycle)
        except HostError as e:
            self.rt.plugin_log(self.pid, f"settings_changed failed: {e}")

    # ------------------------------------------------------------------ ending
    def _on_exit(self, proc: asyncio.subprocess.Process) -> None:
        rc = proc.returncode
        why = self._killing
        self.proc = None
        self._exited.set()
        if self._ready_fut is not None and not self._ready_fut.done():
            self._ready_fut.set_exception(HostError(f"插件进程启动时退出了（退出码 {rc}）：{self._tail()}"))
            self._ready_fut.exception()   # retrieved: no "never retrieved" warning when nobody waits any more
        for rid, fut in list(self.pending.items()):
            if not fut.done():
                fut.set_exception(HostError(f"插件进程意外退出了：{why or self._tail() or f'退出码 {rc}'}", "crashed"))
                fut.exception()
        self.pending.clear()
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        if self._stopping and not why:
            return
        if self.state == "error":
            return
        self._crash(why or f"进程退出（退出码 {rc}）{('：' + self._tail()) if self._tail() else ''}")

    def _tail(self) -> str:
        for line in reversed(self.stderr_tail):
            if line.strip() and not line.startswith(" "):
                return line.strip()[:300]
        return ""

    def _crash(self, reason: str) -> None:
        now = time.monotonic()
        self.crashes = [t for t in self.crashes if now - t < self.lim.crash_window] + [now]
        self.last_error = reason
        self.restarts += 1
        self.rt.audit(self.pid, f"plugin-host crashed: {reason}")
        self.rt.report(self.pid, False, "plugin-host crash / timeout", reason)
        if len(self.crashes) >= self.lim.crash_limit:
            self._fail(f"插件进程 {self.lim.crash_window:g} 秒内出错了 {len(self.crashes)} 次，已经停下：{reason}")
            return
        delay = self.lim.backoff[min(len(self.crashes) - 1, len(self.lim.backoff) - 1)]
        self.state = "backoff"
        self.next_start = now + delay

    def _fail(self, msg: str) -> None:
        self.state = "error"
        self.error = msg
        self.rt.on_error(self, msg)

    async def _kill(self, why: str) -> None:
        """Kill the process (group): `why` non-empty counts as a crash (timeout, protocol), "" doesn't."""
        proc = self.proc
        if proc is None or proc.returncode is not None:
            return
        self._killing = why
        _killpg(proc)
        try:
            await asyncio.wait_for(self._exited.wait(), 5)
        except asyncio.TimeoutError:
            pass

    async def stop(self, reason: str, *, deactivate: bool = True) -> None:
        """A deliberate stop: deactivate hook, shutdown, then kill if it lingers. Never counts as a crash."""
        proc = self.proc
        if proc is None or proc.returncode is not None:
            if self.state not in ("error",):
                self.state = "stopped"
            return
        self._stopping = True
        try:
            if deactivate and self.state == "running":
                try:
                    await self.request("deactivate", {}, min(self.lim.lifecycle, 5), kill_on_timeout=False)
                except HostError as e:
                    self.rt.plugin_log(self.pid, f"deactivate: {e}")
            try:
                await self.request("shutdown", {}, 2, kill_on_timeout=False)
            except HostError:
                pass
            try:
                await asyncio.wait_for(self._exited.wait(), self.lim.stop_grace)
            except asyncio.TimeoutError:
                _killpg(proc)
                try:
                    await asyncio.wait_for(self._exited.wait(), 3)
                except asyncio.TimeoutError:
                    pass
        finally:
            self._stopping = False
            if self.state != "error":
                self.state = "stopped"
            self.secrets_unlocked = False
            self.rt.audit(self.pid, f"plugin-host stopped ({reason})", journal=False)

    def kill_sync(self) -> None:
        proc = self.proc
        if proc is not None and proc.returncode is None:
            self._stopping = True
            _killpg(proc)
            if self.state != "error":
                self.state = "stopped"
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_exception(HostError("插件进程被停止了", "stopped"))
                    fut.exception()
            self.pending.clear()

    def cancel_tasks(self) -> None:
        for t in list(self._tasks):
            if t is not asyncio.current_task():
                t.cancel()
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None


def _killpg(proc: Any) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)   # the plugin's own child processes go too (own session)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass


class Runtime:
    def __init__(self, pm: "PluginManager", limits: Limits | None = None):
        self.pm = pm
        self.limits = limits or Limits()
        self.hosts: dict[str, Host] = {}
        self.retiring: set[Host] = set()   # discarded, still being stopped in the background (quit must reach them too)
        self.python = sys.executable
        self.closed = False
        self.caps: Any = None              # ctx.py's Capabilities (created on first use)
        self.journal = True                # audit lines also go to Genie's journal (docs/11 §7.6)

    # ------------------------------------------------------------------ plumbing
    def get_caps(self) -> Any:
        if self.caps is None:
            try:
                from .ctx import Capabilities
            except ImportError:
                return None
            self.caps = Capabilities(self)
        return self.caps

    def env(self, a: "Active") -> dict:
        """The host's environment: the basics only — none of Genie's keys, tokens or PYTHON* settings."""
        env = {k: os.environ[k] for k in ENV_KEEP if k in os.environ}
        env.update({"GENIE_PLUGIN_ID": a.id, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
        return env

    def plugin_log(self, pid: str, line: str) -> None:
        try:
            self.pm.reg.log(pid, line)
        except Exception:  # noqa: BLE001
            log.info("plugin %s: %s", pid, line)

    def audit(self, pid: str, text: str, *, journal: bool = True) -> None:
        """docs/11 §7.6: plugin actions into the plugin's log and Genie's journal (kind "plugin"; never values)."""
        self.plugin_log(pid, text)
        if journal and self.journal:
            try:
                from ..journal import journal as journal_fn
                journal_fn().add("plugin", f"插件 {pid}：{text}", plugin=pid)
            except Exception:  # noqa: BLE001
                log.debug("journal: plugin audit failed", exc_info=True)

    def report(self, pid: str, good: bool, what: str, err: str = "") -> None:
        """Supervision (docs/11 §7.6): every outcome goes to the manager's failures-in-a-row counter."""
        fn = getattr(self.pm, "report", None)
        if fn is None:
            return
        try:
            fn(pid, good, what, err)
        except Exception:  # noqa: BLE001
            log.exception("plugins: supervision report failed")

    def on_error(self, h: Host, msg: str) -> None:
        log.warning("plugin %s: %s", h.pid, msg)
        if h.pid in self.pm.active:
            self.pm.state[h.pid] = {"state": "error", "error": msg}
        self.audit(h.pid, f"error: {msg}")
        try:
            self.pm._changed()
        except Exception:  # noqa: BLE001
            log.exception("plugins: change listeners failed")

    def host(self, a: "Active") -> Host:
        h = self.hosts.get(a.id)
        if h is not None and h.a is not a:
            if h.a.manifest.get("hash") != a.manifest.get("hash") or h.a.root != a.root:
                self.discard(a.id, "new version")
                h = None
            else:
                h.a = a
        if h is None:
            h = Host(self, a)
            self.hosts[a.id] = h
        return h

    # ------------------------------------------------------------------ the API the manager uses
    async def call_tool(self, a: "Active", spec: dict, args: dict, *, nested: bool = False) -> Any:
        if self.closed:
            raise HostError("Genie 正在退出", "unavailable")
        return await self.host(a).call_tool(spec, args, nested=nested)

    async def dispatch_event(self, pid: str, topic: str, data: dict | None = None, *, wait: bool = False) -> dict:
        """Deliver an event to one plugin (in order with its other events). Skipped without the permission."""
        a = self.pm.active.get(pid)
        if a is None or not a.manifest.get("runtime"):
            return {"ok": False, "skipped": "not running code"}
        miss = event_permission(topic, set(a.manifest.get("permissions") or []))
        if miss:
            return {"ok": False, "skipped": f"needs {miss}"}
        if topic not in LIFECYCLE_TOPICS and topic not in declared_events(a):
            return {"ok": False, "skipped": "not listed in contributes.events"}
        if self.closed:
            return {"ok": False, "skipped": "Genie quits"}
        h = self.host(a)
        if h.state == "error":
            return {"ok": False, "skipped": "error"}
        fut = h.enqueue_event(topic, dict(data or {}))
        if wait:
            return await fut
        return {"ok": True, "queued": True}

    def kick(self, pid: str) -> None:
        """Start a plugin's process now (it was just enabled): its activate hook runs."""
        a = self.pm.active.get(pid)
        if a is None or not a.manifest.get("runtime"):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        h = self.host(a)

        async def go() -> None:
            try:
                await h.start()
                h._touch()
            except HostError as e:
                self.plugin_log(pid, f"start failed: {e}")
        loop.create_task(go())

    def settings_changed(self, pid: str, keys: list[str]) -> None:
        h = self.hosts.get(pid)
        if h is None or not h.alive():
            return
        try:
            asyncio.get_running_loop().create_task(h.notify_settings(keys))
        except RuntimeError:
            pass

    async def stop(self, pid: str, reason: str = "stopped") -> None:
        h = self.hosts.pop(pid, None)
        if h is None:
            return
        try:
            await h.stop(reason)
        finally:
            h.cancel_tasks()

    def discard(self, pid: str, reason: str = "stopped") -> None:
        """Forget a plugin's process (switched off, uninstalled, a new version): stopped politely in the background when
        a loop runs, killed right away otherwise. A later call starts a fresh one."""
        h = self.hosts.pop(pid, None)
        if h is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            h.kill_sync()
            return

        self.retiring.add(h)

        async def go() -> None:
            try:
                await h.stop(reason)
            finally:
                if h.alive():          # cancelled half-way (Genie quitting): don't leave the process behind
                    h.kill_sync()
                h.cancel_tasks()
                self.retiring.discard(h)
        loop.create_task(go())

    def reset(self, pid: str) -> None:
        """The user enabled it again: forget the crash history / error state."""
        h = self.hosts.get(pid)
        if h is not None:
            h.state = "stopped" if not h.alive() else h.state
            h.error, h.crashes, h.next_start = "", [], 0.0

    def status(self, pid: str) -> dict | None:
        a = self.pm.active.get(pid)
        h = self.hosts.get(pid)
        if h is None:
            return {"state": "stopped", "error": "", "pid": None, "restarts": 0} if a is not None and a.manifest.get("runtime") else None
        return h.status()

    async def stop_all(self) -> None:
        self.closed = True
        await asyncio.gather(*(self.stop(pid, "Genie quits") for pid in list(self.hosts)), return_exceptions=True)
        for h in list(self.retiring):   # discarded ones whose polite stop is still under way
            try:
                await asyncio.wait_for(h._exited.wait(), self.limits.stop_grace + 3)
            except asyncio.TimeoutError:
                h.kill_sync()

    def kill_all_sync(self) -> None:
        self.closed = True
        for h in list(self.hosts.values()) + list(self.retiring):
            h.kill_sync()

    # ------------------------------------------------------------------ migrate (sync: runs inside an update switch)
    def run_migrate_sync(self, a: "Active", from_version: str, timeout: float | None = None) -> dict:
        """Start the new version's code once, run its migrate hook, stop it. Only the quick ctx members work here
        (storage · files · settings · log); a failure raises and the update rolls back."""
        rt = a.manifest.get("runtime") or {}
        timeout = float(timeout or rt.get("timeout") or 30)
        a.data_dir.mkdir(parents=True, exist_ok=True)
        info = {"id": a.id, "namespace": a.manifest.get("namespace"), "version": a.manifest.get("version"), "name": a.name,
                "data_dir": str(a.data_dir), "lifecycle": a.manifest.get("lifecycle") or {}}
        argv = [self.python, "-I", "-B", str(HOST_PY), str(SDK_DIR), str(a.root), rt.get("entry") or "main.py",
                json.dumps(info, ensure_ascii=False)]
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    cwd=str(a.data_dir), env=self.env(a), start_new_session=True)
        except OSError as e:
            raise HostError(f"迁移：插件进程起不来：{e}") from None
        lines: queue.Queue = queue.Queue()
        tail: collections.deque[str] = collections.deque(maxlen=10)

        def pump() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                lines.put(raw)
            lines.put(None)

        def pump_err() -> None:
            assert proc.stderr is not None
            for raw in proc.stderr:
                t = raw.decode("utf-8", "replace").rstrip()
                if t:
                    tail.append(t[:400])
                    self.plugin_log(a.id, f"[migrate stderr] {t[:1000]}")
        threading.Thread(target=pump, daemon=True).start()
        threading.Thread(target=pump_err, daemon=True).start()
        peer = Peer(self, a)
        peer.migrating = True
        caps = self.get_caps()
        deadline = time.monotonic() + timeout

        def send(msg: dict) -> None:
            assert proc.stdin is not None
            proc.stdin.write((json.dumps(msg, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
            proc.stdin.flush()

        def finish() -> None:
            try:
                send({"jsonrpc": "2.0", "id": "m_bye", "method": "shutdown", "params": {}})
            except (OSError, ValueError):
                pass
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                _killpg(proc)
                proc.wait(2)

        sent = False
        try:
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    _killpg(proc)
                    raise HostError(f"迁移超过 {timeout:g} 秒，已停止", "timeout")
                try:
                    raw = lines.get(timeout=left)
                except queue.Empty:
                    continue
                if raw is None:
                    raise HostError(f"迁移时插件进程退出了：{(tail[-1] if tail else '')}", "crashed")
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                method = msg.get("method")
                if method == "ready":
                    p = msg.get("params") or {}
                    if p.get("error"):
                        raise HostError(f"迁移：插件代码加载失败：{p['error']}")
                    send({"jsonrpc": "2.0", "id": "m1", "method": "migrate", "params": {"from_version": from_version}})
                    sent = True
                elif method == "log" and "id" not in msg:
                    p = msg.get("params") or {}
                    self.plugin_log(a.id, f"[{str(p.get('level') or 'info')[:8]}] {str(p.get('msg') or '')[:2000]}")
                elif isinstance(method, str) and "id" in msg:
                    try:
                        if caps is None:
                            raise CtxError("unavailable", "这个版本的 Genie 还没有 ctx 能力", -32601)
                        result = caps.handle_sync(peer, method, msg.get("params") if isinstance(msg.get("params"), dict) else {})
                        reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
                    except CtxError as e:
                        reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": e.rpc_code, "message": e.message, "data": {"code": e.code}}}
                    send(reply)
                elif msg.get("id") == "m1" and sent:
                    if "error" in msg:
                        err = msg.get("error") if isinstance(msg.get("error"), dict) else {}
                        raise HostError(f"迁移失败：{str(err.get('message') or '')[:600]}")
                    self.audit(a.id, f"migrate from {from_version} ran ({(msg.get('result') or {}).get('ran', 0)} hook(s))")
                    return msg.get("result") or {}
        finally:
            if proc.poll() is None:
                finish()
