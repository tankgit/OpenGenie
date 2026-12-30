"""Microphone/speaker-free voice replay: real configured O5/ASR, instrumented bridge, no App."""

import asyncio
import base64
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import AsyncExitStack
from functools import partial
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core.conductor import Conductor
from genie_core.config import Config
from genie_core.o5.client import (
    front_tools,
    O5Client,
    O5Config,
    parse_tool_call,
    task_prompt,
)
from genie_core.o5.front import O5Front, asr_from_settings, quick
from genie_core.skydive import FastLane
from genie_core.tasks import Result
from skydive_mvp_test import FakeBridge


class TestConductor(Conductor):
    def add_dialog(self, *args):
        pass

    async def _run(self, task):
        task.result = Result("failed", say="未命中快车道")
        task.status = "failed"


class Bridge(FakeBridge):
    def __init__(self):
        super().__init__()
        self.events = []
        self.start = time.monotonic()
        self.rev = 0
        self.adapter = None

    def mark(self, *a):
        self.events.append([round((time.monotonic() - self.start) * 1000, 1), *a])

    def fire(self, method, **p):
        if method in ("voice.play", "voice.text", "voice.flush", "ui.say"):
            self.mark(method, p.get("text", ""))

    async def call(self, method, **p):
        if method == "sys.status":
            return {**self.status, "hands": True, "locked": False}
        if method == "sys.senses":
            return {"speak": True}
        if method == "voice.play":
            duration = len(base64.b64decode(p["audio"])) / 96000
            self.mark(method, p.get("text", ""), duration)
            return {"duration": duration}
        if method == "see.screenshot":
            self.shots = [str(self.rev).encode()]
            self.shot_n = 0
        if method.startswith("act."):
            self.mark(method, p.get("dy", p.get("combo")))
            self.rev += 1
            if self.adapter:
                if method == "act.scroll":
                    return await self.adapter.call("scroll", dy=-p["dy"])
                if method == "act.key" and p.get("combo") == "cmd+t":
                    return await self.adapter.call("tab", tab="new")
                raise ValueError("not allowed in this probe")
            return {"ok": True, "verified": True}
        return await super().call(method, **p)


def audio(text):
    with tempfile.TemporaryDirectory() as td:
        a = Path(td) / "v.aiff"
        w = a.with_suffix(".wav")
        subprocess.run(["say", "-v", "Tingting", "-o", a, text], check=True)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEF32@16000", "-c", "1", a, w], check=True)
        data = w.read_bytes()
        return data[data.index(b"data") + 8 :]


def levels(pcm):
    return [
        10 * math.log10(max(1e-14, sum(x * x for x in struct.unpack("<800f", pcm[i : i + 3200])) / 800))
        for i in range(0, len(pcm), 3200)
    ]


