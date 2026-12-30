"""Voice cloning, the info library (信息库) and settings Genie changes in conversation (docs/07), headless: a fake app
bridge, a temp support folder. Nothing appears on screen, nothing is recorded or spoken.

    core/.venv/bin/python core/tests/library_e2e.py
"""
from __future__ import annotations

import asyncio
import math
import struct
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core import config as config_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="genie-lib-"))
config_mod.SUPPORT = TMP   # settings.json, voices/, library/ all go here

from genie_core import library, settings, voices  # noqa: E402
from genie_core.o5 import quick  # noqa: E402
from genie_core.o5.client import O5Config  # noqa: E402
from genie_core.o5.front import O5Front  # noqa: E402
from genie_core.rpc import SettingsRPC  # noqa: E402
from genie_core.tasks import Task  # noqa: E402
from genie_core.tools import ToolContext, ToolError, ToolOutput, build_registry  # noqa: E402

voices.CUSTOM = TMP / "voices"
PASSED: list[str] = []


def ok(cond: bool, what: str) -> None:
    if not cond:
        raise AssertionError(what)
    PASSED.append(what)
    print("  ✓", what)


class FakeBridge:
    def __init__(self):
        self.fired: list[tuple[str, dict]] = []
        self.calls: list[tuple[str, dict]] = []
        self.connected = asyncio.Event()
        self.connected.set()
        self.ocr = "电子发票 北京滴滴出行 价税合计 ¥1,280.00"

    def on(self, *_):
        pass

    def fire(self, method: str, **p):
        self.fired.append((method, p))

    async def call(self, method: str, timeout=None, **p):
        self.calls.append((method, p))
        if method == "lib.extract":
            return {"text": self.ocr, "kind": "image", "width": 64, "height": 48}
        if method == "see.screenshot":
            return {"jpeg_b64": JPEG_B64, "rect": [0, 0, 100, 100], "pixels": [64, 48]}
        return {}


