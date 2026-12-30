"""Card packs (docs/11 §4.2, §5.2): card templates with slots, and card sets (presets).

A template is a GenieUI spec (docs/04 §8) with slots `{{$name}}` / `{{$name.path}}`. Instantiating it (a `kind: "card"`
tool call, or the user putting a preset on the desktop) checks the values against the template's `slots`, fills in the
defaults and replaces every slot — in text, in action `args`, in `sources` URLs — before the app ever sees the spec.
Live templates `{{source.path}}` (no `$`) are left alone for the app's renderer. A string that is exactly one slot
becomes the value itself (a number stays a number); a slot inside a longer string is written as text.

    normalize_slots(raw, where, errors)   → {name: decl}                 (manifest validation)
    check_template(spec, slots, …)        → [] or errors                  (manifest validation)
    fill(slots, values)                   → the values, checked and with defaults (SlotError)
    substitute(obj, values)               → a deep copy with every {{$slot}} replaced
    instantiate(tpl, values, origin)      → the spec to show, stamped with `origin`
    check_preset(data, templates, …)      → the normalised card set {kind, title, cards: [{key, title, spec, pinned, size}]}

Every spec from a plugin carries `origin: "plugin:<id>:<template or set>"`: a `tool` button on it may only call that
plugin's own tools (or built-in L0 / L1 tools); L2 still goes through the brain's ask_user (docs/11 §7.2).
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any

SLOT_RX = re.compile(r"\{\{\s*\$([A-Za-z_][A-Za-z0-9_]*)((?:\.[A-Za-z0-9_]+)*)\s*\}\}")
CARD_ID_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
SLOT_NAME_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
SLOT_TYPES = ("string", "integer", "number", "boolean", "array", "object")
SLOT_ALIASES = {"int": "integer", "float": "number", "bool": "boolean", "list": "array", "text": "string"}
CARD_KINDS = ("panel", "glimpse", "widget", "fullscreen", "chat", "list", "form")

MAX_CARDS = 20            # templates per plugin (docs/11 §3.3)
MAX_SETS = 10
MAX_SET_CARDS = 12
MAX_SLOTS = 20
MAX_TEMPLATE = 64 * 1024  # one template / preset file
MAX_STRING_SLOT = 2000


class SlotError(ValueError):
    """A slot value that doesn't fit (Chinese, says which slot)."""


# ---------------------------------------------------------------------------------------------------- slots

def normalize_slots(raw: Any, where: str, errors: list[str]) -> dict[str, dict]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append(f"{where}：slots 应该是对象（{{\"名字\": {{\"type\": \"string\"}}}}）")
        return {}
    if len(raw) > MAX_SLOTS:
        errors.append(f"{where}：槽位太多了（最多 {MAX_SLOTS} 个）")
    out: dict[str, dict] = {}
    for name, d in list(raw.items())[:MAX_SLOTS]:
        w = f"{where} 的槽位 {name}"
        if not SLOT_NAME_RX.match(str(name)):
            errors.append(f"{w}：名字只能用字母、数字、下划线（字母开头，最长 32）")
            continue
        if isinstance(d, str):
            d = {"type": d}
        if not isinstance(d, dict):
            errors.append(f"{w}：应该写成 {{\"type\": …}}")
            continue
        typ = SLOT_ALIASES.get(str(d.get("type") or "string"), str(d.get("type") or "string"))
        if typ not in SLOT_TYPES:
            errors.append(f"{w}：type 只能是 {' / '.join(SLOT_TYPES)}")
            continue
        decl: dict[str, Any] = {"type": typ, "title": str(d.get("title") or name)[:40], "required": bool(d.get("required"))}
        if d.get("description"):
            decl["description"] = str(d["description"])[:200]
        for b in ("min", "max"):
            if d.get(b) is not None:
                if typ not in ("integer", "number", "string", "array"):
                    errors.append(f"{w}：{b} 只对数字、文字长度、列表长度有意义")
                elif not isinstance(d[b], (int, float)) or isinstance(d[b], bool):
                    errors.append(f"{w}：{b} 应该是数字")
                else:
                    decl[b] = d[b]
        if d.get("enum") is not None:
            if not isinstance(d["enum"], list) or not d["enum"] or len(d["enum"]) > 50:
                errors.append(f"{w}：enum 应该是 1–50 个可选值的列表")
            else:
                decl["enum"] = list(d["enum"])
        if "default" in d:
            try:
                decl["default"] = coerce(name, decl, d["default"])
            except SlotError as e:
                errors.append(f"{w}：默认值不对：{e}")
        out[str(name)] = decl
    return out


