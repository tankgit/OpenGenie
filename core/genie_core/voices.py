"""Genie's speaking voice (docs/07): the O5 front copies the timbre of a short reference clip (`front.voice`).

`front.voice` is "" (the default reference voice), "preset:<id>" (one of the clips in assets/voices, so it keeps working
when the app moves), "plugin:<plugin id>:<voice id>" (a clip an enabled plugin brings, docs/11 §4.2 — it disappears with
the plugin), or an absolute path to the user's own clip (imported into ~/Library/Application Support/OpenGenie/voices).
"""
from __future__ import annotations

import base64
import math
import re
import subprocess
import sys
import tempfile
import wave
from array import array
from pathlib import Path

from .config import REPO, SUPPORT

ASSETS = REPO / "assets/voices"
CUSTOM = SUPPORT / "voices"
DEFAULT_FILE = "zh-female-calm.wav"

# id, file, name, description, language
PRESETS = [
    ("default", DEFAULT_FILE, "默认", "温柔女声", "zh"),
    ("zh-female-calm", "zh-female-calm.wav", "温柔女声", "平稳、柔和", "zh"),
    ("zh-female-bright", "zh-female-bright.wav", "明亮女声", "清亮、有精神", "zh"),
    ("zh-male-young", "zh-male-young.wav", "少年男声", "清爽、年轻", "zh"),
    ("zh-male-deep", "zh-male-deep.wav", "低沉男声", "沉稳、有磁性", "zh"),
]


class VoiceError(ValueError):
    """User-facing problem (Chinese message)."""


def _preset_file(name: str) -> Path | None:
    p = ASSETS / name
    return p if p.is_file() else None


PLUGIN_RX = re.compile(r"^plugin:[a-z0-9][a-z0-9.-]{1,62}[a-z0-9]:[a-z0-9_-]{1,32}$")


def plugin_voices() -> list[dict]:
    """Voices of the enabled plugins that were registered (converted) fine: {id, name, desc, lang, path, plugin,
    plugin_name, license, source}. Empty when plugins aren't in play in this process."""
    try:
        from .plugins import manager as plugins_mod
        pm = plugins_mod.peek()
        return pm.voices() if pm is not None else []
    except Exception:  # noqa: BLE001 — a broken plugin never breaks the voice list
        return []


def _plugin_voice(value: str) -> dict | None:
    return next((v for v in plugin_voices() if v["id"] == value), None)


def resolve(value: str | None) -> Path | None:
    """The clip a `front.voice` value points at (None when it can't be found)."""
    v = (value or "").strip()
    if v.startswith("plugin:"):
        hit = _plugin_voice(v)
        return Path(hit["path"]) if hit and Path(hit["path"]).is_file() else None
    if not v or v == "preset:default":
        return _preset_file(DEFAULT_FILE)
    if v.startswith("preset:"):
        pid = v[7:]
        hit = next((p for p in PRESETS if p[0] == pid), None)
        return _preset_file(hit[1]) if hit else None
    p = Path(v).expanduser()
    return p if p.is_file() else None


def _seconds(p: Path) -> float:
    try:
        with wave.open(str(p)) as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, OSError, EOFError):
        return 0.0


