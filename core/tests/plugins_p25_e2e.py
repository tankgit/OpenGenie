"""End-to-end test of plugins P2-5 (docs/11 §6.6, §7.6, §9.3 P2-5, §10): dev mode with hot reload, pack, export of
the user's own tools / skills / a theme as a plugin, safe mode, auto-disable of persistently failing plugins, and the
built-in example code plugin — headless: a temp support folder, a fake app bridge, no notifications, nothing on screen.

    core/.venv/bin/python core/tests/plugins_p25_e2e.py
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core"))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="og-plugins-p25-"))
config_mod.SUPPORT = TMP

from genie_core import journal as journal_mod  # noqa: E402
from genie_core import rpc as rpc_mod  # noqa: E402
from genie_core import settings, skills, toolbox  # noqa: E402
from genie_core.plugins import cli as plugins_cli  # noqa: E402
from genie_core.plugins import contributions as contrib  # noqa: E402
from genie_core.plugins import manager as plugins_mod  # noqa: E402
from genie_core.plugins import manifest as mf  # noqa: E402
from genie_core.plugins.dev import DevWatcher, fingerprint  # noqa: E402
from genie_core.plugins.runtime import Limits  # noqa: E402
from genie_core.tools import build_registry  # noqa: E402

ok = 0


def check(cond: bool, what: str) -> None:
    global ok
    if not cond:
        raise SystemExit(f"✗ {what}")
    ok += 1
    print(f"✓ {what}")


def section(title: str) -> None:
    print(f"\n— {title}")


async def wait_until(cond, timeout: float = 6.0, step: float = 0.05) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(step)
    return cond()


def write_plugin(dst: Path, manifest: dict, files: dict[str, str] | None = None) -> Path:
    shutil.rmtree(dst, ignore_errors=True)
    dst.mkdir(parents=True)
    (dst / mf.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=1))
    for rel, text in (files or {}).items():
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        (dst / rel).write_text(text)
    return dst


def touch(p: Path, text: str) -> None:
    """Rewrite a file and move its mtime forward (a fast edit within the same mtime tick is still seen)."""
    p.write_text(text)
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


def cli(*argv: str) -> tuple[int, str, str]:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    plugins_cli.add_parser(sub)
    args = ap.parse_args(["plugin", *argv])
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = plugins_cli.run(args)
    return rc, out.getvalue(), err.getvalue()


class FakeBridge:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.fired: list[tuple[str, dict]] = []
        self.connected = SimpleNamespace(is_set=lambda: True)
        self.n = 0

    def fire(self, method, **kw):
        self.fired.append((method, kw))

    def on(self, *a):
        pass

    async def call(self, method, timeout=None, **kw):
        self.calls.append((method, kw))
        if method == "ui.card":
            cid = kw.get("id")
            if not cid:
                self.n += 1
                cid = f"c_{self.n}"
            return {"id": cid}
        if method == "sys.senses":
            return {"hear": True, "speak": True, "see": True, "act": True, "mute": {}}
        return {}


class FakeFront:
    def __init__(self):
        self.state, self.detail, self.model = "live", "", "o5"
        self.on_state = None
        self.restarts = 0

    async def announce(self, text: str):
        pass

    def request_restart(self, delay: float = 0.0):
        self.restarts += 1

    def reconfigure(self, restart=True, delay=0.0):
        if restart:
            self.restarts += 1


def make_rpc(pm, bridge):
    rpc = rpc_mod.SettingsRPC(bridge, SimpleNamespace(has_llm=True, model="m", llm_protocol="anthropic", llm_base_url="u", reload=lambda: None, max_steps=30),
                              None, FakeFront())
    rpc.push_status = lambda force=False: None
    rpc.toolbox.attach()
    rpc.plugins.attach()
    return rpc


# ---------------------------------------------------------------------------------------------------- dev mode

DEV_MAIN = '''
from genie_plugin import plugin

@plugin.tool("devp_ver")
def ver(ctx, args):
    return {"v": "%s"}
'''

DEV_SKILL = """---
name: devp-howto
description: %s
metadata:
  scope: brain
---