async def run(text, stack):
    cfg = O5Config.from_settings()
    if cfg is None:
        raise SystemExit("O5 not configured")
    cfg.mode = "audio"
    cl = O5Client(cfg)
    prompt = task_prompt()
    b = Bridge()
    asr = asr_from_settings()
    if asr:
        stack.push_async_callback(asr.close)
    f = O5Front(cfg, b, asr)
    c = TestConductor(Config(), b, None, f)
    f.conductor = c
    # Production Skydive always owns the native AX lane. Keep that true even
    # without the optional local CDP fixture so Finder partials are exercised.
    c.skydive = FastLane(b, native=True, record_metrics=False)
    browser = server = None
    if os.environ.get("SKYDIVE_CDP") == "1":
        from skydive_browser_live import Browser, serve

        real_web = os.environ.get("SKYDIVE_REAL_WEB", "").strip().lower() in ("1", "true", "yes", "on")
        if real_web:
            url = os.environ.get("SKYDIVE_REAL_URL") or "https://www.google.com/"
        else:
            if os.environ.get("SKYDIVE_READ_ZH") == "1":
                serve = partial(serve, page="<!doctype html><meta charset=utf-8><button>开始测试</button>".encode())
            server = await asyncio.start_server(serve, "127.0.0.1", 0)
            await stack.enter_async_context(server)
            url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"

        class Timed(Browser):
            async def call(self, action, **params):
                if not real_web and action == "open" and params.get("url") != url:
                    raise ValueError("loopback fixture only")
                b.mark("cdp", action, params.get("dy"))
                result = await super().call(action, **params)
                b.mark("effect", action, result.get("y", result.get("tab")))
                return result

        browser = Timed()
        stack.push_async_callback(browser.close)
        await browser.call("open", url=url)
        if hasattr(c.skydive, "browser"):
            c.skydive.browser = browser
            c.skydive.native = True
        else:
            b.adapter = browser  # baseline: identical CDP sink for act.scroll/cmd+t only
        b.events.clear()
    if asr:
        transcribe = asr.transcribe

        async def tr(pcm):
            t = time.monotonic()
            v = await transcribe(pcm)
            b.mark("asr", v, round(1000 * (time.monotonic() - t)))
            return v

        asr.transcribe = tr
    pcm = bytes(16000) + audio(text)
    pcm += bytes(-len(pcm) % 64000)
    db = levels(pcm)
    end = 50 * max(i + 1 for i, x in enumerate(db) if x > -38)
    result = {
        "partial": hasattr(f, "_on_transcript"),
        "cdp": browser is not None,
        "input": text,
        "speech_end_ms": end,
        "prompt": "快速通道已开启" in prompt,
        "events": b.events,
    }
    try:
        await cl.open(prompt, front_tools(), timeout=18)
        f.client = cl
        send_unit = cl.send_unit

        async def timed_send(pcm, frame):
            b.mark("unit_send", cl.sent)
            return await send_unit(pcm, frame)

        cl.send_unit = timed_send
        result.update(
            unit=cl.unit_sec,
            voice_check=cl.voice_check,
            render_len=len(cl.prefill_render),
            rendered="快速通道已开启" in cl.prefill_render,
            prompt_sent=True,
            prefill_reported=bool(cl.prefill_render),
        )

        async def read():
            async for e in cl.events():
                kind = e.get("type", "")
                if kind == "response.tool_call.done":
                    name, args = parse_tool_call(e)
                    b.mark("tool", name, args)
                    if name == "delegate_task":
                        b.mark("delegate", args.get("task"))
                elif kind == "response.tool_call.begin":
                    b.mark("tool_begin")
                elif kind == "response.spoken.delta":
                    b.mark("o5_spoke", "".join(s.get("text", "") for s in e.get("steps", [])))
                elif kind == "response.spoken.end":
                    b.mark("spoken_end", e.get("reason"), e.get("full_text"))
                elif kind == "response.unit.started":
                    b.mark("unit_start", e.get("unit_index"))
                elif kind == "response.unit.committed":
                    b.mark("commit", e.get("unit_index"))
                elif kind in ("session.closed", "error"):
                    b.mark(kind, e.get("reason"))
                    return
                await f._handle(cl, e)

        b.start = time.monotonic()
        reader = asyncio.create_task(read())
        pcm += bytes((10 if "读" in text else 6) * 64000)
        size = 16000 if hasattr(f, "_on_transcript") else 64000
        try:
            for i in range(0, len(pcm), size):
                await asyncio.sleep(max(0, b.start + (i + size) / 64000 - time.monotonic()))
                if reader.done():
                    break
                chunk = pcm[i : i + size]
                await f._on_unit(
                    {"audio": base64.b64encode(chunk).decode(), "levels": levels(chunk), "fragment": size == 16000}
                )
        finally:
            # Keep the default probe short. A drain window is useful when measuring
            # queued backend work after the final audio chunk has already arrived.
            try:
                drain = float(os.environ.get('SKYDIVE_LIVE_DRAIN_S') or 0)
            except ValueError:
                drain = 0
            if drain > 0:
                await asyncio.sleep(min(drain, 30))
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            if not reader.cancelled() and reader.exception():
                raise reader.exception()
    except Exception as e:
        result["error"] = type(e).__name__
    finally:
        if f._voice_turn:
            f._voice_turn.stop_chat()
        f.client = None
        if cl.ws:
            await cl.close()
    tool_times = [e[0] for e in b.events if len(e) > 1 and e[1] == "tool"]
    first_tool = tool_times[0] if tool_times else None
    spoken_before_tool = [e for e in b.events if len(e) > 1 and e[1] in ("voice.play", "voice.text")
                          and (first_tool is None or e[0] < first_tool)]
    result["voice_play_count"] = sum(len(e) > 1 and e[1] == "voice.play" for e in b.events)
    result["voice_text_count"] = sum(len(e) > 1 and e[1] == "voice.text" for e in b.events)
    result["spoken_before_first_tool"] = len(spoken_before_tool)
    result["first_tool_ms"] = first_tool
    action_events = [e for e in b.events if len(e) > 1 and (str(e[1]).startswith("act.") or e[1] == "cdp")]
    effect_events = [e for e in b.events if len(e) > 1 and e[1] == "effect"]
    result["first_action_ms"] = action_events[0][0] if action_events else None
    result["first_effect_ms"] = effect_events[0][0] if effect_events else None
    result["speech_end_to_first_action_ms"] = (
        round(action_events[0][0] - end, 1) if action_events else None
    )
    result["action_count"] = len(action_events)
    result["effect_count"] = len(effect_events)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    # Some private gateways accept the task prompt but omit system_prefill.render in
    # session.created. That is an observability gap, not a failed prompt upload.
    if "error" in result or not result.get("prompt_sent") or any(e[1] == "error" for e in b.events):
        raise SystemExit("Voice probe failed; inspect the event trace.")


async def main():
    if os.getenv("GENIE_SKYDIVE", "").lower() in ("", "0", "false", "off") or os.getenv("SKYDIVE_LIVE") != "1":
        raise SystemExit("Set GENIE_SKYDIVE=1 and SKYDIVE_LIVE=1 to use the configured O5/ASR endpoints.")
    for text in sys.argv[1:] or [
        "帮我把页面往下滚动一点",
        "向下滚动",
        "先帮我把页面往下滚动一点，然后往上滚一点，再打开一个新标签页",
    ]:
        # The model can emit arbitrary tool names/arguments. Never invoke a real
        # memory, custom tool, or desktop in a controlled voice replay.
        with (
            patch.object(quick, "handle", return_value=None),
            patch.object(quick, "handle_tool", return_value=None),
        ):
            async with AsyncExitStack() as stack:
                await run(text, stack)


if __name__ == "__main__":
    asyncio.run(main())