def list_voices(current: str) -> dict:
    out = []
    for pid, f, name, desc, lang in PRESETS:
        p = _preset_file(f)
        if p and not (f == DEFAULT_FILE and pid != "default" and current != f"preset:{pid}"):
            out.append({"id": f"preset:{pid}" if pid != "default" else "", "name": name, "desc": desc, "lang": lang,
                        "kind": "preset", "seconds": round(_seconds(p), 1)})
    for v in plugin_voices():
        out.append({"id": v["id"], "name": v["name"], "desc": v["desc"] or f"来自插件「{v['plugin_name']}」", "lang": v["lang"],
                    "kind": "plugin", "plugin": v["plugin"], "plugin_name": v["plugin_name"], "license": v["license"],
                    "source": v["source"], "seconds": round(_seconds(Path(v["path"])), 1)})
    if CUSTOM.is_dir():
        for p in sorted(CUSTOM.glob("*.wav"), key=lambda x: -x.stat().st_mtime):
            out.append({"id": str(p), "name": p.stem, "desc": "你自己的声音", "lang": "", "kind": "custom", "seconds": round(_seconds(p), 1)})
    cur = (current or "").strip()
    if cur == "preset:default":
        cur = ""
    if cur.startswith("plugin:") and not any(v["id"] == cur for v in out):   # its plugin is off: speaks with the default
        out.append({"id": cur, "name": cur.split(":")[-1], "desc": "插件已停用", "lang": "", "kind": "plugin", "seconds": 0,
                    "missing": True})
    elif cur and not any(v["id"] == cur for v in out):   # a clip chosen by path from elsewhere
        p = Path(cur)
        out.append({"id": cur, "name": p.stem, "desc": "自选音频", "lang": "", "kind": "custom", "seconds": round(_seconds(p), 1) if p.is_file() else 0,
                    "missing": not p.is_file()})
    return {"voices": out, "current": cur}


def sample(value: str) -> dict:
    p = resolve(value)
    if p is None:
        raise VoiceError("找不到这段音色音频")
    data = p.read_bytes()
    if len(data) > 4_000_000:
        raise VoiceError("音频太大了")
    return {"data": base64.b64encode(data).decode(), "mime": "audio/wav", "seconds": round(_seconds(p), 1)}


def add(path: str, name: str | None = None, recorded: bool = False) -> dict:
    """Import the user's clip (a file they picked, or one just recorded in settings): converted to 16 kHz mono 16-bit
    WAV (what the presets use), silence trimmed off both ends, level evened out, 3–20 s of voice (longer keeps 15 s)."""
    src = Path(path or "").expanduser()
    if not src.is_file():
        raise VoiceError("找不到这个文件")
    stem = re.sub(r"[^\w一-鿿-]+", "-", (name or ("我的声音" if recorded else src.stem))).strip("-")[:40] or "我的声音"
    CUSTOM.mkdir(parents=True, exist_ok=True)
    dst = CUSTOM / f"{stem}.wav"
    k = 2
    while dst.exists():
        dst = CUSTOM / f"{stem}-{k}.wav"
        k += 1
    prepare(src, dst, recorded=recorded)
    return {"id": str(dst), "name": dst.stem, "desc": "你自己的声音", "kind": "custom", "seconds": round(_seconds(dst), 1)}


def _is_16k_mono(p: Path) -> bool:
    try:
        with wave.open(str(p)) as w:
            return w.getframerate() == 16000 and w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getcomptype() == "NONE"
    except (wave.Error, OSError, EOFError):
        return False


def prepare(src: Path, dst: Path, recorded: bool = False) -> float:
    """A clip made ready for voice copying at `dst` (VoiceError, Chinese, if it can't be): 16 kHz mono 16-bit WAV
    (afconvert, skipped when it already is one), silence trimmed, level evened out, 3–20 s with ≥ 2.5 s of voice
    (longer keeps 15 s). Shared by 设置 › 声音 › 导入 and plugin voices (docs/11 §4.2). Returns its length."""
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d) / "v.wav"
        if _is_16k_mono(src):
            tmp.write_bytes(Path(src).read_bytes())
        else:
            try:
                r = subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", str(src), str(tmp)],
                                   capture_output=True, text=True, timeout=60)
                ok = r.returncode == 0 and tmp.is_file()
            except (OSError, subprocess.TimeoutExpired):
                ok = False
            if not ok:
                raise VoiceError("读不了这个音频，换一个 WAV / M4A / MP3 试试")
        voiced = tidy(tmp)
        if voiced < 2.5:
            raise VoiceError("几乎没录到说话声：靠近麦克风一点，用平常的音量再念一遍" if recorded
                             else f"这段音频里的人声太少（{voiced:.1f} 秒），要 5–15 秒的清晰人声")
        secs = _seconds(tmp)
        if secs < 3:
            raise VoiceError(f"太短了（{secs:.1f} 秒），要 5–15 秒的清晰人声")
        if secs > 20:   # keep the first 15 s
            with wave.open(str(tmp)) as w:
                frames = w.readframes(int(w.getframerate() * 15))
                params = w.getparams()
            with wave.open(str(tmp), "wb") as w:
                w.setparams(params)
                w.writeframes(frames)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(tmp.read_bytes())
    return _seconds(dst)


