"""一键接入 (docs/08): put Genie's MCP bridge into the AI tools on this Mac, so they can reach the user through Genie
without anyone typing a config by hand.

Each tool gets its own connector (its own token, permissions and activity) and one config entry named `genie`:

  claude_code     Claude Code — the CLI and the Code tab of the Claude desktop app share ~/.claude.json;
                  written with `claude mcp add-json -s user` (user scope: every project), or straight into the file
                  when the CLI isn't there.
  claude_desktop  Claude 桌面版的对话 — claude_desktop_config.json (mcpServers) in each Claude app folder present.
  codex           Codex — ~/.codex/config.toml, a [mcp_servers.genie] table.
  cursor          Cursor — ~/.cursor/mcp.json (mcpServers).

Before a config file is edited it is copied to <file>.genie-backup-<time> (the last two are kept). Removing takes out
only Genie's entry. A tool picks the new entry up in its next session (Claude Code: a new conversation; the desktop
apps: after a restart).

The entry runs a launcher in Genie's own support folder (bridge/genie-mcp, next to a copy of mcp.py), not a path
inside OpenGenie.app: a development build has no Python of its own, so an entry pointing into the release bundle
stopped working whenever one was installed over it. genie-core rewrites the bridge at every start and moves older
entries over to it (repair).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .store import ConnectorError, store

log = logging.getLogger("genie.connectors.integrations")

NAME = "genie"
HOME = Path.home()
APP_PY = Path("/Applications/OpenGenie.app/Contents/Resources/genie/python/bin/python3")
APP_MCP = Path("/Applications/OpenGenie.app/Contents/Resources/genie/core/genie_core/connectors/mcp.py")
TRIGGERS = [{"name": "task.done", "level": "notify", "description": "做完了一件事"},
            {"name": "need.input", "level": "ask", "description": "需要你做决定"}]

TOOLS: dict[str, dict] = {
    "claude_code": {"name": "Claude Code", "color": "#FFB48A", "what": "命令行和桌面版的 Code 共用一份配置；新开的对话里就有 genie_* 工具",
                    "after": "新开一个 Claude Code 对话就能用"},
    "claude_desktop": {"name": "Claude 桌面版", "color": "#E8A87C", "what": "Claude 桌面 App 的对话（不是 Code）",
                       "after": "重启 Claude 桌面版后生效"},
    "codex": {"name": "Codex", "color": "#9AA6FF", "what": "OpenAI 的 Codex（命令行和桌面版）", "after": "新开一个 Codex 会话就能用"},
    "cursor": {"name": "Cursor", "color": "#5EE6C8", "what": "Cursor 编辑器里的 Agent", "after": "重启 Cursor 后生效"},
}
# the env tests point these at a temp folder
PATHS = {
    "claude_code": lambda: HOME / ".claude.json",
    "claude_desktop": lambda: [p / "claude_desktop_config.json" for p in
                               (HOME / "Library/Application Support/Claude", HOME / "Library/Application Support/Claude-3p") if p.is_dir()],
    "codex": lambda: HOME / ".codex/config.toml",
    "cursor": lambda: HOME / ".cursor/mcp.json",
}
USE_CLI = True


class IntegrationError(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------- helpers
def bridge_dir() -> Path:
    return config_mod.SUPPORT / "bridge"


def launcher() -> Path:
    return bridge_dir() / "genie-mcp"


def _put(path: Path, text: str, mode: int) -> None:
    """Write only when it changed (an MCP client may be starting it right now); atomic either way."""
    try:
        if path.read_text("utf-8") == text:
            os.chmod(path, mode)
            return
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def ensure_bridge() -> Path:
    """Genie's MCP bridge where no reinstall can take it away: a copy of mcp.py (standard library only) and a small
    launcher in the support folder. Written at every core start, so it is always this core's bridge. The launcher runs
    the first Python that exists: this core's own, the installed app's, the system's."""
    d = bridge_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    _put(d / "mcp.py", Path(__file__).with_name("mcp.py").read_text("utf-8"), 0o600)
    pythons = list(dict.fromkeys([sys.executable, str(APP_PY), "/usr/bin/python3"]))
    script = (
        "#!/bin/sh\n"
        "# Genie's MCP bridge (docs/08 · 一键接入). Written by genie-core at every start; edits are overwritten.\n"
        "# Runs the first Python that exists: genie-core's own, OpenGenie.app's, the system's.\n"
        'here="$(cd "$(dirname "$0")" && pwd)"\n'
        f"for py in {' '.join(shlex.quote(x) for x in pythons)}; do\n"
        '  if [ -x "$py" ]; then exec "$py" "$here/mcp.py" "$@"; fi\n'
        "done\n"
        'echo "OpenGenie: no Python found for the MCP bridge" >&2\n'
        "exit 127\n")
    _put(launcher(), script, 0o700)
    return launcher()


def mcp_argv(token: str) -> list[str]:
    """The command an MCP client runs: the launcher in Genie's support folder (see ensure_bridge)."""
    return [str(ensure_bridge()), "--token", token]


