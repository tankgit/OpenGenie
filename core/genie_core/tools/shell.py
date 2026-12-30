"""Shell: run a non-interactive zsh command on the Mac (brain only; docs/04 §7.7).

Every command gets a tier — read (looks only), local (only talks to services on this Mac: curl / wget / httpie to
localhost, 127.x, ::1), write (changes files, runs programs, uses pipes or redirections), danger (deletes, sudo,
installs, touches the network or the system). What runs without asking is the user's choice (`shell.allow`: ask ·
read · write · all; default read; `shell.localhost`, on by default: a local call never asks). Anything above it needs ask_user(risk="L2") with the exact
command; the user can answer 放行 5 分钟, after which every command runs without asking until the window closes
(`grant_window`). "动手前都先确认" (behavior.confirm_all) still asks before anything at all, unless a window is open.

The command runs in a login shell (the user's PATH), with stdin closed, a hard timeout (default 20 s, max 120 s) and
its output capped; on timeout the whole process group is killed.
"""
from __future__ import annotations

import asyncio
import os
import re
import shlex
import signal
import time
from typing import Any

from .. import settings
from .desktop import require_l2
from .registry import Registry, ToolContext, ToolError

# Commands that only look at things. The first word must be one of these AND the command must be a single simple
# command (no pipes, chains, redirections, substitutions) to skip the confirmation.
SAFE = {
    "ls", "pwd", "cat", "head", "tail", "wc", "grep", "rg", "file", "stat", "du", "df",
    "which", "whoami", "id", "date", "ps", "uname", "sw_vers", "hostname", "printenv",
    "echo", "printf", "mdls", "mdfind", "lsof", "netstat",
}
SAFE_GIT = {"status", "log", "diff", "show", "rev-parse", "describe", "shortlog", "blame"}
FIND_WRITES = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
META = set(";|&<>`$()")


def _words(command: str) -> list[str]:
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return []


def is_safe(command: str) -> bool:
    """True for a single, read-only command with no shell syntax and no writing flags."""
    if not command.strip() or "\n" in command or "\r" in command:
        return False
    if any(ch in command for ch in META):
        return False
    parts = _words(command)
    if not parts:
        return False
    cmd, args = os.path.basename(parts[0]), parts[1:]
    if cmd == "git":
        if not args or args[0] not in SAFE_GIT and args[0] not in ("branch", "remote"):
            return False
        if args[0] in SAFE_GIT:
            return not any(a.startswith("--output") for a in args[1:])
        if args[0] == "branch":
            return all(a in {"-a", "-r", "-v", "-vv", "--list", "-l"} for a in args[1:])
        return all(a == "-v" for a in args[1:])          # git remote -v
    if cmd in ("python", "python3"):
        return len(args) == 1 and args[0] in ("--version", "-V")
    if cmd == "env":
        return not args                                  # env with a command can run anything
    if cmd == "find":
        return not any(a in FIND_WRITES for a in args)
    return cmd in SAFE


# Commands that can't be undone, reach outside the Mac, or change the system: never in the "write" tier.
DANGER_CMDS = {
    "rm", "rmdir", "srm", "shred", "sudo", "su", "doas", "dd", "mkfs", "diskutil", "fdisk", "newfs_apfs", "launchctl",
    "kill", "killall", "pkill", "shutdown", "reboot", "halt", "csrutil", "spctl", "systemsetup", "networksetup",
    "defaults", "scutil", "pmset", "chown", "chmod", "chflags", "xattr", "crontab", "security", "codesign", "tccutil",
    "curl", "wget", "ssh", "scp", "sftp", "rsync", "ftp", "nc", "ncat", "telnet", "open", "osascript",
    "brew", "port", "softwareupdate", "installer", "mas", "docker", "kubectl", "eval", "exec", "source", ".",
}
# Package managers: installing reaches the network and changes the machine (danger); running a project's own
# scripts or tests is ordinary work (write).
PKG = {"pip", "pip3", "npm", "pnpm", "yarn", "gem", "cargo", "go", "uv", "pipx", "conda", "bun", "deno"}
PKG_DANGER = {"install", "i", "add", "remove", "rm", "uninstall", "update", "upgrade", "publish", "get", "global", "link", "ci"}
DANGER_GIT = {"push", "reset", "clean", "rebase", "filter-branch", "filter-repo", "gc", "prune", "reflog", "fetch",
              "pull", "clone", "submodule", "remote", "lfs"}
