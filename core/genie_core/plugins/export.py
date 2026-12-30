"""导出为插件 (docs/11 §6.6): the user's own custom tools, skills and a colour theme as one plugin folder — the
migration path from 工具与技能 to plugins.

    export_plugin(out_dir, pid=…, name=…, tools=[…], skills=[…], theme=…) → {path, id, tools, skills, theme,
                                                                              skipped, settings, warnings}
    genie plugin export <dir> --id com.me.kit --name 我的工具包 [--tools a,b] [--skills x,y] [--theme aurora] [--pack]
    plugins.export {dir?, id, name, tools, skills, theme, pack}

What goes in (validated with the same validator as any plugin before anything is reported done):

    custom tools   → contributes.tools, renamed <namespace>_<name> (plugin tool names carry the namespace; your
                     original tool stays as it is, so both can exist side by side). kind, description, params,
                     scopes, risk, timeout and category are kept. python: the code becomes tools/<name>.py with
                     `run(args)` (a tool written as `main(args)` or `result = …` gets a small run() shim). shell:
                     the command as is. http: url / method / headers / body as is.
    skills         → skills/<namespace>-<name>/ (the whole folder, SKILL.md frontmatter `name` updated, `author`
                     dropped) and contributes.skills with the skill's scope.
    theme          → contributes.theme: one of the app's built-in palettes (copied colours) or your own colours
                     ({name, ion, tide, orchid, ember}); id <plugin id>.theme.

What never goes in: settings.json, Keychain / 密钥库 values, API keys, tokens, environment values, your user name or
home folder. Concretely:

    - an http header or URL query parameter whose name looks secret (authorization, token, key, secret, password,
      cookie, …) has its literal value removed and replaced by `{{settings.<key>}}` — a new plugin setting (empty)
      you fill in after installing; it is listed under `settings` in the result and in the README
    - a python / shell tool or a skill whose text contains what looks like a literal secret (`api_key = "…"`,
      `Bearer …`, `sk-…`, `ghp_…`, `AKIA…`, `TOKEN=…`) is NOT exported: it is listed in `skipped` with the reason
      (move the value into a setting first)
    - your home folder in a shell command becomes `$HOME`; in python code or an http tool it makes the tool skipped
    - a tool that can't be a plugin tool (unknown kind, host written as a template) is skipped with the reason

Built-in tools and skills, plugin tools and skills aren't yours to export (refused with a message). The plugin gets
version 0.1.0, `genie: ">=<this Genie>"`, apiVersion 1 and exactly the permissions its contents need; no author
(your name stays on your Mac). A README.md explains what was exported and what to fill in.
"""
from __future__ import annotations

import json
import re
import shutil
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

from . import manifest as mf

# the app's built-in colour themes (apps/macos/Sources/OpenGenie/Stage/Theme.swift), for --theme <palette>
BUILTIN_PALETTES: dict[str, dict[str, str]] = {
    "starlight": {"name": "星光", "ion": "#7C8CFF", "tide": "#5EE6C8", "orchid": "#C48BFF", "ember": "#FFB48A"},
    "aurora": {"name": "极光", "ion": "#5EE6A8", "tide": "#6CCBFF", "orchid": "#A98BFF", "ember": "#FFD27A"},
    "sakura": {"name": "樱花", "ion": "#FF8FB8", "tide": "#7FD8E8", "orchid": "#C79BFF", "ember": "#FFC59A"},
    "amber": {"name": "琥珀", "ion": "#FFB85C", "tide": "#7DDDC0", "orchid": "#FF8FA8", "ember": "#FFE08A"},
    "ocean": {"name": "深海", "ion": "#4FA8FF", "tide": "#3EE0D0", "orchid": "#8C9BFF", "ember": "#FFB27A"},
    "neon": {"name": "霓虹", "ion": "#FF4FD8", "tide": "#3DFFB0", "orchid": "#9A6BFF", "ember": "#FFE14D"},
    "moon": {"name": "月白", "ion": "#D6DCEB", "tide": "#A8E6D6", "orchid": "#CBBEF2", "ember": "#F2D2B6"},
}

SECRET_NAME_RX = re.compile(r"(?i)(authori[sz]ation|api[_-]?key|apikey|access[_-]?key|secret|token|passw(or)?d|"
                            r"cookie|session|private[_-]?key|credential|^key$|[_-]key$|^x-api)")