先用 devp_ver 看版本。
"""


def dev_manifest(pid: str = "com.test.devp", version: str = "0.1.0", title: str = "开发卡片", extra_tool: bool = False) -> dict:
    tools = [{"name": "devp_ver", "description": "说出插件代码的版本", "kind": "python", "risk": "L0"},
             {"name": "devp_card", "description": "显示开发卡片", "kind": "card", "card": "panel", "risk": "L0"}]
    if extra_tool:
        tools.append({"name": "devp_more", "description": "新加的第二个工具", "kind": "python", "risk": "L0"})
    return {"schemaVersion": 1, "apiVersion": 1, "id": pid, "namespace": "devp", "name": "开发中的插件", "version": version,
            "description": "P2-5 dev 测试插件", "genie": ">=0.4.0", "runtime": {"entry": "main.py"},
            "permissions": ["tools", "exec:python", "skills", "cards"],
            "contributes": {"tools": tools,
                            "cards": [{"id": "panel", "title": title, "file": "cards/panel.json", "slots": {}}],
                            "skills": [{"name": "devp-howto", "path": "skills/devp-howto"}]}}


def dev_files(v: str = "v1", skill_desc: str = "开发插件的用法") -> dict:
    main = DEV_MAIN % v
    if v != "v1":
        main += '\n@plugin.tool("devp_more")\ndef more(ctx, args):\n    return "more"\n'
    return {"main.py": main,
            "cards/panel.json": json.dumps({"kind": "panel", "title": "开发", "blocks": [{"type": "text", "md": "hi"}]}),
            "skills/devp-howto/SKILL.md": DEV_SKILL % skill_desc}


def reg_names() -> set[str]:
    """What the brain is offered right now (Registry.definitions(), plugin tools included)."""
    out = set()
    for d in build_registry().definitions():
        out.add(d.get("name") or (d.get("function") or {}).get("name"))
    return out


async def call_tool(pm, name: str, args: dict | None = None):
    for a in pm.active.values():
        spec = a.tool(name)
        if spec is not None:
            return await contrib.run_tool(a, spec, args or {})
    raise KeyError(name)


async def dev_checks(pm, rpc) -> None:
    section("dev mode: genie plugin dev / plugins.dev_link, hot reload, last good, deletes, id + path switches")
    src = write_plugin(TMP / "work" / "devp", dev_manifest(), dev_files())
    w = DevWatcher(pm, interval=0.05)
    pm.dev_watcher = w

    rc, out, err = cli("dev", str(src), "--no-follow")
    check(rc == 0 and "开发模式" in out and "com.test.devp" in out, "CLI `plugin dev <dir> --no-follow` registers the folder and prints its state")
    rec = pm.reg.get("com.test.devp")
    check(rec["source"] == "dev" and rec["path"] == str(src.resolve()) and rec["enabled"], "a source:dev record pointing at the absolute folder, enabled")
    check(not pm.reg.version_dir("com.test.devp", "0.1.0").exists(), "no copy of the files is made (used in place)")
    check(pm.state["com.test.devp"]["state"] == "enabled" and "devp_ver" in pm.tool_names(), "its contributions are live right away")
    check((await call_tool(pm, "devp_ver")) == {"v": "v1"}, "its runtime tool runs the folder's code")
    pub = pm.get("com.test.devp")
    check(pub["source"] == "dev" and pub["path"] == str(src.resolve()) and pub["dev_errors"] == [], "plugins.get shows the dev source, its folder and no errors")

    w.poll()   # baseline
    check(w.poll() == [], "an unchanged folder is not reloaded")
    rev = pm.rev
    pushes = len([m for m, _ in pm.bridge.fired if m == "plugins.push"])
    touch(src / mf.MANIFEST, json.dumps(dev_manifest(title="改过的卡片", extra_tool=True), ensure_ascii=False))
    touch(src / "main.py", dev_files("v2")["main.py"])
    check(w.poll() == ["com.test.devp"], "editing the manifest and main.py: the watcher reloads it")
    check(pm.rev > rev and len([m for m, _ in pm.bridge.fired if m == "plugins.push"]) > pushes, "reload bumps rev and pushes plugins.push")
    check("devp_more" in pm.tool_names() and pm.active["com.test.devp"].card("panel")["title"] == "改过的卡片",
          "the new tool and the changed card template are live")
    check((await call_tool(pm, "devp_ver")) == {"v": "v2"}, "the running plugin-host was restarted with the new code")
    check("dev: reloaded" in pm.logs("com.test.devp"), "the plugin log says reloaded")

    touch(src / "skills/devp-howto/SKILL.md", DEV_SKILL % "改过的技能说明")
    check(w.poll() == ["com.test.devp"], "editing a skill reloads too")
    sk = skills.store().get("devp-howto")
    check(sk is not None and sk["description"] == "改过的技能说明", "the skill shows its new description")
    touch(src / "cards/panel.json", json.dumps({"kind": "panel", "title": "开发 2", "blocks": [{"type": "text", "md": "hi 2"}]}))
    check(w.poll() == ["com.test.devp"] and pm.active["com.test.devp"].manifest["hash"] == mf.scan_package(src)["hash"],
          "editing a card file reloads to the new content hash")

    # an invalid edit: the last good version keeps running, the errors are shown, core does not crash
    good = (src / mf.MANIFEST).read_text()
    touch(src / mf.MANIFEST, good.replace('"namespace": "devp"', '"namespace": "devp", "contributes_typo": 1').replace("{", "{ broken", 1))
    check(w.poll() == ["com.test.devp"], "a broken manifest is noticed")
    p = pm.get("com.test.devp")
    check(p["state"] == "enabled" and p["dev_errors"] and "devp_ver" in pm.tool_names(), "broken edit: last good contributions keep running, errors on the page")
    check((await call_tool(pm, "devp_ver")) == {"v": "v2"}, "…and its tools still work")
    check("last good version keeps running" in pm.logs("com.test.devp"), "the log says the last good version keeps running")
    r = await rpc.dispatch("plugins.dev_reload", {"id": "com.test.devp"})
    check(r["ok"] is False and r["errors"] and r.get("kept_last_good"), "plugins.dev_reload reports the errors (ok: false, kept_last_good)")
    touch(src / mf.MANIFEST, good)
    check(w.poll() == ["com.test.devp"] and pm.get("com.test.devp")["dev_errors"] == [], "fixed: reloaded cleanly, errors gone")
    r = await rpc.dispatch("plugins.dev_reload", {"id": "com.test.devp"})
    check(r["ok"] and r["reloaded"] is False, "plugins.dev_reload with nothing changed: ok, not reloaded")

    # the folder goes away, then comes back
    hidden = src.with_name("devp.hidden")
    src.rename(hidden)
    check(w.poll() == ["com.test.devp"], "a deleted folder is noticed")
    p = pm.get("com.test.devp")
    check(p["state"] == "error" and "不见了" in p["error"] and "devp_ver" not in pm.tool_names(), "deleted: off with a clear message, tools gone")
    hidden.rename(src)
    check(w.poll() == ["com.test.devp"] and pm.get("com.test.devp")["state"] == "enabled", "the folder is back: reloaded and on again")

    # the same id from another folder: the record moves there
    src2 = TMP / "work" / "devp-copy"
    shutil.copytree(src, src2)
    r = await rpc.dispatch("plugins.dev_link", {"path": str(src2)})
    check(r["ok"] and pm.reg.get("com.test.devp")["path"] == str(src2.resolve()) and len([x for x in pm.reg.records() if x.get("source") == "dev"]) == 1,
          "plugins.dev_link of another folder with the same id re-points the one record")
    r = await rpc.dispatch("plugins.dev_link", {"path": str(TMP / "nowhere")})
    check(r["ok"] is False and r["errors"], "plugins.dev_link of a non-plugin folder: ok false with the reason")
    bad = write_plugin(TMP / "work" / "bad", {**dev_manifest("com.test.bad"), "namespace": "BAD"}, dev_files())
    r = await rpc.dispatch("plugins.dev_link", {"path": str(bad)})
    check(r["ok"] is False and any("namespace" in e or "命名空间" in e for e in r["errors"]) and pm.reg.get("com.test.bad") is None,
          "a folder that doesn't pass: every error listed, nothing registered")
    rc, out, err = cli("dev", str(bad), "--no-follow")
    check(rc == 1 and "没通过检查" in out, "CLI `plugin dev` of a bad folder exits 1 and lists the errors")

    # the id is edited in the folder: re-registered under the new id, the old record removed (no orphans)
    w.poll()
    m2 = json.loads((src2 / mf.MANIFEST).read_text())
    m2["id"] = "com.test.devp2"
    touch(src2 / mf.MANIFEST, json.dumps(m2, ensure_ascii=False))
    moved = w.poll()
    check(pm.reg.get("com.test.devp") is None and pm.reg.get("com.test.devp2", ) is not None and "com.test.devp" not in pm.active
          and pm.state.get("com.test.devp2", {}).get("state") == "enabled", "an edited id: registered under the new id, the old record gone")

    # an installed plugin's id can't be taken over by a dev folder; installed plugins are never hot-reloaded
    inst = write_plugin(TMP / "work" / "inst", {**dev_manifest("com.test.inst"), "namespace": "inst",
                                                 "contributes": {"tools": [{"name": "inst_x", "description": "已安装的工具", "kind": "python", "risk": "L0"}]}},
                        {"main.py": "from genie_plugin import plugin\n@plugin.tool('inst_x')\ndef x(ctx, a):\n    return 1\n"})
    rv = pm.preview_install(inst)
    pm.approve(rv["token"])
    try:
        pm.dev_link(inst)
        check(False, "dev_link of an installed id is refused")
    except plugins_mod.PluginError as e:
        check("先卸载" in str(e), "dev_link of an installed plugin's id is refused (uninstall it first)")
    touch(inst / "main.py", "x = 2\n")
    check("com.test.inst" not in w.poll() and "com.test.inst" not in w._dev_records(), "installed / built-in plugins are never hot-reloaded")
    pm.uninstall("com.test.inst", purge_data=True)
    pm.uninstall("com.test.devp2", purge_data=True)
    check(src2.is_dir() and (src2 / mf.MANIFEST).is_file(), "uninstalling a dev plugin leaves your folder alone")
    check(fingerprint(TMP / "nowhere") is None, "fingerprint of a missing folder is None")

    # the real watcher loop picks up an edit within its interval
    src3 = write_plugin(TMP / "work" / "devp3", dev_manifest("com.test.devp3"), dev_files())
    pm.dev_link(src3)
    w.start()
    await asyncio.sleep(0.15)
    touch(src3 / mf.MANIFEST, json.dumps(dev_manifest("com.test.devp3", version="0.1.1"), ensure_ascii=False))
    check(await wait_until(lambda: pm.active.get("com.test.devp3") and pm.active["com.test.devp3"].manifest["version"] == "0.1.1", 3),
          "the running watcher reloads an edit on its own")
    await w.stop()
    check(pm.dev_watcher is None, "stop() ends the watcher")
    pm.uninstall("com.test.devp3", purge_data=True)


# ---------------------------------------------------------------------------------------------------- pack

async def pack_checks(pm) -> None:
    from genie_core.plugins import pack as pack_mod
    section("pack: genie plugin pack — validated first, deterministic zip, clutter left out, installs back")
    m = {"schemaVersion": 1, "apiVersion": 1, "id": "com.test.packme", "namespace": "packme", "name": "打包测试", "version": "1.2.3",
         "description": "P2-5 pack 测试插件", "genie": ">=0.4.0", "permissions": ["tools", "exec:python", "skills"],
         "contributes": {"tools": [{"name": "packme_hi", "description": "打个招呼", "kind": "python", "entry": "tools/hi.py", "risk": "L0"}],
                         "skills": [{"name": "packme-use", "path": "skills/packme-use"}]}}
    src = write_plugin(TMP / "work" / "packme", m, {
        "tools/hi.py": "def run(args):\n    return {'hi': args.get('name', 'you')}\n",
        "skills/packme-use/SKILL.md": "---\nname: packme-use\ndescription: 打包测试技能\n---\n\n用 packme_hi。\n",
        "README.md": "# 打包测试\n",
        ".DS_Store": "junk", "__pycache__/x.cpython-312.pyc": "junk", "tools/__pycache__/hi.pyc": "junk",
        ".git/HEAD": "ref: refs/heads/main\n", "tools/hi.py.swp": "junk", "node_modules/a/index.js": "junk",
        "notes.txt~": "junk", "old-1.0.0.genieplugin": "junk", ".venv/bin/python": "junk"})
    os.chmod(src / "tools/hi.py", 0o755)
    out_dir = TMP / "dist"
    rc, out, err = cli("pack", str(src), "--out", str(out_dir / "a.genieplugin"), "--json")
    r = json.loads(out)
    check(rc == 0 and r["ok"] and Path(r["path"]).is_file() and r["id"] == "com.test.packme" and r["version"] == "1.2.3",
          "CLI `plugin pack --out --json` writes the package and answers path / id / version")
    data = Path(r["path"]).read_bytes()
    check(r["sha256"] == hashlib.sha256(data).hexdigest() and r["size"] == len(data), "the sha256 and size printed are the file's")
    with zipfile.ZipFile(r["path"]) as zf:
        infos = zf.infolist()
    names = [i.filename for i in infos]
    check(names == sorted(names) and set(names) == {mf.MANIFEST, "README.md", "skills/packme-use/SKILL.md", "tools/hi.py"},
          "entries sorted; .DS_Store, __pycache__, .git, .venv, node_modules, *.pyc, *.swp, *~, *.genieplugin left out")
    check(all(i.date_time == (1980, 1, 1, 0, 0, 0) and (i.external_attr >> 16) == 0o100644 and not i.is_dir() for i in infos),
          "fixed timestamps, mode 0644 (the exec bit of hi.py is not kept), no directory entries")
    check(".git/" in r["skipped"] and "node_modules/" in r["skipped"] and ".DS_Store" in r["skipped"], "what was left out is reported")
    rc2, out2, _ = cli("pack", str(src), "--out", str(out_dir / "b.genieplugin"), "--json")
    r2 = json.loads(out2)
    check(rc2 == 0 and r2["sha256"] == r["sha256"] and Path(r2["path"]).read_bytes() == data, "packing twice gives the same bytes (deterministic)")
    touch(src / ".DS_Store", "other junk")
    r3 = pack_mod.pack(src, out_dir / "c.genieplugin")
    check(r3["sha256"] == r["sha256"], "changing only clutter doesn't change the package")
    rc, out, err = cli("pack", str(src), "--out", str(out_dir / "a.genieplugin"))
    check(rc == 0 and "sha256：" in out and "a.genieplugin" in out, "an explicit --out overwrites, text output shows path / size / sha256")

    # default output: <cwd>/<id>-<version>.genieplugin, never overwritten without --force
    cwd = TMP / "cwd"
    cwd.mkdir(exist_ok=True)
    d = pack_mod.pack(src, cwd=cwd)
    check(Path(d["path"]) == (cwd / "com.test.packme-1.2.3.genieplugin").resolve(), "default output is <cwd>/<id>-<version>.genieplugin")
    try:
        pack_mod.pack(src, cwd=cwd)
        check(False, "default output refuses to overwrite")
    except pack_mod.PackError as e:
        check("--force" in str(e), "an existing default output is not overwritten without --force")
    check(pack_mod.pack(src, cwd=cwd, force=True)["sha256"] == r["sha256"], "--force overwrites it")
    try:
        pack_mod.pack(src, src / "dist")
        check(False, "output inside the plugin folder is refused")
    except pack_mod.PackError as e:
        check("插件文件夹里面" in str(e) and not (src / "dist").exists(), "output inside the plugin folder is refused")

    # an invalid plugin: nonzero, every error, nothing written
    bad = write_plugin(TMP / "work" / "packbad", {**m, "id": "com.test.packbad", "permissions": ["tools"]},
                       {"tools/hi.py": "def run(args):\n    return 1\n", "skills/packme-use/SKILL.md": ""})
    rc, out, err = cli("pack", str(bad), "--out", str(out_dir / "bad.genieplugin"))
    check(rc == 1 and "没通过检查" in out and "exec:python" in out and not (out_dir / "bad.genieplugin").exists(),
          "an invalid plugin: exit 1, the errors listed, no output file")
    rc, out, err = cli("pack", str(bad), "--json")
    j = json.loads(out)
    check(rc == 1 and j["ok"] is False and len(j["errors"]) >= 2, "--json lists every error")
    link = write_plugin(TMP / "work" / "packlink", {**m, "id": "com.test.packlink"}, {"tools/hi.py": "def run(a):\n    return 1\n",
                        "skills/packme-use/SKILL.md": "---\nname: packme-use\ndescription: x\n---\n\nbody\n"})
    os.symlink("/etc/hosts", link / "hosts")
    rc, out, err = cli("pack", str(link), "--out", str(out_dir / "link.genieplugin"))
    check(rc == 1 and "符号链接" in out and not (out_dir / "link.genieplugin").exists(), "a symlink in the folder: refused, nothing written")

    # the package installs back (preview → approve, headless) with the same content hash, and its tool works
    rv = pm.preview_install(r["path"])
    check(rv["id"] == "com.test.packme" and rv["hash"] == r["hash"], "the package previews with the content hash pack printed")
    pm.approve(rv["token"])
    check(pm.state["com.test.packme"]["state"] == "enabled" and "packme_hi" in pm.tool_names(), "installed from the .genieplugin: enabled, tool visible")
    out = await call_tool(pm, "packme_hi", {"name": "包"})
    check(out.get("result") == {"hi": "包"}, "its python tool runs from the installed package")
    inst = pm.reg.version_dir("com.test.packme", "1.2.3")
    check(not (inst / ".git").exists() and not (inst / "node_modules").exists() and not os.access(inst / "tools/hi.py", os.X_OK),
          "the installed copy has no clutter and no exec bits")
    pm.uninstall("com.test.packme", purge_data=True)
    rpc = make_rpc(pm, pm.bridge)
    r = await rpc.dispatch("plugins.pack", {"path": str(src), "out": str(out_dir / "rpc.genieplugin")})
    check(r["ok"] and r["sha256"] == d["sha256"], "plugins.pack {path, out} packs the same bytes")
    r = await rpc.dispatch("plugins.pack", {"path": str(bad)})
    check(r["ok"] is False and r["errors"], "plugins.pack of an invalid folder: ok false with the errors")


# ---------------------------------------------------------------------------------------------------- export

async def export_checks(pm, rpc) -> None:
    from genie_core.plugins import export as export_mod
    from genie_core.plugins import pack as pack_mod
    section("export: your custom tools + skills + a theme → a plugin folder (no secrets), installs and runs")
    box = toolbox.store()
    taken = set()
    home = str(Path.home())
    SECRET = "sk-live-" + "0123456789abcdef" + "FAKE"
    box.save({"name": "greet", "description": "跟人打招呼", "kind": "python", "risk": "L0", "scopes": ["brain", "front"],
              "params": {"type": "object", "properties": {"name": {"type": "string"}}},
              "code": "def run(args):\n    return {'hello': args.get('name', 'world')}\n"}, taken=taken)
    box.save({"name": "legacy_main", "description": "老式 main 写法", "kind": "python", "risk": "L0",
              "code": "def main(args):\n    return 'main ok'\n"}, taken=taken)
    box.save({"name": "home_ls", "description": "列出个人文件夹里的东西", "kind": "shell", "risk": "L1",
              "command": f"printf '%s' {home}/Documents >/dev/null; echo shell-ok"}, taken=taken)
    box.save({"name": "weather_api", "description": "查天气接口", "kind": "http", "risk": "L0",
              "url": f"https://api.weather.example/v1/now?city={{{{city}}}}&api_key={SECRET}",
              "headers": {"Authorization": f"Bearer {SECRET}", "Accept": "application/json"}}, taken=taken)
    box.save({"name": "leaky_py", "description": "代码里写着密钥", "kind": "python",
              "code": f"API_KEY = \"{SECRET}\"\ndef run(args):\n    return 1\n"}, taken=taken)
    box.save({"name": "leaky_sh", "description": "命令里写着 token", "kind": "shell", "command": f"curl -H 'x' https://x.example/?q=1 GITHUB_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123"}, taken=taken)
    skills.store().save("weekly-report", "写周报的步骤", "## 步骤\n1. 汇总\n2. 发出", "brain")
    skills.store().save("leaky-skill", "带密钥的技能", f"调用时用 token: \"{SECRET}\"", "brain")

    out = TMP / "exports" / "kit"
    rc, txt, err = cli("export", str(out), "--id", "com.test.kit", "--name", "我的工具包", "--tools",
                       "greet,legacy_main,home_ls,weather_api,leaky_py,leaky_sh", "--skills", "weekly-report,leaky-skill",
                       "--theme", "aurora", "--json")
    r = json.loads(txt)
    check(rc == 0 and r["ok"] and Path(r["path"]).is_dir() and r["namespace"] == "kit", "CLI `plugin export --json` writes the plugin folder")
    m = mf.validate_dir(out, taken=mf.Taken(), strict_time=True)
    check(m["id"] == "com.test.kit" and m["version"] == "0.1.0" and m["apiVersion"] == 1 and m["genie"] == f">={mf.GENIE_VERSION}",
          "the exported manifest validates: new id, 0.1.0, apiVersion 1, genie >= this Genie")
    names = {t["to"] for t in r["tools"]}
    check(names == {"kit_greet", "kit_legacy_main", "kit_home_ls", "kit_weather_api"}, "tools renamed into the namespace (kit_…)")
    skipped = {x["name"]: x["reason"] for x in r["skipped"]}
    check(set(skipped) == {"leaky_py", "leaky_sh", "leaky-skill"} and all("密钥" in v for v in skipped.values()),
          "a tool / skill with a literal secret in its code / command / text is skipped with the reason")
    check(set(m["permissions"]) == {"tools", "front", "skills", "settings", "theme", "exec:python", "exec:shell", "network:api.weather.example"},
          "exactly the permissions its contents need")
    alltext = "\n".join(p.read_text(errors="ignore") for p in out.rglob("*") if p.is_file())
    check(SECRET not in alltext and "ghp_" not in alltext and home not in alltext, "no secret value and no home folder path anywhere in the export")
    wt = next(t for t in m["contributes"]["tools"] if t["name"] == "kit_weather_api")
    check(wt["headers"]["Authorization"].startswith("{{settings.") and "{{settings." in wt["url"] and "{{city}}" in wt["url"]
          and wt["headers"]["Accept"] == "application/json", "http: secret header / query values became {{settings.…}}, the rest kept")
    check(len(r["settings"]) == 2 and all(s["type"] == "string" and s["default"] == "" for s in m["contributes"]["settings"]),
          "…each an empty plugin setting to fill in after installing")
    check(next(t for t in m["contributes"]["tools"] if t["name"] == "kit_home_ls")["command"].count("$HOME") == 1 and r["warnings"],
          "shell: the home folder became $HOME (with a warning)")
    check((out / "tools/kit_legacy_main.py").read_text().count("def run(args)") == 1, "a main(args) tool gets a run() shim")
    sm = (out / "skills/kit-weekly-report/SKILL.md").read_text()
    check("name: kit-weekly-report" in sm and "author" not in sm and m["contributes"]["skills"][0]["name"] == "kit-weekly-report",
          "skill copied as kit-weekly-report, frontmatter name updated, author dropped")
    th = m["contributes"]["theme"]
    check(th["id"] == "com.test.kit.theme" and th["ion"] == "#5EE6A8", "theme: the built-in aurora palette's colours, id <plugin>.theme")
    readme = (out / "README.md").read_text()
    check("kit_greet" in readme and "安装后要填的设置" in readme and "没有导出的" in readme, "README explains what was exported, what to fill in, what was left out")

    # it installs headless; the tools are visible and run; the skill and theme are there
    rv = pm.preview_install(out)
    pm.approve(rv["token"])
    check(pm.state["com.test.kit"]["state"] == "enabled" and {"kit_greet", "kit_home_ls", "kit_weather_api"} <= set(pm.tool_names()),
          "the exported plugin installs; its tools are in the registry")
    check("kit_greet" in reg_names() and "kit_greet" in {t["name"] for t in pm.catalog()}, "…in Registry.definitions() and the tool catalog")
    check((await call_tool(pm, "kit_greet", {"name": "导出"}))["result"] == {"hello": "导出"}, "python tool runs from the plugin")
    check((await call_tool(pm, "kit_legacy_main"))["result"] == "main ok", "the shimmed main(args) tool runs")
    check("shell-ok" in (await call_tool(pm, "kit_home_ls"))["output"], "shell tool runs with $HOME")
    check(skills.store().get("kit-weekly-report") is not None and any(t["id"] == "com.test.kit.theme" for t in pm.themes()),
          "the skill is visible and the theme is in the app's theme list")
    check(box.custom_get("greet") is not None, "your original custom tool stays")
    r2 = pack_mod.pack(out, TMP / "dist")
    check(r2["ok"] and r2["id"] == "com.test.kit", "the export packs into a .genieplugin")
    pm.uninstall("com.test.kit", purge_data=True)

    # refusals
    def refused(fn, needle: str, what: str) -> None:
        try:
            fn()
            check(False, what)
        except (export_mod.ExportError, mf.ManifestError) as e:
            check(needle in str(e), what)
    refused(lambda: export_mod.export_plugin(TMP / "exports" / "x", pid="com.test.x", name="x", tools=["finish"]), "自定义工具", "a built-in tool can't be exported")
    refused(lambda: export_mod.export_plugin(TMP / "exports" / "x", pid="com.genie.x", name="x", tools=["greet"]), "保留前缀", "a reserved id is refused")
    refused(lambda: export_mod.export_plugin(TMP / "exports" / "x", pid="Bad Id", name="x", tools=["greet"]), "反向域名", "a bad id is refused")
    refused(lambda: export_mod.export_plugin(out, pid="com.test.kit", name="x", tools=["greet"]), "已经存在", "an existing folder is not overwritten")
    refused(lambda: export_mod.export_plugin(TMP / "exports" / "y", pid="com.test.y", name="y", tools=["leaky_py"]), "都不能导出", "nothing exportable: refused, says why")
    (TMP / "exports" / "keep").mkdir(parents=True)
    (TMP / "exports" / "keep" / "mine.txt").write_text("my file")
    refused(lambda: export_mod.export_plugin(TMP / "exports" / "keep", pid="com.test.k", name="k", tools=["greet"], force=True), "已经存在",
            "--force never empties a folder that isn't an earlier export")
    r3 = export_mod.export_plugin(out, pid="com.test.kit", name="我的工具包", tools=["greet"], force=True)
    check(r3["ok"] and not (out / "skills").exists(), "--force replaces an earlier export")
    r4 = await rpc.dispatch("plugins.export", {"id": "com.test.rpc", "name": "RPC 导出", "tools": ["greet"], "skills": ["weekly-report"],
                                               "theme": {"name": "森林", "ion": "#6FB88A", "tide": "#5EE6C8", "orchid": "#C48BFF", "ember": "#FFB48A"},
                                               "dir": str(TMP / "exports" / "rpc"), "pack": True})
    check(r4["ok"] and Path(r4["pack"]["path"]).is_file() and r4["theme"]["name"] == "森林", "plugins.export with custom colours and pack: folder + .genieplugin")
    try:
        await rpc.dispatch("plugins.export", {"id": "com.test.rpc2", "name": "x", "tools": [], "dir": str(TMP / "exports" / "rpc2")})
        check(False, "plugins.export with nothing selected is refused")
    except rpc_mod.RPCError as e:
        check("至少选一个" in str(e), "plugins.export with nothing selected is refused")


# ---------------------------------------------------------------------------------------------------- safe mode

def base_manifest(pid: str, ns: str, perms: list[str], contributes: dict, *, runtime: bool = False, version: str = "1.0.0") -> dict:
    m = {"schemaVersion": 1, "apiVersion": 1, "id": pid, "namespace": ns, "name": f"测试 {ns}", "version": version,
         "description": "P2-5 测试插件", "genie": ">=0.4.0", "permissions": perms, "contributes": contributes}
    if runtime:
        m["runtime"] = {"entry": "main.py"}
    return m


def install(pm, d: Path) -> str:
    rv = pm.preview_install(d)
    pm.approve(rv["token"])
    return rv["id"]


FLAKY_PY = "def run(args):\n    if args.get('fail'):\n        raise ValueError('boom')\n    return 'fine'\n"
CODE_MAIN = r"""
import json, os
from genie_plugin import plugin

