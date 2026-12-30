"""Genie ⇄ Claude Code (docs/09): Genie hands work to Claude Code and reads back what Claude Code has been doing.

Claude Code can't be woken from outside: an idle session only listens to its own user. So when the user wants Claude
to do something, Genie starts a session of its own — the `claude` CLI, headless (`-p`), in the right project folder —
and continues it with `--resume <session id>` for follow-ups. The desktop app runs the very same program and keeps
every conversation in the same place (~/.claude/projects/<folder>/<session>.jsonl), so Genie can also read what the
desktop sessions did and report it. Read-only: Genie never writes to the desktop app's session list.

Pieces:
  find_claude()   the CLI (PATH, Homebrew, ~/.local, or the copy bundled with the desktop app)
  Runs            Genie's own sessions: start / continue / stop, live progress, result
  sessions()      the desktop app's sessions (title, folder, busy/idle, last activity) + their transcripts
"""
from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import re
import shutil
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import config as config_mod
from . import settings

log = logging.getLogger("genie.claude")

HOME = Path.home()
PROJECTS = HOME / ".claude/projects"
LIVE = HOME / ".claude/sessions"                     # one record per running Claude Code process (status busy/idle)
DESKTOP_INDEXES = [HOME / "Library/Application Support/Claude-3p/claude-code-sessions",
                   HOME / "Library/Application Support/Claude/claude-code-sessions"]
TAIL_BYTES = 600_000                                 # how much of a transcript to read from its end
MAX_RUNS_KEPT = 40


class ClaudeError(Exception):
    """User-facing problem (Chinese message)."""


# ---------------------------------------------------------------------------------------------------------- the CLI
def find_claude() -> str | None:
    """The `claude` executable: the user's setting, PATH (a login shell's too), the usual install places, or the copy
    the desktop app keeps for itself (newest version)."""
    want = str(settings.get("claude.path") or "").strip()
    if want and os.access(os.path.expanduser(want), os.X_OK):
        return os.path.expanduser(want)
    for c in [shutil.which("claude"), "/opt/homebrew/bin/claude", "/usr/local/bin/claude", str(HOME / ".local/bin/claude"),
              str(HOME / ".claude/local/claude")]:
        if c and os.access(c, os.X_OK):
            return c
    bundled = sorted(glob.glob(str(HOME / "Library/Application Support/Claude*/claude-code/*/*/claude.app/Contents/MacOS/claude")),
                     key=lambda p: os.path.getmtime(p), reverse=True)
    return bundled[0] if bundled else None


def _env() -> dict[str, str]:
    """A plain environment for the CLI: the user's own login (from ~/.claude/settings.json), not whatever this process
    inherited from the app that started Genie."""
    keep = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SHELL", "SSH_AUTH_SOCK")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env["PATH"] = ":".join(dict.fromkeys(["/opt/homebrew/bin", "/usr/local/bin", str(HOME / ".local/bin"), "/usr/bin", "/bin",
                                          "/usr/sbin", "/sbin", *os.environ.get("PATH", "").split(":")]))
    env["CLAUDE_CODE_ENTRYPOINT"] = "opengenie"
    return env


# ---------------------------------------------------------------------------------------------------------- permissions
# 设置 › Claude Code › 权限. The modes the user picks from, and what each means for a headless session:
#   plan               只出方案: reads and plans, changes nothing
#   ask (default)      每步问我: file edits go through; anything else its rules don't allow is asked through Genie
#   acceptEdits        能改文件: edits go through; steps that would need asking are refused instead (nobody is bothered)
#   auto               自动判断: Claude Code's own classifier lets safe steps through; the risky ones are asked through Genie
#   bypassPermissions  全部放行: nothing is asked
# "default" (an old setting value) is read as ask. Allow / deny lists apply in every mode. In every mode Claude Code's
# own multiple-choice questions (AskUserQuestion) reach the user as buttons, through the same bridge.
PERMIT_SCRIPT = Path(__file__).with_name("connectors") / "cc_permit.py"


