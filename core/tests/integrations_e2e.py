"""一键接入 (docs/08), headless: a temp HOME with fake Claude Code / Claude desktop / Codex / Cursor configs (some with
other servers and settings that must survive), the real integrations module and connector store. No real config is
touched and the claude CLI is not run.

    core/.venv/bin/python core/tests/integrations_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-integ-"))
config_mod.SUPPORT = TMP / "support"

from genie_core import settings  # noqa: E402
from genie_core.connectors import integrations as ig  # noqa: E402
import genie_core.connectors.store  # noqa: E402,F401
from genie_core.connectors.server import guide  # noqa: E402

PASSED: list[str] = []
store_mod = sys.modules["genie_core.connectors.store"]   # (the package re-exports store() under the same name)
HOME = TMP / "home"


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


async def main() -> None:
    settings.use_dir(config_mod.SUPPORT)
    store_mod._store = store_mod.Store(config_mod.SUPPORT / "connectors.json")
    st = store_mod.store()
    HOME.mkdir(parents=True)
    ig.HOME = HOME
    ig.USE_CLI = False
    ig.APP_PY = TMP / "no-app/python3"   # run this checkout's bridge, not the installed app's
    ig.PATHS["claude_code"] = lambda: HOME / ".claude.json"
    ig.PATHS["claude_desktop"] = lambda: [p / "claude_desktop_config.json" for p in (HOME / "Claude", HOME / "Claude-3p") if p.is_dir()]
    ig.PATHS["codex"] = lambda: HOME / ".codex/config.toml"
    ig.PATHS["cursor"] = lambda: HOME / ".cursor/mcp.json"
    # what's already there
    (HOME / ".claude.json").write_text(json.dumps({"numStartups": 42, "mcpServers": {"github": {"command": "gh-mcp", "args": []}},
                                                   "projects": {"/x": {"allowedTools": []}}}))
    (HOME / "Claude").mkdir()
    (HOME / "Claude/claude_desktop_config.json").write_text(json.dumps({"preferences": {"theme": "dark"}}))
    (HOME / ".codex").mkdir()
    (HOME / ".codex/config.toml").write_text('model = "gpt-5"\n\n[desktop]\ntheme = "dark"\n\n[mcp_servers.other]\ncommand = "x"\nargs = []\n')

    print("what's on this Mac")
    s = {t["key"]: t for t in ig.all_status()}
    ok(s["claude_desktop"]["present"] and s["codex"]["present"] and not s["cursor"]["present"], "finds Claude desktop and Codex, not Cursor")
    ok(all(t["state"] == "off" for t in s.values()), "nothing is connected yet")

    print("Claude Code")
    r = await ig.install("claude_code")
    d = json.loads((HOME / ".claude.json").read_text())
    e = d["mcpServers"]["genie"]
    c = st.by_token(e["args"][-1])
    ok(r["state"] == "on" and c is not None and c["name"] == "Claude Code", "writes a genie server with a new Claude Code connector's token")
    ok(e["command"] == str(ig.launcher()) and e["args"][0] == "--token" and e.get("type") == "stdio",
       "the command is the bridge launcher in Genie's support folder, not a path inside the app")
    ok(oct(ig.launcher().stat().st_mode & 0o777) == "0o700" and (ig.bridge_dir() / "mcp.py").read_text()
       == (Path(ig.__file__).with_name("mcp.py")).read_text(), "…executable, private, next to this core's mcp.py")
    ok(d["numStartups"] == 42 and "github" in d["mcpServers"] and "projects" in d, "everything else in ~/.claude.json is left alone")
    ok(list(HOME.glob(".claude.json.genie-backup-*")), "the old file is backed up first")
    ok({t["name"] for t in c["triggers"]} == {"task.done", "need.input"}, "the connector comes with task.done / need.input triggers")
    tok = e["args"][-1]
    await ig.install("claude_code")
    d = json.loads((HOME / ".claude.json").read_text())
    ok(d["mcpServers"]["genie"]["args"][-1] == tok and len([x for x in st.all() if x["name"] == "Claude Code"]) == 1,
       "reconnecting reuses the same connector and token")
    st.rotate(c["id"])
    ok(ig.status("claude_code")["state"] == "stale", "status notices when the token in the config no longer works (token reset)")
    await ig.install("claude_code")
    ok(ig.status("claude_code")["state"] == "on", "…and 重新接入 fixes it")
    d = json.loads((HOME / ".claude.json").read_text())

    print("the MCP bridge it wrote actually answers")
    argv = [d["mcpServers"]["genie"]["command"], *d["mcpServers"]["genie"]["args"]]
    p = subprocess.run(argv, input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n",
                       capture_output=True, text=True, timeout=30)
    res = json.loads(p.stdout.splitlines()[0])["result"]
    ins = res["instructions"]
    ok("genie_secret" in ins and "genie_notify" in ins and "Touch ID" in ins and len(ins) > 800, "it tells the AI what Genie is and how to use every tool")

    print("Claude desktop, Codex")
    await ig.install("claude_desktop")
    cd = json.loads((HOME / "Claude/claude_desktop_config.json").read_text())
    ok(cd["preferences"] == {"theme": "dark"} and cd["mcpServers"]["genie"]["command"] == str(ig.launcher()), "Claude desktop: genie added, preferences kept")
    await ig.install("codex")
    toml = (HOME / ".codex/config.toml").read_text()
    ok("[mcp_servers.genie]" in toml and 'model = "gpt-5"' in toml and "[mcp_servers.other]" in toml and "[desktop]" in toml,
       "Codex: a [mcp_servers.genie] table, the rest of config.toml kept")
    got = ig.entry("codex")
    ok(got and got["command"] == str(ig.launcher()) and st.by_token(got["args"][-1])["name"] == "Codex", "Codex reads back with its own connector")
    try:
        import tomllib
        ok(tomllib.loads(toml)["mcp_servers"]["genie"]["command"] == got["command"], "the TOML is valid")
    except ImportError:
        pass
    await ig.install("codex")
    ok((HOME / ".codex/config.toml").read_text().count("[mcp_servers.genie]") == 1, "installing twice leaves one table")
    try:
        await ig.install("cursor")
        ok(False, "cursor isn't installed")
    except ig.IntegrationError as err:
        ok("没找到" in str(err), "a tool that isn't on the Mac can't be connected")

    print("an app build that comes and goes (repair)")
    # what a release used to write: the bundle's own Python and mcp.py — then a development build replaced the app
    gone = TMP / "OldApp.app/Contents/Resources/genie"
    d = json.loads((HOME / ".claude.json").read_text())
    tok_cc = d["mcpServers"]["genie"]["args"][-1]
    d["mcpServers"]["genie"] = {"type": "stdio", "command": str(gone / "python/bin/python3"),
                                "args": [str(gone / "core/genie_core/connectors/mcp.py"), "--token", tok_cc], "env": {}}
    (HOME / ".claude.json").write_text(json.dumps(d))
    tok_cx = ig.entry("codex")["args"][-1]
    (HOME / ".codex/config.toml").write_text((HOME / ".codex/config.toml").read_text().replace(str(ig.launcher()), str(gone / "python/bin/python3")))
    ok(ig.status("claude_code")["state"] == "moved", "an entry pointing into a replaced app shows as moved")
    moved = await ig.repair()
    d = json.loads((HOME / ".claude.json").read_text())
    ok(set(moved) == {"claude_code", "codex"} and d["mcpServers"]["genie"] == {"type": "stdio", "command": str(ig.launcher()),
                                                                               "args": ["--token", tok_cc], "env": {}},
       "repair (at every core start) moves them to the launcher, keeping each one's token")
    ok(ig.entry("codex")["args"][-1] == tok_cx and ig.status("claude_code")["state"] == "on" and ig.status("codex")["state"] == "on",
       "…and they work again")
    ok(d["numStartups"] == 42 and "github" in d["mcpServers"], "…nothing else in the file changes")
    ok(await ig.repair() == [], "a second start has nothing to move")
    lines = ig.launcher().read_text().splitlines()
    ok(any(sys.executable in ln for ln in lines) and any("/usr/bin/python3" in ln for ln in lines),
       "the launcher tries this core's Python, then the app's, then the system's")
    p2 = subprocess.run([str(ig.launcher()), "--token", tok_cc], input=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n",
                        capture_output=True, text=True, timeout=30)
    ok("genie_notify" in json.loads(p2.stdout.splitlines()[0])["result"]["instructions"], "the launcher starts the bridge and it answers")

    print("disconnecting")
    cid = st.by_token(ig.entry("codex")["args"][-1])["id"]
    await ig.uninstall("codex")
    toml = (HOME / ".codex/config.toml").read_text()
    ok("mcp_servers.genie" not in toml and "[mcp_servers.other]" in toml and 'model = "gpt-5"' in toml, "Codex: only Genie's table goes")
    ok(st.get(cid) is None, "…and its connector (token) is deleted")
    await ig.uninstall("claude_desktop")
    cd = json.loads((HOME / "Claude/claude_desktop_config.json").read_text())
    ok("genie" not in cd.get("mcpServers", {}) and cd["preferences"] == {"theme": "dark"}, "Claude desktop: genie removed, rest kept")
    ok(len(list(HOME.glob(".claude.json.genie-backup-*"))) <= 2, "only the last two backups are kept")

    print("the guide any AI can read")
    g = guide("http://127.0.0.1:47830", "x")
    ok("claude mcp add-json -s user genie" in g and "[mcp_servers.genie]" in g and "mcpServers" in g, "it says how to configure each client")
    ok("/v1/connect" in g and "genie_secret" in g and "能接进来的" in g, "…how to get a token, what each tool is for, and what can plug in")
    print(f"\nintegrations e2e: {len(PASSED)} checks passed")


if __name__ == "__main__":
    asyncio.run(main())