def _backup(p: Path) -> None:
    if not p.exists():
        return
    b = p.with_name(f"{p.name}.genie-backup-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(p, b)
    olds = sorted(p.parent.glob(f"{p.name}.genie-backup-*"))
    for old in olds[:-2]:
        try:
            old.unlink()
        except OSError:
            pass


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    mode = p.stat().st_mode & 0o777 if p.exists() else 0o600
    tmp = p.with_name(f".{p.name}.genie-tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, p)


def _read_json(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        d = json.loads(p.read_text("utf-8") or "{}")
    except ValueError as e:
        raise IntegrationError(f"{p} 不是合法的 JSON，没敢改：{e}") from None
    if not isinstance(d, dict):
        raise IntegrationError(f"{p} 的格式看不懂，没敢改")
    return d


def _token_of(entry: Any) -> str | None:
    if not isinstance(entry, dict):
        return None
    args = entry.get("args") or []
    for i, a in enumerate(args):
        if a == "--token" and i + 1 < len(args):
            return str(args[i + 1])
        if isinstance(a, str) and a.startswith("gk_"):
            return a
    return (entry.get("env") or {}).get("GENIE_TOKEN")


# ---- JSON mcpServers files (Claude Code's ~/.claude.json, Claude desktop, Cursor)
def _json_get(p: Path) -> dict | None:
    try:
        return (_read_json(p).get("mcpServers") or {}).get(NAME)
    except IntegrationError:
        return None


def _json_set(p: Path, argv: list[str] | None, typed: bool) -> None:
    d = _read_json(p)
    servers = d.get("mcpServers") if isinstance(d.get("mcpServers"), dict) else {}
    if argv is None:
        if NAME not in servers:
            return
        servers.pop(NAME, None)
    else:
        e = {"command": argv[0], "args": argv[1:], "env": {}}
        if typed:
            e = {"type": "stdio", **e}
        servers[NAME] = e
    d["mcpServers"] = servers
    _backup(p)
    _write(p, json.dumps(d, ensure_ascii=False, indent=2) + "\n")


# ---- Codex's TOML
_TOML_HEAD = re.compile(r"^\s*\[")


def _toml_strip(text: str) -> str:
    out, skip = [], False
    for line in text.splitlines():
        if _TOML_HEAD.match(line):
            skip = bool(re.match(r"^\s*\[\s*mcp_servers\s*\.\s*(\"genie\"|genie)\s*(\]|\.)", line))
        if not skip:
            out.append(line)
    return "\n".join(out).rstrip() + "\n" if out else ""


def _toml_get(p: Path) -> dict | None:
    if not p.exists():
        return None
    text = p.read_text("utf-8")
    m = re.search(r"^\s*\[\s*mcp_servers\s*\.\s*(?:\"genie\"|genie)\s*\]\s*$(.*?)(?=^\s*\[|\Z)", text, re.M | re.S)
    if not m:
        return None
    body = m.group(1)
    cmd = re.search(r'^\s*command\s*=\s*(".*?")\s*$', body, re.M)
    args = re.search(r"^\s*args\s*=\s*(\[.*?\])\s*$", body, re.M | re.S)
    try:
        return {"command": json.loads(cmd.group(1)) if cmd else "", "args": json.loads(args.group(1)) if args else []}
    except ValueError:
        return {"command": "", "args": []}


def _toml_set(p: Path, argv: list[str] | None) -> None:
    text = p.read_text("utf-8") if p.exists() else ""
    new = _toml_strip(text)
    if argv is not None:
        block = (f"\n[mcp_servers.{NAME}]\ncommand = {json.dumps(argv[0])}\nargs = {json.dumps(argv[1:], ensure_ascii=False)}\n"
                 "startup_timeout_sec = 20\n")
        new = (new.rstrip() + "\n" + block) if new.strip() else block.lstrip()
    elif new == text:
        return
    _backup(p)
    _write(p, new)


# ---------------------------------------------------------------------------------------------------------- per tool
def _paths(key: str) -> list[Path]:
    v = PATHS[key]()
    return v if isinstance(v, list) else [v]


def present(key: str) -> bool:
    """Is this tool on the Mac (installed or at least configured once)?"""
    if key == "claude_code":
        from .. import claude
        return claude.find_claude() is not None or (HOME / ".claude.json").exists()
    if key == "claude_desktop":
        return bool(_paths(key))
    if key == "codex":
        return (HOME / ".codex").is_dir() or shutil.which("codex") is not None or Path("/Applications/Codex.app").exists()
    if key == "cursor":
        return (HOME / ".cursor").is_dir() or Path("/Applications/Cursor.app").exists()
    return False


def entry(key: str) -> dict | None:
    for p in _paths(key):
        e = _toml_get(p) if key == "codex" else _json_get(p)
        if e:
            return e
    return None


def status(key: str) -> dict:
    t = TOOLS[key]
    e = entry(key)
    tok = _token_of(e)
    c = store().by_token(tok) if tok else None
    cmd = str((e or {}).get("command") or "")
    cmd_ok = bool(e) and Path(cmd).exists() and (cmd == str(launcher()) or any(
        str(a).endswith("mcp.py") and Path(str(a)).exists() for a in e.get("args") or []))
    if not e:
        state = "off"
    elif c is None:
        state = "stale"          # Genie's entry is there but its token no longer works (connector deleted / rotated)
    elif not cmd_ok:
        state = "moved"          # the app moved: the command points nowhere
    else:
        state = "on"
    return {"key": key, "name": t["name"], "what": t["what"], "after": t["after"], "present": present(key), "state": state,
            "connector": c["id"] if c else None, "files": [str(p) for p in _paths(key)]}


def all_status() -> list[dict]:
    return [status(k) for k in TOOLS]


def _connector_for(key: str) -> dict:
    """The tool's own connector: the one its current entry's token belongs to, else one with its name, else a new one."""
    st = store()
    tok = _token_of(entry(key))
    c = st.by_token(tok) if tok else None
    if c is None:
        c = next((x for x in st.all() if x["name"] == TOOLS[key]["name"]), None)
    if c is None:
        c = st.create(TOOLS[key]["name"], TOOLS[key]["what"], TOOLS[key]["color"], triggers=TRIGGERS)
        st.note(c["id"], "in", "created", "一键接入")
    elif not c.get("enabled", True):
        c = st.update(c["id"], {"enabled": True})
    return c


async def _claude_cli(args: list[str]) -> tuple[int, str]:
    from .. import claude
    exe = claude.find_claude()
    if exe is None:
        return 127, "no claude"
    proc = await asyncio.create_subprocess_exec(exe, *args, env=claude._env(), cwd=str(HOME), stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 30)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, "timeout"
    return proc.returncode or 0, out.decode("utf-8", "replace")[-400:]


async def install(key: str) -> dict:
    if key not in TOOLS:
        raise IntegrationError(f"不认识的工具：{key}")
    if not present(key):
        raise IntegrationError(f"这台 Mac 上没找到 {TOOLS[key]['name']}")
    try:
        c = _connector_for(key)
    except ConnectorError as e:
        raise IntegrationError(str(e)) from None
    argv = mcp_argv(c["token"])
    if key in ("claude_code", "codex"):
        await _write_entry(key, argv)
    else:   # a fresh install writes every config folder present, not only those that already had Genie
        for p in _paths(key):
            _json_set(p, argv, typed=False)
    store().note(c["id"], "out", "created", f"已接入 {TOOLS[key]['name']}")
    log.info("integrations: %s connected (connector %s)", key, c["id"])
    return {**status(key), "after": TOOLS[key]["after"]}


async def _write_entry(key: str, argv: list[str]) -> None:
    if key == "claude_code":
        done = False
        if USE_CLI:   # Claude Code keeps ~/.claude.json open: its own CLI is the safe way to change it
            await _claude_cli(["mcp", "remove", "-s", "user", NAME])
            code, out = await _claude_cli(["mcp", "add-json", "-s", "user", NAME,
                                           json.dumps({"type": "stdio", "command": argv[0], "args": argv[1:], "env": {}})])
            done = code == 0
            if not done and code != 127:
                log.info("claude mcp add-json failed (%s): %s", code, out.strip()[:200])
        if not done:
            _json_set(_paths(key)[0], argv, typed=True)
    elif key == "codex":
        _toml_set(_paths(key)[0], argv)
    else:
        for p in _paths(key):
            if _json_get(p) is not None:
                _json_set(p, argv, typed=False)


async def repair() -> list[str]:
    """At core start: write the bridge, and move every tool's Genie entry that doesn't run it yet — one pointing into
    an OpenGenie.app that has since been replaced, or at a Python of a particular build — over to the launcher,
    keeping its token. Only Genie's own entry is touched. Returns the tools it moved."""
    launch = str(ensure_bridge())
    moved = []
    for key in TOOLS:
        try:
            e = entry(key)
        except Exception:  # noqa: BLE001 — a config it can't read is left alone
            continue
        tok = _token_of(e)
        if not e or not tok or str(e.get("command") or "") == launch:
            continue
        try:
            await _write_entry(key, [launch, "--token", tok])
            moved.append(key)
        except (IntegrationError, OSError) as err:
            log.info("integrations: could not move %s to the bridge launcher: %s", key, err)
    if moved:
        log.info("integrations: moved %s to %s", ", ".join(moved), launch)
    return moved


async def uninstall(key: str, drop_connector: bool = True) -> dict:
    if key not in TOOLS:
        raise IntegrationError(f"不认识的工具：{key}")
    tok = _token_of(entry(key))
    if key == "claude_code":
        if USE_CLI:
            await _claude_cli(["mcp", "remove", "-s", "user", NAME])
        if entry(key):
            _json_set(_paths(key)[0], None, typed=True)
    elif key == "codex":
        _toml_set(_paths(key)[0], None)
    else:
        for p in _paths(key):
            _json_set(p, None, typed=False)
    c = store().by_token(tok) if tok else None
    if c is not None and drop_connector:
        store().delete(c["id"])
    return status(key)