def _tools(key: str) -> list[str]:
    raw = str(settings.get(key) or "")
    out, depth, cur = [], 0, ""
    for ch in raw:   # split on commas / newlines outside parentheses: Bash(git commit:*), Edit
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch in ",\n；，" and depth == 0:
            if cur.strip():
                out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def permission_args(run_id: str) -> list[str]:
    mode = str(settings.get("claude.permission_mode") or "ask")
    if mode == "default":
        mode = "ask"
    cli_mode = {"plan": "plan", "ask": "acceptEdits", "acceptEdits": "acceptEdits", "auto": "auto",
                "bypassPermissions": "bypassPermissions"}.get(mode, "acceptEdits")
    args = ["--permission-mode", cli_mode]
    allow, deny = _tools("claude.allowed_tools"), _tools("claude.disallowed_tools")
    if allow:
        args += ["--allowedTools", *allow]
    if deny:
        args += ["--disallowedTools", *deny]
    if PERMIT_SCRIPT.is_file():
        # Prompts and questions come to the user through Genie (chips on the Mac, buttons on Feishu): cc_permit.py
        from .connectors import hub as connector_hub
        connector_hub().permit_key()   # make sure the key exists before the script asks for it
        argv = [str(PERMIT_SCRIPT), "--run", run_id, "--mode", mode, "--support", str(config_mod.SUPPORT)]
        mcp = {"mcpServers": {"genie_permit": {"command": sys.executable, "args": argv}}}
        args += ["--mcp-config", json.dumps(mcp), "--permission-prompt-tool", "mcp__genie_permit__ask"]
    return args


# ---------------------------------------------------------------------------------------------------------- Genie's runs
@dataclass
class Run:
    """One Claude Code session Genie started (and every follow-up in it)."""
    id: str                                          # Genie's handle, cc1, cc2 …
    cwd: str
    title: str
    session: str = ""                                # Claude Code's session id (for --resume)
    status: str = "starting"                         # starting · running · done · failed · stopped
    turns: list[dict] = field(default_factory=list)  # [{prompt, result, at, ms, cost, error}]
    steps: list[str] = field(default_factory=list)   # live progress of the current turn ("读 app.py", "跑 pytest" …)
    started: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    proc: Any = field(default=None, repr=False)
    done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    reply_to: dict | None = field(default=None, repr=False)   # started from Feishu: report there (docs/10)
    allowed: set = field(default_factory=set, repr=False)      # 本任务都允许: kinds of steps the user let through
    waiting: str = ""                                          # a permission prompt waiting for the user, if any

    def public(self, full: bool = False) -> dict:
        last = self.turns[-1] if self.turns else {}
        d = {"id": self.id, "cwd": self.cwd, "folder": Path(self.cwd).name, "title": self.title, "session": self.session,
             "status": self.status, "turns": len(self.turns), "started": self.started, "updated": self.updated,
             "steps": self.steps[-8:], "result": (last.get("result") or "")[: None if full else 600],
             "error": last.get("error") or "", "waiting": self.waiting}
        if full:
            d["history"] = self.turns
        return d


def _step_of(block: dict) -> str | None:
    """A one-line description of a tool call, for live progress."""
    if block.get("type") != "tool_use":
        return None
    name, a = block.get("name") or "", block.get("input") or {}
    short = lambda s, n=60: (s if len(s) <= n else s[:n] + "…")   # noqa: E731
    if name == "Bash":
        return "跑 " + short(str(a.get("command") or "").split("\n")[0])
    if name in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        verb = {"Read": "读", "Write": "写", "NotebookEdit": "改"}.get(name, "改")
        return f"{verb} {Path(str(a.get('file_path') or a.get('notebook_path') or '')).name}"
    if name in ("Grep", "Glob"):
        return "找 " + short(str(a.get("pattern") or ""))
    if name in ("WebFetch", "WebSearch"):
        return "查 " + short(str(a.get("query") or a.get("url") or ""))
    if name in ("Task", "Agent"):
        return "派子任务 " + short(str(a.get("description") or ""))
    return name