def write_wav(path: Path, segments: list[tuple[float, float]], rate: int = 24000) -> None:
    """segments: (seconds, amplitude 0…1) of a 220 Hz tone (amplitude 0 = silence)."""
    frames = bytearray()
    for secs, amp in segments:
        for k in range(int(secs * rate)):
            frames += struct.pack("<h", int(amp * 32767 * math.sin(2 * math.pi * 220 * k / rate)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(bytes(frames))


def make_jpeg() -> bytes:
    src, out = TMP / "dot.bmp", TMP / "dot.jpg"
    # a 64×48 24-bit BMP, converted by sips (the same tool the library uses)
    row = (b"\x80\x60\x40" * 64)
    data = row * 48
    head = b"BM" + struct.pack("<IHHI", 54 + len(data), 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, 64, 48, 1, 24, 0, len(data), 2835, 2835, 0, 0)
    src.write_bytes(head + data)
    subprocess.run(["sips", "-s", "format", "jpeg", str(src), "--out", str(out)], capture_output=True)
    return out.read_bytes()


import base64  # noqa: E402

JPEG = make_jpeg()
JPEG_B64 = base64.b64encode(JPEG).decode()


async def main() -> None:
    print("recording a voice: the clip is cleaned up")
    raw = TMP / "take.wav"
    write_wav(raw, [(1.5, 0), (6.0, 0.12), (2.0, 0)])
    v = voices.add(str(raw), "我的声音", recorded=True)
    secs = v["seconds"]
    ok(5.8 <= secs <= 6.9, f"silence before and after the voice is cut off ({secs} s of 9.5 s kept)")
    with wave.open(v["id"]) as w:
        ok(w.getframerate() == 16000 and w.getnchannels() == 1, "stored as 16 kHz mono like the presets")
        import array
        a = array.array("h"); a.frombytes(w.readframes(w.getnframes()))
    peak = max(abs(x) for x in a)
    ok(25000 < peak <= 32767, f"a quiet take is brought up to a full level (peak {peak})")
    hush = TMP / "hush.wav"
    write_wav(hush, [(6.0, 0.0005)])
    try:
        voices.add(str(hush), recorded=True)
        ok(False, "a silent take is refused")
    except voices.VoiceError as e:
        ok("没录到" in str(e), "a silent take is refused with a hint (" + str(e)[:18] + "…)")
    ok(voices.find("我自己的")[0]["name"] == "我的声音", "\"我自己的\" finds the recorded voice")
    ok(voices.label(v["id"]) == "我的声音" and voices.label("preset:zh-male-deep") == "低沉男声", "voices have names to say")

    print("the info library")
    lib = library.use_dir(TMP / "library")
    t1 = lib.add_text("示例科技园 B 座 12 层，前台找小王。", title="公司地址", tags="地址，常用")
    lib.add_text("访客网络 Example-Guest，密码在前台立牌上。", title="Wi-Fi 说明")
    ok(t1["id"] == "i1" and t1["tags"] == ["地址", "常用"], "a note gets an id and its tags")
    doc = TMP / "合同.txt"
    doc.write_text("房屋租赁合同 租期一年 月租金 6500 元", encoding="utf-8")
    f1 = lib.add_file(str(doc), tags=["合同"])
    ok(f1["kind"] == "file" and "月租金" in f1["text"], "a text file is read when it comes in")
    img = TMP / "发票.jpg"
    img.write_bytes(JPEG)
    i1 = lib.add_file(str(img))
    ok(i1["kind"] == "image" and lib.thumb(i1) is not None, "an image gets a thumbnail")
    br = FakeBridge()
    i1 = await library.extract(lib, i1, br)
    ok(br.calls[-1][0] == "lib.extract" and i1["width"] == 64 and "价税合计" in i1["text"], "the app reads the words in an image (OCR)")
    hits = lib.search("发票多少钱")
    ok(hits and hits[0]["id"] == i1["id"], "searching finds the image by the words inside it")
    ok("发票" in hits[0]["snippet"] or "价税" in hits[0]["snippet"], "with a snippet around the match")
    ok(lib.search("地址")[0]["id"] == "i1", "a title match ranks first")
    ok(lib.search("完全无关的东西") == [], "nothing related → nothing")
    lib.update("i1", tags=["地址"], note="寄快递用")
    ok(lib.get("i1")["note"] == "寄快递用", "notes and tags can be changed")
    try:
        lib.update(i1["id"], text="改正文")
        ok(False, "an image's text can't be edited")
    except library.LibraryError:
        ok(True, "an image's recognised text can't be overwritten by hand")
    stored = lib.path(i1)
    ok(lib.delete(i1["id"]) and not stored.exists() and lib.thumb(i1) is None, "deleting removes the copy and its thumbnail")
    ok(doc.exists(), "the user's own file is untouched")
    again = library.Library(TMP / "library")
    ok([x["id"] for x in again.list()] == [x["id"] for x in lib.list()], "the library survives a restart")

    print("the voice front: 查信息库 / 存信息库")
    r = quick.handle("查信息库：公司地址在哪")
    ok(r is not None and "示例科技园" in (r.facts or ""), "查信息库 answers from the library without the brain")
    r = quick.handle("存到信息库：明天下午三点和老王开会，带上合同")
    ok(r is not None and r.say == "存进信息库了。" and lib.list()[0]["source"] == "genie", "存到信息库 keeps the words (as Genie's)")
    ok(quick.handle("查记忆：我喜欢什么") is not None and quick.kind("查信息库：发票") == "recall", "memory commands still work beside it")
    settings.store().set({"library.enabled": False})
    ok("关着" in quick.handle("查信息库：地址").say, "switched off → it says so")
    settings.store().set({"library.enabled": True})

    print("brain tools")
    reg = build_registry()
    names = {d["name"] for d in reg.definitions()}
    ok({"voice_list", "voice_set", "rule_list", "rule_add", "rule_update", "rule_delete",
        "info_search", "info_get", "info_save", "info_update", "info_delete"} <= names, "all eleven tools are offered")

    class FakeRPC:
        def __init__(self):
            self.applied: list[dict] = []

        def apply_values(self, values, delay=5.0):
            self.applied.append(values)
            settings.store().set(values)
            return "front"

    class FakeConductor:
        settings_rpc = FakeRPC()

    br = FakeBridge()
    ctx = ToolContext(bridge=br, task=Task(id="t1", text=""), conductor=FakeConductor())

    async def run(name, **a):
        return await reg.get(name).handler(ctx, a)

    out = await run("voice_list")
    ok("低沉男声" in out and "我的声音" in out and "（正在用）" in out, "voice_list shows presets, the user's own and the current one")
    out = await run("voice_set", voice="低沉男声")
    ok(settings.get("front.voice") == "preset:zh-male-deep" and "换成「低沉男声」" in out, "voice_set switches the voice")
    try:
        await run("voice_set", voice="男声")
        ok(False, "an ambiguous name asks back")
    except ToolError as e:
        ok(e.code == "ambiguous" and "少年男声" in e.message, "an ambiguous name (男声) lists the choices instead of guessing")
    out = await run("voice_set", voice="低沉男声")
    ok("就是" in out and len(FakeConductor.settings_rpc.applied) == 1, "asking for the voice already in use changes nothing")

    settings.store().set({"behavior.rules": ["不要用表情符号"]})
    out = await run("rule_add", text="写给别人的消息先给我看一眼")
    ok(settings.get("behavior.rules") == ["不要用表情符号", "写给别人的消息先给我看一眼"] and "第 2 条" in out, "rule_add adds a 约定")
    ok("已经有" in await run("rule_add", text="不要用表情符号"), "a duplicate is not added twice")
    out = await run("rule_update", match="消息先给我看", text="写给别人的消息发出前先给我看")
    ok(settings.get("behavior.rules")[1] == "写给别人的消息发出前先给我看", "rule_update finds a 约定 by what it says")
    out = await run("rule_update", n=1, text="不要用表情符号和颜文字")
    ok(settings.get("behavior.rules")[0] == "不要用表情符号和颜文字", "…or by its number")
    try:
        await run("rule_delete", match="天气预报")
        ok(False, "deleting something that isn't there fails")
    except ToolError as e:
        ok(e.code == "not_found" and "1. " in e.message, "deleting a 约定 that isn't there lists the real ones")
    await run("rule_delete", n=2)
    ok(settings.get("behavior.rules") == ["不要用表情符号和颜文字"], "rule_delete removes it")
    ok("1. 不要用表情符号和颜文字" in await run("rule_list"), "rule_list numbers them")
    settings.store().set({"settings.self_manage": False})
    names = {d["name"] for d in reg.definitions()}
    ok("voice_set" not in names and "rule_add" not in names and "rule_list" in names, "switched off: Genie can still read them, not change them")
    settings.store().set({"settings.self_manage": True})

    out = await run("info_search", query="合同租金")
    ok("合同" in out and "[i3]" in out, "info_search finds the contract")
    out = await run("info_get", id="i3")
    ok(isinstance(out, ToolOutput) and "6500" in out.text and "文件：" in out.text, "info_get reads it in full, with the file path")
    out = await run("info_save", screenshot=True, title="屏幕上的发票")
    shot = lib.list()[0]
    ok(shot["kind"] == "image" and shot["source"] == "genie" and "价税合计" in shot["text"] and "识别出" in out,
       "info_save screenshot=true keeps a screenshot, already readable")
    got = await run("info_get", id=shot["id"])
    ok(len(got.images) == 1, "info_get hands an image to the brain to look at")
    out = await run("info_save", text="车牌号 京A·12345", title="车牌")
    ok(lib.search("车牌")[0]["title"] == "车牌", "info_save text keeps a note")
    await run("info_update", id=shot["id"], tags=["报销"])
    ok(lib.get(shot["id"])["tags"] == ["报销"], "info_update tags it")
    await run("info_delete", id=shot["id"])
    ok(lib.get(shot["id"]) is None, "info_delete removes it")

    print("settings RPC: what the settings page and the tools share")
    rpc = SettingsRPC(br, config_mod.load())
    rev = rpc.settings_rev

    class FakeFront:
        state, detail, model, voice_check = "live", "", "o5", "ok"

        def __init__(self):
            self.calls = []

        def reconfigure(self, restart=True, delay=0.0):
            self.calls.append((restart, delay))

        def request_restart(self, delay=0.0):
            pass

    rpc.front = FakeFront()
    settings.store().set({"front.enabled": True})
    effect = rpc.apply_values({"front.voice": "preset:zh-female-calm"})
    ok(effect == "front" and rpc.front.calls[-1] == (True, 5.0), "a voice change from a tool reconnects after 5 s (time to say 好了)")
    ok(rpc.settings_rev == rev + 1, "and tells the settings page to reload")
    st = rpc.status()
    ok(st["library"]["count"] == lib.count and "settings_rev" in st, "status carries the library and the settings revision")
    r = await rpc.dispatch("library.add", {"path": str(img)})
    ok(r["item"]["kind"] == "image" and r["item"]["thumb"] and "价税" in lib.get(r["item"]["id"])["text"],
       "library.add (settings page) copies a file in and reads it before answering")
    t = await rpc.dispatch("library.thumb", {"id": r["item"]["id"]})
    ok(t["data"] and t["mime"] == "image/jpeg", "library.thumb serves the preview")
    s = await rpc.dispatch("library.search", {"query": "地址"})
    ok(s["items"][0]["title"] == "公司地址", "library.search for the page's search box")

    print("a new voice says hello in itself")
    settings.store().set({"front.voice": "", "front.url": "wss://example.invalid/v1/realtime", "front.api_key": "k"})
    bridge = FakeBridge()
    f = O5Front(O5Config.from_settings(), bridge)
    f.request_restart = lambda delay=0.0: None
    settings.store().set({"front.voice": v["id"]})
    f.reconfigure(restart=True)
    ok(f._greet == "我的声音", "switching voices queues a greeting")

    class Client:
        voice_check = "ok"
        events: list = []

        async def send_event(self, c):
            self.events.append(c)

    c = Client()
    f.client = c
    await f._greet_voice(c, "我的声音")
    ok(c.events == ["[结果] 声音换好了，现在用的是「我的声音」。"], "once live, Genie says it in the new voice")
    c.voice_check = "replaced"
    await f._greet_voice(c, "我的声音")
    ok("不接受自选音色" in c.events[-1], "if the endpoint swapped the voice, it says so honestly")

    print(f"\n{len(PASSED)} passed")


if __name__ == "__main__":
    asyncio.run(main())