def coerce(name: str, decl: dict, v: Any) -> Any:
    """A value of the slot's type (SlotError with a readable message)."""
    typ, label = decl["type"], decl.get("title") or name
    if typ == "integer":
        if isinstance(v, bool):
            raise SlotError(f"{label} 应该是整数")
        if isinstance(v, str) and re.fullmatch(r"\s*-?\d+\s*", v):
            v = int(v)
        if isinstance(v, float) and v == int(v):
            v = int(v)
        if not isinstance(v, int):
            raise SlotError(f"{label} 应该是整数")
    elif typ == "number":
        if isinstance(v, bool):
            raise SlotError(f"{label} 应该是数字")
        if isinstance(v, str):
            try:
                v = float(v.strip())
            except ValueError:
                raise SlotError(f"{label} 应该是数字") from None
        if not isinstance(v, (int, float)) or v != v:
            raise SlotError(f"{label} 应该是数字")
    elif typ == "boolean":
        if isinstance(v, str) and v.strip().lower() in ("true", "false", "1", "0", "on", "off", "yes", "no"):
            v = v.strip().lower() in ("true", "1", "on", "yes")
        if not isinstance(v, bool):
            raise SlotError(f"{label} 应该是开或关（true / false）")
    elif typ == "string":
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v)
        if not isinstance(v, str):
            raise SlotError(f"{label} 应该是文字")
        if len(v) > MAX_STRING_SLOT:
            raise SlotError(f"{label} 太长了（最多 {MAX_STRING_SLOT} 字）")
    elif typ == "array":
        if not isinstance(v, list):
            raise SlotError(f"{label} 应该是列表")
    elif typ == "object":
        if not isinstance(v, dict):
            raise SlotError(f"{label} 应该是对象")
    if typ in ("array", "object") and len(json.dumps(v, ensure_ascii=False)) > MAX_TEMPLATE // 4:
        raise SlotError(f"{label} 太大了")
    size = len(v) if typ in ("string", "array") else v if typ in ("integer", "number") else None
    if size is not None:
        lo, hi = decl.get("min"), decl.get("max")
        if (lo is not None and size < lo) or (hi is not None and size > hi):
            what = "长度" if typ in ("string", "array") else ""
            raise SlotError(f"{label}{what} 应在 {lo if lo is not None else '…'} 到 {hi if hi is not None else '…'} 之间")
    if decl.get("enum") is not None and v not in decl["enum"]:
        raise SlotError(f"{label} 只能是 {' / '.join(str(x) for x in decl['enum'])}")
    return v


def fill(slots: dict[str, dict], values: Any) -> dict:
    """The values for a template: checked against `slots`, defaults filled in, unknown keys dropped."""
    values = values if isinstance(values, dict) else {}
    out: dict[str, Any] = {}
    missing = []
    for name, decl in slots.items():
        v = values.get(name)
        if v is None or v == "":
            if "default" in decl:
                out[name] = copy.deepcopy(decl["default"])
            elif decl.get("required"):
                missing.append(decl.get("title") or name)
            else:
                out[name] = _empty(decl["type"])
            continue
        out[name] = coerce(name, decl, v)
    if missing:
        raise SlotError(f"缺少：{'、'.join(missing)}")
    return out


def _empty(typ: str) -> Any:
    return {"string": "", "integer": 0, "number": 0, "boolean": False, "array": [], "object": {}}[typ]


def _lookup(values: dict, name: str, path: str) -> Any:
    v: Any = values.get(name)
    for part in [p for p in path.split(".") if p]:
        if isinstance(v, dict):
            v = v.get(part)
        elif isinstance(v, list) and part.isdigit() and int(part) < len(v):
            v = v[int(part)]
        else:
            return ""
    return "" if v is None else v