DANGER_RX = re.compile(r"(^|[\s;&|(])(rm|sudo|curl|wget|ssh|dd|mkfs|launchctl|osascript)\b|>\s*/(etc|usr|bin|sbin|System|Library)\b"
                       r"|\bgit\s+(push|reset\s+--hard|clean|rebase)\b|--force\b|:\(\)\s*\{")
TIERS = ("read", "local", "write", "danger")
ALLOW_TIERS = {"ask": set(), "read": {"read"}, "write": {"read", "write"}, "all": {"read", "local", "write", "danger"}}
TIER_WORD = {"read": "只读", "local": "访问本机服务", "write": "会改动文件或运行程序", "danger": "删除 / 联网 / 改系统"}

# ---------------------------------------------------------------- calls to services on this Mac (shell.localhost)
LOOPBACK = re.compile(r"^(?:https?://)?(?:[^@/\s]*@)?(?:localhost|127(?:\.\d{1,3}){3}|\[::1\]|::1|0\.0\.0\.0)(?::\d{1,5})?(?:[/?#].*)?$", re.I)
HTTP_TOOLS = {"curl", "wget", "http", "https", "xh"}
# options whose next word is their value (not a URL)
HTTP_VALUE_OPTS = {
    "-H", "--header", "-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "-X", "--request",
    "-u", "--user", "-m", "--max-time", "--connect-timeout", "-A", "--user-agent", "-e", "--referer", "-b", "--cookie",
    "-F", "--form", "-T", "--upload-file", "-w", "--write-out", "--retry", "--retry-delay", "-r", "--range",
    "--post-data", "--post-file", "--body-data", "--method", "--header", "-t", "--tries", "-T", "--timeout", "--url",
}
# options that would send the request somewhere else, or write a file
HTTP_FORBIDDEN = {"-x", "--proxy", "--preproxy", "--resolve", "--connect-to", "-o", "--output", "-O", "--remote-name",
                  "--output-dir", "-K", "--config", "-P", "--directory-prefix", "--output-document", "-c", "--cookie-jar",
                  "-D", "--dump-header", "--trace", "--trace-ascii", "--libcurl", "--create-dirs", "-a", "--append-output"}
# read-only filters a local call may be piped through
FILTERS = {"jq", "json_pp", "head", "tail", "grep", "rg", "wc", "cat", "less", "more", "column", "cut", "tr", "uniq", "sed"}
SAFE_REDIRECT = re.compile(r"\s*(?:\d?>&\d|\d?>\s*/dev/null)\s*")