SECRET_VALUE_RXS = [
    re.compile(r"""(?i)(api[_-]?key|apikey|access[_-]?key|secret|token|passw(?:or)?d|authorization|credential)\w*["']?\s*[:=]\s*["'][^"'\s{}]{6,}["']"""),
    re.compile(r"""(?i)\b[\w-]*(key|token|secret|password)\w*=(?!\$|\{\{)[^\s"'&;|]{8,}"""),
    re.compile(r"(?i)\bbearer\s+(?!\{\{)[A-Za-z0-9._~+/=-]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
TEMPLATE_ONLY_RX = re.compile(r"^\s*(\{\{\s*[A-Za-z0-9_.]+\s*\}\}\s*)+$")


class ExportError(Exception):
    pass


def looks_secret(text: str) -> str | None:
    """What in `text` looks like a literal secret (a short masked excerpt), or None."""
    for rx in SECRET_VALUE_RXS:
        m = rx.search(text or "")
        if m:
            s = m.group(0)
            return (s[:10] + "…") if len(s) > 10 else s
    return None


def _home_strings() -> list[str]:
    home = str(Path.home())
    out = [home]
    try:
        out.append(str(Path.home().resolve()))
    except OSError:
        pass
    return sorted({h for h in out if h and h != "/"}, key=len, reverse=True)


def _has_home(text: str) -> bool:
    return any(h in (text or "") for h in _home_strings())


def _sub_home(text: str) -> str:
    for h in _home_strings():
        text = text.replace(h, "$HOME")
    return text


def default_namespace(pid: str) -> str:
    last = pid.rsplit(".", 1)[-1]
    ns = re.sub(r"[^a-z0-9]", "", last.lower())
    ns = ns.lstrip("0123456789")[:16]
    return ns if mf.NS_RX.match(ns) else "exp"


def _setting_key(*parts: str) -> str:
    k = re.sub(r"[^a-z0-9_]+", "_", "_".join(parts).lower()).strip("_")
    k = re.sub(r"_+", "_", k)
    if not k or not k[0].isalpha():
        k = "s_" + k
    return k[:32].rstrip("_")


def _tool_name(ns: str, name: str) -> str:
    n = name if name.startswith(ns + "_") else f"{ns}_{name}"
    return n[:48].rstrip("_")


def _skill_name(ns: str, name: str) -> str:
    n = name if name.startswith(ns + "-") else f"{ns}-{name}"
    return n[:64].rstrip("-")


PY_SHIM = '''

# —— 导出为插件时加的：插件的 python 工具调用 run(args) ——
def run(args):
    _f = globals().get("main")
    return _f(args) if callable(_f) else globals().get("result")
'''


def _convert_tool(spec: dict, ns: str, pkg: Path, settings: list[dict], warnings: list[str]) -> tuple[dict | None, str | None]:
    """A custom tool → a plugin tool entry (files written under pkg), or (None, why it can't be exported)."""
    kind = spec.get("kind")
    new = _tool_name(ns, spec["name"])
    out: dict[str, Any] = {"name": new, "description": spec.get("description") or spec["name"], "kind": kind,
                           "params": spec.get("params") or {"type": "object", "properties": {}},
                           "scopes": [s for s in (spec.get("scopes") or ["brain"]) if s in mf.SCOPES] or ["brain"],
                           "risk": spec.get("risk") if spec.get("risk") in mf.RISKS else "L1",
                           "timeout": max(1, min(int(spec.get("timeout") or 30), 120))}
    cat = str(spec.get("category") or "").strip()
    if cat and cat != "自定义":
        out["category"] = cat[:12]
    if kind == "python":
        code = str(spec.get("code") or "")
        hit = looks_secret(code)
        if hit:
            return None, f"代码里像是直接写着密钥（{hit}）：先改成从设置读取再导出"
        if _has_home(code):
            return None, "代码里写着你的个人文件夹路径：改成相对路径或 os.path.expanduser('~/…') 再导出"
        if not re.search(r"^def\s+run\s*\(", code, re.M):
            code = code.rstrip() + "\n" + PY_SHIM
        rel = f"tools/{new}.py"
        (pkg / rel).parent.mkdir(parents=True, exist_ok=True)
        (pkg / rel).write_text(code if code.endswith("\n") else code + "\n", encoding="utf-8")
        out.update(entry=rel, function="run")
    elif kind == "shell":
        cmd = str(spec.get("command") or "")
        hit = looks_secret(cmd)
        if hit:
            return None, f"命令里像是直接写着密钥（{hit}）：先改成环境变量或插件设置再导出"
        if _has_home(cmd):
            cmd = _sub_home(cmd)
            warnings.append(f"工具 {new}：命令里的个人文件夹路径换成了 $HOME")
        out["command"] = cmd
    elif kind == "http":
        url = str(spec.get("url") or "")
        if _has_home(url):
            return None, "网址里有你的个人文件夹路径"
        host = mf.url_host(url) if re.match(r"^https?://", url, re.I) else None
        if host is None:
            return None, "网址的主机名不是直接写出来的（插件工具的主机名不能用模板，权限要按主机声明）"
        parts = urllib.parse.urlsplit(url)
        if parts.username or parts.password:
            return None, "网址里带着用户名 / 密码"
        if parts.query:   # secret-looking query parameters → settings
            q = []
            for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
                if SECRET_NAME_RX.search(k) and v and not TEMPLATE_ONLY_RX.match(v):
                    key = _setting_key(spec["name"], k)
                    settings.append({"key": key, "label": f"{spec['name']} · {k}"[:40], "type": "string", "default": "",
                                     "description": "导出时去掉了原来的值（看起来是密钥），安装后在这里重新填写"})
                    q.append(f"{urllib.parse.quote(k, safe='')}={{{{settings.{key}}}}}")
                else:
                    q.append(f"{urllib.parse.quote(k, safe='')}={urllib.parse.quote(v, safe='{}')}")
            url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(q), parts.fragment))
        headers = {}
        for k, v in (spec.get("headers") or {}).items():
            v = str(v)
            if (SECRET_NAME_RX.search(k) or looks_secret(v)) and v and not TEMPLATE_ONLY_RX.match(v):
                key = _setting_key(spec["name"], k)
                settings.append({"key": key, "label": f"{spec['name']} · {k}"[:40], "type": "string", "default": "",
                                 "description": "导出时去掉了原来的值（看起来是密钥），安装后在这里重新填写（整行值，如 Bearer xxx）"})
                headers[k] = f"{{{{settings.{key}}}}}"
            else:
                headers[k] = v
        body = str(spec.get("body") or "")
        hit = looks_secret(body)
        if hit:
            return None, f"请求体里像是直接写着密钥（{hit}）：先改成参数或设置再导出"
        out.update(url=url, method=str(spec.get("method") or "GET").upper(), headers=headers)
        if body:
            out["body"] = body
    else:
        return None, f"不认识的工具类型 {kind}"
    return out, None


