"""Screenshot frame + accessibility element table for the Skydive planner (docs/12).

The planner sees a screenshot of the display under the pointer (Genie's `see.screenshot`), and the front
window's accessibility tree (`see.ax_tree`). Coordinates the model writes are pixels of that screenshot;
`shot_frame()` builds the FrameInfo that maps them back to global screen points (scale = rect_w / image_w,
so a downscaled screenshot on a Retina display maps correctly).

Element lines (`press #N`, `type #N "text"`) use the numbered table parsed from the AX tree lines
(`[el_155] AXButton "Send" (-478,-1205 385×99)`): `AxTable.get(n)` returns the element dict the freefall
parser expects, including the Genie handle (`el_155`) the executor passes to act.press / act.type.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .executor import FrameInfo

# `[el_155] AXButton "CLICK 0" (-478,-1205 385×99)` / `... value="x" (…) focused disabled`
_LINE = re.compile(r'^\[(el_\d+)\]\s+(\S+)(.*?)\s+\((-?\d+),(-?\d+) (\d+)×(\d+)\)(.*)$')
_QUOTED = re.compile(r'^(?:\S+\s+)?"([^"]*)"')
_VALUE = re.compile(r'\bvalue="([^"]*)"')
_SKIP_ROLES = {"AXStaticText", "AXImage", "AXHeading", "AXCell", "AXRow", "AXToolbar", "AXTabGroup", "AXWebArea"}
MAX_ELEMENTS = 150  # plenty for a browser window (tabs + toolbar + page controls); keeps the prompt compact


@dataclass
class AxTable:
    """Numbered element table (1-based) for one screenshot; `get(n)` is what freefall's parser calls."""

    elements: dict[int, dict] = field(default_factory=dict)
    table: str = "ax"  # table id freefall attaches to element commands

    def get(self, n: int) -> dict | None:
        return self.elements.get(n)

    def __len__(self) -> int:
        return len(self.elements)


def _label(rest: str) -> str:
    m = _QUOTED.match(rest.strip())
    return m.group(1) if m else ""


def parse_ax_table(lines: list[str], *, max_elements: int = MAX_ELEMENTS) -> AxTable:
    """Actionable elements from Genie `see.ax_tree` lines, numbered #1..#N in tree order."""
    out = AxTable()
    n = 0
    for line in lines or []:
        m = _LINE.match((line or "").strip())
        if not m:
            continue
        handle, role, rest, x, y, w, h, tail = m.groups()
        if role in _SKIP_ROLES:
            continue
        label = _label(rest)
        if not label:
            v = _VALUE.search(rest)
            label = v.group(1) if v else ""
        if not label and role not in {"AXButton", "AXTextField", "AXTextArea", "AXSearchField", "AXCheckBox", "AXLink"}:
            continue
        n += 1
        if n > max_elements:
            break
        out.elements[n] = {
            "id": n, "el": handle, "role": role, "name": label[:80],
            "x": int(x), "y": int(y), "w": int(w), "h": int(h),
            "value": v.group(1) if (v := _VALUE.search(rest)) else "",
            "enabled": " disabled" not in tail,
            "focused": " focused" in tail,
        }
    return out


def ax_prompt_lines(table: AxTable, frame: FrameInfo | None = None) -> str:
    """Compact text of the table for the planner prompt: `#N ROLE "name" center=(cx,cy) WxH[ flags]`.

    AX coordinates are global screen points. With `frame` (the screenshot's FrameInfo) the centers are converted
    to screenshot pixels — the same coordinate space as the model's click/scroll commands — and elements whose
    centre falls outside the screenshot are flagged `offscreen` so the model does not click at them blindly.
    Without `frame` the raw global center is shown."""
    if not table.elements:
        return "(no actionable elements)"
    rows = []
    for n, e in table.elements.items():
        cx, cy = e["x"] + e["w"] // 2, e["y"] + e["h"] // 2
        offscreen = False
        if frame is not None:
            scale = frame.scale or 1.0
            cx = int(round((cx - frame.origin[0]) / scale))
            cy = int(round((cy - frame.origin[1]) / (frame.scale_y or scale)))
            offscreen = not (0 <= cx < frame.width and 0 <= cy < frame.height)
        name = e["name"].replace('"', "'")[:60]
        flags = (' value="' + e["value"][:60].replace('"', "'") + '"') if e.get("value") else ""
        if not e["enabled"]:
            flags += " disabled"
        if e["focused"]:
            flags += " focused"
        if offscreen:
            flags += " offscreen"
        rows.append(f'#{n} {e["role"]} "{name}" center=({cx},{cy}) {e["w"]}x{e["h"]}{flags}')
    return "\n".join(rows)


def shot_frame(shot: dict, status: dict | None = None) -> FrameInfo:
    """FrameInfo for a `see.screenshot` result: pixels → global points through the screenshot's rect.

    shot: {"jpeg_b64", "rect": [x, y, w, h] (global points), "pixels": [pw, ph] (image px)}.
    The screenshot without a target is the display under the pointer; `status` gives the pointer in frame pixels
    for scroll-at-pointer commands."""
    rect = shot.get("rect") or [0, 0, 1280, 800]
    px = shot.get("pixels") or [int(rect[2]), int(rect[3])]
    pw = max(int(px[0]), 1)
    ph = max(int(px[1]), 1)
    scale = float(rect[2]) / pw
    scale_y = float(rect[3]) / ph
    pointer = None
    if status:
        p = status.get("pointer") or [0, 0]
        lx, ly = (p[0] - rect[0]) / scale, (p[1] - rect[1]) / scale_y
        if 0 <= lx < pw and 0 <= ly < ph:
            pointer = (min(pw - 1, round(lx)), min(ph - 1, round(ly)))
    return FrameInfo(pw, ph, (float(rect[0]), float(rect[1])), pointer, scale=scale, scale_y=scale_y)


__all__ = ["AxTable", "parse_ax_table", "ax_prompt_lines", "shot_frame"]