class Runs:
    def __init__(self) -> None:
        self.runs: dict[str, Run] = {}
        self._n = 0
        self.listeners: list[Callable[[], None]] = []
        # called when a turn ends (the run, whether anyone was still waiting on it): Genie tells the user (see attach)
        self.on_finished: Callable[[Run, bool], Any] | None = None
        self._watched: set[str] = set()   # runs a tool call is waiting on right now: the tool reports those itself

    def changed(self) -> None:
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:  # noqa: BLE001
                log.exception("claude runs listener failed")

    def get(self, rid: str) -> Run | None:
        rid = (rid or "").strip()
        if rid in self.runs:
            return self.runs[rid]
        return next((r for r in self.runs.values() if r.session and r.session.startswith(rid)), None) if len(rid) >= 6 else None

    def latest(self) -> Run | None:
        return max(self.runs.values(), key=lambda r: r.updated, default=None)

    def list(self) -> list[dict]:
        return [r.public() for r in sorted(self.runs.values(), key=lambda r: -r.updated)]

    def start(self, prompt: str, cwd: str, title: str = "", resume: str | None = None) -> Run:
        """A new session (or `resume` = a Claude Code session id to continue, e.g. a desktop one). Returns at once;
        the turn runs in the background — await run.done or call wait()."""
        cwd = os.path.expanduser(cwd or "")
        if not os.path.isdir(cwd):
            raise ClaudeError(f"没有这个文件夹：{cwd}")
        if find_claude() is None:
            raise ClaudeError("这台 Mac 上找不到 Claude Code（claude 命令）。装好 Claude Code，或在 设置 › Claude Code 里填它的路径。")
        busy = [r for r in self.runs.values() if r.status in ("starting", "running")]
        if len(busy) >= int(settings.get("claude.max_parallel") or 3):
            raise ClaudeError(f"已经有 {len(busy)} 个 Claude Code 任务在跑了，等它们做完或停掉一个再说")
        self._n += 1
        r = Run(id=f"cc{self._n}", cwd=cwd, title=(title or prompt.strip().split("\n")[0])[:40], session=resume or "")
        self.runs[r.id] = r
        while len(self.runs) > MAX_RUNS_KEPT:
            oldest = min((x for x in self.runs.values() if x.status not in ("starting", "running")), key=lambda x: x.updated, default=None)
            if oldest is None:
                break
            self.runs.pop(oldest.id, None)
        asyncio.get_running_loop().create_task(self._turn(r, prompt))
        self.changed()
        return r

    def follow_up(self, rid: str, prompt: str) -> Run:
        """Say something more in one of Genie's sessions (it keeps its context)."""
        r = self.get(rid)
        if r is None:
            raise ClaudeError(f"没有这个 Claude Code 任务：{rid}")
        if r.status in ("starting", "running"):
            raise ClaudeError(f"「{r.title}」还在做，等它这一轮做完再追加，或者先停掉")
        if not r.session:
            raise ClaudeError(f"「{r.title}」没能开始，没有可以接着说的会话；重新交一次吧")
        r.done = asyncio.Event()
        asyncio.get_running_loop().create_task(self._turn(r, prompt))
        self.changed()
        return r

    async def stop(self, rid: str) -> Run:
        r = self.get(rid)
        if r is None:
            raise ClaudeError(f"没有这个 Claude Code 任务：{rid}")
        if r.proc is not None and r.proc.returncode is None:
            try:
                os.killpg(r.proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        r.status = "stopped"
        r.updated = time.time()
        r.done.set()
        self.changed()
        return r

    async def wait(self, r: Run, seconds: float) -> bool:
        self._watched.add(r.id)
        try:
            await asyncio.wait_for(asyncio.shield(r.done.wait()), max(0.0, seconds))
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            self._watched.discard(r.id)

    async def _turn(self, r: Run, prompt: str) -> None:
        exe = find_claude()
        cmd = [exe or "claude", "-p", prompt, "--output-format", "stream-json", "--verbose"] + permission_args(r.id)
        model = str(settings.get("claude.model") or "").strip()
        if model:
            cmd += ["--model", model]
        if r.session:
            cmd += ["--resume", r.session]
        extra = str(settings.get("claude.append_prompt") or "").strip()
        cmd += ["--append-system-prompt",
                "你是被用户的桌面助手 Genie 叫来的：用户通过 Genie 把这件事交给你，看不到你的过程，只会听到 Genie 转述你的最后一段话。"
                "做完后最后用两三句中文说清结论（做了什么、结果如何、要用户决定什么），不要长篇大论。" + (("\n" + extra) if extra else "")]
        turn = {"prompt": prompt, "result": "", "at": time.time(), "ms": 0, "cost": 0.0, "error": ""}
        r.turns.append(turn)
        r.steps = []
        r.status = "running"
        r.updated = time.time()
        self.changed()
        t0 = time.monotonic()
        timeout = float(settings.get("claude.timeout") or 1800)
        try:
            r.proc = await asyncio.create_subprocess_exec(
                *cmd, cwd=r.cwd, env=_env(), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=8 << 20)
            await asyncio.wait_for(self._read(r, turn), timeout)
            await r.proc.wait()
            if r.status == "stopped":
                turn["error"] = turn["error"] or "被停掉了"
            elif turn["error"] or not turn["result"]:
                if not turn["error"]:
                    err = (await r.proc.stderr.read()).decode("utf-8", "replace").strip()
                    turn["error"] = (err[-400:] if err else f"Claude Code 退出了（{r.proc.returncode}），没有给出结果")
                r.status = "failed"
            else:
                r.status = "done"
        except asyncio.TimeoutError:
            try:
                os.killpg(r.proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, AttributeError):
                pass
            turn["error"] = f"超过 {int(timeout // 60)} 分钟还没做完，停掉了"
            r.status = "failed"
        except (OSError, ValueError) as e:
            turn["error"] = f"启动 Claude Code 失败：{e}"
            r.status = "failed"
        turn["ms"] = int((time.monotonic() - t0) * 1000)
        r.updated = time.time()
        r.done.set()
        log.info("claude %s (%s) turn %d: %s in %.0fs", r.id, r.session[:8], len(r.turns), r.status, turn["ms"] / 1000)
        self.changed()
        if self.on_finished is not None:
            await asyncio.sleep(0)   # a tool call waiting on this turn gets to report it first
            try:
                res = self.on_finished(r, r.id in self._watched)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:  # noqa: BLE001
                log.exception("claude: telling the user failed")

    async def _read(self, r: Run, turn: dict) -> None:
        assert r.proc is not None and r.proc.stdout is not None
        async for raw in r.proc.stdout:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            t = e.get("type")
            if e.get("session_id") and not r.session:
                r.session = e["session_id"]
            if t == "assistant":
                for b in ((e.get("message") or {}).get("content") or []):
                    s = _step_of(b) if isinstance(b, dict) else None
                    if s:
                        r.steps.append(s)
                        r.updated = time.time()
                        self.changed()
            elif t == "result":
                turn["result"] = str(e.get("result") or "").strip()
                turn["cost"] = float(e.get("total_cost_usd") or 0)
                if e.get("is_error"):
                    turn["error"] = turn["result"][:400] or "Claude Code 报错了"
                    if "Not logged in" in turn["result"] or "/login" in turn["result"]:
                        turn["error"] = "Claude Code 在桌面 App 之外没有登录：在终端里运行一次 claude 并登录（或在 ~/.claude/settings.json 里配置 API）"
                r.session = e.get("session_id") or r.session


# ---------------------------------------------------------------------------------------------------------- desktop sessions
def _project_dir(cwd: str) -> Path:
    return PROJECTS / re.sub(r"[^A-Za-z0-9]", "-", cwd)


def transcript_path(session: str, cwd: str = "") -> Path | None:
    if cwd:
        p = _project_dir(cwd) / f"{session}.jsonl"
        if p.is_file():
            return p
    hits = glob.glob(str(PROJECTS / "*" / f"{session}.jsonl"))
    return Path(hits[0]) if hits else None


def _live() -> dict[str, dict]:
    """Running Claude Code processes by session id: {status: busy|idle, name, pid}."""
    out = {}
    for f in LIVE.glob("*.json"):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        pid = d.get("pid")
        try:
            if pid:
                os.kill(int(pid), 0)
        except ProcessLookupError:
            continue
        except PermissionError:
            pass
        if d.get("sessionId"):
            out[d["sessionId"]] = d
    return out


def sessions(limit: int = 30, since: float = 0, query: str = "") -> list[dict]:
    """The desktop app's Code sessions, most recent first: {id, title, folder, cwd, state, last, created, turns, session}.
    Falls back to the transcripts alone when the app's index can't be read (its format is the app's own)."""
    live = _live()
    out: list[dict] = []
    seen: set[str] = set()
    for root in DESKTOP_INDEXES:
        for f in glob.glob(str(root / "**/local_*.json"), recursive=True):
            try:
                d = json.loads(Path(f).read_text())
            except (OSError, ValueError):
                continue
            cid = d.get("cliSessionId") or d.get("lastAssistantCliSessionId") or ""
            if not cid or cid in seen:
                continue
            seen.add(cid)
            last = float(d.get("lastActivityAt") or 0) / (1000 if float(d.get("lastActivityAt") or 0) > 1e11 else 1) or os.path.getmtime(f)
            st = live.get(cid, {}).get("status")
            out.append({"id": d.get("sessionId") or cid, "session": cid, "title": d.get("title") or "", "cwd": d.get("cwd") or "",
                        "folder": Path(d.get("cwd") or "").name, "archived": bool(d.get("isArchived")),
                        "state": "working" if st == "busy" else "open" if st else "closed", "last": last,
                        "created": float(d.get("createdAt") or 0) / 1000, "turns": int(d.get("completedTurns") or 0), "app": True})
    if not out:   # no app index: every transcript is a session
        for p in PROJECTS.glob("*/*.jsonl"):
            cid = p.stem
            st = live.get(cid, {}).get("status")
            out.append({"id": cid, "session": cid, "title": live.get(cid, {}).get("name") or "", "cwd": "", "folder": p.parent.name,
                        "archived": False, "state": "working" if st == "busy" else "open" if st else "closed",
                        "last": p.stat().st_mtime, "created": 0, "turns": 0, "app": False})
    q = (query or "").strip().lower()
    if q:
        out = [s for s in out if q in s["title"].lower() or q in s["folder"].lower() or s["session"].startswith(q) or q in s["id"].lower()]
    out = [s for s in out if s["last"] >= since]
    out.sort(key=lambda s: -s["last"])
    return out[:limit]


def find_session(who: str) -> dict | None:
    """A desktop session by title (exact, then contained), folder, or id prefix — how the user names one."""
    w = (who or "").strip().lower()
    if not w:
        return None
    ss = sessions(400)
    for test in (lambda s: s["title"].lower() == w, lambda s: s["session"].startswith(w) or s["id"].lower().startswith(w),
                 lambda s: w in s["title"].lower(), lambda s: w == s["folder"].lower()):
        hits = [s for s in ss if test(s)]
        if hits:
            return hits[0]   # most recent first
    return None


def read(session: str, cwd: str = "", turns: int = 6, chars: int = 6000) -> dict:
    """The end of a session's conversation: the last `turns` exchanges, as {user, assistant, tools, at}, the
    assistant's final text clipped, plus which files it touched. Reads only the tail of the transcript — more of it
    when a long turn (hundreds of tool calls) pushed the user's message out of the usual tail."""
    p = transcript_path(session, cwd)
    if p is None:
        raise ClaudeError("找不到这个会话的记录")
    size = p.stat().st_size
    tail = TAIL_BYTES
    while True:
        with open(p, "rb") as fh:
            fh.seek(max(0, size - tail))
            lines = fh.read().decode("utf-8", "ignore").splitlines()
        exchanges, files = _exchanges(lines)
        whole = tail >= size
        if whole or (exchanges and not exchanges[0].get("partial")) or tail >= TAIL_BYTES * 16:
            break
        tail *= 4
    exchanges = exchanges[-turns:]
    budget = chars
    for x in reversed(exchanges):          # the newest keeps the most
        x["assistant"] = x["assistant"][:max(400, budget)]
        budget = max(0, budget - len(x["assistant"]))
    return {"session": session, "transcript": str(p), "bytes": size, "exchanges": exchanges, "files_changed": files[-30:]}


def _exchanges(lines: list[str]) -> tuple[list[dict], list[str]]:
    exchanges: list[dict] = []
    files: list[str] = []
    cur: dict | None = None
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        typ, msg = e.get("type"), e.get("message") or {}
        content = msg.get("content")
        if typ == "user" and not e.get("isMeta"):
            text = content if isinstance(content, str) else " ".join(
                c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")
            text = re.sub(r"<(system-reminder|command-[a-z-]+|local-command-[a-z-]+)>.*?</\1>", "", text or "", flags=re.S).strip()
            if text and not text.startswith(("[Request interrupted", "Caveat:")):
                cur = {"user": text[:1200], "assistant": "", "tools": [], "at": e.get("timestamp") or ""}
                exchanges.append(cur)
        elif typ == "assistant" and isinstance(content, list):
            if cur is None:   # the tail starts in the middle of a turn: keep what it did, the question is further up
                cur = {"user": "", "assistant": "", "tools": [], "at": e.get("timestamp") or ""}
                exchanges.append(cur)
            for c in content:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "text" and c.get("text", "").strip():
                    cur["assistant"] = c["text"].strip()          # the last text of the turn is its answer
                elif c.get("type") == "tool_use":
                    s = _step_of(c)
                    if s:
                        cur["tools"].append(s)
                        del cur["tools"][:-40]                    # the latest steps say what it's doing now
                    fp = (c.get("input") or {}).get("file_path")
                    if fp and c.get("name") in ("Edit", "Write", "MultiEdit") and fp not in files:
                        files.append(fp)
    for x in exchanges:
        if not x["user"]:
            x["user"] = "（这一轮开始得很早，用户的原话不在记录的结尾里）"
            x["partial"] = True
    return exchanges, files


def attach(bridge, front) -> None:
    """When a Claude Code task finishes in the background (nobody was waiting on it), Genie says so — a line, and the
    full answer as an entry in the notices card (with the other messages from outside)."""
    async def finished(r: Run, watched: bool) -> None:
        if watched or r.status == "stopped":
            return
        last = r.turns[-1] if r.turns else {}
        if r.status == "done":
            text = last.get("result") or ""
            first = re.split(r"(?<=[。！？!?])\s*|\n", text.strip(), maxsplit=1)[0][:80]
            line = f"Claude Code 做完了「{r.title}」：{first}" if first else f"Claude Code 做完了「{r.title}」"
        else:
            text = last.get("error") or ""
            line = f"Claude Code 没做成「{r.title}」：{text[:80]}"
        from . import feishu
        to = getattr(r, "reply_to", None)
        if to:   # started from a Feishu message: the result goes back to that chat (docs/10)
            word = "做完了" if r.status == "done" else "没做成"
            try:
                await feishu.bot().reply(to, f"Claude Code {word}「{r.title}」：\n\n{text[:8000]}" if text else line)
                return
            except Exception as e:  # noqa: BLE001 — fall back to saying it on the Mac
                log.info("claude: could not report to Feishu: %s", e)
        else:
            asyncio.ensure_future(feishu.bot().relay(f"{line}" + (f"\n\n{text[:6000]}" if len(text) > 80 else ""), kind="claude"))
        try:
            if hasattr(front, "announce"):
                await front.announce(line)
            else:
                bridge.fire("ui.say", text=line)
            # the whole answer goes into the notices card, with the other messages from outside (docs/08)
            from .connectors import hub as connector_hub
            word = "做完了" if r.status == "done" else "没做成"
            connector_hub().notice("Claude Code", f"{word}「{r.title}」", text[:20000] or line, key=f"claude:{r.id}:{len(r.turns)}",
                                   blocks=[{"type": "text", "md": text[:20000] or line},
                                           {"type": "kv", "items": [{"k": "项目", "v": r.cwd}, {"k": "会话", "v": r.session or "—"}]}])
            connector_hub().refresh_notices()
        except Exception as e:  # noqa: BLE001
            log.info("claude: could not tell the user: %s", e)
    runs().on_finished = finished


RETIRED_HOOK = "genie_core/connectors/cc_wait.py"


def retire_wake_hook(path: Path | None = None) -> int:
    """0.3.17 could add a 叫醒 hook (cc_wait.py) to ~/.claude/settings.json; it can't work and is gone. Take Genie's
    own entries out again — nothing else in the file changes — after a timestamped backup. Returns how many were
    removed (0 = nothing to do; the file is not touched then)."""
    path = path or HOME / ".claude/settings.json"
    try:
        raw = path.read_text()
        d = json.loads(raw)
    except (OSError, ValueError):
        return 0
    hooks = d.get("hooks") if isinstance(d, dict) else None
    if not isinstance(hooks, dict):
        return 0
    removed = 0
    for ev in list(hooks):
        groups = hooks[ev] if isinstance(hooks[ev], list) else []
        kept_groups = []
        for g in groups:
            if not isinstance(g, dict):
                kept_groups.append(g)
                continue
            hs = g.get("hooks") or []
            keep = [h for h in hs if not (isinstance(h, dict) and RETIRED_HOOK in str(h.get("command", "")))]
            removed += len(hs) - len(keep)
            if keep:
                kept_groups.append({**g, "hooks": keep})
            elif not hs:
                kept_groups.append(g)
        if kept_groups:
            hooks[ev] = kept_groups
        else:
            hooks.pop(ev)
    if not removed:
        return 0
    if not hooks:
        d.pop("hooks")
    path.with_name(f"settings.json.genie-backup-{time.strftime('%Y%m%d-%H%M%S')}").write_text(raw)
    tmp = path.with_name(".settings.json.genie-tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, path)
    log.info("removed %d retired Genie wake hook(s) from %s", removed, path)
    return removed


def today_start() -> float:
    t = time.localtime()
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))


_runs: Runs | None = None
_lock = threading.Lock()


def runs() -> Runs:
    global _runs
    with _lock:
        if _runs is None:
            _runs = Runs()
        return _runs