@plugin.tool("tpc_ping")
def ping(ctx, args):
    if args.get("fail"):
        raise RuntimeError("tool failed on purpose")
    return {"pong": True, "pid": os.getpid()}

@plugin.on("task.finished")
def done(ctx, e):
    if (e.get("text") or "").startswith("fail"):
        raise RuntimeError("handler failed on purpose")
    with open("events.txt", "a") as f:
        f.write((e.get("text") or "") + "\n")
"""


def host_alive(pm, pid: str) -> bool:
    h = pm._runtime.hosts.get(pid) if pm._runtime is not None else None
    return bool(h is not None and h.alive())


async def safe_checks(pm, rpc) -> None:
    from genie_core.plugins import schedule as sched
    section("safe mode: plugins.safe_mode / GENIE_SAFE_MODE=1 — every third-party plugin off, built-ins stay, flags kept")
    # a built-in plugin (official presets live in Resources; here a temp built-in folder)
    broot = TMP / "builtin"
    write_plugin(broot / "com.genie.btest", {**base_manifest("com.genie.btest", "btest", ["tools", "exec:python"],
                 {"tools": [{"name": "btest_ok", "description": "内置插件的工具", "kind": "python", "entry": "t.py", "risk": "L0"},
                            {"name": "btest_flaky", "description": "内置插件会失败的工具", "kind": "python", "entry": "f.py", "risk": "L0"}]}),
                 "defaultEnabled": True}, {"t.py": "def run(args):\n    return 'builtin ok'\n", "f.py": FLAKY_PY})
    pm.builtin_root = broot
    pm.load()
    check(pm.state["com.genie.btest"]["state"] == "enabled", "a built-in (defaultEnabled) plugin is on")
    src = TMP / "work"
    tp = write_plugin(src / "tp", base_manifest("com.test.tp", "tp", ["tools", "front", "skills", "prompts:append", "theme", "automations", "exec:python"], {
        "tools": [{"name": "tp_hi", "description": "第三方插件的工具", "kind": "python", "entry": "t.py", "risk": "L0", "scopes": ["brain", "front"]}],
        "front": {"commands": [{"prefix": "第三方：", "tool": "tp_hi"}]},
        "skills": [{"name": "tp-skill", "path": "skills/tp-skill"}],
        "prompts": {"append": [{"target": "brain_system", "text": "第三方插件的提示词片段 TP-MARK"}]},
        "theme": {"id": "com.test.tp.forest", "name": "森林", "ion": "#6FB88A", "tide": "#5EE6C8", "orchid": "#C48BFF", "ember": "#FFB48A"},
        "automations": [{"id": "tick", "every": 60, "run": {"tool": "tp_hi", "args": {}}}]}),
        {"t.py": "def run(args):\n    return 'tp ok'\n", "skills/tp-skill/SKILL.md": "---\nname: tp-skill\ndescription: 第三方技能\n---\n\n正文\n"})
    tpc = write_plugin(src / "tpc", base_manifest("com.test.tpc", "tpc", ["tools", "exec:python", "events:tasks"],
                       {"tools": [{"name": "tpc_ping", "description": "代码插件的工具", "kind": "python", "risk": "L0"}],
                        "events": ["task.finished"]}, runtime=True), {"main.py": CODE_MAIN})
    off = write_plugin(src / "off", base_manifest("com.test.off", "off", ["tools", "exec:python"],
                       {"tools": [{"name": "off_x", "description": "用户自己停用的", "kind": "python", "entry": "t.py", "risk": "L0"}]}),
                       {"t.py": "def run(args):\n    return 1\n"})
    for d in (tp, tpc, off):
        install(pm, d)
    pm.disable("com.test.off")
    clock = {"t": time.time()}
    s = sched.Scheduler(pm, TMP / "plugins" / "auto-safe.json", now=lambda: clock["t"])
    async def senses():
        return {"silent": False, "speak": True}
    s.senses = senses
    s.start(run_loop=False)
    check(any(k.startswith("com.test.tp/") for k in s.entries), "the third-party automation is scheduled")
    check((await call_tool(pm, "tpc_ping"))["pong"] and host_alive(pm, "com.test.tpc"), "the code plugin's host runs")
    check({"tp_hi", "tpc_ping", "btest_ok"} <= reg_names() and "TP-MARK" in pm.prompt_block("brain_system")
          and pm.match_command("第三方：你好") is not None and any(t["id"] == "com.test.tp.forest" for t in pm.themes())
          and skills.store().get("tp-skill") is not None, "before: third-party tools, prompt, front command, theme, skill all live")

    r = await rpc.dispatch("plugins.safe_mode", {"on": True})
    check(r["safe_mode"] == {"on": True, "env": False, "setting": True} and settings.get("plugins.safe_mode") is True,
          "plugins.safe_mode {on: true} saves the setting and answers {on, env, setting}")
    third = {"com.test.tp", "com.test.tpc", "com.test.off"}
    check(not (third & set(pm.active)) and "com.genie.btest" in pm.active, "no third-party plugin is active; the built-in still is")
    names = reg_names()
    check(not ({"tp_hi", "tpc_ping"} & names) and "btest_ok" in names, "third-party tools gone from Registry.definitions(); built-in tool stays")
    check("TP-MARK" not in pm.prompt_block("brain_system") and pm.match_command("第三方：你好") is None
          and not any(t["id"] == "com.test.tp.forest" for t in pm.themes()) and skills.store().get("tp-skill") is None,
          "…prompt piece, front command, theme and skill gone too")
    check(not any(k.startswith("com.test.tp/") for k in s.entries), "its automation is no longer scheduled")
    check(await wait_until(lambda: not host_alive(pm, "com.test.tpc"), 5), "the third-party plugin-host process is stopped")
    check(pm.emit_event("task.finished", {"text": "x"}) == [], "no third-party plugin receives events")
    lst = {p["id"]: p for p in (await rpc.dispatch("plugins.list", {}))["plugins"]}
    check(lst["com.test.tp"]["safe_mode"] and lst["com.test.tp"]["state"] == "disabled" and lst["com.test.tp"]["enabled"],
          "plugins.list: third-party shown disabled with safe_mode (its own switch still on)")
    check(not lst["com.test.off"]["safe_mode"] and not lst["com.genie.btest"]["safe_mode"] and lst["com.genie.btest"]["state"] == "enabled",
          "the user-disabled one isn't marked safe-mode; the built-in stays enabled")
    check(pm.reg.get("com.test.tp")["enabled"] and pm.reg.get("com.test.tpc")["enabled"] and not pm.reg.get("com.test.off")["enabled"],
          "nobody's enabled flag was changed in registry.json")
    check((await rpc.dispatch("plugins.list", {}))["safe_mode"]["on"] and pm.summary()["safe_mode"]["on"]
          and any("安全模式打开" in (x.get("text") or "") for x in journal_mod.journal().entries(kinds=("plugin",))),
          "core.status / plugins.list carry safe_mode; the journal records it")
    check((await call_tool(pm, "btest_ok"))["result"] == "builtin ok", "the built-in plugin keeps working")
    # install during safe mode: installed, kept off
    nw = write_plugin(src / "nw", base_manifest("com.test.nw", "nw", ["tools", "exec:python"],
                      {"tools": [{"name": "nw_x", "description": "安全模式里安装的", "kind": "python", "entry": "t.py", "risk": "L0"}]}),
                      {"t.py": "def run(args):\n    return 1\n"})
    install(pm, nw)
    check(pm.reg.get("com.test.nw")["enabled"] and "com.test.nw" not in pm.active and pm.get("com.test.nw")["safe_mode"],
          "a plugin installed during safe mode is recorded on but stays off")

    r = await rpc.dispatch("plugins.safe_mode", {"on": False})
    check(r["safe_mode"]["on"] is False, "plugins.safe_mode {on: false} turns it off")
    check({"com.test.tp", "com.test.tpc", "com.test.nw"} <= set(pm.active) and "com.test.off" not in pm.active,
          "exactly the plugins switched on come back; the user-disabled one stays off")
    check({"tp_hi", "tpc_ping"} <= reg_names() and "TP-MARK" in pm.prompt_block("brain_system") and any(k.startswith("com.test.tp/") for k in s.entries),
          "tools, prompt and automation are back")
    check(await wait_until(lambda: host_alive(pm, "com.test.tpc"), 8), "the code plugin's host is started again")

    # the environment forces it on, whatever the setting says
    os.environ["GENIE_SAFE_MODE"] = "yes"
    pm.ensure_loaded()
    check(not (third & set(pm.active)) and pm.safe_mode_info() == {"on": True, "env": True, "setting": False},
          "GENIE_SAFE_MODE=yes switches third-party plugins off (noticed live)")
    r = await rpc.dispatch("plugins.safe_mode", {"on": False})
    check(r["safe_mode"]["on"] and r["safe_mode"]["env"], "with the environment variable set, turning the setting off keeps it on (env shown)")
    pm2 = plugins_mod.PluginManager(TMP / "plugins", broot)
    pm2.load()
    check(not ({"com.test.tp", "com.test.tpc"} & set(pm2.active)) and "com.genie.btest" in pm2.active, "starting with GENIE_SAFE_MODE=1: third-party off from the start")
    rc, out, _ = cli("list")
    check("安全模式" in out, "CLI `plugin list` says safe mode is on")
    del os.environ["GENIE_SAFE_MODE"]
    pm.ensure_loaded()
    check({"com.test.tp", "com.test.tpc"} <= set(pm.active), "the variable gone: they come back")
    rc, out, _ = cli("safe-mode", "on")
    check(rc == 0 and "开" in out and settings.get("plugins.safe_mode") is True and not (third & set(pm.active)), "CLI `plugin safe-mode on`")
    rc, out, _ = cli("safe-mode", "off")
    check(rc == 0 and settings.get("plugins.safe_mode") is False and "com.test.tp" in pm.active, "CLI `plugin safe-mode off`")
    r = await rpc.dispatch("settings.set", {"values": {"plugins.safe_mode": True}})
    check(not (third & set(pm.active)), "settings.set plugins.safe_mode applies it live too")
    await rpc.dispatch("settings.set", {"values": {"plugins.safe_mode": False}})
    check("com.test.tp" in pm.active, "…and off again")
    check(mf.DEFAULTS_DENY_PREFIXES[-1] == "plugins." , "a plugin can never propose a default for plugins.safe_mode")
    await s.stop()
    for pid in ("com.test.tp", "com.test.nw", "com.test.off"):
        pm.uninstall(pid, purge_data=True)


# ---------------------------------------------------------------------------------------------------- auto-disable

async def autodisable_checks(pm, rpc) -> None:
    from genie_core.plugins import schedule as sched
    section("auto-disable: 10 failures in a row switch a third-party plugin off (tools, events, automations); built-ins kept")
    notices: list[tuple[str, str]] = []

    async def notifier(pid, text):
        notices.append((pid, text))
    pm.notifier = notifier
    check(plugins_mod.FAIL_LIMIT == 10 and pm.fail_limit == 10, "the threshold is 10 failures in a row")
    fl = write_plugin(TMP / "work" / "flaky", base_manifest("com.test.flaky", "flaky", ["tools", "exec:python", "automations"], {
        "tools": [{"name": "flaky_go", "description": "有时失败的工具", "kind": "python", "entry": "t.py", "risk": "L0",
                   "params": {"type": "object", "properties": {"fail": {"type": "boolean"}, "need": {"type": "string"}}, "required": []}},
                  {"name": "flaky_req", "description": "要参数的工具", "kind": "python", "entry": "t.py", "risk": "L1",
                   "params": {"type": "object", "properties": {"need": {"type": "string"}}, "required": ["need"]}}],
        "automations": [{"id": "bad", "every": 60, "run": {"tool": "flaky_go", "args": {"fail": True}}}]}), {"t.py": FLAKY_PY})
    install(pm, fl)
    a = pm.active["com.test.flaky"]
    for _ in range(9):
        await call_tool(pm, "flaky_go", {"fail": True})
    check(pm.failures.get("com.test.flaky") == 9 and "com.test.flaky" in pm.active, "9 failures in a row: still on, counted")
    await call_tool(pm, "flaky_go", {})
    check(not pm.failures.get("com.test.flaky"), "one success resets the count")
    for _ in range(9):
        await call_tool(pm, "flaky_go", {"fail": True})
    # refusals don't count: missing arguments, 动手前都先确认, L2 not confirmed
    try:
        await call_tool(pm, "flaky_req", {})
    except contrib.PluginToolError:
        pass
    settings.store().set({"behavior.confirm_all": True})
    tool = next(t for t in pm.brain_tools() if t.name == "flaky_req")
    ctx = SimpleNamespace(task=SimpleNamespace(acts_confirmed=False, cards=[], shell_ask=False, l2_grants=0))
    from genie_core.tools.registry import ToolError
    for _ in range(3):
        try:
            await tool.handler(ctx, {"need": "x"})
        except ToolError as e:
            assert e.code == "needs_confirmation"
    settings.store().set({"behavior.confirm_all": False})
    check(pm.failures.get("com.test.flaky") == 9 and "com.test.flaky" in pm.active, "refusals (bad args, confirmation needed) don't count")
    await call_tool(pm, "flaky_go", {"fail": True})
    await asyncio.sleep(0.05)
    rec = pm.reg.get("com.test.flaky")
    check("com.test.flaky" not in pm.active and rec["enabled"] is False and rec["auto_disabled"]["count"] == 10
          and "连续失败 10 次" in rec["auto_disabled"]["reason"], "the 10th failure: auto-disabled, enabled false, reason recorded")
    check("flaky_go" not in reg_names() and not any(k.startswith("com.test.flaky/") for k in (pm.scheduler.entries if pm.scheduler else {})),
          "its tools are gone and its automation unscheduled")
    p = pm.get("com.test.flaky")
    check(p["auto_disabled"] and p["state"] == "disabled" and "auto-disabled" in pm.logs("com.test.flaky"), "plugins.get shows auto_disabled; the log says so")
    check(notices and notices[-1][0] == "com.test.flaky" and "停用" in notices[-1][1], "the user is told (best effort, through the notifier)")
    jr = journal_mod.journal().entries(kinds=("plugin",))
    check(any("已自动停用" in (x.get("text") or "") and x.get("plugin") == "com.test.flaky" for x in jr), "a journal line (kind plugin) records it")
    pm.enable("com.test.flaky")
    check("com.test.flaky" in pm.active and not pm.reg.get("com.test.flaky").get("auto_disabled") and not pm.failures.get("com.test.flaky"),
          "re-enabling clears auto_disabled and the count")
    check((await call_tool(pm, "flaky_go", {}))["result"] == "fine", "…and it works again")

    # automation runs that fail count as well
    clock = {"t": time.time()}
    s = sched.Scheduler(pm, TMP / "plugins" / "auto-ad.json", now=lambda: clock["t"])
    async def senses():
        return {"silent": False, "speak": True}
    s.senses = senses
    s.start(run_loop=False)
    for i in range(12):
        e = s.entries.get("com.test.flaky/bad")
        if e is None:
            break
        clock["t"] = (e.next or clock["t"]) + 1
        await s.tick()
        await asyncio.sleep(0)
    await asyncio.sleep(0.05)
    check("com.test.flaky" not in pm.active and pm.reg.get("com.test.flaky")["auto_disabled"], "failing automation runs: auto-disabled again after 10")
    await s.stop()
    pm.uninstall("com.test.flaky", purge_data=True)

    # event handlers that fail count; a successful event resets
    pid = "com.test.tpc"
    pm.failures.pop(pid, None)
    for i in range(9):
        pm.emit_event("task.finished", {"text": f"fail {i}"})
    check(await wait_until(lambda: pm.failures.get(pid) == 9, 10), "failing event handlers are counted")
    pm.emit_event("task.finished", {"text": "ok"})
    check(await wait_until(lambda: not pm.failures.get(pid), 5), "a handled event resets the count")
    for i in range(10):
        pm.emit_event("task.finished", {"text": f"fail {i}"})
    check(await wait_until(lambda: pid not in pm.active and bool((pm.reg.get(pid) or {}).get("auto_disabled")), 10),
          "10 failing events in a row: the code plugin is auto-disabled")
    check(await wait_until(lambda: not host_alive(pm, pid), 5), "…and its plugin-host stopped")
    pm.uninstall(pid, purge_data=True)

    # built-ins are never switched off behind the user's back
    for _ in range(10):
        await call_tool(pm, "btest_flaky", {"fail": True})
    await asyncio.sleep(0.05)
    check("com.genie.btest" in pm.active and any("没有自动停用" in n for n in pm.notes.get("com.genie.btest", [])),
          "a built-in plugin failing 10 times stays on, with a note on its page")
    pm.notifier = None
    pm._notify("com.genie.btest", "x")   # the default notifier without a hub bridge: nothing, no crash
    await asyncio.sleep(0.05)
    check(True, "the default notice without an app / hub does nothing and doesn't crash")


# ---------------------------------------------------------------------------------------------------- example code plugin

async def example_checks(pm, rpc) -> None:
    import subprocess
    from genie_core.plugins import schedule as sched
    section("example code plugin com.example.pulse: tool + task.finished handler + daily automation + setting")
    ex = ROOT / "plugins" / "com.example.pulse"
    r = subprocess.run([sys.executable, "-m", "genie_core", "plugin", "validate", str(ex)], cwd=ROOT / "core", capture_output=True, text=True,
                       env={**os.environ, "HOME": str(TMP)})
    check(r.returncode == 0 and "com.example.pulse" in r.stdout, "`genie plugin validate plugins/com.example.pulse` passes")
    every = [d for d in sorted((ROOT / "plugins").iterdir()) if (d / mf.MANIFEST).is_file()]
    bad = []
    for d in every:
        try:
            mf.validate_dir(d, taken=mf.Taken(), source="builtin", strict_time=True)
        except mf.ManifestError as e:
            bad.append(f"{d.name}: {e}")
    check(len(every) >= 4 and not bad, f"every built-in plugin in plugins/ validates ({', '.join(d.name for d in every)})")
    pm.builtin_root = ROOT / "plugins"
    pm.load()
    p = pm.get("com.example.pulse")
    check(p["source"] == "builtin" and not p["enabled"] and not p["default_enabled"], "built-in, off by default (an example)")
    check(pm.get("com.example.weather")["source"] == "builtin", "the weather example is still there")
    notes: list[tuple[str, str]] = []

    async def fake_notify(peer, text, level, title):
        notes.append((peer.pid, text))
        return "recorded"
    pm.runtime.get_caps().notifier = fake_notify
    pm.enable("com.example.pulse")
    check(pm.state["com.example.pulse"]["state"] == "enabled" and "pulse_stats" in reg_names(), "enabled: pulse_stats is a brain tool")
    st = await call_tool(pm, "pulse_stats", {})
    check(st["done"] == 0 and st["failed"] == 0, "no tasks yet: 0 / 0")
    for status in ("done", "done", "failed"):
        pm.emit_event("task.finished", {"task_id": "t", "status": status, "say": f"任务 {status}", "origin": "typed"})
    def stored() -> dict:
        try:
            return json.loads((pm.reg.data_dir("com.example.pulse") / "storage.json").read_text())
        except (OSError, ValueError):
            return {}
    check(await wait_until(lambda: sum((v or {}).get("failed", 0) for v in (stored().get("days") or {}).values()) == 1, 8),
          "task.finished events are counted by its handler (ctx.storage)")
    st = await call_tool(pm, "pulse_stats", {"days": 3})
    check(st["done"] == 2 and st["failed"] == 1 and st["last"]["say"] == "任务 failed" and len(st["days"]) == 3, "pulse_stats answers the counts")
    st = await call_tool(pm, "pulse_stats", {"show": True})
    check(st.get("card_id") and any(m == "ui.card" and str((kw.get("card") or {}).get("origin") or "").startswith("plugin:com.example.pulse")
                                    for m, kw in pm.bridge.calls), "show=true puts a card on the desktop (origin plugin:com.example.pulse)")
    clock = {"t": time.time()}
    s = sched.Scheduler(pm, TMP / "plugins" / "auto-pulse.json", now=lambda: clock["t"])

    async def senses():
        return {"silent": False, "speak": True}
    s.senses = senses
    s.start(run_loop=False)
    e = s.entries.get("com.example.pulse/daily")
    check(e is not None and e.next is not None and time.localtime(e.next).tm_hour == 18, "the daily automation is scheduled at 18:00 (its setting)")
    clock["t"] = e.next + 1
    out = await s.tick()
    check(out and out[0][1] == "ran", "the automation fires the schedule event")
    check(await wait_until(lambda: "last_summary" in stored(), 5) and not notes,
          "its handler writes the summary; announce is off, so nothing is said")
    pm.settings_set("com.example.pulse", {"announce": True, "summary_at": "07:15"})
    s.refresh()
    e = s.entries.get("com.example.pulse/daily")
    check(time.localtime(e.next).tm_hour == 7 and time.localtime(e.next).tm_min == 15, "changing summary_at reschedules it")
    clock["t"] = e.next + 1
    await s.tick()
    check(await wait_until(lambda: bool(notes), 5) and "今天做完了 2 个任务" in notes[-1][1], "announce on: the summary goes through ctx.notify")
    await s.stop()
    pm.disable("com.example.pulse")
    check("pulse_stats" not in reg_names() and await wait_until(lambda: not host_alive(pm, "com.example.pulse"), 5),
          "disabled again: tool gone, process stopped")


# ---------------------------------------------------------------------------------------------------- docs/11 §10 map

V10 = {   # docs/11 §10 item → (test file, a section / check it contains)
    1: [("plugins_manifest_test.py", "def "), ("plugins_e2e.py", "1 · 清单校验")],
    2: [("plugins_e2e.py", "2 · 安装审批")],
    3: [("plugins_e2e.py", "3 · 声明式工具")],
    4: [("plugins_e2e.py", "4 · 前台命令与提示词")],
    5: [("plugins_p1_e2e.py", "P1-1 · 卡片模板与槽位"), ("plugins_p1_e2e.py", "P1-2 · 卡片整套（预设）")],
    6: [("plugins_p1_e2e.py", "P1-4 · 主题")],
    7: [("plugins_e2e.py", "更新需要重新批准"), ("plugins_p1_e2e.py", "P1-6 · 更新 .next、diff、迁移与回滚"), ("plugins_p2_e2e.py", "P2-1 · 更新时的 migrate 钩子")],
    8: [("plugins_e2e.py", "8 · 停用 / 卸载"), ("plugins_p1_e2e.py", "P1-3 · 插件服务")],
    9: [("plugins_p2_e2e.py", "P2-2 · ctx.cards（只能动自己的卡片）"), ("plugins_p2_e2e.py", "P2-2 · ctx.net（主机白名单）"),
        ("plugins_p2_e2e.py", "P2-2 · ctx.secrets"), ("plugins_e2e.py", "9 · 坏插件不拖垮核心"), ("plugins_p25_e2e.py", "safe mode:")],
    10: [("plugins_e2e.py", "10 · 内置示例插件全链路"), ("plugins_p25_e2e.py", "example code plugin")],
}


def map_checks() -> None:
    section("docs/11 §10: every acceptance item maps to tests that exist")
    tests = ROOT / "core" / "tests"
    doc = (ROOT / "docs" / "11-Plugins.md").read_text()
    for item, refs in V10.items():
        missing = [f"{f}: {needle}" for f, needle in refs if needle not in (tests / f).read_text()]
        check(not missing, f"§10 item {item} → " + ", ".join(sorted({f for f, _ in refs})) + (f" (missing {missing})" if missing else ""))
    check("§10 验收对照" in doc or "验收对照" in doc, "docs/11 has the §10 verification table")


async def main() -> None:
    settings.use_dir(TMP, ROOT)
    toolbox.use_dir(TMP / "tools")
    skills.use_dir(TMP / "skills", None)
    journal_mod.use_path(TMP / "journal.json")
    pm = plugins_mod.use_dir(TMP / "plugins")
    reg = build_registry()
    pm.registry_get = reg.get
    bridge = FakeBridge()
    pm.bridge = bridge
    pm.runtime.limits = Limits(idle=60, backoff=(0.05, 0.1, 0.2), crash_window=120, crash_limit=5, ready=10,
                               lifecycle=3, event=5, stop_grace=2)
    rpc = make_rpc(pm, bridge)
    pm.ensure_loaded()
    try:
        await dev_checks(pm, rpc)
        await pack_checks(pm)
        await export_checks(pm, rpc)
        await safe_checks(pm, rpc)
        await autodisable_checks(pm, rpc)
        await example_checks(pm, rpc)
        map_checks()
    finally:
        await pm.runtime.stop_all()
    print(f"\nall {ok} checks passed ({TMP})")


if __name__ == "__main__":
    asyncio.run(main())