def _copy_skill(src: Path, dst: Path, new: str, warnings: list[str]) -> str | None:
    """Copy a skill folder; returns why it can't be exported, or None."""
    from .. import skills as skills_mod
    files = []
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        if any(part.startswith(".") or part in mf.SKIP_NAMES for part in rel.parts):
            continue
        if p.is_symlink():
            return f"技能文件夹里有符号链接：{rel}"
        if p.is_file():
            if p.stat().st_size > mf.MAX_FILE:
                return f"文件太大：{rel}"
            files.append(rel)
    for rel in files:
        try:
            text = (src / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        hit = looks_secret(text)
        if hit:
            return f"{rel} 里像是直接写着密钥（{hit}）：先删掉再导出"
    dst.mkdir(parents=True, exist_ok=True)
    for rel in files:
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / rel, dst / rel)
    md = dst / "SKILL.md"
    meta, body = skills_mod.parse(md.read_text(encoding="utf-8", errors="replace"))
    meta["name"] = new
    if isinstance(meta.get("metadata"), dict):
        meta["metadata"] = {k: v for k, v in meta["metadata"].items() if k != "author"}
    md.write_text(skills_mod.render(meta, body), encoding="utf-8")
    if any(_has_home((dst / rel).read_text(encoding="utf-8", errors="ignore")) for rel in files if (dst / rel).suffix in (".md", ".txt", ".py", ".sh", ".json")):
        warnings.append(f"技能 {new}：文字里提到了你的个人文件夹路径，发给别人前看一眼")
    return None


