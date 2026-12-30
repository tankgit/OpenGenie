"""Map freefall line commands to Genie app bridge calls (act.*), through the Skydive safety gate.

The fast lane runs on Genie's existing Hands pipeline (preview → execute → verify → undo journal, risk
policy, user-input interrupt), so this module only translates: frame pixels → global screen points, the
scroll sign to Genie's convention, key names to what Synth.parse accepts. Execution never raises for a
bad line; it returns a Step whose `status` says what happened and leaves policy to `lane.py`.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from . import gate
from ._freefall.commands import Command, Rejected
from ._freefall.open_links import SCHEME, instant_link, link_error

Call = Callable[..., Awaitable[dict]]

# What Genie's Synth.parse + keyCodes accept (Hands/Synth.swift).
GENIE_KEYS = frozenset(
    list("abcdefghijklmnopqrstuvwxyz0123456789") + ["-", "=", "[", "]", ";", "'", ",", ".", "/", "\\", "`"]
    + ["return", "enter", "tab", "space", "delete", "backspace", "forwarddelete", "esc", "escape",
       "left", "right", "up", "down", "home", "end", "pageup", "pagedown"]
    + [f"f{n}" for n in range(1, 13)]
)
GENIE_MODS = frozenset({"cmd", "shift", "option", "control", "fn"})
# freefall canonical key name → Genie name. "+" is the "=" key on both sides.
KEY_REMAP = {"+": "=", "escape": "escape", "option": "option", "control": "control"}

ELEMENT_VERBS = {"el_press", "el_type", "el_focus", "el_point"}


class Unsupported(Exception):
    """The line has no Genie bridge equivalent (yet)."""


@dataclass
class FrameInfo:
    """The screen frame a turn works on: size in pixels, origin in global screen points, pointer in frame pixels.

    `scale` is global points per frame pixel: 1.0 for a display-point frame (sys.status), or
    rect_width / image_width for a downscaled screenshot (see `shot_frame` in planner.py)."""

    width: int
    height: int
    origin: tuple[float, float] = (0.0, 0.0)
    pointer: tuple[float, float] | None = None
    scale: float = 1.0
    scale_y: float | None = None  # capture rounds each image dimension independently

    def px_to_point(self, x: float, y: float) -> list[float]:
        return [round(self.origin[0] + x * self.scale, 2), round(self.origin[1] + y * (self.scale_y or self.scale), 2)]


def frame_from_status(status: dict) -> FrameInfo:
    """FrameInfo for the display under the pointer, from Genie's sys.status payload."""
    displays = status.get("displays") or []
    pointer = status.get("pointer") or [0, 0]
    gx, gy = float(pointer[0]), float(pointer[1])
    chosen = None
    for d in displays:
        f = d.get("frame") or [0, 0, 0, 0]
        if f[0] <= gx < f[0] + f[2] and f[1] <= gy < f[1] + f[3]:
            chosen = d
            break
    if chosen is None and displays:
        chosen = displays[0]
    f = (chosen or {}).get("frame") or [0, 0, 1280, 800]
    local = None
    if chosen is not None:
        lx, ly = int(round(gx - f[0])), int(round(gy - f[1]))
        if 0 <= lx < f[2] and 0 <= ly < f[3]:
            local = (lx, ly)
    return FrameInfo(int(f[2]), int(f[3]), (float(f[0]), float(f[1])), local)


@dataclass
class Step:
    raw: str
    verb: str
    status: str  # done | dry_run | would_ask | rejected | denied | needs_confirmation | unsupported | error | skipped
    detail: str = ""
    call: tuple[str, dict] | None = None
    speech: str = ""
    verified: bool | None = None
    dispatch_ms: float | None = None
    ms: float = 0.0               # time spent inside the bridge call for this step
    done_ms: float | None = None  # ms since the request started when this step's bridge call returned
    reobserve: bool = False  # explicit pre-dispatch refusal, never inferred from error text


def _point(frame: FrameInfo, x: float, y: float) -> dict:
    return {"point": frame.px_to_point(x, y)}


def _combo(keys: list[str]) -> str:
    """freefall canonical keys -> a Genie combo string, or raise Unsupported."""
    if not keys:
        raise Unsupported("empty key chord")
    out: list[str] = []
    for k in keys:
        k = KEY_REMAP.get(k, k)
        if k in GENIE_MODS:
            out.append(k)
        elif k in GENIE_KEYS:
            if out and out[-1] not in GENIE_MODS:
                raise Unsupported(f"more than one key in press {keys}: Genie takes one key with modifiers")
            out.append(k)
        else:
            raise Unsupported(f"key {k!r} has no Genie key name")
    if out[-1] in GENIE_MODS:
        raise Unsupported("press needs a key after the modifiers")
    return "+".join(out)


