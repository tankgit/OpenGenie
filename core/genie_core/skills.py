"""Skills: reusable know-how in the Agent Skills format (docs/07 · 工具与技能).

Each skill is a folder with a `SKILL.md`: YAML frontmatter (`name`, `description`, optional `license`,
`allowed-tools`, `metadata`) and a Markdown body, plus any files it refers to (scripts, references, templates).

    ~/Library/Application Support/OpenGenie/skills/<name>/SKILL.md     your skills (and the ones Genie writes)
    <repo>/skills/<name>/SKILL.md                                       built-in examples (read-only)
    <plugin>/skills/<name>/SKILL.md                                     from an enabled plugin (read-only, docs/11)

Who uses it is OpenGenie's own extension, kept inside the standard `metadata` map: `metadata.scope` is
`brain` (default), `front` or `both`. Brain skills follow progressive disclosure: only name + description sit in the
brain's system prompt, the body is loaded with `skill_read` when a task needs it. Front skills (O5 can't call tools)
are written straight into the voice front's prompt, so keep them short.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import config as config_mod

log = logging.getLogger("genie.skills")

NAME_RX = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SCOPES = ("brain", "front", "both")
MAX_DESC = 1024
MAX_BODY = 60_000
FRONT_BODY_CLIP = 600       # per skill, in the voice front's prompt
FRONT_TOTAL_CLIP = 1800


class SkillError(Exception):
    pass


# ---------------------------------------------------------------------------------------------------- frontmatter

def _unquote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        inner = v[1:-1]
        return inner.replace('\\"', '"').replace("\\n", "\n") if v[0] == '"' else inner.replace("''", "'")
    return v


def _scalar(v: str) -> Any:
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        return [_unquote(x) for x in v[1:-1].split(",") if x.strip()]
    return _unquote(v)


def parse(text: str) -> tuple[dict, str]:
    """Split a SKILL.md into (frontmatter, body). A small YAML subset: scalars, quoted strings, inline lists,
    `|` / `>` block scalars and one level of nested maps (enough for the Agent Skills fields)."""
    text = text.lstrip("﻿")
    m = re.match(r"^---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    if not m:
        return {}, text
    meta: dict[str, Any] = {}
    lines = m.group(1).splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        km = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line)
        if not km:
            i += 1
            continue
        key, rest = km.group(1), km.group(2)
        if rest in ("|", ">", "|-", ">-", "|+", ">+"):
            block = []
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                block.append(lines[i].strip())
                i += 1
            meta[key] = ("\n" if rest.startswith("|") else " ").join(block).strip()
            continue
        if rest == "":
            sub: dict[str, Any] = {}
            items: list[Any] = []
            i += 1
            while i < len(lines) and (not lines[i].strip() or lines[i].startswith((" ", "\t"))):
                s = lines[i].strip()
                if s.startswith("- "):
                    items.append(_unquote(s[2:]))
                elif (sm := re.match(r"^([A-Za-z0-9_.-]+)\s*:\s*(.*)$", s)):
                    sub[sm.group(1)] = _scalar(sm.group(2))
                i += 1
            meta[key] = items if items and not sub else sub
            continue
        meta[key] = _scalar(rest)
        i += 1
    return meta, text[m.end():]


def _yaml_str(v: str) -> str:
    if v == "" or re.search(r"[:#\[\]{}&*!|>'\"%@`,]|^\s|\s$|^(true|false|null|yes|no)$", v, re.I) or "\n" in v:
        return json.dumps(v, ensure_ascii=False)
    return v


def render(meta: dict, body: str) -> str:
    """A SKILL.md: frontmatter in the standard field order, then the body."""
    out = ["---"]
    for key in ("name", "description", "license", "allowed-tools"):
        v = meta.get(key)
        if v in (None, "", []):
            continue
        out.append(f"{key}: [{', '.join(_yaml_str(str(x)) for x in v)}]" if isinstance(v, list) else f"{key}: {_yaml_str(str(v))}")
    md = meta.get("metadata") or {}
    if md:
        out.append("metadata:")
        for k, v in md.items():
            out.append(f"  {k}: {_yaml_str(str(v))}")
    for key, v in meta.items():
        if key in ("name", "description", "license", "allowed-tools", "metadata") or v in (None, ""):
            continue
        out.append(f"{key}: {_yaml_str(str(v))}")
    out.append("---")
    return "\n".join(out) + "\n\n" + body.strip() + "\n"


# ---------------------------------------------------------------------------------------------------- store

class Skills:
    def __init__(self, root: Path, builtin: Path | None = None):
        self.root = Path(root)
        self.builtin = Path(builtin) if builtin else None
        self._lock = threading.Lock()
        self.listeners: list[Callable[[], None]] = []
        self._plugin_scope: dict[str, str] = {}   # a plugin's manifest decides its skill's scope

    # ---- reading
    def _own_dirs(self) -> list[tuple[Path, str]]:
        out: list[tuple[Path, str]] = []
        seen: set[str] = set()
        for base, origin in ((self.root, "user"), (self.builtin, "builtin")):
            if not base or not base.is_dir():
                continue
            for d in sorted(base.iterdir()):
                if d.is_dir() and (d / "SKILL.md").is_file() and d.name not in seen:
                    seen.add(d.name)
                    out.append((d, origin))
        return out

    def own_names(self) -> dict[str, str]:
        """name → user | builtin (without plugin skills: the plugin manager checks new plugins against these)."""
        return {d.name: origin for d, origin in self._own_dirs()}

    def _dirs(self) -> list[tuple[Path, str]]:
        """Your skills, the built-in ones, then those of enabled plugins (origin "plugin:<id>"); a name is taken by
        the first that has it."""
        out = self._own_dirs()
        seen = {d.name for d, _ in out}
        for d, origin, scope in _plugin_dirs():
            if d.name not in seen and (d / "SKILL.md").is_file():
                seen.add(d.name)
                self._plugin_scope[d.name] = scope
                out.append((d, origin))
        return out

    def _state(self) -> dict:
        try:
            return json.loads((self.root / ".state.json").read_text())
        except (OSError, ValueError):
            return {}

    def _save_state(self, st: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".state.json").write_text(json.dumps(st, ensure_ascii=False, indent=1))

    def _load(self, d: Path, origin: str, state: dict, full: bool = False) -> dict:
        text = (d / "SKILL.md").read_text(errors="replace")
        meta, body = parse(text)
        md = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
        scope = str(md.get("scope") or "brain").lower()
        if origin.startswith("plugin:"):
            scope = self._plugin_scope.get(d.name, scope)
        if scope not in SCOPES:
            scope = "brain"
        info = {} if origin.startswith("plugin:") else state.get(d.name, {})   # plugin skills follow their plugin
        files = sorted(str(p.relative_to(d)) for p in d.rglob("*") if p.is_file() and p.name != "SKILL.md" and not p.name.startswith("."))
        item = {
            "name": d.name,
            "description": str(meta.get("description") or ""),
            "scope": scope,
            "enabled": not info.get("disabled", False),
            "source": origin,
            "author": origin if origin == "builtin" or origin.startswith("plugin:") else str(md.get("author") or "user"),
            "readonly": origin != "user",
            "files": files[:50],
            "updated": (d / "SKILL.md").stat().st_mtime,
            "chars": len(body.strip()),
            "license": meta.get("license") or "",
            "allowed_tools": meta.get("allowed-tools") or [],
        }
        if full:
            item["body"] = body.strip()
            item["raw"] = text
        return item

    def list(self) -> list[dict]:
        st = self._state()
        out = []
        for d, origin in self._dirs():
            try:
                out.append(self._load(d, origin, st))
            except OSError as e:
                log.info("skill %s unreadable: %s", d, e)
        return out

    def get(self, name: str) -> dict | None:
        for d, origin in self._dirs():
            if d.name == name:
                return self._load(d, origin, self._state(), full=True)
        return None

    def read_file(self, name: str, rel: str) -> str:
        for d, _ in self._dirs():
            if d.name == name:
                p = (d / rel).resolve()
                if d.resolve() not in p.parents or not p.is_file():
                    raise SkillError(f"技能 {name} 里没有文件 {rel}")
                data = p.read_bytes()[:200_000]
                return data.decode("utf-8", errors="replace")
        raise SkillError(f"没有这个技能：{name}")

    def enabled(self, scope: str) -> list[dict]:
        """Enabled skills a model sees: scope brain → brain + both; front → front + both."""
        return [s for s in self.list() if s["enabled"] and (s["scope"] == scope or s["scope"] == "both")]

    @property
    def count(self) -> int:
        return len(self._dirs())

    # ---- writing
    def save(self, name: str, description: str, body: str, scope: str = "brain", *, original: str | None = None,
             by: str = "user", extra: dict | None = None) -> dict:
        name = (name or "").strip().lower()
        if not NAME_RX.match(name) or len(name) > 64:
            raise SkillError("技能名只能用小写字母、数字和连字符（如 weekly-report），最长 64 个字符")
        description = (description or "").strip()
        if not description:
            raise SkillError("要写一句描述：做什么、什么时候用（模型靠它决定要不要用这个技能）")
        if len(description) > MAX_DESC:
            raise SkillError(f"描述太长（最多 {MAX_DESC} 字）")
        body = (body or "").strip()
        if not body:
            raise SkillError("技能正文不能为空")
        if len(body) > MAX_BODY:
            raise SkillError("技能正文太长了")
        scope = scope if scope in SCOPES else "brain"
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            target = self.root / name
            if original and original != name:
                src = self.root / original
                if not (src / "SKILL.md").is_file():
                    raise SkillError(f"没有这个技能：{original}（内置技能不能改名）")
                if target.exists():
                    raise SkillError(f"已经有叫 {name} 的技能了")
                src.rename(target)
            elif not original and (target / "SKILL.md").exists():
                raise SkillError(f"已经有叫 {name} 的技能了")
            prev_meta: dict = {}
            if (target / "SKILL.md").is_file():
                prev_meta, _ = parse((target / "SKILL.md").read_text(errors="replace"))
            meta = {k: v for k, v in prev_meta.items() if k not in ("name", "description", "metadata")}
            meta.update(extra or {})
            md = dict(prev_meta.get("metadata") or {}) if isinstance(prev_meta.get("metadata"), dict) else {}
            md["scope"] = scope
            md.setdefault("author", by)
            meta.update({"name": name, "description": description, "metadata": md})
            target.mkdir(parents=True, exist_ok=True)
            (target / "SKILL.md").write_text(render(meta, body))
            st = self._state()
            if original and original != name and original in st:
                st[name] = st.pop(original)
            self._save_state(st)
        self._changed()
        return self.get(name) or {}

    def save_raw(self, text: str, *, original: str | None = None, by: str = "user", scope: str | None = None) -> dict:
        """Create/replace a skill from a whole SKILL.md (as pasted or imported)."""
        meta, body = parse(text or "")
        if not meta.get("name"):
            raise SkillError("SKILL.md 开头要有 --- 包起来的 frontmatter，至少写 name 和 description")
        md = meta.get("metadata") if isinstance(meta.get("metadata"), dict) else {}
        extra = {k: v for k, v in meta.items() if k in ("license", "allowed-tools")}
        return self.save(str(meta["name"]), str(meta.get("description") or ""), body, scope or str(md.get("scope") or "brain"),
                         original=original, by=by, extra=extra)

    def set_enabled(self, name: str, on: bool) -> None:
        hit = next((origin for d, origin in self._dirs() if d.name == name), None)
        if hit is None:
            raise SkillError(f"没有这个技能：{name}")
        if hit.startswith("plugin:"):
            raise SkillError(f"{name} 来自插件，随插件启停（在 设置 › 插件 里管理）")
        with self._lock:
            st = self._state()
            st.setdefault(name, {})["disabled"] = not on
            self._save_state(st)
        self._changed()

    def delete(self, name: str) -> None:
        d = self.root / name
        if not (d / "SKILL.md").is_file():
            if self.builtin and (self.builtin / name / "SKILL.md").is_file():
                raise SkillError("内置技能不能删除，可以停用")
            if any(x.name == name and o.startswith("plugin:") for x, o in self._dirs()):
                raise SkillError(f"{name} 来自插件，不能单独删除（停用或卸载插件）")
            raise SkillError(f"没有这个技能：{name}")
        with self._lock:
            trash = self.root / ".trash"
            trash.mkdir(exist_ok=True)
            dest = trash / f"{name}-{int(time.time())}"
            shutil.move(str(d), str(dest))      # recoverable by hand
            st = self._state()
            st.pop(name, None)
            self._save_state(st)
        self._changed()

    def _changed(self) -> None:
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:  # noqa: BLE001
                log.exception("skills listener failed")


# ---------------------------------------------------------------------------------------------------- prompts

def brain_block(store: "Skills") -> str:
    items = store.enabled("brain")
    if not items:
        return ""
    lines = [f"- {s['name']}：{s['description']}" for s in items]
    return ("# 技能（Skills）\n下面是可用的技能：只有名字和用途。任务和某个技能相关时，先调用 skill_read(name) 读完整说明，"
            "按说明做（它可能还附带脚本或参考文件，用 skill_read(name, file) 读）。\n" + "\n".join(lines))


def front_block(store: "Skills") -> str:
    items = store.enabled("front")
    if not items:
        return ""
    parts, total = [], 0
    for s in items:
        full = store.get(s["name"]) or {}
        body = (full.get("body") or "").strip()
        if len(body) > FRONT_BODY_CLIP:
            body = body[:FRONT_BODY_CLIP] + "…"
        chunk = f"【{s['name']}】{s['description']}\n{body}"
        if total + len(chunk) > FRONT_TOTAL_CLIP:
            break
        parts.append(chunk)
        total += len(chunk)
    return "技能（照着做）：\n" + "\n".join(parts) if parts else ""


_store: Skills | None = None
_store_lock = threading.Lock()


def store() -> Skills:
    global _store
    with _store_lock:
        if _store is None:
            _store = Skills(config_mod.SUPPORT / "skills", _builtin_dir())
        return _store


def use_dir(root: Path, builtin: Path | None = None) -> Skills:
    """Point the store at another directory (tests)."""
    global _store
    with _store_lock:
        _store = Skills(root, builtin)
    return _store


def _plugin_dirs() -> list[tuple[Path, str, str]]:
    """(folder, "plugin:<id>", scope) for each skill of an enabled plugin (docs/11 §4.1)."""
    try:
        from .plugins import manager as plugins_mod
        pm = plugins_mod.peek()
        return pm.skill_dirs() if pm is not None else []
    except Exception:  # noqa: BLE001 — a broken plugin must not hide the user's skills
        log.exception("plugin skills unavailable")
        return []


def _builtin_dir() -> Path | None:
    here = Path(__file__).resolve()
    for p in (here.parents[2] / "skills", here.parents[1] / "skills"):   # repo/skills (dev) · Resources/genie/skills (release)
        if p.is_dir():
            return p
    return None
