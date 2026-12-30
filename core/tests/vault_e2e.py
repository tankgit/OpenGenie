"""密钥库 (docs/07 · 信息库), headless: a fake app bridge stands in for the Keychain and Touch ID (the real ones are
exercised by the app; asking for a fingerprint is always the user's own act). Checks that values never land in the
library's files, that every read asks, that a "no" stops it, and that other paths can't reach secrets.

    core/.venv/bin/python core/tests/vault_e2e.py
"""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-vault-"))
config_mod.SUPPORT = TMP

from genie_core import library, settings  # noqa: E402
from genie_core.bridge import BridgeError  # noqa: E402
from genie_core.o5 import quick  # noqa: E402
from genie_core.rpc import SettingsRPC  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolContext, ToolError, build_registry  # noqa: E402

PASSED: list[str] = []
SECRET = "sk-proj-" + "0123456789abcdef" + "FAKE"


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


class FakeApp:
    """The app's vault.* methods: a dict for the Keychain, `answer` for the user at the Touch ID prompt."""
    def __init__(self):
        self.keychain: dict[str, str] = {}
        self.asked: list[str] = []
        self.answer = True
        self.clipboard = ""
        self.pasted = ""
        self.fired = []
        self.connected = asyncio.Event()
        self.connected.set()

    def fire(self, method, **p):
        self.fired.append((method, p))

    async def call(self, method, timeout=None, **p):
        if method == "vault.store":
            self.keychain[p["id"]] = p["value"]
            return {"ok": True}
        if method == "vault.delete":
            self.keychain.pop(p["id"], None)
            return {"ok": True}
        if method == "vault.method":
            return {"method": "Touch ID"}
        if method in ("vault.reveal", "vault.copy", "vault.paste"):
            self.asked.append(p["reason"])
            if p["id"] not in self.keychain:
                raise BridgeError("not_found", "密钥库里没有这一条")
            if not self.answer:
                raise BridgeError("denied", "用户没有通过验证")
            v = self.keychain[p["id"]]
            if method == "vault.copy":
                self.clipboard = v
                return {"ok": True, "seconds": 30}
            if method == "vault.paste":
                self.pasted = v
                return {"ok": True}
            return {"value": v}
        return {}