def _open_params(text: str) -> dict:
    if link_error(text):
        raise Unsupported(link_error(text) or "bad link")
    if SCHEME.match(text):
        return {"url": text}
    link = instant_link(text)
    if link:
        return {"url": link}
    if text.startswith(("/", "~", "./")):
        return {"path": text}
    return {"app": text}


def _scale(v: float, k: float) -> int:
    """v times k, keeping the sign and at least 1 px when v was non-zero."""
    if not v:
        return 0
    out = int(round(v * k))
    if out == 0:
        out = 1 if v > 0 else -1
    return out


def to_call(cmd: Command, frame: FrameInfo, *, scroll_scale: float = 1.0,
            click_lead_ms: int | None = None) -> tuple[str, dict] | None:
    """(bridge method, params) for a command, or None for the local verbs wait / say / done (run by Executor)."""
    v, a = cmd.verb, cmd.args
    if v == "move":
        return "act.move", {"target": _point(frame, a["x"], a["y"])}
    if v == "click":
        if a.get("button") == "middle":
            raise Unsupported("Genie's act.click takes left / right only")
        params: dict[str, Any] = {"target": _point(frame, a["x"], a["y"])}
        if a.get("button", "left") != "left":
            params["button"] = a["button"]
        if a.get("count", 1) != 1:
            params["count"] = a["count"]
        if click_lead_ms is not None:
            params["lead_ms"] = int(click_lead_ms)  # Hands' preview lead (default 350 ms, 120 ms near the last action)
        return "act.click", params
    if v == "double":
        params = {"target": _point(frame, a["x"], a["y"]), "count": 2}
        if click_lead_ms is not None:
            params["lead_ms"] = int(click_lead_ms)
        return "act.click", params
    if v == "drag":
        return "act.drag", {"from": _point(frame, a["x1"], a["y1"]), "to": _point(frame, a["x2"], a["y2"])}
    if v == "scroll":
        # freefall: dy > 0 scrolls down. Genie Hands.scroll: dy < 0 scrolls down (pixel units). Mirror the sign.
        # `scroll_scale` tunables the amount (1.0 = freefall's 120 px / notch, 3 notches by default).
        dx, dy = _scale(a["dx"], scroll_scale), _scale(a["dy"], scroll_scale)
        return "act.scroll", {"target": _point(frame, a["x"], a["y"]), "dx": -dx, "dy": -dy}
    if v == "type":
        return "act.type", {"text": a["text"]}
    if v == "press":
        return "act.key", {"combo": _combo(list(a["keys"]))}
    if v == "open":
        return "act.open", _open_params(a["text"])
    if v in ("wait", "say", "done"):
        return None
    raise Unsupported(f"{v!r} has no Genie bridge call yet")