def _theme(pid: str, theme: Any, name: str | None) -> dict:
    if isinstance(theme, str):
        pal = BUILTIN_PALETTES.get(theme.strip().lower())
        if pal is None:
            raise ExportError(f"没有叫 {theme} 的内置主题（可选：{', '.join(BUILTIN_PALETTES)}），或者给出四个颜色")
        t = {"name": (name or f"{pal['name']}·导出")[:12], **{k: pal[k] for k in mf.THEME_ROLES}}
    elif isinstance(theme, dict):
        t = {"name": str(theme.get("name") or name or "导出主题")[:12], **{k: theme.get(k) for k in mf.THEME_ROLES}}
    else:
        raise ExportError("theme 要么是内置主题名，要么是 {name, ion, tide, orchid, ember}")
    return {"id": f"{pid}.theme", **t}


def parse_theme_arg(text: str) -> Any:
    """CLI: `aurora` or `name=森林,ion=#6FB88A,tide=#…,orchid=#…,ember=#…`."""
    text = (text or "").strip()
    if "=" not in text:
        return text
    d = {}
    for part in text.split(","):
        k, _, v = part.partition("=")
        d[k.strip()] = v.strip()
    return d


def export_plugin(out_dir: str | Path, *, pid: str, name: str, namespace: str | None = None, version: str = "0.1.0",
                  description: str = "", tools: list[str] | None = None, skills: list[str] | None = None,
                  theme: Any = None, theme_name: str | None = None, force: bool = False) -> dict:
    from .. import skills as skills_mod
    from .. import toolbox as toolbox_mod
    pid = (pid or "").strip()
    if not mf.ID_RX.match(pid) or ".." in pid:
        raise ExportError("插件 id 要写成反向域名，如 com.yourname.kit（小写字母、数字、点、连字符）")
    if pid.startswith(mf.RESERVED_ID_PREFIXES):
        raise ExportError(f"{pid} 以保留前缀开头（{' / '.join(mf.RESERVED_ID_PREFIXES)}），换一个 id")
    name = (name or "").strip()
    if not name:
        raise ExportError("要给插件起个名字")
    ns = (namespace or default_namespace(pid)).strip()
    if not mf.NS_RX.match(ns):
        raise ExportError("命名空间要 2–16 个小写字母 / 数字、字母开头（如 kit）")
    tools, skills = list(tools or []), list(skills or [])
    if not tools and not skills and theme is None:
        raise ExportError("至少选一个工具、技能或主题")
    out = Path(str(out_dir)).expanduser()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        if not (force and out.is_dir() and (out / mf.MANIFEST).is_file()):
            raise ExportError(f"{out} 已经存在且不是空文件夹（只有之前导出的插件文件夹可以用 --force 覆盖）")

    box = toolbox_mod.store()
    sk = skills_mod.store()
    own_skills = sk.own_names()
    skipped: list[dict] = []
    warnings: list[str] = []
    settings: list[dict] = []
    tool_entries: list[dict] = []
    skill_entries: list[dict] = []
    mapping_tools: list[dict] = []
    mapping_skills: list[dict] = []

    tmp = Path(tempfile.mkdtemp(prefix="genie-export-"))
    try:
        pkg = tmp / "pkg"
        pkg.mkdir()
        for tname in tools:
            spec = box.custom_get(tname)
            if spec is None or spec.get("name") != tname:
                raise ExportError(f"没有叫 {tname} 的自定义工具（内置工具和插件工具不能导出）")
            entry, why = _convert_tool(spec, ns, pkg, settings, warnings)
            if entry is None:
                skipped.append({"kind": "tool", "name": tname, "reason": why})
                continue
            tool_entries.append(entry)
            mapping_tools.append({"from": tname, "to": entry["name"], "kind": entry["kind"]})
        for sname in skills:
            if own_skills.get(sname) != "user":
                raise ExportError(f"没有叫 {sname} 的技能是你自己的（内置技能和插件技能不能导出）")
            new = _skill_name(ns, sname)
            src = sk.root / sname
            item = sk.get(sname) or {}
            why = _copy_skill(src, pkg / "skills" / new, new, warnings)
            if why:
                shutil.rmtree(pkg / "skills" / new, ignore_errors=True)
                skipped.append({"kind": "skill", "name": sname, "reason": why})
                continue
            skill_entries.append({"name": new, "path": f"skills/{new}", "scope": item.get("scope") or "brain"})
            mapping_skills.append({"from": sname, "to": new})
        theme_entry = _theme(pid, theme, theme_name) if theme is not None else None
        if not tool_entries and not skill_entries and theme_entry is None:
            raise ExportError("选的东西都不能导出：" + "；".join(f"{x['name']}：{x['reason']}" for x in skipped))

        perms: set[str] = set()
        for t in tool_entries:
            perms.add("tools")
            if "front" in t["scopes"]:
                perms.add("front")
            if t["kind"] == "python":
                perms.add("exec:python")
            elif t["kind"] == "shell":
                perms.add("exec:shell")
            elif t["kind"] == "http":
                perms.add("network:" + (mf.url_host(t["url"]) or "").split(":")[0])
        for s in skill_entries:
            perms.add("skills")
            if s["scope"] in ("front", "both"):
                perms.add("front")
        if settings:
            perms.add("settings")
        if theme_entry:
            perms.add("theme")
        order = list(mf.PERMISSIONS)
        contributes: dict[str, Any] = {}
        if tool_entries:
            contributes["tools"] = tool_entries
        if skill_entries:
            contributes["skills"] = skill_entries
        if settings:
            contributes["settings"] = settings
        if theme_entry:
            contributes["theme"] = theme_entry
        manifest = {"schemaVersion": mf.SCHEMA_VERSION, "apiVersion": mf.API_VERSION, "id": pid, "namespace": ns, "name": name,
                    "version": version, "description": description or f"从「工具与技能」导出：{len(tool_entries)} 个工具、{len(skill_entries)} 个技能"
                    + ("、1 个主题" if theme_entry else ""), "genie": f">={mf.GENIE_VERSION}",
                    "permissions": sorted(perms, key=lambda p: (order.index(p) if p in order else len(order), p)),
                    "contributes": contributes}
        (pkg / mf.MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (pkg / "README.md").write_text(_readme(manifest, mapping_tools, mapping_skills, theme_entry, settings, skipped, warnings), encoding="utf-8")
        m = mf.validate_dir(pkg, taken=mf.Taken(), strict_time=True)   # ManifestError: nothing is written
        if out.exists():
            shutil.rmtree(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(pkg, out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {"ok": True, "path": str(out.resolve()), "id": pid, "name": name, "version": version, "namespace": ns,
            "hash": m["hash"], "permissions": m["permissions"], "summary_text": mf.summary_text(m),
            "tools": mapping_tools, "skills": mapping_skills, "theme": theme_entry, "settings": [s["key"] for s in settings],
            "skipped": skipped, "warnings": warnings}


def _readme(m: dict, tools: list[dict], skills: list[dict], theme: dict | None, settings: list[dict], skipped: list[dict],
            warnings: list[str]) -> str:
    out = [f"# {m['name']}", "", m["description"], "",
           "这个插件是从 OpenGenie「设置 › 工具与技能」导出的（docs/11 §6.6 导出为插件）。", ""]
    if tools:
        out += ["## 工具", ""] + [f"- `{t['to']}`（{t['kind']}）← 原来的自定义工具 `{t['from']}`" for t in tools] + [""]
    if skills:
        out += ["## 技能", ""] + [f"- `{s['to']}` ← 原来的技能 `{s['from']}`" for s in skills] + [""]
    if theme:
        out += ["## 主题", "", f"- {theme['name']}：{theme['ion']} · {theme['tide']} · {theme['orchid']} · {theme['ember']}", ""]
    if settings:
        out += ["## 安装后要填的设置", "", "下面这些值看起来是密钥，导出时去掉了；安装后在 设置 › 插件 › 本插件 里填写：", ""]
        out += [f"- `{s['key']}`：{s['label']}" for s in settings] + [""]
    if skipped:
        out += ["## 没有导出的", ""] + [f"- {x['name']}：{x['reason']}" for x in skipped] + [""]
    if warnings:
        out += ["## 注意", ""] + [f"- {w}" for w in warnings] + [""]
    out += ["## 安装 / 分发", "", "- 本机试用：`genie plugin dev <这个文件夹>`（开发模式，改了自动重载）",
            "- 打包：`genie plugin pack <这个文件夹>` → `.genieplugin`，别人在 设置 › 插件 里安装",
            "- 原来的自定义工具 / 技能还在；插件里的名字带了命名空间前缀，两者可以同时存在，确认插件好用后可以删掉原来的。",
            "", "导出不包含：settings.json、钥匙串 / 密钥库里的值、API Key、环境变量、你的用户名或个人文件夹路径。", ""]
    return "\n".join(out)