def _as_text(v: Any) -> str:
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v, ensure_ascii=False)


def substitute(obj: Any, values: dict) -> Any:
    """A deep copy of `obj` with every {{$slot}} / {{$slot.path}} replaced; {{source.path}} untouched."""
    if isinstance(obj, str):
        m = SLOT_RX.fullmatch(obj.strip())
        if m:
            return copy.deepcopy(_lookup(values, m.group(1), m.group(2)))
        return SLOT_RX.sub(lambda mm: _as_text(_lookup(values, mm.group(1), mm.group(2))), obj)
    if isinstance(obj, list):
        return [substitute(x, values) for x in obj]
    if isinstance(obj, dict):
        return {(substitute(k, values) if isinstance(k, str) else k): substitute(v, values) for k, v in obj.items()}
    return obj


def slots_used(obj: Any, out: set[str] | None = None) -> set[str]:
    out = set() if out is None else out
    if isinstance(obj, str):
        out.update(m.group(1) for m in SLOT_RX.finditer(obj))
    elif isinstance(obj, list):
        for x in obj:
            slots_used(x, out)
    elif isinstance(obj, dict):
        for k, v in obj.items():
            slots_used(k, out)
            slots_used(v, out)
    return out


def action_tools(spec: Any, out: list[dict] | None = None) -> list[dict]:
    """Every action item that names a `tool` (in `actions` blocks, nested stacks / columns / folds too)."""
    out = [] if out is None else out
    if isinstance(spec, dict):
        if isinstance(spec.get("tool"), str) and ("label" in spec or "args" in spec):
            out.append(spec)
        for v in spec.values():
            action_tools(v, out)
    elif isinstance(spec, list):
        for x in spec:
            action_tools(x, out)
    return out


# ---------------------------------------------------------------------------------------------------- templates

def check_spec(spec: Any, where: str, errors: list[str], *, own_tools: set[str], ns: str) -> None:
    """The shape a GenieUI spec must have (the renderer's own lint still applies in the app)."""
    if not isinstance(spec, dict):
        errors.append(f"{where}：卡片应该是一个 JSON 对象（GenieUI spec）")
        return
    kind = spec.get("kind", "panel")
    if not isinstance(kind, str) or kind not in CARD_KINDS:
        errors.append(f"{where}：kind 只能是 {' / '.join(CARD_KINDS)}")
    blocks = spec.get("blocks")
    if blocks is not None and not isinstance(blocks, list):
        errors.append(f"{where}：blocks 应该是列表")
    elif isinstance(blocks, list):
        for i, b in enumerate(blocks):
            if not isinstance(b, dict) or not isinstance(b.get("type"), str):
                errors.append(f"{where}：blocks 第 {i + 1} 项要是带 type 的对象")
                break
    if "title" in spec and not isinstance(spec["title"], str):
        errors.append(f"{where}：title 应该是文字")
    for key in ("sources", "store", "style"):
        if key in spec and not isinstance(spec[key], dict):
            errors.append(f"{where}：{key} 应该是对象")
    if isinstance(spec.get("sources"), dict):
        for name, src in spec["sources"].items():
            url = src.get("url") if isinstance(src, dict) else None
            if not isinstance(url, str) or not re.match(r"^(svc://|https?://|\{\{\s*\$)", url.strip()):
                errors.append(f"{where}：sources.{name} 要写 url（svc://服务/路径 或 http(s)://…）")
    if "origin" in spec:
        errors.append(f"{where}：origin 由 Genie 自动写上，模板里不能自己写")
    if "services" in spec and (not isinstance(spec["services"], list) or not all(isinstance(x, str) for x in spec["services"])):
        errors.append(f"{where}：services 应该是服务名列表")
    for a in action_tools(spec):
        t = a["tool"]
        if t.startswith(ns + "_") and t not in own_tools:
            errors.append(f"{where}：按钮「{a.get('label') or t}」要调用的工具 {t} 不在这个插件里")
        if "args" in a and not isinstance(a["args"], dict):
            errors.append(f"{where}：按钮「{a.get('label') or t}」的 args 应该是对象")
    if len(json.dumps(spec, ensure_ascii=False)) > MAX_TEMPLATE:
        errors.append(f"{where}：卡片太大了（上限 {MAX_TEMPLATE // 1024} KB）")