async def main() -> None:
    lib = library.use_dir(TMP / "library")
    app = FakeApp()
    reg = build_registry()
    ctx = ToolContext(bridge=app, task=Task(id="t1", text=""), conductor=None)
    run = lambda tool, **a: reg.get(tool).handler(ctx, a)   # noqa: E731

    print("saving")
    ok({"vault_list", "vault_use", "vault_reveal", "vault_save"} <= {d["name"] for d in reg.definitions()}, "the brain has the four vault tools")
    out = await run("vault_save", name="OpenAI API Key", value=SECRET, account="工作账号", note="给 Cursor 用")
    ok("存好了" in out and SECRET not in out, "vault_save stores it and doesn't echo the value")
    item = lib.list("secret")[0]
    ok(app.keychain[f"s_{item['id']}"] == SECRET, "the value went to the Keychain")
    on_disk = "".join(p.read_text(errors="ignore") for p in TMP.rglob("*") if p.is_file())
    ok(SECRET not in on_disk, "and appears in none of genie-core's files")
    ok(item["hint"] == f"sk-…（{len(SECRET)} 位）" and item["account"] == "工作账号", "the library keeps only its name, account and a shape hint")

    print("listing never unlocks")
    asked = len(app.asked)
    lst = await run("vault_list")
    ok("OpenAI API Key" in lst and SECRET not in lst and len(app.asked) == asked, "vault_list shows names only, without asking")

    print("using it: every time asks; the value bypasses the model")
    out = await run("vault_use", name="openai", how="paste", why="填到 Cursor 的 API Key 设置里")
    ok(app.pasted == SECRET and SECRET not in out, "paste puts it where the cursor is; the tool result doesn't contain it")
    ok(app.asked[-1] == "Genie 想用「OpenAI API Key」：填到 Cursor 的 API Key 设置里", "the Touch ID prompt says who wants it and what for")
    await run("vault_use", name="OpenAI API Key", how="copy", why="粘到终端里")
    ok(app.clipboard == SECRET and len(app.asked) == asked + 2, "copy asks again (nothing is remembered between uses)")
    out = await run("vault_reveal", name="OpenAI API Key", why="写进 .env 文件")
    ok(SECRET in out and "不要" in out and len(app.asked) == asked + 3, "reveal hands the value to this one step, with a warning, after asking")
    ok(lib.get(item["id"])["used"] > 0, "the list shows when it was last used")

    print("a no is a no")
    app.answer = False
    try:
        await run("vault_use", name="OpenAI API Key", how="paste", why="随便试试")
        ok(False, "a declined prompt stops it")
    except ToolError as e:
        ok(e.code == "denied" and "不要再试" in e.message, "a declined fingerprint stops it, and the brain is told not to retry")
    app.answer = True
    try:
        await run("vault_use", name="不存在的东西", how="copy", why="x")
        ok(False, "unknown names are refused")
    except ToolError as e:
        ok(e.code == "not_found" and "OpenAI API Key" in e.message, "an unknown name lists what's there (names only)")

    print("other paths can't reach secrets")
    s = await reg.get("info_search").handler(ctx, {"query": "OpenAI"})
    ok("OpenAI" not in s, "info_search doesn't list secrets")
    try:
        await reg.get("info_get").handler(ctx, {"id": item["id"]})
        ok(False, "info_get refuses")
    except ToolError as e:
        ok(e.code == "locked", "info_get refuses a secret (points to vault_use)")
    for t in ("info_update", "info_delete"):
        try:
            await reg.get(t).handler(ctx, {"id": item["id"], "title": "x"})
            ok(False, f"{t} refuses")
        except ToolError as e:
            ok(e.code == "locked", f"{t} can't change or delete a secret")
    r = quick.handle("查信息库：OpenAI key")
    ok(r is None or "OpenAI API Key" not in (r.facts or "") + (r.say or ""), "the voice front's 查信息库 never lists secrets")
    settings.store().set({"vault.enabled": False})
    ok(not ({"vault_list", "vault_use", "vault_reveal", "vault_save"} & {d["name"] for d in reg.definitions()}), "switched off: the brain can't see the vault at all")
    settings.store().set({"vault.enabled": True})

    print("the settings page")
    rpc = SettingsRPC(app, config_mod.load())
    r = await rpc.dispatch("vault.add", {"name": "公司 VPN", "value": "hunter2-hunter2", "account": "demo-user"})
    vpn = r["item"]
    ok(app.keychain[f"s_{vpn['id']}"] == "hunter2-hunter2" and "value" not in json.dumps(r), "vault.add stores the value; the reply has no value")
    try:
        await rpc.dispatch("vault.add", {"name": "公司 VPN", "value": "x"})
        ok(False, "duplicate names are refused")
    except Exception as e:  # noqa: BLE001
        ok("已经有" in str(getattr(e, "message", e)), "two secrets can't share a name")
    await rpc.dispatch("vault.set", {"id": vpn["id"], "value": "new-password-9"})
    ok(app.keychain[f"s_{vpn['id']}"] == "new-password-9" and lib.get(vpn["id"])["hint"] == "new-…（14 位）", "vault.set replaces the value and its hint")
    lst = await rpc.dispatch("library.list", {})
    ok(all("hunter2" not in json.dumps(i) and "new-password" not in json.dumps(i) for i in lst["items"]), "library.list never carries a value")
    await rpc.dispatch("vault.delete", {"id": vpn["id"]})
    ok(f"s_{vpn['id']}" not in app.keychain and lib.get(vpn["id"]) is None, "vault.delete removes it from the Keychain and the library")
    info = await rpc.dispatch("vault.info", {})
    ok(info["method"] == "Touch ID", "vault.info tells the page how the Mac will ask")
    print(f"\n{len(PASSED)} passed")


if __name__ == "__main__":
    asyncio.run(main())