class Executor:
    """Runs parsed lines one at a time: gate → translate → bridge (or dry-run)."""

    def __init__(
        self,
        call: Call | None,
        *,
        frame: FrameInfo,
        dry_run: bool = False,
        platform: str = "macos",
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        elements: dict[int, dict] | None = None,
        scroll_scale: float = 1.0,
        settle_ms: int = 0,
        click_lead_ms: int | None = None,
        started: float | None = None,
        native: bool = False,
        should_stop: Callable[[], bool] | None = None,
    ):
        self.call = call
        self.native = native
        self.should_stop = should_stop  # polled during wait / settle pauses so a cancel ends them promptly
        self.frame = frame
        self.dry_run = dry_run
        self.platform = platform
        self.sleep = sleep
        self.elements = elements or {}
        self.scroll_scale = scroll_scale
        self.settle_ms = settle_ms
        self.click_lead_ms = click_lead_ms
        self.started = started  # perf_counter of the user request; first_action_ms is measured from it
        self.steps: list[Step] = []
        # Why the run stopped early: done | needs_confirmation | denied | rejected | unsupported | error
        self.stopped: str | None = None

    async def _sleep(self, seconds: float) -> None:
        """Pause, in short slices when cancellable, so `cancel()` ends a long wait within ~50 ms."""
        if self.should_stop is None:
            await self.sleep(seconds)
            return
        end = time.perf_counter() + seconds
        while not self.should_stop():
            left = end - time.perf_counter()
            if left <= 0:
                return
            await self.sleep(min(0.05, left))

    def _element(self, cmd: Command) -> tuple[str, dict] | None:
        el = cmd.args.get("element") or {}
        ref = el.get("id")
        entry = self.elements.get(ref) if ref is not None else None
        if not isinstance(entry, dict) or not entry.get("el"):
            return None
        if cmd.verb == "el_press":
            return "act.press", {"target": {"el": entry["el"]}}
        if cmd.verb == "el_type":
            return "act.type", {"target": {"el": entry["el"]}, "text": cmd.args["text"]}
        if cmd.verb == "el_focus":
            params = {"target": {"el": entry["el"]}}
            if self.native:
                params["focus"] = True
            return "act.press", params
        return None

    async def execute(self, parsed: Command | Rejected) -> Step:
        if self.stopped is not None:
            # The run already ended (done / confirm / deny / rejected / unsupported / error): nothing after it runs.
            step = Step(getattr(parsed, "raw", ""), getattr(parsed, "verb", ""), "skipped",
                        f"run already stopped ({self.stopped})")
            self.steps.append(step)
            return step
        if isinstance(parsed, Rejected):
            step = Step(parsed.raw, "", "rejected", parsed.reason)
            self.steps.append(step)
            self.stopped = "rejected"
            return step
        cmd = parsed
        target_name, target_role = "", ""
        if cmd.verb in ELEMENT_VERBS:
            el = cmd.args.get("element") or {}
            ref = el.get("id")
            entry = self.elements.get(ref) if ref is not None else None
            if isinstance(entry, dict):
                target_name, target_role = str(entry.get("name") or ""), str(entry.get("role") or "")

        verdict = gate.check(cmd, target_name=target_name, target_role=target_role)
        if verdict.action == "deny":
            step = Step(cmd.raw, cmd.verb, "denied", verdict.reason)
            self.steps.append(step)
            self.stopped = "denied"
            return step
        if verdict.action == "confirm":
            if self.dry_run:
                # Nothing is injected in dry-run: report "would ask" and keep planning.
                step = Step(cmd.raw, cmd.verb, "would_ask", verdict.reason)
                self.steps.append(step)
                return step
            step = Step(cmd.raw, cmd.verb, "needs_confirmation", verdict.reason)
            self.steps.append(step)
            self.stopped = "needs_confirmation"
            return step

        try:
            if cmd.verb in ELEMENT_VERBS:
                call = self._element(cmd)
                if call is None:
                    raise Unsupported("element lines need an element handle table (not wired yet)")
            else:
                call = to_call(cmd, self.frame, scroll_scale=self.scroll_scale, click_lead_ms=self.click_lead_ms)
        except Unsupported as e:
            step = Step(cmd.raw, cmd.verb, "unsupported", str(e))
            self.steps.append(step)
            self.stopped = "unsupported"
            return step

        if call is None:  # wait / say / done
            if cmd.verb == "wait":
                ms = int(cmd.args.get("ms") or 0)
                if not self.dry_run:
                    await self._sleep(min(ms, 10000) / 1000.0)
                step = Step(cmd.raw, cmd.verb, "dry_run" if self.dry_run else "done")
            else:
                speech = str(cmd.args.get("text") or "")
                step = Step(cmd.raw, cmd.verb, "done", speech=speech)
                if cmd.verb == "done":
                    self.stopped = "done"
            self.steps.append(step)
            return step

        if self.dry_run:
            step = Step(cmd.raw, cmd.verb, "dry_run", call=call)
            self.steps.append(step)
            return step

        if self.call is None:
            step = Step(cmd.raw, cmd.verb, "error", "no bridge call available")
            self.steps.append(step)
            self.stopped = "error"
            return step

        method, params = call
        t_call = time.perf_counter()
        try:
            result = await self.call(method, **params) or {}
            if result.get('ok') is False or result.get('verified') is False:
                raise RuntimeError('target verification failed')
        except Exception as e:  # noqa: BLE001 — a bridge error becomes a Step, never kills the lane
            from ..tools import ToolError
            step = Step(cmd.raw, cmd.verb, "error", f"{getattr(e, 'code', '')} {getattr(e, 'message', '') or e}".strip(),
                        call=call, ms=round((time.perf_counter() - t_call) * 1000, 1),
                        reobserve=isinstance(e, ToolError) and e.code == 'reobserve')
            self.steps.append(step)
            self.stopped = "error"
            return step
        now = time.perf_counter()
        step = Step(cmd.raw, cmd.verb, "done", call=call,
                    verified=True if result.get('verified') is True else None,
                    dispatch_ms=round((t_call-self.started)*1000, 1) if self.started is not None else None,
                    ms=round((now - t_call) * 1000, 1),
                    done_ms=round((now - self.started) * 1000, 1) if self.started is not None else None)
        self.steps.append(step)
        if self.settle_ms > 0:
            # Optional pause after an act.* call so the screen can react before the next line runs.
            await self._sleep(min(self.settle_ms, 2000) / 1000.0)
        return step


__all__ = [
    "Executor", "FrameInfo", "Step", "Unsupported", "frame_from_status", "to_call", "Call",
    "GENIE_KEYS", "GENIE_MODS", "ELEMENT_VERBS",
]
