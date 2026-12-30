"""Card services (docs/02 §7.13): small backends that cards use, run and kept alive by Genie on this Mac.

An AI (Claude Code through genie_service, or Genie's own brain) hands over the files and a command; Genie keeps them in
~/Library/Application Support/OpenGenie/services/<name>/, gives the service a port (PORT, HOST=127.0.0.1), runs it in
the user's login shell, keeps its log, restarts it if it crashes, and stops it a while after no card on screen uses it.
Cards reach it at svc://<name>/path — the app rewrites that to http://127.0.0.1:<port>/path, so a card never cares
which port it got. Nothing runs before the user has approved that exact code (files + command + env, by hash); a
change needs approving again. A change to a service the user already approved waits in <name>/.next/ while they look at
it (what changed, as a diff): the approved version keeps running — and its cards keep working — until they say yes.
An AI asking never waits longer than APPROVAL_WAIT: the question stays open, and an answer later still takes effect.

The app tells genie-core which services the cards on screen use (`services.used`); genie-core answers with where each
one listens (`ui.services`). `services.json` (0600) keeps the registry; the code itself is in each service's folder.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import difflib
import re
import shutil
import signal
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import config as config_mod
from . import settings

log = logging.getLogger("genie.services")

NAME_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
MAX_FILES = 60
MAX_FILE = 512 * 1024
LOG_MAX = 1_000_000
CRASH_WINDOW, CRASH_LIMIT = 120.0, 5
BACKOFF = (1, 2, 4, 8, 16, 30)
NEXT = ".next"            # a changed version waiting for the user's yes (the approved one keeps running meanwhile)
APPROVAL_WAIT = 90.0      # how long a create / update call waits for that yes before it answers "still asking"


class ServiceError(Exception):
    pass


def _free_port(prefer: int | None = None) -> int:
    for p in ([prefer] if prefer else []) + [0]:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", p))
            return s.getsockname()[1]
        except OSError:
            continue
        finally:
            s.close()
    raise ServiceError("找不到空闲端口")


def _port_busy(port: int) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.2)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


class Proc:
    """A running service: its process, how it is doing, and its supervisor task."""
    def __init__(self) -> None:
        self.proc: asyncio.subprocess.Process | None = None
        self.state = "stopped"       # stopped · starting · running · crashed
        self.detail = ""
        self.started = 0.0
        self.restarts = 0
        self.crashes: list[float] = []
        self.stopping = False
        self.task: asyncio.Task | None = None


class Services:
    def __init__(self, root: Path | None = None):
        self.root = root or (config_mod.SUPPORT / "services")
        self.entries: dict[str, dict] = {}
        self.procs: dict[str, Proc] = {}
        self.used: set[str] = set()
        self._idle: dict[str, asyncio.TimerHandle] = {}
        self.listeners: list[Callable[[], None]] = []
        self.on_ports: Callable[[dict], None] | None = None
        # how to ask the user to approve code: async (entry, who) -> bool (set by genie-core: the connector hub)
        self.approver: Callable[[dict, str], Awaitable[bool]] | None = None
        self._approvals: dict[str, tuple[asyncio.Task, str]] = {}   # name → the open question about its code, and that code's hash
        self._load()
        self._reap()

    def _reap(self) -> None:
        """Services a previous genie-core left running (it was killed before it could stop them): stop them now."""
        for name, e in self.entries.items():
            pid = e.pop("pid", None)
            if not pid:
                continue
            try:
                import subprocess
                cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=3).stdout
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
            first = (e.get("cmd") or "").split()[:1]
            if cmd.strip() and first and first[0] in cmd:   # still that service (not a reused pid)
                try:
                    os.killpg(pid, signal.SIGTERM)
                    log.info("service %s: stopped the copy an earlier genie-core left running (pid %s)", name, pid)
                except (ProcessLookupError, PermissionError):
                    pass

    def kill_all_sync(self) -> None:
        """genie-core is going away: no service outlives it (each runs in its own process group)."""
        for p in self.procs.values():
            p.stopping = True
            if p.proc is not None and p.proc.returncode is None:
                try:
                    os.killpg(p.proc.pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass

    # ------------------------------------------------------------------ registry
    @property
    def index(self) -> Path:
        return self.root / "services.json"

    def _load(self) -> None:
        try:
            data = json.loads(self.index.read_text("utf-8"))
        except (OSError, ValueError):
            return
        self.entries = {k: v for k, v in (data.get("services") or {}).items() if NAME_RX.match(k) and isinstance(v, dict)}

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        tmp = self.index.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"services": self.entries}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.index)
        self._changed()

    def _changed(self) -> None:
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.exception("services listener failed")
        if self.on_ports is not None:
            try:
                self.on_ports(self.ports())
            except Exception:  # noqa: BLE001
                log.exception("services: telling the app the ports failed")

    def folder(self, name: str) -> Path:
        return self.root / name

    def _hash(self, e: dict, d: Path | None = None) -> str:
        h = hashlib.sha256()
        h.update(json.dumps({"cmd": e.get("cmd"), "env": e.get("env") or {}}, sort_keys=True).encode())
        d = d or self.folder(e["name"])
        for rel in sorted(e.get("files") or []):
            h.update(rel.encode() + b"\0")
            try:
                h.update((d / rel).read_bytes())
            except OSError:
                pass
        return h.hexdigest()

    # ------------------------------------------------------------------ create / update
    def write(self, name: str, *, title: str = "", files: dict | None = None, cmd: str | None = None,
              health: str | None = None, env: dict | None = None, owner: str = "", update: bool = False) -> dict:
        """Create a service (or update one): its files go into its folder, the command and settings into the registry.
        Doesn't run anything: approve() then start(). When an approved version is there and the code changes, the new
        version waits in <name>/.next/ (entry["next"]) until the user approves it; the approved one stays as it is."""
        name = str(name or "").strip().lower()
        if not NAME_RX.match(name):
            raise ServiceError("服务名只能是小写字母、数字和 -，最长 40 个字符")
        live = self.entries.get(name)
        if live is None and update:
            raise ServiceError(f"没有这个服务：{name}")
        stage = live is not None and bool(live.get("approved")) and not self.needs_approval(name)
        nxt = (live or {}).get("next") if stage else None
        # the version being changed: the one already waiting for approval, if any, else the one there now
        e = dict(live or {"name": name, "created": time.time(), "port": None, "approved": ""})
        e.pop("next", None)
        if nxt:
            e.update({k: nxt[k] for k in ("title", "cmd", "env", "health", "files") if k in nxt})
        if title:
            e["title"] = str(title)[:60]
        if cmd is not None:
            if not str(cmd).strip():
                raise ServiceError("cmd 不能为空")
            e["cmd"] = str(cmd).strip()[:2000]
        if not e.get("cmd"):
            raise ServiceError("需要 cmd（比如 python3 server.py）")
        if health is not None:
            e["health"] = ("/" + str(health).lstrip("/")) if str(health).strip() else ""
        if env is not None:
            if not isinstance(env, dict):
                raise ServiceError("env 应该是对象")
            e["env"] = {str(k): str(v) for k, v in list(env.items())[:40] if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(k))}
        d = self.folder(name)
        new: dict[str, str] = {}
        if files:
            if not isinstance(files, dict) or len(files) > MAX_FILES:
                raise ServiceError(f"files 应该是 {{相对路径: 内容}}，最多 {MAX_FILES} 个")
            for rel, content in files.items():
                rel = str(rel).strip().lstrip("/")
                target = (d / rel).resolve()
                if not rel or ".." in Path(rel).parts or rel.split("/")[0] == NEXT or not str(target).startswith(str(d.resolve()) + os.sep):
                    raise ServiceError(f"文件路径不对：{rel}")
                data = str(content if content is not None else "")
                if len(data.encode("utf-8")) > MAX_FILE:
                    raise ServiceError(f"{rel} 太大（单个文件最多 512KB）")
                new[rel] = data
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        into = d / NEXT if stage else d
        if stage:   # the whole new version side by side: what it starts from, then the changed files
            base = d / NEXT if nxt else d
            tmp = d / (NEXT + ".tmp")
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir()
            for rel in e.get("files") or []:
                if (base / rel).is_file():
                    (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(base / rel, tmp / rel)
            shutil.rmtree(d / NEXT, ignore_errors=True)
            tmp.rename(d / NEXT)
        else:
            shutil.rmtree(d / NEXT, ignore_errors=True)
        for rel, data in new.items():
            (into / rel).parent.mkdir(parents=True, exist_ok=True)
            (into / rel).write_text(data, "utf-8")
        e["files"] = sorted(set(e.get("files") or []) | set(new))
        e["owner"] = owner or e.get("owner") or ""
        e["updated"] = time.time()
        if not e.get("port"):
            e["port"] = _free_port()
        if stage:
            assert live is not None
            h = self._hash(e, into)
            if h == live.get("approved"):   # the same code (a new title or health path): nothing to approve
                shutil.rmtree(into, ignore_errors=True)
                live.pop("next", None)
                live.update({k: e[k] for k in ("title", "health", "owner", "updated") if k in e})
            else:
                live["next"] = {k: e.get(k) for k in ("title", "cmd", "env", "health", "files")} | {"hash": h, "at": time.time()}
                live["owner"], live["updated"] = e["owner"], e["updated"]
        else:
            self.entries[name] = e
        self._save()
        return self.status(name)

    def has_next(self, name: str) -> bool:
        return bool((self.entries.get(name) or {}).get("next"))

    def _apply_next(self, name: str) -> None:
        """The user approved the waiting version: its files replace the old ones and it becomes the service."""
        e = self.entries[name]
        nx = e.pop("next", None)
        if not nx:
            return
        src, dst = self.folder(name) / NEXT, self.folder(name)
        for rel in nx.get("files") or []:
            if (src / rel).is_file():
                (dst / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src / rel, dst / rel)
        shutil.rmtree(src, ignore_errors=True)
        for k in ("title", "cmd", "env", "health", "files"):
            if nx.get(k) is not None:
                e[k] = nx[k]
        e["approved"], e["approved_at"] = self._hash(e), time.time()   # what is on disk now is what was approved
        self._save()

    def forget(self, name: str) -> None:
        """Take a service out without a running loop (its plugin was uninstalled from the CLI): nothing of it is left."""
        if self.entries.pop(name, None) is not None:
            self.procs.pop(name, None)
            shutil.rmtree(self.folder(name), ignore_errors=True)
            self._save()

    def drop_next(self, name: str) -> None:
        e = self.entries.get(name)
        if e is not None and e.pop("next", None) is not None:
            shutil.rmtree(self.folder(name) / NEXT, ignore_errors=True)
            self._save()

    def needs_approval(self, name: str) -> bool:
        e = self.entries.get(name)
        return bool(e) and e.get("approved") != self._hash(e)

    def _wanted(self, name: str) -> str:
        """The hash of the code that needs the user's yes now: the waiting version, or the service itself."""
        e = self.entries[name]
        nx = e.get("next")
        return self._hash({"name": name, **nx}, self.folder(name) / NEXT) if nx else self._hash(e)   # from disk, every time

    async def approve(self, name: str, who: str) -> bool:
        """Ask the user to let this exact code run (once per version). True when it may run; a waiting version that is
        approved replaces the old one (on disk — restarting is the caller's business)."""
        e = self.entries.get(name)
        if e is None:
            return False
        want = self._wanted(name)
        if e.get("approved") == want:
            self._apply_next(name)
            return True
        if self.approver is None:
            return False
        ok = await self.approver(e, who)
        e = self.entries.get(name)
        if not ok or e is None or self._wanted(name) != want:   # changed again while the user was looking: not this
            return False
        if e.get("next"):
            self._apply_next(name)
        else:
            e["approved"] = want
            e["approved_at"] = time.time()
            self._save()
        return True

    def approval(self, name: str, who: str) -> asyncio.Task:
        """The open question about this service's code (one at a time): ask, and once the user says yes, run that version
        (restarting the old one). It goes on after the AI that asked stopped waiting. Newer code replaces the question."""
        want = self._wanted(name)
        t, asked = self._approvals.get(name) or (None, "")
        if t is not None and not t.done():
            if asked == want:
                return t
            t.cancel()   # that code was replaced: its question goes away, a new one comes
        t = asyncio.get_running_loop().create_task(self._approve_then_run(name, who, want))
        self._approvals[name] = (t, want)
        return t

    async def _approve_then_run(self, name: str, who: str, want: str) -> bool:
        ok = await self.approve(name, who)
        e = self.entries.get(name)
        if e is None:
            return False
        if not ok:
            if e.get("next") and self._wanted(name) == want:
                self.drop_next(name)   # 不允许 / no answer: the version that runs stays as it is
            return False
        p = self.procs.get(name)
        await (self.restart(name) if p is not None and p.state in ("starting", "running") else self.start(name))
        self.keep_awhile(name)
        return True

    async def settle(self, name: str, who: str) -> dict:
        """Get the service's code approved and running, waiting at most APPROVAL_WAIT: its status, with a note for the
        AI when the user said no or hasn't answered yet."""
        e = self.entries[name]
        update = bool(e.get("next"))
        t = self.approval(name, who)
        try:
            ok = await asyncio.wait_for(asyncio.shield(t), APPROVAL_WAIT)
        except asyncio.TimeoutError:
            st = self.status(name)
            st["note"] = ("已经在桌面上问用户了（不在电脑前时也会发到飞书），还没回答。用户允许后会自动" +
                          ("换成新版本并重启；在那之前之前的版本照常运行，卡片不受影响。" if update else "启动。") +
                          "不用再发一次，过一会儿用 genie_service status 看看。")
            return st
        except asyncio.CancelledError:
            if not t.cancelled():
                raise
            st = self.status(name)
            st["note"] = "这次的改动已经被更新的改动替换了，用户看到的是最新的那一版。"
            return st
        st = self.status(name)
        if not ok:
            st["note"] = ("用户没有允许新版本（或没有回答）。新代码没有用上，还在运行的是之前的版本。" if update else
                          "用户没有允许运行这段代码（或没有回答）。服务已保存，没有运行。")
        return st

    def review(self, name: str, max_chars: int = 6000) -> dict:
        """What the user sees before approving: the command, the port, the folder, and the code — for a change to an
        approved service, what changed (a diff per file, and the command if it changed)."""
        e = self.entries[name]
        nx = e.get("next")
        d = self.folder(name)
        src = d / NEXT if nx else d
        v = nx or e
        files, left = [], max_chars
        for rel in v.get("files") or []:
            try:
                text = (src / rel).read_text("utf-8", errors="replace")
            except OSError:
                continue
            item = {"path": rel, "lines": text.count("\n") + 1}
            if nx:
                try:
                    old = (d / rel).read_text("utf-8", errors="replace")
                except OSError:
                    old = None
                if old == text:
                    continue
                if old is not None:
                    diff = "\n".join(difflib.unified_diff(old.splitlines(), text.splitlines(), lineterm="", n=2))
                    diff = "\n".join(diff.splitlines()[2:])   # without the ---/+++ header
                    show = diff[:max(400, left)]
                    left -= len(show)
                    files.append({**item, "diff": show, "text": show, "cut": len(show) < len(diff)})
                    continue
                item["new"] = True
            show = text[:max(400, left)]
            left -= len(show)
            files.append({**item, "text": show, "cut": len(show) < len(text)})
        out = {"name": name, "title": v.get("title") or e.get("title") or name, "cmd": v["cmd"], "port": e["port"], "folder": str(d),
               "env": v.get("env") or {}, "files": files, "update": bool(nx)}
        if nx and nx.get("cmd") != e.get("cmd"):
            out["old_cmd"] = e.get("cmd")
        return out

    # ------------------------------------------------------------------ running
    def status(self, name: str) -> dict:
        e = self.entries.get(name)
        if e is None:
            raise ServiceError(f"没有这个服务：{name}")
        p = self.procs.get(name) or Proc()
        st = "waiting_approval" if self.needs_approval(name) else p.state
        return {"name": name, "title": e.get("title") or name, "state": st, "detail": p.detail, "port": e.get("port"),
                "url": f"http://127.0.0.1:{e.get('port')}", "svc": f"svc://{name}/", "cmd": e.get("cmd"),
                "health": e.get("health") or "", "folder": str(self.folder(name)), "files": e.get("files") or [],
                "owner": e.get("owner") or "", "used": name in self.used, "restarts": p.restarts,
                "uptime": int(time.time() - p.started) if p.state == "running" and p.started else 0,
                "pid": p.proc.pid if p.proc and p.proc.returncode is None else None,
                **({"update": "waiting_approval"} if e.get("next") else {})}

    def list(self) -> list[dict]:
        return [self.status(n) for n in sorted(self.entries)]

    def ports(self) -> dict[str, str]:
        """Where each approved service listens (svc://name → this), whether or not it is running right now."""
        return {n: f"http://127.0.0.1:{e['port']}" for n, e in self.entries.items() if e.get("port") and not self.needs_approval(n)}

    def log_file(self, name: str) -> Path:
        return self.folder(name) / ".genie-service.log"

    def logs(self, name: str, lines: int = 80) -> str:
        f = self.log_file(name)
        try:
            data = f.read_bytes()[-200_000:]
        except OSError:
            return ""
        return "\n".join(data.decode("utf-8", "replace").splitlines()[-max(1, min(int(lines or 80), 1000)):])

    async def start(self, name: str) -> dict:
        e = self.entries.get(name)
        if e is None:
            raise ServiceError(f"没有这个服务：{name}")
        if self.needs_approval(name):
            raise ServiceError("这个服务（这一版代码）还没得到用户允许")
        p = self.procs.setdefault(name, Proc())
        if p.state in ("starting", "running") and p.proc and p.proc.returncode is None:
            return self.status(name)
        p.stopping = False
        p.crashes = [t for t in p.crashes if time.time() - t < CRASH_WINDOW]
        p.state, p.detail = "starting", ""   # before the supervisor gets going: _wait_ready waits for it
        if p.task is None or p.task.done():
            p.task = asyncio.get_running_loop().create_task(self._supervise(name))
        await self._wait_ready(name, 20)
        return self.status(name)

    async def _spawn(self, name: str) -> asyncio.subprocess.Process:
        e = self.entries[name]
        if _port_busy(int(e["port"])):   # someone else took it meanwhile: a new one (cards use svc://, nothing breaks)
            e["port"] = _free_port()
            self._save()
        lf = self.log_file(name)
        try:
            if lf.exists() and lf.stat().st_size > LOG_MAX:
                lf.replace(lf.with_suffix(".log.1"))
        except OSError:
            pass
        fd = os.open(lf, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        os.write(fd, f"\n--- {stamp} · genie starts: {e['cmd']} (PORT={e['port']}) ---\n".encode())
        env = {**os.environ, **(e.get("env") or {}), "PORT": str(e["port"]), "HOST": "127.0.0.1",
               "GENIE_SERVICE": name, "GENIE_PYTHON": sys.executable, "PYTHONUNBUFFERED": "1"}
        try:
            proc = await asyncio.create_subprocess_exec(
                "/bin/zsh", "-lc", e["cmd"], cwd=str(self.folder(name)), env=env,
                stdin=asyncio.subprocess.DEVNULL, stdout=fd, stderr=fd, start_new_session=True)
        finally:
            os.close(fd)
        return proc

    async def _supervise(self, name: str) -> None:
        """Run it; when it exits by itself, start it again (backing off), unless it keeps crashing."""
        p = self.procs[name]
        attempt = 0
        while not p.stopping and name in self.entries:
            p.state, p.detail = "starting", ""
            self._changed()
            try:
                p.proc = await self._spawn(name)
            except (OSError, ValueError) as err:
                p.state, p.detail = "crashed", f"启动失败：{err}"
                self._changed()
                return
            p.started = time.time()
            self.entries[name]["pid"] = p.proc.pid   # a core that dies leaves it running: the next one cleans it up
            self._save()
            asyncio.get_running_loop().create_task(self._health(name, p.proc))
            code = await p.proc.wait()
            if p.stopping:
                break
            p.crashes.append(time.time())
            p.crashes = [t for t in p.crashes if time.time() - t < CRASH_WINDOW]
            tail = self.logs(name, 6).strip().splitlines()[-1:] or [""]
            log.info("service %s exited (%s)", name, code)
            if len(p.crashes) >= CRASH_LIMIT:
                p.state = "crashed"
                p.detail = f"{CRASH_WINDOW:.0f} 秒内退出了 {CRASH_LIMIT} 次（最后退出码 {code}）：{tail[0][:160]}"
                self._changed()
                return
            p.restarts += 1
            p.state, p.detail = "starting", f"退出码 {code}，正在重启"
            self._changed()
            await asyncio.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
            attempt += 1
        p.state = "stopped"
        self._changed()

    async def _health(self, name: str, proc: asyncio.subprocess.Process) -> None:
        """Ready = its health path answers (or, without one, it is still alive after a moment and its port is open)."""
        e = self.entries.get(name)
        p = self.procs.get(name)
        if e is None or p is None:
            return
        url = f"http://127.0.0.1:{e['port']}{e.get('health') or ''}"
        for _ in range(100):   # ~20 s
            if proc.returncode is not None or p.proc is not proc:
                return
            if e.get("health"):
                ok = await asyncio.to_thread(self._get_ok, url)
            else:
                ok = _port_busy(int(e["port"]))
            if ok:
                p.state, p.detail = "running", ""
                self._changed()
                return
            await asyncio.sleep(0.2)
        if proc.returncode is None and p.proc is proc:
            p.state = "running"
            p.detail = f"{'健康检查 ' + e['health'] + ' 一直没回应' if e.get('health') else '端口 ' + str(e['port']) + ' 一直没打开'}（服务要监听 PORT={e['port']}）"
            self._changed()

    @staticmethod
    def _get_ok(url: str) -> bool:
        try:
            with urllib.request.urlopen(url, timeout=1) as r:   # noqa: S310 — the service on this Mac
                return 200 <= r.status < 400
        except (urllib.error.URLError, OSError, ValueError):
            return False

    async def _wait_ready(self, name: str, seconds: float) -> None:
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            p = self.procs.get(name)
            if p is None or p.state in ("running", "crashed", "stopped"):
                return
            await asyncio.sleep(0.15)

    async def stop(self, name: str) -> dict:
        p = self.procs.get(name)
        if p is not None:
            p.stopping = True
            proc = p.proc
            if proc is not None and proc.returncode is None:
                for sig, wait in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 2.0)):
                    try:
                        os.killpg(proc.pid, sig)
                    except (ProcessLookupError, PermissionError):
                        break
                    try:
                        await asyncio.wait_for(proc.wait(), wait)
                        break
                    except asyncio.TimeoutError:
                        continue
            p.state, p.detail = "stopped", ""
            if p.task and not p.task.done():
                try:
                    await asyncio.wait_for(asyncio.shield(p.task), 3)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    p.task.cancel()
        self._changed()
        return self.status(name) if name in self.entries else {"name": name, "state": "deleted"}

    async def restart(self, name: str) -> dict:
        await self.stop(name)
        p = self.procs.get(name)
        if p is not None:
            p.crashes.clear()
        return await self.start(name)

    async def delete(self, name: str) -> dict:
        if name not in self.entries:
            raise ServiceError(f"没有这个服务：{name}")
        t, _ = self._approvals.pop(name, None) or (None, "")
        if t is not None and not t.done():
            t.cancel()   # its open question goes away with it
        await self.stop(name)
        self.entries.pop(name, None)
        self.procs.pop(name, None)
        shutil.rmtree(self.folder(name), ignore_errors=True)
        self._save()
        return {"name": name, "state": "deleted"}

    async def stop_all(self) -> None:
        for n in list(self.procs):
            await self.stop(n)

    # ------------------------------------------------------------------ which services the cards on screen use
    async def set_used(self, names: list[str] | set[str]) -> None:
        """From the app: the services the cards on screen use. Those start (if approved); the others stop after
        services.idle_stop minutes without a card."""
        now = {str(n) for n in names if str(n) in self.entries}
        self.used = now
        loop = asyncio.get_running_loop()
        for n in now:
            h = self._idle.pop(n, None)
            if h:
                h.cancel()
            owner = (self.entries.get(n) or {}).get("owner") or ""
            if owner.startswith("plugin:") and (self.needs_approval(n) or self.has_next(n)):
                self.approval(n, f"插件 {owner[7:]}")   # a plugin's card wants it: ask (once per version of its code)
            p = self.procs.get(n)
            if not self.needs_approval(n) and (p is None or p.state in ("stopped",)):
                try:
                    await self.start(n)
                except ServiceError as err:
                    log.info("service %s: %s", n, err)
        idle = float(settings.get("services.idle_stop") or 10) * 60
        for n, p in self.procs.items():
            if n not in now and p.state in ("starting", "running") and n not in self._idle:
                self._idle[n] = loop.call_later(idle, lambda n=n: asyncio.ensure_future(self._idle_stop(n)))
        self._changed()

    def keep_awhile(self, name: str) -> None:
        """Just made or started by an AI: keep it up for the idle period even before a card uses it."""
        h = self._idle.pop(name, None)
        if h:
            h.cancel()
        idle = float(settings.get("services.idle_stop") or 10) * 60
        self._idle[name] = asyncio.get_running_loop().call_later(idle, lambda: asyncio.ensure_future(self._idle_stop(name)))

    async def _idle_stop(self, name: str) -> None:
        self._idle.pop(name, None)
        if name in self.used:
            return
        log.info("service %s: no card uses it; stopping", name)
        await self.stop(name)