def check_template(spec: Any, slots: dict, where: str, errors: list[str], *, own_tools: set[str], ns: str) -> None:
    check_spec(spec, where, errors, own_tools=own_tools, ns=ns)
    unknown = sorted(slots_used(spec) - set(slots))
    if unknown:
        errors.append(f"{where}：用到了没在 slots 里声明的槽位：{'、'.join(unknown)}")


def instantiate(tpl: dict, values: Any, origin: str) -> dict:
    """The template as a card: slots checked and filled, `origin` stamped (a SlotError when a value doesn't fit)."""
    vals = fill(tpl.get("slots") or {}, values)
    spec = substitute(tpl["spec"], vals)
    spec["origin"] = origin
    return spec


# ---------------------------------------------------------------------------------------------------- card sets

def check_preset(data: Any, where: str, errors: list[str], *, templates: dict[str, dict], own_tools: set[str], ns: str) -> dict:
    """A card set file: {kind: collection, title, cards: [{title, spec | template + slots, pinned?, size?}]} — or one
    card ({title, spec} / a bare spec). Cards made from a template are filled in here, once."""
    if not isinstance(data, dict):
        errors.append(f"{where}：应该是一个 JSON 对象")
        return {}
    if data.get("kind") == "collection" or "cards" in data:
        title = str(data.get("title") or "").strip()[:40]
        raw = data.get("cards")
        if not isinstance(raw, list) or not raw:
            errors.append(f"{where}：cards 至少要有一张卡片")
            return {}
        coll = True
    else:
        title = str(data.get("title") or (data.get("spec") or {}).get("title") or "").strip()[:40]
        raw = [data if "spec" in data or "template" in data else {"spec": data, "title": data.get("title")}]
        coll = False
    if len(raw) > MAX_SET_CARDS:
        errors.append(f"{where}：一套最多 {MAX_SET_CARDS} 张卡片")
    cards = []
    keys: set[str] = set()
    for i, c in enumerate(raw[:MAX_SET_CARDS]):
        w = f"{where} 的第 {i + 1} 张"
        if not isinstance(c, dict):
            errors.append(f"{w}：应该是对象")
            continue
        n_err = len(errors)
        if c.get("template") is not None:
            tid = str(c["template"])
            tpl = templates.get(tid)
            if tpl is None:
                errors.append(f"{w}：没有叫 {tid} 的卡片模板")
                continue
            try:
                spec = substitute(tpl["spec"], fill(tpl.get("slots") or {}, c.get("slots") or {}))
            except SlotError as e:
                errors.append(f"{w}：{e}")
                continue
        else:
            spec = c.get("spec")
            check_spec(spec, w, errors, own_tools=own_tools, ns=ns)
            if len(errors) == n_err and slots_used(spec):
                errors.append(f"{w}：预设里的卡片要把 {{{{$槽位}}}} 都写好（或用 template + slots）")
        key = str(c.get("key") or f"card{i + 1}")
        if not CARD_ID_RX.match(key) or key in keys:
            errors.append(f"{w}：key 要是唯一的小写字母 / 数字 / 连字符")
        keys.add(key)
        size = c.get("size")
        if size is not None and (not isinstance(size, dict) or not all(
                k in ("width", "height") and isinstance(v, (int, float)) and not isinstance(v, bool) and 120 <= v <= 2000
                for k, v in size.items())):
            errors.append(f"{w}：size 写成 {{\"width\": 380, \"height\": 240}}（120–2000）")
            size = None
        if len(errors) != n_err:
            continue
        ctitle = str(c.get("title") or (spec or {}).get("title") or f"卡片 {i + 1}").strip()[:40]
        cards.append({"key": key, "title": ctitle, "spec": spec, "pinned": bool(c.get("pinned")),
                      **({"size": {k: float(v) for k, v in size.items()}} if size else {})})
    return {"kind": "collection" if coll else "card", "title": title, "cards": cards}