def _local_call(words: list[str]) -> bool:
    """One command that only reaches this Mac: an HTTP tool whose every target is a loopback address (and that
    neither uses a proxy / remapping nor writes a file), or `nc -z` on loopback."""
    cmd, args = os.path.basename(words[0]), words[1:]
    if cmd == "nc":
        hosts = [a for a in args if not a.startswith("-") and not a.isdigit() and not re.fullmatch(r"\d+(-\d+)?", a)]
        return "-z" in "".join(a for a in args if a.startswith("-")) and bool(hosts) and all(LOOPBACK.match(h) for h in hosts)
    if cmd not in HTTP_TOOLS:
        return False
    targets, skip, out_next = [], False, False
    for a in args:
        if out_next:   # where -o / -O sends it: only "-" (the screen) keeps it from writing a file
            out_next = False
            if a != "-":
                return False
            continue
        if skip:
            skip = False
            continue
        name = a.split("=", 1)[0]
        if name in HTTP_FORBIDDEN:
            return False
        if a == "--url":
            continue
        if name in HTTP_VALUE_OPTS:
            skip = "=" not in a
            continue
        if a.startswith("-") and not a.startswith("--") and len(a) > 1:   # a cluster of short flags: -sS, -qO-, -sH
            flags = a[1:]
            m = re.search(r"[oO]", flags)
            if m:
                if cmd == "curl" and m.group(0) == "O":
                    return False                       # --remote-name: saves a file
                val = flags[m.end():]
                if val == "-":
                    continue                           # to the screen
                if val == "":
                    out_next = True
                    continue
                return False                           # to a file
            if flags[-1] in "HdXumAebFTwrt":
                skip = True                            # the next word is that flag's value, not a URL
            continue
        if a.startswith("-"):
            continue
        if cmd in ("http", "https", "xh") and re.match(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)$", a, re.I):
            continue
        if cmd in ("http", "https", "xh") and targets and (":" in a or "=" in a) and not a.startswith(("http", "localhost", "127.", "[")):
            continue   # httpie request items (Header:value, field=value) after the URL
        targets.append(a)
    return bool(targets) and all(LOOPBACK.match(t) for t in targets)


def local_only(command: str) -> bool:
    """The whole line only talks to services on this Mac: local calls, optionally piped through read-only filters,
    no other redirection, no substitution. `curl -s http://127.0.0.1:8000/visit | jq .` is; `curl … > out.json` isn't."""
    if not command.strip() or "\n" in command or "`" in command or "$(" in command:
        return False
    line = SAFE_REDIRECT.sub(" ", command)
    if any(ch in line for ch in "<>"):
        return False
    called = False
    for part in re.split(r"\|\|?|&&|;", line):
        words = _words(part.strip())
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):   # FOO=bar cmd …
            words = words[1:]
        if not words:
            continue
        cmd = os.path.basename(words[0])
        if _local_call(words):
            called = True
        elif cmd in FILTERS and not (cmd == "sed" and any(w.startswith("-i") for w in words[1:])):
            continue
        elif cmd in ("sleep", "echo", "printf", "true"):
            continue
        else:
            return False
    return called


def tier(command: str) -> str:
    """read · local · write · danger for one command line (a pipeline or chain takes its riskiest part)."""
    if is_safe(command):
        return "read"
    if local_only(command):
        return "local"
    if DANGER_RX.search(command):
        return "danger"
    for part in re.split(r"\|\|?|&&|;|\n", command):
        words = _words(part.strip()) or part.split()
        while words and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[0]):   # FOO=bar cmd …
            words = words[1:]
        if not words:
            continue
        cmd = os.path.basename(words[0])
        if cmd in DANGER_CMDS:
            return "danger"
        if cmd == "git" and len(words) > 1 and words[1] in DANGER_GIT:
            return "danger"
        if cmd in PKG and any(w in PKG_DANGER for w in words[1:3]):
            return "danger"
        if cmd == "find" and any(a in ("-delete", "-exec", "-execdir") for a in words[1:]):
            return "danger"
    return "write"


# ---------------------------------------------------------------- 放行 window: every command runs without asking
_window_until = 0.0


def grant_window(seconds: float = 300) -> float:
    """The user said 放行 5 分钟: no command asks until the returned time (seconds since the epoch)."""
    global _window_until
    _window_until = time.time() + max(0.0, seconds)
    return _window_until


def window_left() -> float:
    return max(0.0, _window_until - time.time())


def close_window() -> None:
    global _window_until
    _window_until = 0.0