_services: Services | None = None


def manager() -> Services:
    global _services
    if _services is None:
        _services = Services()
    return _services


async def handle(action: str, a: dict, who: str, owner: str = "") -> dict:
    """One genie_service / card_service call: create · update · status · logs · restart · stop · delete · list."""
    m = manager()
    action = str(action or "status")
    name = str(a.get("name") or "").strip().lower()
    if action == "list":
        return {"services": m.list()}
    if not name:
        raise ServiceError("需要 name")
    held = (m.entries.get(name) or {}).get("owner") or ""
    if held.startswith("plugin:") and owner != held and action in ("create", "update", "delete"):
        raise ServiceError(f"服务 {name} 属于插件 {held[7:]}：在 设置 › 插件 里管理（改它要更新插件）")
    if action in ("create", "update"):
        m.write(name, title=str(a.get("title") or ""), files=a.get("files"), cmd=a.get("cmd"),
                health=a.get("health"), env=a.get("env"), owner=owner, update=action == "update")
        if m.needs_approval(name) or m.has_next(name):
            st = await m.settle(name, who)   # asks; the approved version (if any) keeps running meanwhile
        else:   # the same code as before: (re)start it
            was_running = (m.procs.get(name) or Proc()).state in ("starting", "running")
            st = await m.restart(name) if was_running else await m.start(name)
            m.keep_awhile(name)
        if st.get("state") in ("running", "starting") and "note" not in st:
            st["logs"] = m.logs(name, 15)
            st["hint"] = f"卡片里用 svc://{name}/路径 访问它，并在 card.services 里写上 \"{name}\"。"
        return st
    if action == "status":
        st = m.status(name)
        st["logs"] = m.logs(name, 10)
        return st
    if action == "logs":
        return {"name": name, "logs": m.logs(name, int(a.get("lines") or 80))}
    if action in ("restart", "start"):
        if m.needs_approval(name) or m.has_next(name):
            live_ok = name in m.entries and not m.needs_approval(name)
            st = await m.settle(name, who)
            if st.get("state") in ("running", "starting") or "还没回答" in st.get("note", ""):
                return st
            if not live_ok:
                raise ServiceError("用户没有允许运行这段代码")
        st = await m.restart(name) if action == "restart" else await m.start(name)
        m.keep_awhile(name)
        st["logs"] = m.logs(name, 15)
        return st
    if action == "stop":
        return await m.stop(name)
    if action == "delete":
        return await m.delete(name)
    raise ServiceError(f"不认识的 action：{action}")