def tidy(path: Path) -> float:
    """Clean a 16-bit mono clip in place for voice copying: cut the silence before and after the voice (keeping 0.2 s
    around it) and bring its peak to about −1 dBFS (at most +18 dB, so a quiet room isn't blown up). Returns how many
    seconds of it are voice."""
    with wave.open(str(path)) as w:
        params, rate = w.getparams(), w.getframerate()
        a = array("h")
        a.frombytes(w.readframes(w.getnframes()))
    if sys.byteorder == "big":
        a.byteswap()
    if not a or params.sampwidth != 2 or params.nchannels != 1:
        return 0.0
    win = max(rate // 50, 1)   # 20 ms frames
    rms = [math.sqrt(sum(x * x for x in a[k:k + win]) / len(a[k:k + win])) for k in range(0, len(a), win)]
    floor = sorted(rms)[len(rms) // 5]
    thr = max(floor * 3, max(rms) * 0.06, 120.0)
    loud = [i for i, v in enumerate(rms) if v >= thr]
    if not loud:
        return 0.0
    pad = int(0.2 * rate / win)
    lo, hi = max(loud[0] - pad, 0) * win, min((loud[-1] + pad + 1) * win, len(a))
    a = a[lo:hi]
    peak = max(abs(x) for x in a) or 1
    gain = min(29200 / peak, 8.0)
    if abs(gain - 1) > 0.05:
        a = array("h", (max(-32768, min(32767, int(x * gain))) for x in a))
    if sys.byteorder == "big":
        a.byteswap()
    with wave.open(str(path), "wb") as w:
        w.setparams(params)
        w.writeframes(a.tobytes())
    return len(loud) * win / rate


def label(value: str | None) -> str:
    """The name a `front.voice` value is shown under."""
    v = (value or "").strip()
    if v in ("", "preset:default"):
        return "默认"
    if v.startswith("preset:"):
        hit = next((p for p in PRESETS if p[0] == v[7:]), None)
        return hit[2] if hit else v[7:]
    if v.startswith("plugin:"):
        hit = _plugin_voice(v)
        return hit["name"] if hit else v.split(":")[-1]
    return Path(v).stem


def find(query: str, current: str = "") -> tuple[dict | None, list[dict]]:
    """A voice by id or by what the user calls it ("低沉男声", "男声", "我自己的", "默认"): (the match, other candidates).
    No single match → (None, the candidates to choose from)."""
    vs = list_voices(current)["voices"]
    raw = (query or "").strip()
    for v in vs:
        if raw and v["id"].lower() in (raw.lower(), f"preset:{raw.lower()}"):
            return v, []
    k = lambda s: re.sub(r"[\s·・,，、]+", "", (s or "").lower())   # noqa: E731
    q = k(raw).removesuffix("的声音").removesuffix("声音").removesuffix("音色") or "默认"
    exact = [v for v in vs if k(v["name"]) == q]
    if exact:
        return exact[0], []
    if q in ("我", "我自己", "我自己的", "自己", "自己的", "我的"):
        mine = [v for v in vs if v["kind"] == "custom"]
        return (mine[0], mine[1:]) if mine else (None, [])
    hits = [v for v in vs if q in k(v["name"]) or q in k(v["desc"]) or (len(k(v["name"])) >= 2 and k(v["name"]) in q)]
    if len(hits) == 1:
        return hits[0], []
    return None, hits


def remove(value: str) -> None:
    if (value or "").startswith("plugin:"):
        hit = _plugin_voice(value)
        who = f"插件「{hit['plugin_name']}」" if hit else "插件"
        raise VoiceError(f"这是{who}带来的音色，不能在这里删除：在 设置 › 插件 里停用或卸载它")
    p = Path(value or "")
    if p.parent != CUSTOM or not p.is_file():
        raise VoiceError("只能删除你自己导入的声音")
    p.unlink()