def needs_asking(command: str) -> tuple[bool, str]:
    """(must ask first, the command's tier) under the user's settings and any open 放行 window. A call to a service
    on this Mac never asks while 设置 › 想与做 › 终端 › 访问本机服务不用问 is on (the default); off, it is treated as 联网."""
    t = tier(command)
    if window_left() > 0:
        return False, t
    if settings.get("behavior.confirm_all"):
        return True, t
    if t == "local":
        if settings.get("shell.localhost"):
            return False, t
        t = "danger"
    return t not in ALLOW_TIERS.get(str(settings.get("shell.allow") or "read"), {"read"}), t


def _cap(text: str, limit: int = 13_000) -> str:
    if len(text) <= limit:
        return text
    head, tail = 5_000, 8_000
    return text[:head] + f"\n…（省略 {len(text) - head - tail} 字符）…\n" + text[-tail:]


async def _execute(command: str, cwd: str, timeout: int) -> str:
    home = os.path.expanduser("~")
    work = os.path.expanduser(cwd or home)
    if not os.path.isdir(work):
        raise ToolError("invalid", f"工作目录不存在：{work}")
    timeout = max(1, min(int(timeout or 20), 120))
    env = {**os.environ, "TERM": "dumb", "NO_COLOR": "1", "CLICOLOR": "0", "PAGER": "cat", "GIT_PAGER": "cat"}
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        "/bin/zsh", "-lc", command, cwd=work,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env=env, start_new_session=True)
    timed_out = False
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)          # it may have children (sleep, npm…)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            data, _ = await asyncio.wait_for(proc.communicate(), timeout=3)
        except asyncio.TimeoutError:
            data = b""
    ms = int((time.monotonic() - started) * 1000)
    out = (data or b"").decode("utf-8", "replace").strip()
    head = f"exit {proc.returncode} · {ms}ms · {work}" + (f" · TIMED OUT after {timeout}s (killed)" if timed_out else "")
    return head + "\n" + (_cap(out) if out else "(no output)")


def register(reg: Registry) -> None:
    @reg.tool("shell",
              "在本机终端运行一条 zsh 命令（非交互，stdin 关闭；默认超时 20 秒，最多 120；输出约 13KB，超长保留头尾）。"
              "直接调用就行：用户在设置里定了哪些命令不用问（只读 / 也能改文件 / 全部）；只访问本机服务的 curl / wget（localhost、127.0.0.1）"
              "默认不用问，直接跑，别为它去问用户。超出范围时工具返回 needs_confirmation，"
              "这时用 ask_user(risk='L2', preview=完整命令和影响) 问用户，同意后再用同一条命令调用；"
              "用户也可以选「放行 5 分钟」，之后 5 分钟内的命令都不用再问。"
              "不要跑交互式命令（vim、top、要输密码的），不要用它打开应用或点界面（有专门工具）；能用专门工具的事优先用专门工具。",
              {"command": {"type": "string", "description": "一条完整的 zsh 命令"},
               "cwd": {"type": "string", "description": "工作目录，默认家目录"},
               "timeout": {"type": "integer", "description": "秒，1–120，默认 20"}},
              ["command"], kind="act", risk="L2")
    async def shell(ctx: ToolContext, a: dict):
        command = str(a.get("command") or "").strip()
        if not command:
            raise ToolError("invalid", "command 不能为空")
        ask, t = needs_asking(command)
        if ask:
            if settings.get("behavior.confirm_all") and t in ALLOW_TIERS.get(str(settings.get("shell.allow") or "read"), set()):
                if not ctx.task.acts_confirmed:
                    raise ToolError("needs_confirmation",
                                    "用户设置了“动手前都先确认”：先用 ask_user（risk='L1'）说明要跑什么命令，用户同意后再执行。")
            else:
                ctx.task.shell_ask = True   # the next L2 question offers 放行 5 分钟
                await require_l2(ctx, f"运行命令（{TIER_WORD[t]}）：{command[:120]}")
        ctx.task.status = "running"
        return await _execute(command, str(a.get("cwd") or ""), int(a.get("timeout") or 20))
