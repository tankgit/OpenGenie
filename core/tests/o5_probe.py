"""Probe the O5 realtime endpoint with Genie's real recipe (lockstep, synthetic speech, one frame per unit).

    core/.venv/bin/python core/tests/o5_probe.py [frame.jpg]

Checks: session opens with the expected model and input mode, `delegate_task` is rendered into the prefill,
the model answers a greeting, calls delegate_task for a desktop action, and voices the tool result.
Writes the model's speech to /tmp/o5-probe.wav.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.config import REPO, _load_dotenv  # noqa: E402
from genie_core.o5 import DELEGATE_TOOL, O5Client, O5Config, parse_tool_call, task_prompt  # noqa: E402

SR = 16000


def speech(text: str, voice: str = "Tingting") -> bytes:
    """macOS TTS → 16 kHz mono float32 little-endian PCM."""
    with tempfile.TemporaryDirectory() as d:
        aiff, wav = Path(d) / "a.aiff", Path(d) / "a.wav"
        subprocess.run(["say", "-v", voice, "-o", str(aiff), text], check=True)
        subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEF32@16000", "-c", "1", str(aiff), str(wav)], check=True)
        b = wav.read_bytes()
    o = 12
    while o + 8 <= len(b):   # walk RIFF chunks (afconvert writes FLLR/fmt/… before data)
        cid, size = b[o:o + 4], struct.unpack("<I", b[o + 4:o + 8])[0]
        if cid == b"data":
            return b[o + 8:o + 8 + size]
        o += 8 + size + (size & 1)
    raise ValueError("no data chunk")


def units(pcm: bytes) -> list[bytes]:
    step = SR * 4
    out = [pcm[i:i + step] for i in range(0, len(pcm), step)]
    if out and len(out[-1]) < step:
        out[-1] = out[-1] + b"\x00" * (step - len(out[-1]))
    return out


SILENCE = b"\x00" * (SR * 4)


def write_wav(path: str, pcm_f32: bytes, rate: int) -> None:
    hdr = b"RIFF" + struct.pack("<I", 36 + len(pcm_f32)) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 3, 1, rate, rate * 4, 4, 32)
    Path(path).write_bytes(hdr + b"data" + struct.pack("<I", len(pcm_f32)) + pcm_f32)


async def main() -> int:
    env = {**_load_dotenv(REPO / ".env"), **os.environ}
    cfg = O5Config.from_env(env)
    if cfg is None:
        print("set O5_REALTIME_URL and O5_API_KEY in .env")
        return 1
    frame_path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    frame = base64.b64encode(frame_path.read_bytes()).decode() if frame_path else None
    if frame is None:
        cfg.mode = "audio"
    print(f"endpoint {cfg.url.split('/e/')[-1]} mode={cfg.mode} voice={cfg.voice.name if cfg.voice else None}")

    plan = [SILENCE] * 2 + units(speech(os.environ.get("PROBE_Q1", "Genie，你好，你是谁？"))) + [SILENCE] * 6 \
        + units(speech(os.environ.get("PROBE_Q2", "帮我把这个窗口放到左半屏。"))) + [SILENCE] * 10
    c = O5Client(cfg)
    t0 = time.time()
    variant = os.environ.get("PROBE_TASK", "genie")
    task = {"minimal": "You are a helpful voice assistant. Respond briefly in the language used by the user.",
            "genie": task_prompt(),
            "genie_nohead": (REPO / "prompts/o5_task.md").read_text(encoding="utf-8"),
            "lite": (REPO / "prompts/o5_task_lite.md").read_text(encoding="utf-8")}[variant]
    cfg.layout = os.environ.get("O5_LAYOUT", cfg.layout)
    print(f"variant layout={cfg.layout} task={variant}")
    created = await c.open(task, [DELEGATE_TOOL])
    render = c.prefill_render
    print(f"created in {time.time() - t0:.1f}s model={(created.get('model') or {}).get('profile_id')} "
          f"input_mode={(created.get('session_config') or {}).get('input_mode')} "
          f"tools_block={'<tools>' in render} delegate_rendered={'delegate_task' in render}")

    spoken: list[tuple[int, str]] = []
    audio = bytearray()
    tools: list[dict] = []
    ok_tool_result_spoken = False
    after_tool = False
    events = c.events()
    for k, pcm in enumerate(plan):
        await c.send_unit(pcm, frame)
        while True:
            e = await asyncio.wait_for(events.__anext__(), 30)
            t = e.get("type")
            if os.environ.get("PROBE_DEBUG") and t not in ("response.spoken.delta", "response.unit.committed") and not (t == "response.spoken.end" and e.get("reason") == "listen"):
                print("    ev", json.dumps({kk: vv for kk, vv in e.items() if kk != "_audio"}, ensure_ascii=False)[:260])
            if t == "response.spoken.delta":
                text = "".join(s.get("text", "") for s in e.get("steps") or [] if s.get("kind") == "text")
                if text:
                    spoken.append((e.get("unit_index", k), text))
                    if after_tool:
                        ok_tool_result_spoken = True
                if "_audio" in e:
                    audio += e["_audio"]
            elif t == "response.spoken.end":
                print(f"  u{e.get('unit_index')}: turn end ({e.get('reason')}) → {e.get('full_text', '')!r}")
            elif t == "response.tool_call.done":
                name, args = parse_tool_call(e)
                tools.append({"unit": e.get("unit_index"), "name": name, "args": args, "error": e.get("error")})
                print(f"  u{e.get('unit_index')}: TOOL {name}({json.dumps(args, ensure_ascii=False)}) error={e.get('error')}")
                if not e.get("error"):
                    await c.send_tool_result(e["tool_call_id"], json.dumps({"status": "done", "say": "窗口已经放到左半屏了"}, ensure_ascii=False))
                    after_tool = True
            elif t in ("session.closed", "error"):
                print("  closed:", json.dumps(e, ensure_ascii=False)[:300])
                return 1
            elif t == "response.unit.committed":
                break
    await c.close()
    write_wav("/tmp/o5-probe.wav", bytes(audio), 24000)
    said = "".join(t for _, t in spoken)
    print(f"\nspoken ({len(audio) / 4 / 24000:.1f}s audio → /tmp/o5-probe.wav): {said}")
    print("tool calls:", tools)
    passed = bool(said) and any(t["name"] == "delegate_task" for t in tools)
    print("PASS" if passed else "CHECK", "| voiced tool result:", ok_tool_result_spoken)
    return 0 if passed else 2


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
