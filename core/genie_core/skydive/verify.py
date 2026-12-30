"""Local evidence for an action. An RPC acknowledgment is not evidence of its effect."""

from __future__ import annotations

import re
import unicodedata

from .executor import Step


def document_target(hit):
    """Resolve a desktop file, without treating an arbitrary control label as a document."""
    for key in ('file_name', 'value', 'label'):
        name = hit.get(key)
        if (isinstance(name, str) and name.isprintable() and '/' not in name
                and (key == 'file_name' or re.fullmatch(r'.+\.[a-zA-Z0-9]{1,10}', name))):
            return name
    return ''


def opened_document(source, current, name):
    """A matching AX document takes precedence over a possibly abbreviated title."""
    from ._freefall.instant import is_browser
    old, new = source.get('window') or {}, current.get('window') or {}
    if (not name or not current.get('pid') or not new.get('win') or is_browser(current.get('app'))
            or new.get('pid', current['pid']) != current['pid']
            or (source.get('pid'), old.get('win')) == (current['pid'], new['win'])):
        return False

    def canonical(s):
        return unicodedata.normalize('NFC', s or '').casefold()

    expected = canonical(name)
    if actual := current.get('document_name'):
        return canonical(actual) == expected
    title = canonical(new.get('title'))
    stem, _, suffix = expected.rpartition('.')
    return bool(title and (title == expected or (suffix and title == stem)))


def layout(name, visible, frame):
    """Match Hands.layoutRect in global points, including older bridges checking only the origin."""
    if not frame or len(frame) != 4:
        return False
    x, y, w, h = visible
    x, y, w, h = x + 8, y + 8, w - 16, h - 16
    if name == 'center':
        goal = (x + w*.18, y + h*.14, w*.64, h*.72)
    else:
        half = (w - 8) / 2
        goal = (x if name == 'left' else x + half + 8, y, half, h)
    return all(abs(a - b) < 8 for a, b in zip(frame, goal))


def _target(look, params):
    target = params.get("target") or {}
    for el in look["table"].elements.values():
        if el["el"] == target.get("el"):
            return el
    if "point" in target:
        x, y = target["point"]
        candidates = [
            e
            for e in look["table"].elements.values()
            if e["x"] <= x < e["x"] + e["w"] and e["y"] <= y < e["y"] + e["h"]
        ]
        return min(candidates, key=lambda e: e["w"] * e["h"], default=None)
    return None


_ROW = re.compile(r'^\[(el_\d+)\] (AX\w+ [^\n]*) \((-?\d+),(-?\d+) (\d+)×(\d+)\)')


def _scroll_changed(before, after, params):
    """Fallback for scrollers without an AX bar. Insist on coherent local movement."""
    old, new = before['front'].get('window') or {}, after['front'].get('window') or {}
    point = params.get('expected_point') or (params.get('target') or {}).get('point')
    pointer = after['status'].get('pointer')
    if (not old.get('win') or old.get('win') != new.get('win') or not old.get('frame')
            or old['frame'] != new.get('frame') or not point or not pointer
            or any(abs(a - b) > 2 for a, b in zip(point, pointer))):
        return False
    dx, dy = params.get('dx', 0), params.get('dy', 0)
    if not all(type(v) in (int, float) for v in (dx, dy)):
        return False
    axis = 1 if abs(dy) >= abs(dx) else 0
    delta = (dx, dy)[axis]
    x, y, w, h = old['frame']

    def anchors(look):
        result = {}
        for line in look.get('rows', []):
            if m := _ROW.match(line):
                left, top, width, height = map(int, m.groups()[2:])
                center = (left + width/2, top + height/2)
                if not (x <= center[0] < x+w and y <= center[1] < y+h):
                    continue
                cross = 1 - axis
                if (left, top)[cross] - 4 <= point[cross] <= (left+width, top+height)[cross] + 4:
                    result[m[1], m[2], width, height] = center
        return result

    first, last = anchors(before), anchors(after)
    shifts = {}
    for key in first.keys() & last.keys():
        a, b = first[key], last[key]
        shift = b[axis] - a[axis]
        if shift * delta > 0 and abs(a[1-axis] - b[1-axis]) <= 1:
            shifts.setdefault(shift, set()).add(a[axis])
    return any(len(rows) >= 2 and min(rows) - 100 <= point[axis] <= max(rows) + 100 for rows in shifts.values())


def effect(before: dict | None, after: dict | None, step: Step) -> bool:
    if step.verified is not None:
        return step.verified
    if not before or not after:
        return False
    method, params = step.call
    old, new = before["front"], after["front"]
    if method == "act.open" and params.get("app"):
        return params["app"].casefold() == str(new.get("app", "")).casefold()
    if method == "act.move":
        point = after["status"].get("pointer")
        goal = (params.get("target") or {}).get("point")
        return bool(point and goal and len(goal) == 2 and all(abs(a - b) <= 2 for a, b in zip(point, goal)))
    if old.get("pid") != new.get("pid"):
        return method == "act.open"  # losing the front window is not proof that we hit the target
    if method == 'act.scroll' and before.get('native'):
        return _scroll_changed(before, after, params)
    if method == "act.key" and params.get("combo", "").lower() == "cmd+a":
        return False  # this key needs a target-specific readback from the App
    if method in ("act.click", "act.press", "act.type"):
        target = _target(before, params)
        if target:
            match = next(
                (
                    e
                    for e in after["table"].elements.values()
                    if e["role"] == target["role"]
                    and abs(e["x"] - target["x"]) <= 3
                    and abs(e["y"] - target["y"]) <= 3
                ),
                None,
            )
            if method == "act.type":
                return bool(
                    match and params["text"] in match.get("value", "") and match["value"] != target["value"]
                )
            if match:
                if target["role"] in ("AXTextField", "AXTextArea", "AXSearchField"):
                    return match["focused"]
                return (
                    any(match[k] != target[k] for k in ("value", "name", "enabled"))
                    or before["title"] != after["title"]
                )
            return bool(
                after["ax_ok"]
                and (
                    before["title"] != after["title"]
                    or (len(after["table"]) and before["ax_lines"] != after["ax_lines"])
                )
            )
        if method == "act.type":
            f = new.get("focused") or {}
            return params["text"] in str(f.get("value", "")) and f.get("value") != (old.get("focused") or {}).get(
                "value"
            )
        if method == "act.press" or (params.get("target") or {}).get("el"):
            return False
        # For a point with no control in the table, require local evidence, not a clock elsewhere.
        if "crop" in before:
            return (
                bool(before["crop"] and after.get("crop") and before["crop"] != after["crop"])
                or before["title"] != after["title"]
            )
        return False
    if method == "act.key" and old.get("pid"):
        # Ignore the desktop clock, an unrelated animation or a changed cursor.
        return (
            before["title"] != after["title"]
            or before["ax_lines"] != after["ax_lines"]
            or any(
                (old.get("focused") or {}).get(k) != (new.get("focused") or {}).get(k)
                for k in ("role", "label", "value", "frame")
            )
        )
    return before["sig"] != after["sig"] or before["title"] != after["title"]
