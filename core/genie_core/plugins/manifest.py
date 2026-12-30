"""`genie-plugin.json`: parse, validate, normalise (docs/11 §3, §4, §7.1).

One validator for every path in: `python -m genie_core plugin validate <dir>`, installing (folder or `.genieplugin`),
loading at startup, and built-in plugins. It never installs anything. Errors are collected (not just the first) and
written so a person can fix them: which field, which file, who holds the name already.

    validate_dir(root, taken=Taken(...), source="installed") → normalised manifest dict (raises ManifestError)
    scan_package(root)        → files, total size, content hash (refuses symlinks, too many / too big files)
    extract_zip(path, dest)   → safe unzip of a `.genieplugin` (no absolute paths, `..`, symlinks, oversize)
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

MANIFEST = "genie-plugin.json"
SCHEMA_VERSION = 1
API_VERSION = 1
# The OpenGenie version that plugins are checked against (`genie` range). Plugins arrive with 0.4.
GENIE_VERSION = "0.4.0"

ID_RX = re.compile(r"^[a-z0-9][a-z0-9.-]{1,62}[a-z0-9]$")
NS_RX = re.compile(r"^[a-z][a-z0-9]{1,15}$")
SEMVER_RX = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")
SETTING_KEY_RX = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SKILL_RX = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
FN_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HOST_RX = re.compile(r"^(\*|[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*)(:\d{1,5})?$")

# Limits (docs/11 §3.1, §3.3)
MAX_TOOLS = 20
MAX_SKILLS = 20
MAX_SETTINGS = 20
MAX_COMMANDS = 10
MAX_RULES = 10
MAX_APPENDS = 10
MAX_RULE_CHARS = 200
BRAIN_PROMPT_CHARS = 4000
FRONT_PROMPT_CHARS = 1200
MAX_FILES = 500
MAX_TOTAL = 50 * 1024 * 1024         # unpacked
MAX_ZIP = 20 * 1024 * 1024           # packed
MAX_FILE = 2 * 1024 * 1024
MAX_ASSET = 10 * 1024 * 1024         # assets/ (icons, voices)
MAX_ICON = 128 * 1024
MAX_MANIFEST = 256 * 1024
SKIP_NAMES = {".DS_Store", "__pycache__", ".git", ".gitignore"}

PROMPT_TARGETS = {"persona": "brain", "brain_system": "brain", "front_task": "front"}
OVERRIDE_TARGETS = ("persona", "front_task")             # prompts.override: non-safety prompts only (docs/11 §11 #3)
SAFETY_PROMPTS = ("brain_system", "front_protocol")      # the safety rules and the O5 protocol: never replaced
OVERRIDE_ID_RX = re.compile(r"^[a-z0-9_-]{1,40}$")
OVERRIDE_CHARS = 20000
SETTING_TYPES = ("string", "text", "int", "float", "bool", "choice", "secret", "list", "path")
TOOL_KINDS = ("http", "python", "shell", "card")
SCOPES = ("brain", "front")
RISKS = ("L0", "L1", "L2")

# Permission → what the user is told (docs/11 §7.1). `high` ones are shown in red on the approval sheet.
PERMISSIONS: dict[str, tuple[str, bool]] = {
    "tools": ("给 Genie 增加新工具", False),
    "front": ("改变语音前台：加命令前缀、提示词或技能", False),
    "skills": ("增加技能（做事的方法说明）", False),
    "prompts:append": ("在 Genie 的提示词里追加说明和约定", False),
    "prompts:override": ("替换 Genie 的部分提示词", True),
    "cards": ("在桌面上显示卡片", False),
    "settings": ("增加自己的设置项", False),
    "settings:defaults": ("修改 Genie 内置设置的默认值", False),
    "automations": ("定时或按条件自动做事", False),
    "services": ("在这台 Mac 上运行后台服务", True),
    "connectors": ("创建连接器、收发连接器消息", False),
    "exec:python": ("运行插件自带的 Python 代码", True),
    "exec:shell": ("运行你电脑上的命令", True),
    "secrets": ("使用插件自己的密钥", True),
    "library": ("读写你的信息库", False),
    "memory": ("读写 Genie 的记忆", False),
    "notify": ("主动开口说话或发通知", False),
    "ui:settings": ("在设置页显示自己的面板", False),
    "theme": ("增加颜色主题", False),
    "voice": ("增加音色", False),
    "appearance": ("增加形象动作", False),
    "mcp": ("接入 MCP 服务器", True),
}
PREFIX_PERMISSIONS = {"network:": True, "events:": False, "secrets:": True}
EVENT_PERMISSION_TEXT = {"events:tasks": "知道 Genie 每个任务什么时候做完、结果如何",
                         "events:connectors": "看到连接器发来的消息和你给连接器的回答",
                         "events:settings": "知道你改了哪些 Genie 设置（不含密钥）",
                         "events:senses": "知道听 / 说 / 看 / 做 开关什么时候变化",
                         "events:*": "收到 Genie 的全部核心事件（任务、连接器、设置、感官）"}

# docs/11 §4.3: the core events a code plugin may subscribe to (contributes.events) and the permission each needs.
EVENT_TOPICS: dict[str, str | None] = {
    "task.finished": "events:tasks", "card.action": "cards", "connector.message": "events:connectors",
    "connector.reply": "events:connectors", "settings.changed": "events:settings", "sense.changed": "events:senses",
    "schedule": "automations", "lifecycle.startup": None, "lifecycle.shutdown": None,
}
MAX_AUTOMATIONS = 10
AUTOMATION_ID_RX = re.compile(r"^[a-z][a-z0-9_-]{0,47}$")

# Contribution points handled now (P0 + P1); the others are reserved names refused until their phase lands.
P0_CONTRIBUTIONS = ("tools", "front", "skills", "prompts", "settings", "cards", "cardSets", "services", "theme",
                    "events", "automations", "defaults", "voice", "appearance", "ui", "connectors")
LATER_CONTRIBUTIONS = {"onboarding": "P2", "mcp": "P3"}

# Ids only the official built-in plugins (repo plugins/, shipped in the app) may use.
RESERVED_ID_PREFIXES = ("genie.", "com.genie.")

# Built-in voice-front prefixes (o5/quick.py) a plugin command may never take (docs/11 §4.6).
BUILTIN_PREFIX_WORDS = ("查记忆", "回忆", "记住", "记一下", "记下", "改记忆", "修改记忆", "更新记忆", "忘掉", "忘记", "删记忆",
                        "用工具", "调用工具", "工具", "静默", "查信息库", "搜信息库", "存信息库", "存到信息库", "查对话",
                        "查聊天", "发飞书", "回复", "答复", "告诉", "转告", "recall", "remember", "forget", "reply")


class ManifestError(Exception):
    """The manifest or package doesn't pass. `errors` lists every problem (Chinese, actionable)."""

    def __init__(self, errors: list[str] | str):
        self.errors = [errors] if isinstance(errors, str) else list(errors)
        super().__init__("；".join(self.errors))

    def __str__(self) -> str:
        if len(self.errors) == 1:
            return self.errors[0]
        return "插件没通过检查：\n" + "\n".join(f"- {e}" for e in self.errors)


@dataclass
class Taken:
    """Names other parts of Genie hold already, each with who holds it (for the error message)."""
    tools: dict[str, str] = field(default_factory=dict)
    skills: dict[str, str] = field(default_factory=dict)
    prefixes: dict[str, str] = field(default_factory=dict)
    ids: dict[str, str] = field(default_factory=dict)
    services: dict[str, str] = field(default_factory=dict)   # card service names (services.json + other plugins)
    themes: dict[str, str] = field(default_factory=dict)
    defaults: dict[str, str] = field(default_factory=dict)   # built-in setting key → the plugin whose default it carries


# ---------------------------------------------------------------------------------------------------- versions

def parse_version(v: str) -> tuple[int, int, int, str] | None:
    m = SEMVER_RX.match(str(v or "").strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or ""


def _vkey(v: tuple[int, int, int, str]) -> tuple:
    return (v[0], v[1], v[2], 1 if not v[3] else 0, v[3])   # a release sorts after its pre-releases


def compare_versions(a: str, b: str) -> int:
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        raise ValueError("不是语义化版本")
    ka, kb = _vkey(pa), _vkey(pb)
    return (ka > kb) - (ka < kb)


def _partial(v: str) -> tuple[int, int, int, str] | None:
    parts = v.strip().split(".")
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts[: len(parts)]):
        return parse_version(v)
    nums = [int(p) for p in parts] + [0] * (3 - len(parts))
    return nums[0], nums[1], nums[2], ""


def check_range(rng: str) -> list[tuple[str, tuple]]:
    """`>=0.4.0`, `>=0.4 <1.0`, `^0.4.0`, `~1.2.0`, `0.4.x` / `*` → [(op, version)]; ValueError when unreadable."""
    rng = str(rng or "").strip()
    if not rng or rng in ("*", "x"):
        return []
    out: list[tuple[str, tuple]] = []
    for tok in re.split(r"[\s,]+", rng):
        if not tok:
            continue
        m = re.match(r"^(>=|<=|>|<|==|=|\^|~)?\s*v?([0-9][0-9A-Za-z.+-]*)$", tok)
        if not m:
            raise ValueError(tok)
        op, ver = m.group(1) or "=", m.group(2)
        if ver.endswith((".x", ".*")):
            base = ver[:-2]
            v = _partial(base)
            if v is None:
                raise ValueError(tok)
            out.append((">=", v))
            out.append(("<", (v[0] + 1, 0, 0, "") if base.count(".") == 0 else (v[0], v[1] + 1, 0, "")))
            continue
        v = _partial(ver)
        if v is None:
            raise ValueError(tok)
        if op == "^":
            upper = (v[0] + 1, 0, 0, "") if v[0] > 0 else (0, v[1] + 1, 0, "")
            out += [(">=", v), ("<", upper)]
        elif op == "~":
            out += [(">=", v), ("<", (v[0], v[1] + 1, 0, ""))]
        else:
            out.append(("==" if op in ("=", "==") else op, v))
    return out


def satisfies(version: str, rng: str) -> bool:
    pv = parse_version(version)
    if pv is None:
        return False
    k = _vkey(pv)
    for op, v in check_range(rng):
        kv = _vkey(v)
        ok = {">=": k >= kv, ">": k > kv, "<=": k <= kv, "<": k < kv, "==": k == kv}[op]
        if not ok:
            return False
    return True


# ---------------------------------------------------------------------------------------------------- package safety

def _rel_ok(rel: str) -> bool:
    if not rel or "\\" in rel or "\x00" in rel:
        return False
    p = PurePosixPath(rel)
    return not p.is_absolute() and ".." not in p.parts and not rel.startswith("~")


def _skipped(rel_parts: tuple[str, ...]) -> bool:
    return any(part in SKIP_NAMES for part in rel_parts)


def scan_package(root: Path) -> dict:
    """Every file in the package (sorted), the total size and a content hash; refuses symlinks and oversize."""
    root = Path(root)
    if not root.is_dir():
        raise ManifestError(f"找不到插件文件夹：{root}")
    errors: list[str] = []
    files: list[tuple[str, int, str]] = []
    total = 0
    for p in sorted(root.rglob("*")):
        rel_parts = p.relative_to(root).parts
        if _skipped(rel_parts):
            continue
        rel = "/".join(rel_parts)
        if p.is_symlink():
            errors.append(f"包里不能有符号链接：{rel}")
            continue
        if p.is_dir():
            continue
        if not p.is_file():
            errors.append(f"包里有不是普通文件的东西：{rel}")
            continue
        size = p.stat().st_size
        cap = MAX_ASSET if rel_parts[0] == "assets" else MAX_FILE
        if size > cap:
            errors.append(f"文件太大：{rel}（{size // 1024} KB，上限 {cap // 1024 // 1024} MB）")
            continue
        total += size
        files.append((rel, size, hashlib.sha256(p.read_bytes()).hexdigest()))
        if len(files) > MAX_FILES:
            errors.append(f"文件太多（超过 {MAX_FILES} 个）")
            break
    if total > MAX_TOTAL:
        errors.append(f"插件总大小 {total // 1024 // 1024} MB，超过上限 {MAX_TOTAL // 1024 // 1024} MB")
    if errors:
        raise ManifestError(errors)
    h = hashlib.sha256()
    for rel, _, digest in files:
        h.update(f"{rel}\x00{digest}\n".encode())
    return {"files": [{"path": r, "size": s, "sha256": d} for r, s, d in files], "total": total,
            "hash": "sha256:" + h.hexdigest()}


def extract_zip(path: Path, dest: Path) -> Path:
    """Unpack a `.genieplugin` into `dest` safely; returns the folder holding `genie-plugin.json` (the zip may wrap it
    in one top-level folder)."""
    path, dest = Path(path), Path(dest)
    if not path.is_file():
        raise ManifestError(f"找不到插件包：{path}")
    if path.stat().st_size > MAX_ZIP:
        raise ManifestError(f"插件包太大（上限 {MAX_ZIP // 1024 // 1024} MB）")
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ManifestError(f"{path.name} 不是有效的 .genieplugin（zip）文件") from None
    errors: list[str] = []
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES + 50:
            raise ManifestError(f"插件包里文件太多（上限 {MAX_FILES} 个）")
        total = 0
        for zi in infos:
            name = zi.filename
            mode = zi.external_attr >> 16
            if not _rel_ok(name.rstrip("/")):
                errors.append(f"插件包里有不安全的路径：{name}（不能是绝对路径或含 ..）")
                continue
            if stat.S_ISLNK(mode):
                errors.append(f"插件包里不能有符号链接：{name}")
                continue
            if zi.is_dir():
                continue
            parts = PurePosixPath(name).parts
            cap = MAX_ASSET if "assets" in parts[:2] else MAX_FILE
            if zi.file_size > cap:
                errors.append(f"插件包里的文件太大：{name}")
            total += zi.file_size
        if total > MAX_TOTAL:
            errors.append(f"插件包解压后超过 {MAX_TOTAL // 1024 // 1024} MB")
        if errors:
            raise ManifestError(errors)
        dest.mkdir(parents=True, exist_ok=True)
        base = dest.resolve()
        written = 0
        for zi in infos:
            if zi.is_dir():
                continue
            target = (dest / zi.filename).resolve()
            if base not in target.parents:
                raise ManifestError(f"插件包里有不安全的路径：{zi.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(zi) as src, open(target, "wb") as out:
                while chunk := src.read(65536):
                    written += len(chunk)
                    if written > MAX_TOTAL:   # the sizes in the zip lied
                        raise ManifestError(f"插件包解压后超过 {MAX_TOTAL // 1024 // 1024} MB")
                    out.write(chunk)
            target.chmod(0o644)   # no executable bits from the archive
    if (dest / MANIFEST).is_file():
        return dest
    subs = [d for d in dest.iterdir() if d.is_dir() and d.name not in SKIP_NAMES]
    if len(subs) == 1 and (subs[0] / MANIFEST).is_file():
        return subs[0]
    raise ManifestError(f"插件包里没有 {MANIFEST}")


def _file(root: Path, rel: Any, what: str, errors: list[str], *, suffix: tuple[str, ...] = (), is_dir: bool = False) -> Path | None:
    """A path inside the package that exists, or None (and an error)."""
    if not isinstance(rel, str) or not rel.strip():
        errors.append(f"{what}：要写包内的相对路径")
        return None
    rel = rel.strip().rstrip("/")
    if not _rel_ok(rel):
        errors.append(f"{what}：路径 {rel} 不安全（不能是绝对路径、不能含 ..）")
        return None
    p = root / rel
    cur = root
    for part in PurePosixPath(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            errors.append(f"{what}：{rel} 是符号链接，不允许")
            return None
    try:
        inside = root.resolve() in p.resolve().parents
    except OSError:
        inside = False
    if not inside:
        errors.append(f"{what}：{rel} 在插件文件夹外面")
        return None
    if is_dir:
        if not p.is_dir():
            errors.append(f"{what}：包里没有文件夹 {rel}")
            return None
    elif not p.is_file():
        errors.append(f"{what}：包里没有文件 {rel}")
        return None
    if suffix and p.suffix.lower() not in suffix:
        errors.append(f"{what}：{rel} 应该是 {' / '.join(suffix)} 文件")
        return None
    return p


# ---------------------------------------------------------------------------------------------------- validation

def _str(m: dict, key: str, errors: list[str], what: str, *, required: bool = True, max_len: int = 400) -> str:
    v = m.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errors.append(f"缺少 {what}（字段 {key}）")
        return ""
    if not isinstance(v, str):
        errors.append(f"{what}（{key}）应该是文字")
        return ""
    v = v.strip()
    if len(v) > max_len:
        errors.append(f"{what}（{key}）太长了，最多 {max_len} 字")
        v = v[:max_len]
    return v


def permission_text(perm: str) -> tuple[str, bool]:
    """A permission in plain words, and whether it is high-risk."""
    if perm in PERMISSIONS:
        return PERMISSIONS[perm]
    if perm == "network:*":
        return "访问任意网站", True
    if perm.startswith("network:"):
        return f"访问 {perm[8:]}", True
    if perm in EVENT_PERMISSION_TEXT:
        return EVENT_PERMISSION_TEXT[perm], False
    if perm.startswith("events:"):
        return f"收到 Genie 的 {perm[7:]} 事件", False
    if perm.startswith("secrets:"):
        return f"使用你密钥库里的「{perm[8:]}」", True
    return perm, False


def _v6_host_ok(host: str) -> bool:
    """`[v6]` or `[v6]:port` — the bracketed IPv6 form of network:<host>."""
    m = re.match(r"^\[([0-9a-f:.]+)\](?::(\d{1,5}))?$", host)
    if not m:
        return False
    try:
        ipaddress.IPv6Address(m.group(1))
    except ValueError:
        return False
    return m.group(2) is None or 0 < int(m.group(2)) < 65536


def _check_permission(perm: Any) -> str | None:
    if not isinstance(perm, str) or not perm.strip():
        return "permissions 里每一项都应该是文字"
    perm = perm.strip()
    if perm in PERMISSIONS:
        return None
    if perm.startswith("network:"):
        host = perm[8:].lower()
        if not host or not (HOST_RX.match(host) or _v6_host_ok(host)):
            return f"权限 {perm} 的主机名不对（写成 network:api.example.com 或 network:*）"
        return None
    if perm.startswith(("events:", "secrets:")) and len(perm.split(":", 1)[1]) >= 1:
        return None
    return f"不认识的权限：{perm}"


def _host_allowed(host: str, perms: set[str]) -> bool:
    if "network:*" in perms:
        return True
    host = host.lower()
    for p in perms:
        if not p.startswith("network:"):
            continue
        allowed = p[8:].lower()
        if allowed == host or (":" not in allowed and host.split(":")[0] == allowed):
            return True
    return False


def url_host(url: str) -> str | None:
    """The host[:port] of a tool URL; None when the host part has a template or is missing."""
    m = re.match(r"^https?://([^/?#]*)", url.strip(), re.I)
    if not m:
        return None
    netloc = m.group(1)
    if "{{" in netloc or "@" in netloc or not netloc:
        return None
    return netloc.lower()


def _norm_scopes(v: Any, errors: list[str], what: str) -> list[str]:
    if v is None:
        return ["brain"]
    if isinstance(v, str):
        v = ["brain", "front"] if v == "both" else [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        errors.append(f"{what}：scopes 应该是 [\"brain\"]、[\"front\"] 或两者")
        return ["brain"]
    bad = [x for x in v if x not in SCOPES]
    if bad:
        errors.append(f"{what}：scopes 里的 {', '.join(bad)} 不认识（只能是 brain / front）")
    out = [s for s in SCOPES if s in v]
    if not out:
        errors.append(f"{what}：scopes 至少要有 brain 或 front")
        return ["brain"]
    return out


def _tools(c: Any, root: Path, ns: str, perms: set[str], need: set[str], taken: Taken, errors: list[str],
           templates: dict[str, dict] | None = None, runtime: dict | None = None) -> list[dict]:
    from .. import toolbox as toolbox_mod
    if not isinstance(c, list):
        errors.append("contributes.tools 应该是一个列表")
        return []
    if len(c) > MAX_TOOLS:
        errors.append(f"工具太多了：{len(c)} 个，一个插件最多 {MAX_TOOLS} 个")
    out: list[dict] = []
    seen: set[str] = set()
    rx = re.compile(rf"^{re.escape(ns)}_[a-z0-9_]+$")
    for i, t in enumerate(c[:MAX_TOOLS]):
        where = f"工具 #{i + 1}"
        if not isinstance(t, dict):
            errors.append(f"{where} 应该是一个对象")
            continue
        name = str(t.get("name") or "").strip()
        where = f"工具 {name or '#' + str(i + 1)}"
        n_err = len(errors)
        if not rx.match(name) or len(name) > 48:
            errors.append(f"{where}：工具名要以命名空间开头，写成 {ns}_xxx（小写字母、数字、下划线，最长 48 个字符）")
        elif name in seen:
            errors.append(f"{where}：这个插件里有两个同名工具")
        elif name in taken.tools:
            errors.append(f"{where}：名字已经被 {taken.tools[name]} 占用了，换个名字")
        seen.add(name)
        desc = str(t.get("description") or "").strip()
        if len(desc) < 4:
            errors.append(f"{where}：要写清楚描述（做什么、什么时候用，至少 4 个字）")
        kind = t.get("kind")
        if kind not in TOOL_KINDS:
            errors.append(f"{where}：kind 只能是 http / python / shell / card")
            continue
        tpl = None
        if kind == "card":
            tpl = (templates or {}).get(str(t.get("card") or ""))
            if tpl is None:
                errors.append(f"{where}：card 要写本插件 contributes.cards 里的模板 id（没有 {t.get('card') or '（空）'}）")
                continue
        try:
            params = toolbox_mod._schema(t.get("params") if t.get("params") is not None or tpl is None else _slot_params(tpl))
        except toolbox_mod.ToolboxError as e:
            errors.append(f"{where}：{e}")
            params = {"type": "object", "properties": {}}
        scopes = _norm_scopes(t.get("scopes"), errors, where)
        risk = t.get("risk", "L1")
        if risk not in RISKS:
            errors.append(f"{where}：risk 只能是 L0 / L1 / L2")
            risk = "L1"
        try:
            timeout = int(t.get("timeout") or 30)
        except (TypeError, ValueError):
            errors.append(f"{where}：timeout 应该是秒数")
            timeout = 30
        if not 1 <= timeout <= 120:
            errors.append(f"{where}：timeout 要在 1–120 秒之间")
            timeout = max(1, min(timeout, 120))
        spec: dict[str, Any] = {"name": name, "description": desc[:2000], "kind": kind, "params": params,
                                "scopes": scopes, "risk": risk, "timeout": timeout,
                                "category": (str(t.get("category") or "").strip())[:12]}
        need.add("tools")
        if "front" in scopes:
            need.add("front")
        if kind == "http":
            url = str(t.get("url") or "").strip()
            host = url_host(url) if re.match(r"^https?://", url, re.I) else None
            if not re.match(r"^https?://", url, re.I):
                errors.append(f"{where}：url 要以 http:// 或 https:// 开头")
            elif host is None:
                errors.append(f"{where}：url 的主机名要直接写出来（主机部分不能用 {{{{参数}}}} 模板）")
            elif not _host_allowed(host, perms):
                errors.append(f"{where}：要访问 {host}，permissions 里得声明 network:{host.split(':')[0]}（或 network:*）")
            method = str(t.get("method") or "GET").upper()
            if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                errors.append(f"{where}：method 只能是 GET / POST / PUT / PATCH / DELETE")
            headers = t.get("headers") or {}
            if not isinstance(headers, dict):
                errors.append(f"{where}：headers 应该是对象")
                headers = {}
            spec.update(url=url, method=method, headers={str(k): str(v) for k, v in headers.items()},
                        body=t.get("body") if isinstance(t.get("body"), str) else (json.dumps(t["body"], ensure_ascii=False) if t.get("body") else ""))
            if host:
                need.add("network:" + host.split(":")[0])
        elif kind == "card":
            assert tpl is not None
            spec["card"] = tpl["id"]
            need.add("cards")
        elif kind == "python":
            # With `runtime` the tool runs in the plugin's plugin-host: its handler is `@plugin.tool("name")` in the
            # runtime entry (no `entry` needed), or — when `entry` is given — that file's `function` (run(args) or
            # run(ctx, args)). Without `runtime` it is P1's one-shot subprocess and `entry` is required.
            has_entry = runtime is None or t.get("entry") not in (None, "")
            entry = _file(root, t.get("entry"), f"{where} 的 entry", errors, suffix=(".py",)) if has_entry else None
            fn = str(t.get("function") or "run")
            if not FN_RX.match(fn):
                errors.append(f"{where}：function 应该是一个函数名（默认 run）")
            if entry is not None:
                try:
                    compile(entry.read_text(encoding="utf-8"), str(entry), "exec")
                except SyntaxError as e:
                    errors.append(f"{where}：{t.get('entry')} 第 {e.lineno} 行有语法错误：{e.msg}")
                except (OSError, UnicodeDecodeError) as e:
                    errors.append(f"{where}：读不了 {t.get('entry')}：{e}")
            spec.update(entry=str(t.get("entry") or "").strip(), function=fn, host=runtime is not None)
            need.add("exec:python")
        else:
            cmd = str(t.get("command") or "").strip()
            if not cmd:
                errors.append(f"{where}：shell 工具要写 command")
            spec["command"] = cmd
            need.add("exec:shell")
        if len(errors) == n_err:
            out.append(spec)
    return out


def _slot_params(tpl: dict) -> dict:
    """A card tool without `params`: its template's slots, as the tool's JSON schema."""
    jtype = {"string": "string", "integer": "integer", "number": "number", "boolean": "boolean", "array": "array", "object": "object"}
    props, req = {}, []
    for name, d in (tpl.get("slots") or {}).items():
        p: dict[str, Any] = {"type": jtype[d["type"]], "description": d.get("description") or d.get("title") or name}
        if "default" in d:
            p["default"] = d["default"]
        if d.get("enum"):
            p["enum"] = d["enum"]
        props[name] = p
        if d.get("required") and "default" not in d:
            req.append(name)
    return {"type": "object", "properties": props, **({"required": req} if req else {})}


def _load_json(root: Path, rel: Any, what: str, errors: list[str]) -> tuple[str, Any] | None:
    from . import cards as cards_mod
    p = _file(root, rel, what, errors, suffix=(".json",))
    if p is None:
        return None
    if p.stat().st_size > cards_mod.MAX_TEMPLATE:
        errors.append(f"{what}：{rel} 太大了（上限 {cards_mod.MAX_TEMPLATE // 1024} KB）")
        return None
    try:
        return str(rel).strip(), json.loads(p.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        errors.append(f"{what}：{rel} 不是合法的 JSON（{getattr(e, 'msg', e)}）")
        return None


def _cards(c: Any, root: Path, ns: str, own_tools: set[str], need: set[str], errors: list[str]) -> list[dict]:
    """Card templates: {id, title, description, sigil, file, slots} → the template spec loaded and checked."""
    from . import cards as cards_mod
    if not isinstance(c, list):
        errors.append("contributes.cards 应该是一个列表")
        return []
    if len(c) > cards_mod.MAX_CARDS:
        errors.append(f"卡片模板太多了：{len(c)} 个，一个插件最多 {cards_mod.MAX_CARDS} 个")
    out, seen = [], set()
    for i, t in enumerate(c[:cards_mod.MAX_CARDS]):
        if not isinstance(t, dict):
            errors.append(f"卡片模板 #{i + 1} 应该是一个对象")
            continue
        tid = str(t.get("id") or "").strip()
        where = f"卡片模板 {tid or '#' + str(i + 1)}"
        n_err = len(errors)
        if not cards_mod.CARD_ID_RX.match(tid):
            errors.append(f"{where}：id 只能用小写字母、数字和连字符（最长 40）")
        elif tid in seen:
            errors.append(f"{where}：这个插件里有两个同 id 的卡片模板")
        seen.add(tid)
        slots = cards_mod.normalize_slots(t.get("slots"), where, errors)
        loaded = _load_json(root, t.get("file"), f"{where} 的 file", errors)
        if loaded is not None:
            cards_mod.check_template(loaded[1], slots, where, errors, own_tools=own_tools, ns=ns)
        need.add("cards")
        if len(errors) == n_err and loaded is not None:
            out.append({"id": tid, "title": str(t.get("title") or loaded[1].get("title") or tid).strip()[:40],
                        "description": str(t.get("description") or "").strip()[:200], "sigil": str(t.get("sigil") or "")[:20],
                        "file": loaded[0], "slots": slots, "spec": loaded[1]})
    return out


def _card_sets(c: Any, root: Path, ns: str, templates: dict[str, dict], own_tools: set[str], need: set[str],
               errors: list[str]) -> list[dict]:
    """Card sets (presets): {id, title, description, file, autoShow} → the set file loaded, its cards filled in."""
    from . import cards as cards_mod
    if not isinstance(c, list):
        errors.append("contributes.cardSets 应该是一个列表")
        return []
    if len(c) > cards_mod.MAX_SETS:
        errors.append(f"卡片整套太多了：{len(c)} 套，一个插件最多 {cards_mod.MAX_SETS} 套")
    out, seen = [], set()
    for i, t in enumerate(c[:cards_mod.MAX_SETS]):
        if not isinstance(t, dict):
            errors.append(f"卡片整套 #{i + 1} 应该是一个对象")
            continue
        sid = str(t.get("id") or "").strip()
        where = f"卡片整套 {sid or '#' + str(i + 1)}"
        n_err = len(errors)
        if not cards_mod.CARD_ID_RX.match(sid):
            errors.append(f"{where}：id 只能用小写字母、数字和连字符（最长 40）")
        elif sid in seen:
            errors.append(f"{where}：这个插件里有两套同 id 的卡片")
        seen.add(sid)
        if "autoShow" in t and not isinstance(t["autoShow"], bool):
            errors.append(f"{where}：autoShow 应该是 true / false")
        loaded = _load_json(root, t.get("file"), f"{where} 的 file", errors)
        preset = cards_mod.check_preset(loaded[1], where, errors, templates=templates, own_tools=own_tools, ns=ns) if loaded else {}
        need.add("cards")
        if len(errors) == n_err and loaded is not None:
            out.append({"id": sid, "title": str(t.get("title") or preset.get("title") or sid).strip()[:40],
                        "description": str(t.get("description") or "").strip()[:200], "file": loaded[0],
                        "autoShow": bool(t.get("autoShow")), "preset": preset})
    return out


# The app's own colour themes (apps/macos/Sources/OpenGenie/Stage/Theme.swift): a plugin theme can't take their ids.
BUILTIN_THEMES = ("starlight", "aurora", "sakura", "amber", "ocean", "neon", "moon")
THEME_ROLES = ("ion", "tide", "orchid", "ember")   # body · listening/working · thinking · speaking/confirming
COLOR_RX = re.compile(r"^#[0-9A-Fa-f]{6}$")
THEME_ID_RX = re.compile(r"^[a-z0-9][a-z0-9.-]{1,62}[a-z0-9]$")


def _theme(c: Any, need: set[str], taken: Taken, errors: list[str]) -> dict | None:
    """One colour theme, the same shape as the app's seven (docs/11 §4.2): id, name and the four role colours."""
    if not isinstance(c, dict):
        errors.append("contributes.theme 应该是对象：{\"id\", \"name\", \"ion\", \"tide\", \"orchid\", \"ember\"}")
        return None
    n_err = len(errors)
    tid = str(c.get("id") or "").strip()
    if not THEME_ID_RX.match(tid) or ".." in tid:
        errors.append("主题：id 要 3–64 个字符，只用小写字母、数字、点和连字符（如 com.acme.forest）")
    elif tid in BUILTIN_THEMES:
        errors.append(f"主题：id {tid} 是内置主题的名字，换一个（推荐带上插件 id，如 com.acme.forest）")
    elif tid in taken.themes:
        errors.append(f"主题：id {tid} 已经被 {taken.themes[tid]} 占用了")
    name = c.get("name")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 12:
        errors.append("主题：name 要写 1–12 个字的名字（显示在 设置 › 形象 › 颜色主题）")
    colors = {}
    for role in THEME_ROLES:
        v = c.get(role)
        if v is None:
            errors.append(f"主题：缺少 {role} 颜色（四个角色色 ion / tide / orchid / ember 都要写）")
        elif not isinstance(v, str) or not COLOR_RX.match(v.strip()):
            errors.append(f"主题：{role} 的颜色 {v!r} 不对，要写成 #RRGGBB（如 #6FB88A）")
        else:
            colors[role] = v.strip().upper()
    unknown = set(c) - {"id", "name", "description", *THEME_ROLES}
    if unknown:
        errors.append(f"主题里不认识：{', '.join(sorted(unknown))}")
    need.add("theme")
    if len(errors) != n_err:
        return None
    return {"id": tid, "name": name.strip(), **colors}


MAX_VOICES = 10
VOICE_ID_RX = re.compile(r"^[a-z0-9_-]{1,32}$")
VOICE_SUFFIXES = (".wav", ".mp3", ".m4a")


def audio_kind(head: bytes) -> str | None:
    """"wav" / "mp3" / "m4a" from a file's first bytes (None: not an audio file we take)."""
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"ID3" or (len(head) >= 2 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0):
        return "mp3"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "m4a"
    return None


def _voices(c: Any, root: Path, pid: str, need: set[str], errors: list[str]) -> list[dict]:
    """`contributes.voice` (docs/11 §4.2, P2-4): reference clips the voice front can copy, each with its licence and
    where it comes from. Registered as `plugin:<plugin id>:<voice id>` in the voice list (never replacing a built-in
    or the user's own); the clip goes through the same clean-up as 设置 › 声音 › 导入 when the plugin is switched on."""
    if not isinstance(c, list):
        errors.append("contributes.voice 应该是列表：[{\"id\", \"name\", \"file\", \"license\", \"source\"}]")
        return []
    if len(c) > MAX_VOICES:
        errors.append(f"音色最多 {MAX_VOICES} 个")
    out: list[dict] = []
    seen: set[str] = set()
    for i, v in enumerate(c[:MAX_VOICES]):
        where = f"音色 #{i + 1}"
        if not isinstance(v, dict):
            errors.append(f"{where} 应该是对象")
            continue
        n_err = len(errors)
        unknown = set(v) - {"id", "name", "desc", "lang", "file", "license", "source"}
        if unknown:
            errors.append(f"{where} 里不认识：{', '.join(sorted(unknown))}")
        vid = v.get("id")
        if not isinstance(vid, str) or not VOICE_ID_RX.match(vid):
            errors.append(f"{where}：id 只能用小写字母、数字、_ 和 -（1–32 个字符）")
            vid = ""
        elif vid in seen:
            errors.append(f"{where}：id {vid} 重复了")
        seen.add(vid)
        where = f"音色 {vid or '#' + str(i + 1)}"
        name = v.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
            errors.append(f"{where}：name 要写 1–40 个字的名字（显示在 设置 › 声音）")
        for key, cap in (("desc", 80), ("lang", 8)):
            if v.get(key) is not None and (not isinstance(v[key], str) or len(v[key].strip()) > cap):
                errors.append(f"{where}：{key} 应该是不超过 {cap} 字的文字")
        for key, what in (("license", "许可（如 CC-BY-4.0、自录授权）"), ("source", "来源（网址或说明）")):
            x = v.get(key)
            if not isinstance(x, str) or not x.strip():
                errors.append(f"{where}：必须写 {key}：{what}")
            elif len(x.strip()) > (80 if key == "license" else 300):
                errors.append(f"{where}：{key} 太长了")
        rel = v.get("file")
        p = None
        if not isinstance(rel, str) or not rel.strip().startswith("assets/"):
            errors.append(f"{where}：file 要写包内 assets/ 下的音频（.wav / .mp3 / .m4a）")
        else:
            p = _file(root, rel, f"{where} 的 file", errors, suffix=VOICE_SUFFIXES)
        digest = ""
        if p is not None:
            data = p.read_bytes()
            if not data:
                errors.append(f"{where}：{rel} 是空文件")
            elif len(data) > MAX_ASSET:
                errors.append(f"{where}：{rel} 太大了（上限 {MAX_ASSET // 1024 // 1024} MB）")
            elif audio_kind(data[:16]) is None:
                errors.append(f"{where}：{rel} 不是 WAV / MP3 / M4A 音频")
            digest = hashlib.sha256(data).hexdigest()
        need.add("voice")
        if len(errors) == n_err:
            out.append({"id": vid, "full": f"plugin:{pid}:{vid}", "name": name.strip(), "desc": (v.get("desc") or "").strip(),
                        "lang": (v.get("lang") or "").strip(), "file": rel.strip(), "sha256": digest,
                        "license": v["license"].strip(), "source": v["source"].strip()})
    return out


PANEL_SUFFIXES = (".html", ".htm")
MAX_PANEL = 200 * 1024


def _ui(c: Any, root: Path, need: set[str], errors: list[str]) -> dict:
    """`contributes.ui` (docs/11 §4.2, P2-4): v1 is the rich settings panel only —
    `{"settings": {"panel": "panel.html", "title": "…"}}`. The panel is one self-contained HTML file in the package
    (≤ 200 KB, UTF-8); the settings page shows it in a sandboxed iframe (scripts only, no same-origin, a CSP that
    blocks every network request) whose only way out is the `GenieSettings` bridge to this plugin's own settings.
    Its sha256 is kept so `plugins.panel` serves exactly the approved bytes."""
    if not isinstance(c, dict):
        errors.append("contributes.ui 应该是对象：{\"settings\": {\"panel\": \"panel.html\"}}")
        return {}
    unknown = set(c) - {"settings"}
    if unknown:
        errors.append(f"contributes.ui 里不认识：{', '.join(sorted(unknown))}（这个版本只支持 settings 面板）")
    st = c.get("settings")
    if st is None:
        if not unknown:
            errors.append("contributes.ui 要写 settings：{\"panel\": \"panel.html\"}")
        return {}
    if not isinstance(st, dict):
        errors.append("contributes.ui.settings 应该是对象：{\"panel\": \"panel.html\", \"title\": \"…\"}")
        return {}
    unknown = set(st) - {"panel", "title"}
    if unknown:
        errors.append(f"contributes.ui.settings 里不认识：{', '.join(sorted(unknown))}")
    need.add("ui:settings")
    title = st.get("title")
    if title is not None and (not isinstance(title, str) or not title.strip() or len(title.strip()) > 40):
        errors.append("contributes.ui.settings.title 应该是 1–40 个字")
        title = None
    n_err = len(errors)
    p = _file(root, st.get("panel"), "设置面板 contributes.ui.settings.panel", errors, suffix=PANEL_SUFFIXES)
    if p is None:
        return {}
    data = p.read_bytes()
    if not data.strip():
        errors.append(f"设置面板 {st['panel']} 是空文件")
    elif len(data) > MAX_PANEL:
        errors.append(f"设置面板 {st['panel']} 太大了（上限 {MAX_PANEL // 1024} KB，只能是一个自带样式和脚本的 HTML 文件）")
    else:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"设置面板 {st['panel']} 要用 UTF-8 编码")
    if len(errors) != n_err:
        return {}
    out = {"panel": st["panel"].strip().rstrip("/"), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    if title:
        out["title"] = title.strip()
    return {"settings": out}


MAX_CONNECTOR_TEMPLATES = 5
MAX_TEMPLATE_TRIGGERS = 10
CONNECTOR_ID_RX = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
TRIGGER_NAME_RX = re.compile(r"^[\w.\-:/一-鿿]+$")   # the same rule as connectors/store._trigger
CONNECTOR_KEYS = {"id", "name", "description", "color", "triggers", "perms", "callback_url"}
TRIGGER_KEYS = {"name", "kind", "description", "level"}


def _connectors(c: Any, need: set[str], errors: list[str]) -> list[dict]:
    """`contributes.connectors` (docs/11 §4.4, P2-4): connector templates — pure declarations. Nothing is created on
    install or enable; the user clicks 「添加连接器」 (设置 › 连接) and a normal connector is made from the template (its
    own token, rate limits, permissions, audit), which then stays even if the plugin is switched off or removed.
    Tokens and secrets can't be declared (unknown keys are refused)."""
    from ..connectors.store import LEVELS, PERMS
    if not isinstance(c, list) or not c:
        errors.append("contributes.connectors 应该是非空列表：[{\"id\", \"name\", \"triggers\", \"perms\"}]")
        return []
    if len(c) > MAX_CONNECTOR_TEMPLATES:
        errors.append(f"连接器模板最多 {MAX_CONNECTOR_TEMPLATES} 个")
    out: list[dict] = []
    seen: set[str] = set()
    need.add("connectors")
    for i, t in enumerate(c[:MAX_CONNECTOR_TEMPLATES]):
        where = f"连接器模板 #{i + 1}"
        if not isinstance(t, dict):
            errors.append(f"{where} 应该是对象")
            continue
        n_err = len(errors)
        unknown = set(t) - CONNECTOR_KEYS
        if unknown:
            errors.append(f"{where} 里不认识：{', '.join(sorted(unknown))}（令牌由 Genie 在你添加时生成，模板里不能写令牌或密钥）")
        tid = t.get("id")
        if not isinstance(tid, str) or not CONNECTOR_ID_RX.match(tid):
            errors.append(f"{where}：id 要小写字母开头，只用小写字母、数字、_ 和 -（1–32 个字符）")
            tid = ""
        elif tid in seen:
            errors.append(f"{where}：id {tid} 重复了")
        seen.add(tid)
        where = f"连接器模板 {tid or '#' + str(i + 1)}"
        name = t.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
            errors.append(f"{where}：name 要写 1–40 个字的名字")
            name = ""
        desc = t.get("description", "")
        if desc is None:
            desc = ""
        if not isinstance(desc, str) or len(desc.strip()) > 200:
            errors.append(f"{where}：description 应该是不超过 200 字的文字")
            desc = ""
        color = t.get("color")
        if color is not None and (not isinstance(color, str) or not COLOR_RX.match(color)):
            errors.append(f"{where}：color 要写 #RRGGBB")
            color = None
        cb = t.get("callback_url", "")
        if cb is None:
            cb = ""
        if not isinstance(cb, str) or (cb.strip() and not re.match(r"^https?://[^\s/]+", cb.strip())) or len(cb.strip()) > 500:
            errors.append(f"{where}：callback_url 要以 http:// 或 https:// 开头（不超过 500 字符），不需要就不写")
            cb = ""
        perms_raw = t.get("perms", {})
        perms: dict[str, bool] = {}
        if perms_raw is None:
            perms_raw = {}
        if not isinstance(perms_raw, dict):
            errors.append(f"{where}：perms 应该是对象，如 {{\"speak\": true, \"task\": false}}")
        else:
            for k, v in perms_raw.items():
                if k not in PERMS:
                    errors.append(f"{where}：perms 里不认识 {k}（只能是 {' / '.join(PERMS)}）")
                elif not isinstance(v, bool):
                    errors.append(f"{where}：perms.{k} 应该是 true / false")
                else:
                    perms[k] = v
        trig_raw = t.get("triggers", [])
        triggers: list[dict] = []
        if trig_raw is None:
            trig_raw = []
        if not isinstance(trig_raw, list):
            errors.append(f"{where}：triggers 应该是列表")
            trig_raw = []
        if len(trig_raw) > MAX_TEMPLATE_TRIGGERS:
            errors.append(f"{where}：触发器最多 {MAX_TEMPLATE_TRIGGERS} 个")
        tseen: set[str] = set()
        for j, tr in enumerate(trig_raw[:MAX_TEMPLATE_TRIGGERS]):
            tw = f"{where} 的触发器 #{j + 1}"
            if not isinstance(tr, dict):
                errors.append(f"{tw} 应该是对象：{{\"name\", \"kind\", \"description\", \"level\"}}")
                continue
            bad = set(tr) - TRIGGER_KEYS
            if bad:
                errors.append(f"{tw} 里不认识：{', '.join(sorted(bad))}")
            tn = tr.get("name")
            if not isinstance(tn, str) or not tn.strip() or len(tn.strip()) > 48 or not TRIGGER_NAME_RX.match(tn.strip()):
                errors.append(f"{tw}：name 要 1–48 个字符，只用字母、数字、汉字和 _ . - : /")
                continue
            tn = tn.strip()
            if tn in tseen:
                errors.append(f"{tw}：name {tn} 重复了")
            tseen.add(tn)
            kind = tr.get("kind", "in")
            if kind not in ("in", "action"):
                errors.append(f"{tw}：kind 只能是 in（它发来的事）或 action（Genie 可以让它做的事）")
                kind = "in"
            td = tr.get("description", "")
            if td is None:
                td = ""
            if not isinstance(td, str) or len(td.strip()) > 200:
                errors.append(f"{tw}：description 应该是不超过 200 字的文字")
                td = ""
            level = tr.get("level")
            if level is not None and level not in LEVELS:
                errors.append(f"{tw}：level 只能是 {' / '.join(LEVELS)}")
                level = None
            triggers.append({"name": tn, "kind": kind, "description": td.strip(),
                             "level": level or ("notify" if kind == "in" else "silent")})
        if len(errors) == n_err:
            item = {"id": tid, "name": name.strip(), "description": desc.strip(), "triggers": triggers, "perms": perms,
                    "callback_url": cb.strip()}
            if color:
                item["color"] = color.upper()
            out.append(item)
    return out


def connector_perms_text(perms: dict) -> list[str]:
    """A template's requested connector permissions in plain words (what differs from the defaults is what matters,
    but every switched-on one is listed)."""
    from ..connectors.store import DEFAULT_PERMS
    words = {"speak": "让 Genie 开口转告", "wake": "睡着时叫醒 Genie", "ask": "问你问题、等你回答", "card": "在桌面显示卡片",
             "task": "让 Genie 去做任务", "secret": "向你要密钥库里的条目（每次都要你验证）"}
    eff = {**DEFAULT_PERMS, **(perms or {})}
    return [words.get(k, k) for k, v in eff.items() if v]


# The app's idle acts (apps/macos/Sources/OpenGenie/Stage/Ember.swift, Ember.Act) and their names there.
IDLE_ACTS = {"music": "听歌", "sing": "哼歌", "read": "看书", "game": "打游戏", "juggle": "抛球", "bubble": "吹泡泡",
             "coffee": "喝咖啡", "stars": "看星星", "yoyo": "玩悠悠球", "stretch": "伸懒腰"}
MAX_IDLE_ACTS = 12
ACT_ID_RX = re.compile(r"^[a-z0-9_-]{1,32}$")


def _appearance(c: Any, pid: str, need: set[str], errors: list[str]) -> dict:
    """`contributes.appearance` (docs/11 §4.2, P2-4): pure data the app checks again and renders with its own code —
    never plugin Swift. v1 supports `idleActs` only: a named variation of one of the app's built-in idle acts
    (`base`), with its own length (`duration`, 4–120 s) and prop colour (`tint`, #RRGGBB). Skins and frame sequences
    are not supported yet and are refused rather than accepted and ignored."""
    if not isinstance(c, dict):
        errors.append("contributes.appearance 应该是对象：{\"idleActs\": [...]}")
        return {"idleActs": []}
    unknown = set(c) - {"idleActs"}
    if unknown:
        errors.append(f"contributes.appearance 里不认识：{', '.join(sorted(unknown))}（这个版本只支持 idleActs：待机小动作）")
    raw = c.get("idleActs")
    if not isinstance(raw, list) or not raw:
        errors.append("appearance.idleActs 应该是非空列表：[{\"id\", \"name\", \"base\", \"duration\"?, \"tint\"?}]")
        return {"idleActs": []}
    if len(raw) > MAX_IDLE_ACTS:
        errors.append(f"待机小动作最多 {MAX_IDLE_ACTS} 个")
    out: list[dict] = []
    seen: set[str] = set()
    for i, x in enumerate(raw[:MAX_IDLE_ACTS]):
        where = f"待机小动作 #{i + 1}"
        if not isinstance(x, dict):
            errors.append(f"{where} 应该是对象")
            continue
        n_err = len(errors)
        bad = set(x) - {"id", "name", "base", "duration", "tint"}
        if bad:
            errors.append(f"{where} 里不认识：{', '.join(sorted(bad))}（只能写 id / name / base / duration / tint）")
        aid = x.get("id")
        if not isinstance(aid, str) or not ACT_ID_RX.match(aid):
            errors.append(f"{where}：id 只能用小写字母、数字、_ 和 -（1–32 个字符）")
        elif aid in seen:
            errors.append(f"{where}：id {aid} 重复了")
        seen.add(str(aid))
        name = x.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 24:
            errors.append(f"{where}：name 要写 1–24 个字的名字（显示在 设置 › 性格 › 待机小动作）")
        base = x.get("base")
        if base not in IDLE_ACTS:
            errors.append(f"{where}：base 只能是内置小动作之一：{' / '.join(IDLE_ACTS)}")
        dur = x.get("duration")
        if dur is not None and (not isinstance(dur, (int, float)) or isinstance(dur, bool) or not 4 <= dur <= 120):
            errors.append(f"{where}：duration 要写 4 到 120 之间的秒数")
        tint = x.get("tint")
        if tint is not None and (not isinstance(tint, str) or not COLOR_RX.match(tint)):
            errors.append(f"{where}：tint 的颜色 {tint!r} 不对，要写成 #RRGGBB")
        if len(errors) == n_err:
            item = {"id": aid, "full": f"plugin:{pid}:{aid}", "name": name.strip(), "base": base}
            if dur is not None:
                item["duration"] = float(dur)
            if tint is not None:
                item["tint"] = tint.upper()
            out.append(item)
    need.add("appearance")
    return {"idleActs": out}


MAX_DEFAULTS = 20
# Built-in settings a plugin may never propose a default for (docs/11 §4.2 plugin defaults), on top of every secret,
# url and path setting: what connects Genie to the outside, runs commands, or widens what Genie may do on its own.
DEFAULTS_DENY_PREFIXES = ("connectors.", "shell.", "claude.", "feishu.", "plugin.", "plugins.")
DEFAULTS_DENY = {"front.enabled", "tools.self_manage", "settings.self_manage", "vault.enabled", "behavior.act_directly",
                 "front.voice", "front.ref_audio"}


def _defaults(c: Any, need: set[str], taken: Taken, errors: list[str]) -> list[dict]:
    """`contributes.defaults: {"brain.temperature": 0.5, "behavior.rules": ["…"]}` (docs/11 §4.2, P2-4): new defaults
    for built-in settings. Only keys of settings.SCHEMA, never secrets / urls / paths / the deny list; each value must
    pass that setting's own check. Nothing applies until the user approves each item; their own value always wins."""
    from .. import settings as settings_mod
    if not isinstance(c, dict):
        errors.append("contributes.defaults 应该是对象：{\"内置设置键\": 默认值, …}（如 {\"brain.temperature\": 0.5}）")
        return []
    if not c:
        errors.append("contributes.defaults 是空的")
        return []
    if len(c) > MAX_DEFAULTS:
        errors.append(f"contributes.defaults 最多 {MAX_DEFAULTS} 项（现在 {len(c)} 项）")
    out: list[dict] = []
    for key, v in list(c.items())[:MAX_DEFAULTS]:
        where = f"默认值 {key}"
        spec = settings_mod.SCHEMA.get(key) if isinstance(key, str) else None
        if spec is None:
            errors.append(f"{where}：没有这个内置设置（插件自己的设置写在 contributes.settings）"
                          if not str(key).startswith("plugin.") else f"{where}：插件不能改 plugin.* 的默认值")
            continue
        if spec.secret:
            errors.append(f"{where}：密钥类设置不能由插件设默认值")
            continue
        if spec.kind in ("url", "path") or key in DEFAULTS_DENY or key.startswith(DEFAULTS_DENY_PREFIXES):
            errors.append(f"{where}：「{spec.label}」关系到连接、命令或权限，插件不能改它的默认值")
            continue
        if key in taken.defaults:
            errors.append(f"{where}：「{spec.label}」的默认值已经由 {taken.defaults[key]} 设置了（同一项只能归一个插件）")
            continue
        try:
            value = settings_mod._coerce(spec, v)
        except settings_mod.Invalid as e:
            errors.append(f"{where}：值不对：{e}")
            continue
        out.append({"key": key, "label": spec.label, "value": value})
    need.add("settings:defaults")
    return out


SERVICE_RX = re.compile(r"^[a-z0-9][a-z0-9-]{0,22}$")
ENV_RX = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_SERVICES = 5


def _services(c: Any, root: Path, ns: str, need: set[str], taken: Taken, errors: list[str]) -> list[dict]:
    """Card services in the package (docs/11 §4.4): same shape as services.py; registered as <namespace>-<name>."""
    from .. import services as svc_mod
    if not isinstance(c, list):
        errors.append("contributes.services 应该是一个列表")
        return []
    if len(c) > MAX_SERVICES:
        errors.append(f"服务太多了：{len(c)} 个，一个插件最多 {MAX_SERVICES} 个")
    out, seen = [], set()
    for i, sv in enumerate(c[:MAX_SERVICES]):
        if not isinstance(sv, dict):
            errors.append(f"服务 #{i + 1} 应该是一个对象")
            continue
        name = str(sv.get("name") or "").strip()
        full = f"{ns}-{name}"
        where = f"服务 {name or '#' + str(i + 1)}"
        n_err = len(errors)
        if not SERVICE_RX.match(name) or not svc_mod.NAME_RX.match(full):
            errors.append(f"{where}：name 只能用小写字母、数字和连字符（最长 23）；注册名会是 {ns}-<name>")
        elif name in seen:
            errors.append(f"{where}：这个插件里有两个同名服务")
        elif full in taken.services:
            errors.append(f"{where}：服务名 {full} 已经被 {taken.services[full]} 占用了")
        seen.add(name)
        cmd = str(sv.get("cmd") or "").strip()
        if not cmd:
            errors.append(f"{where}：要写 cmd（比如 python3 server.py）")
        elif len(cmd) > 2000:
            errors.append(f"{where}：cmd 太长了")
        health = sv.get("health")
        if health is not None and (not isinstance(health, str) or (health.strip() and not health.strip().startswith("/"))):
            errors.append(f"{where}：health 要写一个以 / 开头的路径（如 /health）")
        env = sv.get("env") or {}
        if not isinstance(env, dict) or len(env) > 40 or not all(ENV_RX.match(str(k)) and isinstance(v, (str, int, float)) for k, v in env.items()):
            errors.append(f"{where}：env 写成 {{\"名字\": \"值\"}}（名字用字母、数字、下划线）")
            env = {}
        d = _file(root, sv.get("files"), f"{where} 的 files", errors, is_dir=True)
        flist: list[dict] = []
        if d is not None:
            for f in sorted(d.rglob("*")):
                rel_parts = f.relative_to(d).parts
                if _skipped(rel_parts) or f.is_dir():
                    continue
                rel = "/".join(rel_parts)
                if rel.split("/")[0] in (".next", ".next.tmp") or rel.startswith(".genie-service"):
                    errors.append(f"{where}：文件名 {rel} 是保留的")
                    continue
                if f.stat().st_size > svc_mod.MAX_FILE:
                    errors.append(f"{where}：{rel} 太大（服务的单个文件最多 {svc_mod.MAX_FILE // 1024} KB）")
                    continue
                data = f.read_bytes()
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    errors.append(f"{where}：{rel} 不是 UTF-8 文本（服务文件只能是文本）")
                    continue
                flist.append({"path": rel, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
            if len(flist) > svc_mod.MAX_FILES:
                errors.append(f"{where}：文件太多了（最多 {svc_mod.MAX_FILES} 个）")
            if not flist and len(errors) == n_err:
                errors.append(f"{where}：files 文件夹是空的")
        need.add("services")
        if len(errors) == n_err and d is not None:
            out.append({"name": name, "full": full, "title": str(sv.get("title") or name).strip()[:60], "cmd": cmd,
                        "health": (health or "").strip(), "env": {str(k): str(v) for k, v in env.items()},
                        "files": str(sv.get("files")).strip().rstrip("/"), "file_list": flist})
    return out


def _skills(c: Any, root: Path, ns: str, need: set[str], taken: Taken, errors: list[str]) -> list[dict]:
    from .. import skills as skills_mod
    if not isinstance(c, list):
        errors.append("contributes.skills 应该是一个列表")
        return []
    if len(c) > MAX_SKILLS:
        errors.append(f"技能太多了：{len(c)} 个，一个插件最多 {MAX_SKILLS} 个")
    out, seen = [], set()
    for i, s in enumerate(c[:MAX_SKILLS]):
        if not isinstance(s, dict):
            errors.append(f"技能 #{i + 1} 应该是一个对象")
            continue
        name = str(s.get("name") or "").strip()
        where = f"技能 {name or '#' + str(i + 1)}"
        n_err = len(errors)
        if not SKILL_RX.match(name) or len(name) > 64:
            errors.append(f"{where}：技能名只能用小写字母、数字和连字符（推荐 {ns}-xxx）")
        elif name in seen:
            errors.append(f"{where}：这个插件里有两个同名技能")
        elif name in taken.skills:
            errors.append(f"{where}：名字已经被 {taken.skills[name]} 占用了")
        seen.add(name)
        d = _file(root, s.get("path"), f"{where} 的 path", errors, is_dir=True)
        if d is not None:
            if d.name != name:
                errors.append(f"{where}：技能文件夹名要和技能名一样（{s.get('path')} → 应该叫 {name}）")
            md = d / "SKILL.md"
            if not md.is_file():
                errors.append(f"{where}：{s.get('path')} 里没有 SKILL.md")
            else:
                meta, body = skills_mod.parse(md.read_text(errors="replace"))
                if not str(meta.get("description") or "").strip():
                    errors.append(f"{where}：SKILL.md 的 frontmatter 要写 description")
                if not body.strip():
                    errors.append(f"{where}：SKILL.md 正文是空的")
                if len(body) > skills_mod.MAX_BODY:
                    errors.append(f"{where}：SKILL.md 正文太长了")
        scope = str(s.get("scope") or "brain")
        if scope not in ("brain", "front", "both"):
            errors.append(f"{where}：scope 只能是 brain / front / both")
            scope = "brain"
        need.add("skills")
        if scope in ("front", "both"):
            need.add("front")
        if len(errors) == n_err:
            out.append({"name": name, "path": str(s.get("path")).strip().rstrip("/"), "scope": scope})
    return out


def _prompts(c: Any, root: Path, need: set[str], errors: list[str]) -> dict:
    if not isinstance(c, dict):
        errors.append("contributes.prompts 应该是对象（append / rules / override）")
        return {"append": [], "rules": [], "override": []}
    unknown = set(c) - {"append", "rules", "override"}
    if unknown:
        errors.append(f"contributes.prompts 里不认识：{', '.join(sorted(unknown))}")
    overrides = _overrides(c["override"], root, need, errors) if "override" in c else []
    appends, totals = [], {"brain": 0, "front": 0}
    raw = c.get("append") or []
    if not isinstance(raw, list):
        errors.append("prompts.append 应该是列表")
        raw = []
    if len(raw) > MAX_APPENDS:
        errors.append(f"prompts.append 最多 {MAX_APPENDS} 段")
    for i, a in enumerate(raw[:MAX_APPENDS]):
        where = f"提示词片段 #{i + 1}"
        if not isinstance(a, dict):
            errors.append(f"{where} 应该是对象")
            continue
        target = a.get("target")
        if target not in PROMPT_TARGETS:
            errors.append(f"{where}：target 只能是 persona / brain_system / front_task")
            continue
        if bool(a.get("text")) == bool(a.get("file")):
            errors.append(f"{where}：text 和 file 二选一")
            continue
        if a.get("file"):
            p = _file(root, a["file"], f"{where} 的 file", errors, suffix=(".md", ".txt"))
            if p is None:
                continue
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        else:
            text = str(a["text"]).strip() if isinstance(a.get("text"), str) else ""
        if not text:
            errors.append(f"{where}：内容是空的")
            continue
        totals[PROMPT_TARGETS[target]] += len(text)
        appends.append({"target": target, "text": text, **({"file": a["file"]} if a.get("file") else {})})
        need.add("prompts:append")
        if PROMPT_TARGETS[target] == "front":
            need.add("front")
    if totals["brain"] > BRAIN_PROMPT_CHARS:
        errors.append(f"给大脑追加的提示词共 {totals['brain']} 字，超过上限 {BRAIN_PROMPT_CHARS} 字")
    if totals["front"] > FRONT_PROMPT_CHARS:
        errors.append(f"给语音前台追加的提示词共 {totals['front']} 字，超过上限 {FRONT_PROMPT_CHARS} 字")
    rules_raw = c.get("rules") or []
    rules: list[str] = []
    if not isinstance(rules_raw, list):
        errors.append("prompts.rules 应该是文字列表")
        rules_raw = []
    if len(rules_raw) > MAX_RULES:
        errors.append(f"prompts.rules 最多 {MAX_RULES} 条")
    for r in rules_raw[:MAX_RULES]:
        if not isinstance(r, str) or not r.strip():
            errors.append("prompts.rules 里每一条都应该是文字")
            continue
        if len(r.strip()) > MAX_RULE_CHARS:
            errors.append(f"约定「{r.strip()[:20]}…」太长了（每条最多 {MAX_RULE_CHARS} 字）")
            continue
        rules.append(r.strip())
        need.add("prompts:append")
    return {"append": appends, "rules": rules, "override": overrides}


def _overrides(raw: Any, root: Path, need: set[str], errors: list[str]) -> list[dict]:
    """`prompts.override` (docs/11 §4.1, P2-4): replace a whole non-safety prompt — persona or front_task — with the
    plugin's text. brain_system and front_protocol hold the safety rules (risk levels, prompt injection, privacy) and
    the O5 protocol: never replaceable. One override per target per plugin; `priority` (-100..100, default 0) decides
    between plugins (higher wins, ties: the smaller plugin id); the user's own edit of that prompt always wins."""
    if not isinstance(raw, list):
        errors.append("prompts.override 应该是列表：[{\"target\": \"persona\", \"text\": \"…\"}]")
        return []
    if len(raw) > len(OVERRIDE_TARGETS):
        errors.append(f"prompts.override 最多 {len(OVERRIDE_TARGETS)} 条（每个目标一条）")
    out: list[dict] = []
    ids: set[str] = set()
    targets: set[str] = set()
    for i, o in enumerate(raw[:len(OVERRIDE_TARGETS)]):
        where = f"提示词覆盖 #{i + 1}"
        if not isinstance(o, dict):
            errors.append(f"{where} 应该是对象")
            continue
        n_err = len(errors)
        unknown = set(o) - {"id", "target", "text", "file", "priority"}
        if unknown:
            errors.append(f"{where} 里不认识：{', '.join(sorted(unknown))}")
        target = o.get("target")
        if target in SAFETY_PROMPTS:
            errors.append(f"{where}：{target} 是安全段（风险分级、提示注入、隐私规则 / O5 协议），插件不能覆盖；"
                          "只能覆盖 persona / front_task，或用 append 追加")
            continue
        if target not in OVERRIDE_TARGETS:
            errors.append(f"{where}：target 只能是 persona / front_task")
            continue
        if target in targets:
            errors.append(f"{where}：{target} 已经覆盖过了（每个目标只能一条）")
        targets.add(target)
        oid = o.get("id", f"{target}")
        if not isinstance(oid, str) or not OVERRIDE_ID_RX.match(oid):
            errors.append(f"{where}：id 只能用小写字母、数字、_ 和 -（1–40 个字符）")
        elif oid in ids:
            errors.append(f"{where}：id {oid} 重复了")
        ids.add(str(oid))
        pr = o.get("priority", 0)
        if not isinstance(pr, int) or isinstance(pr, bool) or not -100 <= pr <= 100:
            errors.append(f"{where}：priority 要写 -100 到 100 的整数（默认 0，大的优先）")
            pr = 0
        has_text, has_file = o.get("text") is not None, o.get("file") is not None
        if has_text == has_file:
            errors.append(f"{where}：text 和 file 二选一")
            continue
        if has_file:
            p = _file(root, o["file"], f"{where} 的 file", errors, suffix=(".md", ".txt"))
            if p is None:
                continue
            text = p.read_text(encoding="utf-8", errors="replace").strip()
        else:
            text = o["text"].strip() if isinstance(o.get("text"), str) else ""
        if not text:
            errors.append(f"{where}：内容是空的")
            continue
        if len(text) > OVERRIDE_CHARS:
            errors.append(f"{where}：内容 {len(text)} 字，超过上限 {OVERRIDE_CHARS} 字")
            continue
        need.add("prompts:override")
        if PROMPT_TARGETS[target] == "front":
            need.add("front")
        if len(errors) == n_err:
            out.append({"id": oid, "target": target, "text": text, "priority": pr,
                        **({"file": o["file"]} if has_file else {})})
    return out


def _settings(c: Any, need: set[str], errors: list[str]) -> list[dict]:
    if not isinstance(c, list):
        errors.append("contributes.settings 应该是列表")
        return []
    if len(c) > MAX_SETTINGS:
        errors.append(f"设置项太多了：{len(c)} 个，最多 {MAX_SETTINGS} 个")
    out, seen = [], set()
    for i, s in enumerate(c[:MAX_SETTINGS]):
        if not isinstance(s, dict):
            errors.append(f"设置项 #{i + 1} 应该是对象")
            continue
        key = str(s.get("key") or "").strip()
        where = f"设置项 {key or '#' + str(i + 1)}"
        n_err = len(errors)
        if not SETTING_KEY_RX.match(key):
            errors.append(f"{where}：key 只能用小写字母开头的字母、数字、下划线（最长 32）")
        elif key in seen:
            errors.append(f"{where}：key 重复了")
        seen.add(key)
        typ = s.get("type", "string")
        if typ not in SETTING_TYPES:
            errors.append(f"{where}：type 只能是 {' / '.join(SETTING_TYPES)}")
            continue
        label = str(s.get("label") or key).strip()[:40]
        item: dict[str, Any] = {"key": key, "label": label, "type": typ,
                                "description": str(s.get("description") or "").strip()[:200]}
        if typ == "choice":
            ch = s.get("choices")
            pairs: list[list[str]] = []
            if not isinstance(ch, list) or not ch:
                errors.append(f"{where}：choice 类型要写 choices")
            else:
                for x in ch:
                    if isinstance(x, str):
                        pairs.append([x, x])
                    elif isinstance(x, list) and len(x) == 2 and all(isinstance(y, str) for y in x):
                        pairs.append([x[0], x[1]])
                    else:
                        errors.append(f"{where}：choices 每项写成 \"值\" 或 [\"值\", \"显示名\"]")
                        break
            item["choices"] = pairs
        if typ in ("int", "float"):
            for b in ("min", "max"):
                if s.get(b) is not None:
                    if not isinstance(s[b], (int, float)) or isinstance(s[b], bool):
                        errors.append(f"{where}：{b} 应该是数字")
                    else:
                        item[b] = s[b]
        if typ == "secret":
            if s.get("default") not in (None, ""):
                errors.append(f"{where}：密钥类设置不能写默认值")
            item["default"] = ""
        elif "default" in s:
            try:
                item["default"] = coerce_setting(item, s["default"])
            except ValueError as e:
                errors.append(f"{where}：默认值不对：{e}")
        else:
            item["default"] = default_for(typ, item)
        need.add("settings")
        if len(errors) == n_err:
            out.append(item)
    return out


def default_for(typ: str, item: dict) -> Any:
    if typ == "bool":
        return False
    if typ in ("int", "float"):
        return item.get("min", 0)
    if typ == "list":
        return []
    if typ == "choice":
        return (item.get("choices") or [[""]])[0][0]
    return ""


def coerce_setting(item: dict, v: Any) -> Any:
    """A plugin setting value of the declared type (ValueError with a Chinese message)."""
    typ, label = item["type"], item.get("label") or item.get("key")
    if typ == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.strip().lower() in ("true", "1", "on", "yes", "false", "0", "off", "no"):
            return v.strip().lower() in ("true", "1", "on", "yes")
        raise ValueError(f"{label} 应为开或关")
    if typ in ("int", "float"):
        if isinstance(v, bool):
            raise ValueError(f"{label} 应为数字")
        try:
            n = float(v.strip()) if isinstance(v, str) else float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{label} 应为数字") from None
        if n != n:
            raise ValueError(f"{label} 应为数字")
        if typ == "int":
            if n != int(n):
                raise ValueError(f"{label} 应为整数")
            n = int(n)
        if (item.get("min") is not None and n < item["min"]) or (item.get("max") is not None and n > item["max"]):
            raise ValueError(f"{label} 应在 {item.get('min', '…')} 到 {item.get('max', '…')} 之间")
        return n
    if typ == "list":
        if isinstance(v, str):
            v = v.splitlines()
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ValueError(f"{label} 应为文字列表")
        out = [x.strip() for x in v if x.strip()]
        if len(out) > 50 or any(len(x) > 500 for x in out):
            raise ValueError(f"{label} 太长了")
        return out
    if v is None:
        v = ""
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        raise ValueError(f"{label} 应为文字")
    v = str(v).strip() if typ != "text" else str(v)
    if len(v) > (4000 if typ == "text" else 500):
        raise ValueError(f"{label} 太长了")
    if typ == "choice":
        allowed = [c[0] for c in item.get("choices") or []]
        if v not in allowed:
            raise ValueError(f"{label} 只能是 {' / '.join(allowed)}")
    if typ == "path" and v:
        v = str(Path(v).expanduser())
    return v


def _prefix_key(p: str) -> str:
    return p.strip().replace(":", "：").lower()


def builtin_prefix_conflict(prefix: str) -> str | None:
    """The built-in front prefix a plugin prefix would shadow, or None."""
    k = _prefix_key(prefix).rstrip("：，, ")
    for w in BUILTIN_PREFIX_WORDS:
        if k.startswith(w) or w.startswith(k):
            return w
    try:
        from ..o5 import quick
        named = (("查对话", quick.TALK), ("查信息库", quick.INFO_FIND), ("存信息库", quick.INFO_SAVE), ("查记忆", quick.RECALL),
                 ("改记忆", quick.UPDATE), ("忘掉", quick.FORGET), ("记住", quick.REMEMBER), ("用工具", quick.TOOL),
                 ("发飞书", quick.FEISHU))
        for sample in (prefix + "测试一下", prefix + "abc"):
            for label, rx in named:
                if rx.match(sample):
                    return label
    except Exception:  # noqa: BLE001 — the word list above still guards
        pass
    return None


def _front(c: Any, tools: list[dict], need: set[str], taken: Taken, errors: list[str]) -> dict:
    if not isinstance(c, dict):
        errors.append("contributes.front 应该是对象（commands）")
        return {"commands": []}
    unknown = set(c) - {"commands"}
    if unknown:
        errors.append(f"contributes.front 里不认识：{', '.join(sorted(unknown))}")
    raw = c.get("commands") or []
    if not isinstance(raw, list):
        errors.append("front.commands 应该是列表")
        return {"commands": []}
    if len(raw) > MAX_COMMANDS:
        errors.append(f"前台命令最多 {MAX_COMMANDS} 个")
    by_name = {t["name"]: t for t in tools}
    out, seen = [], []
    for i, cmd in enumerate(raw[:MAX_COMMANDS]):
        where = f"前台命令 #{i + 1}"
        if not isinstance(cmd, dict):
            errors.append(f"{where} 应该是对象")
            continue
        prefix = str(cmd.get("prefix") or "").lstrip()
        where = f"前台命令「{prefix}」" if prefix else where
        n_err = len(errors)
        if not 2 <= len(prefix) <= 12 or len(prefix.strip()) < 1:
            errors.append(f"{where}：prefix 要 2–12 个字（如 \"天气：\"）")
        else:
            hit = builtin_prefix_conflict(prefix)
            k = _prefix_key(prefix)
            if hit:
                errors.append(f"{where}：和内置前缀「{hit}」冲突，内置前缀不能占用")
            elif any(k.startswith(s) or s.startswith(k) for s in seen):
                errors.append(f"{where}：和本插件的另一个前缀重叠")
            else:
                for other, owner in taken.prefixes.items():
                    ok = _prefix_key(other)
                    if k.startswith(ok) or ok.startswith(k):
                        errors.append(f"{where}：和 {owner} 的前缀「{other}」冲突")
                        break
            seen.append(k)
        tool = str(cmd.get("tool") or "")
        spec = by_name.get(tool)
        if spec is None:
            errors.append(f"{where}：tool 要写本插件自己的工具名（没有 {tool or '（空）'}）")
        arg = cmd.get("arg")
        if spec is not None:
            props = (spec.get("params") or {}).get("properties") or {}
            if arg is None:
                req = (spec.get("params") or {}).get("required") or []
                arg = next((k for k in req if props.get(k, {}).get("type", "string") == "string"), None) \
                    or next((k for k, v in props.items() if v.get("type", "string") == "string"), None)
            if props and arg not in props:
                errors.append(f"{where}：arg 要是工具 {tool} 的参数名（{', '.join(props)}）")
        usage = str(cmd.get("usage") or "").strip()[:80]
        need.add("front")
        if len(errors) == n_err:
            out.append({"prefix": prefix, "tool": tool, "arg": arg, "usage": usage})
    return {"commands": out}


def validate(raw: Any, root: Path, *, taken: Taken | None = None, source: str = "installed",
             genie_version: str = GENIE_VERSION, strict_time: bool = False) -> dict:
    """The normalised manifest, or ManifestError listing everything that's wrong. `strict_time` (installing,
    validating, staging an update): a one-shot automation already in the past is an error; at load time it isn't
    (it simply fired, or expired — the scheduler knows)."""
    taken = taken or Taken()
    root = Path(root)
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise ManifestError(f"{MANIFEST} 应该是一个 JSON 对象")
    sv = raw.get("schemaVersion")
    if sv != SCHEMA_VERSION:
        errors.append(f"schemaVersion 要写 {SCHEMA_VERSION}（现在是 {sv!r}）" if sv is not None else "缺少 schemaVersion（写 1）")
    av = raw.get("apiVersion")
    if not isinstance(av, int) or isinstance(av, bool) or av < 1:
        errors.append("缺少 apiVersion（写 1）" if av is None else f"apiVersion 应该是正整数（现在是 {av!r}）")
    elif av > API_VERSION:
        errors.append(f"这个插件要 apiVersion {av}，当前 Genie 只支持到 {API_VERSION}：请先升级 Genie")
    pid = str(raw.get("id") or "").strip()
    if not ID_RX.match(pid) or ".." in pid:
        errors.append("id 要 3–64 个字符，只用小写字母、数字、点和连字符，推荐 com.作者.插件名" if pid else "缺少 id")
    elif pid.startswith(RESERVED_ID_PREFIXES) and source != "builtin":
        errors.append(f"id 不能以 {' / '.join(RESERVED_ID_PREFIXES)} 开头（留给随 App 内置的官方插件）")
    elif pid in taken.ids:
        errors.append(f"id {pid} 已经被 {taken.ids[pid]} 占用了")
    ns = raw.get("namespace")
    if ns is None and pid:
        ns = re.sub(r"[^a-z0-9]", "", pid.split(".")[-1])
    ns = str(ns or "")
    if not NS_RX.match(ns):
        errors.append(f"namespace「{ns}」不合法：要 2–16 个小写字母或数字、字母开头（不写时取 id 的最后一段）")
    name = _str(raw, "name", errors, "插件名", max_len=40)
    desc = _str(raw, "description", errors, "插件说明", max_len=400)
    version = str(raw.get("version") or "").strip()
    if parse_version(version) is None:
        errors.append(f"version 要写语义化版本 MAJOR.MINOR.PATCH（如 1.0.0），现在是 {version!r}" if version else "缺少 version（如 1.0.0）")
    genie = str(raw.get("genie") or "").strip()
    if not genie:
        errors.append("缺少 genie（兼容的 Genie 版本范围，如 \">=0.4.0\"）")
    else:
        try:
            check_range(genie)
            if not satisfies(genie_version, genie):
                errors.append(f"这个插件要求 Genie {genie}，当前是 {genie_version}：版本不兼容")
        except ValueError:
            errors.append(f"genie 版本范围看不懂：{genie!r}（写成 \">=0.4.0\" 或 \">=0.4.0 <1.0.0\"）")
    perms_raw = raw.get("permissions")
    perms: list[str] = []
    if perms_raw is None:
        errors.append("缺少 permissions（可以是空列表 []）")
    elif not isinstance(perms_raw, list):
        errors.append("permissions 应该是列表")
    else:
        for p in perms_raw:
            e = _check_permission(p)
            if e:
                errors.append(e)
            elif p.strip() not in perms:
                perms.append(p.strip())
    default_on = raw.get("defaultEnabled", False)
    if not isinstance(default_on, bool):
        errors.append("defaultEnabled 应该是 true / false（只对随 App 内置的插件有效：第一次就是启用的）")
        default_on = False
    migrate = _migrate(raw.get("migrate"), raw, errors) if raw.get("migrate") is not None else {}
    if raw.get("update"):
        errors.append("update（自动更新）这个版本的 Genie 还不支持（P3）")
    runtime = _runtime(raw.get("runtime"), root, errors) if raw.get("runtime") is not None else None
    lifecycle = _lifecycle(raw.get("lifecycle"), runtime, errors) if raw.get("lifecycle") is not None else {}
    author = raw.get("author")
    if isinstance(author, str):
        author = {"name": author.strip()[:60]}
    elif isinstance(author, dict):
        author = {k: str(author[k]).strip()[:200] for k in ("name", "homepage", "email") if author.get(k)}
    elif author is not None:
        errors.append("author 应该是文字或 {\"name\", \"homepage\"}")
        author = {}
    icon = raw.get("icon")
    if icon:
        p = _file(root, icon, "icon", errors, suffix=(".png",))
        if p is not None and p.stat().st_size > MAX_ICON:
            errors.append(f"icon 太大了（上限 {MAX_ICON // 1024} KB）")
    contrib = raw.get("contributes")
    need: set[str] = set()
    out_c: dict[str, Any] = {}
    if not isinstance(contrib, dict) or not contrib:
        errors.append("contributes 至少要有一项（tools / skills / prompts / settings / front / cards …）")
        contrib = {}
    for key in contrib:
        if key in LATER_CONTRIBUTIONS:
            errors.append(f"contributes.{key} 这个版本的 Genie 还不支持（计划在 {LATER_CONTRIBUTIONS[key]} 加入）")
        elif key not in P0_CONTRIBUTIONS:
            errors.append(f"contributes 里不认识：{key}")
    if NS_RX.match(ns):
        raw_tools = contrib.get("tools") if isinstance(contrib.get("tools"), list) else []
        own = {str(t.get("name") or "") for t in raw_tools if isinstance(t, dict)}
        out_c["cards"] = _cards(contrib["cards"], root, ns, own, need, errors) if "cards" in contrib else []
        templates = {t["id"]: t for t in out_c["cards"]}
        out_c["cardSets"] = _card_sets(contrib["cardSets"], root, ns, templates, own, need, errors) if "cardSets" in contrib else []
        out_c["tools"] = _tools(contrib["tools"], root, ns, set(perms), need, taken, errors, templates, runtime) if "tools" in contrib else []
        out_c["skills"] = _skills(contrib["skills"], root, ns, need, taken, errors) if "skills" in contrib else []
        out_c["services"] = _services(contrib["services"], root, ns, need, taken, errors) if "services" in contrib else []
    else:
        out_c["tools"], out_c["skills"], out_c["cards"], out_c["cardSets"], out_c["services"] = [], [], [], [], []
    out_c["prompts"] = _prompts(contrib["prompts"], root, need, errors) if "prompts" in contrib else {"append": [], "rules": [], "override": []}
    out_c["settings"] = _settings(contrib["settings"], need, errors) if "settings" in contrib else []
    out_c["front"] = _front(contrib["front"], out_c["tools"], need, taken, errors) if "front" in contrib else {"commands": []}
    out_c["theme"] = _theme(contrib["theme"], need, taken, errors) if "theme" in contrib else None
    out_c["defaults"] = _defaults(contrib["defaults"], need, taken, errors) if "defaults" in contrib else []
    out_c["voice"] = _voices(contrib["voice"], root, pid, need, errors) if "voice" in contrib else []
    out_c["appearance"] = _appearance(contrib["appearance"], pid, need, errors) if "appearance" in contrib else {"idleActs": []}
    out_c["ui"] = _ui(contrib["ui"], root, need, errors) if "ui" in contrib else {}
    out_c["connectors"] = _connectors(contrib["connectors"], need, errors) if "connectors" in contrib else []
    out_c["events"] = _events(contrib["events"], runtime, need, errors) if "events" in contrib else []
    out_c["automations"] = (_automations(contrib["automations"], runtime, out_c["tools"], out_c["settings"],
                                         out_c["events"], need, errors, strict_time)
                            if "automations" in contrib else [])
    if runtime is not None:   # docs/11 §7.1: running package code is exec:python; its own secrets need `secrets`
        need.add("exec:python")
        if any(s["type"] == "secret" for s in out_c["settings"]):
            need.add("secrets")
    missing = sorted(p for p in need if p not in perms and not (p.startswith("network:") and "network:*" in perms)
                     and not (p.startswith("events:") and "events:*" in perms))
    if missing:
        errors.append("用到了没声明的权限，要在 permissions 里加上：" + "、".join(missing))
    if errors:
        raise ManifestError(errors)
    return {
        "schemaVersion": SCHEMA_VERSION, "apiVersion": av, "id": pid, "namespace": ns, "name": name,
        "description": desc, "version": version, "genie": genie, "author": author or {},
        "license": str(raw.get("license") or "")[:40], "icon": icon or "", "sigil": str(raw.get("sigil") or "")[:20],
        "permissions": perms, "contributes": out_c,
        # built-in plugins only: on until the user switches it off (installed plugins are on once approved anyway)
        "defaultEnabled": default_on and source == "builtin",
        "migrate": migrate,
        "runtime": runtime,
        "lifecycle": lifecycle,
    }


def _events(c: Any, runtime: dict | None, need: set[str], errors: list[str]) -> list[str]:
    """`contributes.events: ["task.finished", …]` (docs/11 §4.3): which core events the plugin's code receives.
    Code plugins only (needs `runtime`); each topic brings the permission it needs (see EVENT_TOPICS). A handler for a
    topic not listed here never gets called."""
    if not isinstance(c, list):
        errors.append("contributes.events 应该是事件名列表，如 [\"task.finished\", \"schedule\"]")
        return []
    if runtime is None:
        errors.append("contributes.events 要配合 runtime 使用（事件由插件代码里的 @plugin.on(…) 处理）")
    out: list[str] = []
    for t in c:
        if not isinstance(t, str) or t not in EVENT_TOPICS:
            errors.append(f"contributes.events 里不认识：{t!r}（可以订阅：{' / '.join(EVENT_TOPICS)}）")
            continue
        if t in out:
            errors.append(f"contributes.events 里 {t} 写了两次")
            continue
        out.append(t)
        if EVENT_TOPICS[t]:
            need.add(EVENT_TOPICS[t])
    return out


def _automations(c: Any, runtime: dict | None, tools: list[dict], settings: list[dict], events: list[str],
                 need: set[str], errors: list[str], strict_time: bool) -> list[dict]:
    """`contributes.automations` (docs/11 §4.3; schedule.py has the semantics):
    {id, title?, every | cron | at (one of them; `at: "HH:MM"` and `weekday` go with every day / week), run?, condition?}
    run: {"tool": "<own tool>", "args": {…}} or {"event": true} (or no run: code plugins get the `schedule` event)."""
    from . import contributions as contrib
    from . import schedule as sched
    import time as _time
    if not isinstance(c, list):
        errors.append("contributes.automations 应该是列表")
        return []
    if len(c) > MAX_AUTOMATIONS:
        errors.append(f"自动化太多了：{len(c)} 个，一个插件最多 {MAX_AUTOMATIONS} 个")
    own = {t["name"]: t for t in tools}
    sets = {s["key"]: s for s in settings}
    out: list[dict] = []
    seen: set[str] = set()
    for i, a in enumerate(c[:MAX_AUTOMATIONS]):
        if not isinstance(a, dict):
            errors.append(f"自动化 #{i + 1} 应该是对象")
            continue
        aid = a.get("id")
        where = f"自动化 {aid if isinstance(aid, str) and aid else '#' + str(i + 1)}"
        n_err = len(errors)
        unknown = sorted(set(a) - {"id", "title", "every", "cron", "at", "weekday", "run", "condition"})
        if unknown:
            errors.append(f"{where}：不认识 {', '.join(unknown)}（只有 id / title / every / cron / at / weekday / run / condition）")
        if not isinstance(aid, str) or not AUTOMATION_ID_RX.match(aid):
            errors.append(f"{where}：id 要小写字母开头，只用小写字母、数字、_ 和 -（最长 48）")
        elif aid in seen:
            errors.append(f"{where}：id 重复了")
        seen.add(str(aid))
        title = a.get("title", "")
        if not isinstance(title, str) or len(title) > 40:
            errors.append(f"{where}：title 应该是 40 字以内的文字")
            title = ""
        item: dict[str, Any] = {"id": str(aid), "title": title.strip()}
        has = [k for k in ("every", "cron") if k in a]
        if not has and "at" in a:
            has = ["at"]
        if len(has) != 1:
            errors.append(f"{where}：every / cron / at（一次性）要写且只写一个" + ("（at 配合 every 时是每天几点）" if "at" in a else ""))
        elif has == ["every"]:
            ev = a["every"]
            if isinstance(ev, bool) or not (isinstance(ev, int) or ev in sched.EVERY_NAMES):
                errors.append(f"{where}：every 只能是 minute / hour / day / week，或秒数（≥ {sched.MIN_INTERVAL}）")
            elif isinstance(ev, int):
                if ev < sched.MIN_INTERVAL:
                    errors.append(f"{where}：every 最短 {sched.MIN_INTERVAL} 秒（现在是 {ev}）")
                item.update(kind="interval", every=ev)
            else:
                item.update(kind="every", every=ev)
            if "at" in a or "weekday" in a:
                if ev not in ("day", "week"):
                    errors.append(f"{where}：at / weekday 只配合 every: \"day\" / \"week\" 使用")
            if ev in ("day", "week"):
                at = a.get("at", sched.DEFAULT_AT)
                ref = sched.SETTING_REF_RX.match(at) if isinstance(at, str) else None
                if ref:
                    s = sets.get(ref.group(1))
                    if s is None or s["type"] not in ("string", "choice"):
                        errors.append(f"{where}：at 引用的设置 {ref.group(1)} 要是本插件的 string / choice 设置项")
                elif sched.parse_hhmm(at) is None:
                    errors.append(f"{where}：at 写成 24 小时制 \"HH:MM\"（如 \"08:30\"），现在是 {at!r}")
                item["at"] = at.strip() if isinstance(at, str) else sched.DEFAULT_AT
            if ev == "week":
                wd = a.get("weekday", 0)
                if isinstance(wd, bool) or not isinstance(wd, int) or not 0 <= wd <= 6:
                    errors.append(f"{where}：weekday 是 0–6（0 = 周一 … 6 = 周日）")
                    wd = 0
                item["weekday"] = wd
        elif has == ["cron"]:
            if "weekday" in a:
                errors.append(f"{where}：weekday 只配合 every: \"week\"（cron 自己写星期）")
            try:
                sched.parse_cron(a["cron"])
                item.update(kind="cron", cron=" ".join(a["cron"].split()))
            except ValueError as e:
                errors.append(f"{where}：{e}")
        else:
            when = sched.parse_at(a["at"])
            if when is None:
                errors.append(f"{where}：一次性的 at 写成 \"YYYY-MM-DD HH:MM\"（本机时间），现在是 {a['at']!r}")
            elif strict_time and when.timestamp() <= _time.time():
                errors.append(f"{where}：at {a['at']} 已经过去了")
            if "weekday" in a:
                errors.append(f"{where}：weekday 只配合 every: \"week\"")
            item.update(kind="at", at=a["at"].strip().replace("T", " ") if isinstance(a["at"], str) else "")
        run = a.get("run", None)
        if run is None or (isinstance(run, dict) and run.get("event") is True and set(run) == {"event"}):
            if runtime is None:
                errors.append(f"{where}：没有 runtime 的插件要写 run: {{\"tool\": \"本插件的工具\", \"args\": {{…}}}}")
            elif "schedule" not in events:
                errors.append(f"{where}：交给插件代码处理（schedule 事件）要在 contributes.events 里加上 \"schedule\"")
            item["run"] = {"event": True}
        elif isinstance(run, dict) and isinstance(run.get("tool"), str) and not set(run) - {"tool", "args"}:
            spec = own.get(run["tool"])
            args = run.get("args", {})
            if spec is None:
                errors.append(f"{where}：run.tool 要写本插件自己的工具（没有 {run['tool']}）")
            elif contrib.effective_risk(spec) == "L2":
                errors.append(f"{where}：{run['tool']} 是 L2（有后果的）工具，自动化没人确认，不能定时运行")
            if not isinstance(args, dict):
                errors.append(f"{where}：run.args 应该是对象")
                args = {}
            elif len(json.dumps(args, ensure_ascii=False)) > 4000:
                errors.append(f"{where}：run.args 太大了（上限 4000 字）")
            for ref in _template_refs(args):
                if ref.startswith("settings."):
                    s = sets.get(ref[9:])
                    if s is None:
                        errors.append(f"{where}：run.args 里的 {{{{{ref}}}}} 不是本插件的设置项")
                    elif s["type"] == "secret":
                        errors.append(f"{where}：run.args 不能引用密钥类设置 {ref[9:]}")
                elif ref not in sched.TEMPLATE_WORDS:
                    errors.append(f"{where}：run.args 里不认识 {{{{{ref}}}}}（可以用 settings.<键> / date / time / datetime）")
            if spec is not None and isinstance(args, dict):
                props = (spec.get("params") or {}).get("properties") or {}
                miss = [k for k in (spec.get("params") or {}).get("required") or []
                        if k not in args and not (isinstance(props.get(k), dict) and "default" in props[k])]
                if miss:
                    errors.append(f"{where}：run.args 缺少 {run['tool']} 的必填参数：{', '.join(miss)}")
            item["run"] = {"tool": run["tool"], "args": args}
        else:
            errors.append(f"{where}：run 写成 {{\"tool\": \"工具名\", \"args\": {{…}}}} 或 {{\"event\": true}}")
        cond = a.get("condition")
        if cond is not None:
            if not isinstance(cond, dict) or set(cond) - {"when", "skip_if"}:
                errors.append(f"{where}：condition 写成 {{\"when\": \"idle\", \"skip_if\": [\"muted\", \"meeting\"]}}")
                cond = {}
            when_c = cond.get("when")
            if when_c not in (None, "idle"):
                errors.append(f"{where}：condition.when 只能是 \"idle\"（大脑没有任务在做时）")
            skip = cond.get("skip_if", [])
            if not isinstance(skip, list) or any(x not in ("muted", "meeting") for x in skip):
                errors.append(f"{where}：condition.skip_if 只能包含 \"muted\" / \"meeting\"")
                skip = []
            item["condition"] = {k: v for k, v in (("when", when_c), ("skip_if", sorted(set(skip)))) if v}
        need.add("automations")
        if len(errors) == n_err:
            out.append(item)
    return out


def _template_refs(v: Any) -> list[str]:
    from .schedule import TEMPLATE_RX
    if isinstance(v, dict):
        return [r for x in v.values() for r in _template_refs(x)]
    if isinstance(v, list):
        return [r for x in v for r in _template_refs(x)]
    return [m.group(1) for m in TEMPLATE_RX.finditer(v)] if isinstance(v, str) else []


def python_version() -> str:
    import sys
    return "%d.%d.%d" % sys.version_info[:3]


def _runtime(c: Any, root: Path, errors: list[str]) -> dict | None:
    """`runtime: {entry, timeout?, python?}` (docs/11 §3.3, §4.5): the plugin's code runs in its own plugin-host process.
    The entry must be a .py file inside the package that compiles; timeout is the default per call (1–120 s, 30);
    python is a version range the bundled interpreter must satisfy."""
    if not isinstance(c, dict):
        errors.append("runtime 应该是 {\"entry\": \"main.py\", \"timeout\": 30, \"python\": \">=3.11\"}")
        return None
    unknown = sorted(set(c) - {"entry", "timeout", "python"})
    if unknown:
        errors.append(f"runtime 里不认识：{', '.join(unknown)}（只有 entry / timeout / python）")
    rel = c.get("entry", "main.py")
    entry = _file(root, rel, "runtime.entry", errors, suffix=(".py",))
    if entry is not None:
        try:
            compile(entry.read_text(encoding="utf-8"), str(entry), "exec")
        except SyntaxError as e:
            errors.append(f"runtime.entry：{rel} 第 {e.lineno} 行有语法错误：{e.msg}")
        except (OSError, UnicodeDecodeError) as e:
            errors.append(f"runtime.entry：读不了 {rel}：{e}")
    t = c.get("timeout", 30)
    if not isinstance(t, int) or isinstance(t, bool) or not 1 <= t <= 120:
        errors.append("runtime.timeout 要是 1–120 之间的整数（秒）")
        t = 30
    py = str(c.get("python") or "").strip()
    if py:
        try:
            check_range(py)
            if not satisfies(python_version(), py):
                errors.append(f"这个插件要求 Python {py}，Genie 自带的是 {python_version()}：版本不兼容")
        except ValueError:
            errors.append(f"runtime.python 版本范围看不懂：{py!r}（写成 \">=3.11\"）")
    return {"entry": str(rel).strip(), "timeout": t, "python": py}


LIFECYCLE_HOOKS = ("activate", "deactivate", "migrate")


def _lifecycle(c: Any, runtime: dict | None, errors: list[str]) -> dict:
    """`lifecycle: {activate, deactivate, migrate}` — function names in the runtime entry (default on_<hook>; the SDK's
    @plugin.on("activate") / @plugin.migrate work too). Needs `runtime`."""
    if runtime is None:
        errors.append("lifecycle 要配合 runtime 使用（生命周期函数写在 runtime.entry 里）")
        return {}
    if not isinstance(c, dict):
        errors.append("lifecycle 应该是 {\"activate\": \"函数名\", \"deactivate\": …, \"migrate\": …}")
        return {}
    out = {}
    for k, v in c.items():
        if k not in LIFECYCLE_HOOKS:
            errors.append(f"lifecycle 里不认识：{k}（只有 activate / deactivate / migrate）")
        elif not isinstance(v, str) or not FN_RX.match(v):
            errors.append(f"lifecycle.{k} 应该是一个函数名")
        else:
            out[k] = v
    return out


def _migrate(c: Any, raw: dict, errors: list[str]) -> dict:
    """Declarative migration run when the user approves an update (docs/11 §6.4; code migrations come with the P2
    runtime): {"settings": {"rename": {"old_key": "new_key"}, "drop": ["gone_key"]}}. A renamed value must fit the new
    setting's type, else the update fails and the old version stays."""
    if not isinstance(c, dict) or set(c) - {"settings"}:
        errors.append("migrate 只支持 {\"settings\": {\"rename\": {旧键: 新键}, \"drop\": [旧键]}}")
        return {}
    s = c.get("settings") or {}
    if not isinstance(s, dict) or set(s) - {"rename", "drop"}:
        errors.append("migrate.settings 只认识 rename / drop")
        return {}
    keys = {str(x.get("key")) for x in ((raw.get("contributes") or {}).get("settings") or []) if isinstance(x, dict)}
    rename = s.get("rename") or {}
    drop = s.get("drop") or []
    if not isinstance(rename, dict) or not all(SETTING_KEY_RX.match(str(k)) and isinstance(v, str) for k, v in rename.items()):
        errors.append("migrate.settings.rename 写成 {\"旧键\": \"新键\"}")
        rename = {}
    for old, new in rename.items():
        if new not in keys:
            errors.append(f"migrate：要把 {old} 改名成 {new}，但新版本的设置里没有 {new}")
    if not isinstance(drop, list) or not all(isinstance(k, str) and SETTING_KEY_RX.match(k) for k in drop):
        errors.append("migrate.settings.drop 写成键名列表")
        drop = []
    return {"settings": {"rename": dict(rename), "drop": list(drop)}} if rename or drop else {}


def read_manifest(root: Path) -> dict:
    p = Path(root) / MANIFEST
    if p.is_symlink():
        raise ManifestError(f"{MANIFEST} 不能是符号链接")
    if not p.is_file():
        raise ManifestError(f"{root} 里没有 {MANIFEST}")
    if p.stat().st_size > MAX_MANIFEST:
        raise ManifestError(f"{MANIFEST} 太大了")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise ManifestError(f"{MANIFEST} 要用 UTF-8 编码") from None
    except json.JSONDecodeError as e:
        raise ManifestError(f"{MANIFEST} 不是合法的 JSON：第 {e.lineno} 行第 {e.colno} 列，{e.msg}") from None


def validate_dir(root: Path, *, taken: Taken | None = None, source: str = "installed", strict_time: bool = False) -> dict:
    """Package scan + manifest validation; the normalised manifest with `hash` and `files` added."""
    root = Path(root)
    pkg = scan_package(root)
    m = validate(read_manifest(root), root, taken=taken, source=source, strict_time=strict_time)
    m["hash"] = pkg["hash"]
    m["files"] = pkg["files"]
    m["size"] = pkg["total"]
    return m


def summary(m: dict) -> dict:
    """What the plugin adds, counted (for the approval sheet and the list)."""
    c = m.get("contributes") or {}
    return {"tools": [t["name"] for t in c.get("tools") or []],
            "skills": [s["name"] for s in c.get("skills") or []],
            "prompts": len((c.get("prompts") or {}).get("append") or []),
            "rules": len((c.get("prompts") or {}).get("rules") or []),
            "overrides": [{"target": o["target"], "priority": o["priority"]} for o in (c.get("prompts") or {}).get("override") or []],
            "settings": [s["key"] for s in c.get("settings") or []],
            "commands": [x["prefix"] for x in (c.get("front") or {}).get("commands") or []],
            "cards": [t["id"] for t in c.get("cards") or []],
            "cardSets": [t["id"] for t in c.get("cardSets") or []],
            "services": [t["full"] for t in c.get("services") or []],
            "theme": (c.get("theme") or {}).get("id"),
            "defaults": [d["key"] for d in c.get("defaults") or []],
            "idleActs": [{"id": x["full"], "name": x["name"], "base": x["base"]} for x in (c.get("appearance") or {}).get("idleActs") or []],
            "voices": [{"id": v["full"], "name": v["name"], "license": v["license"], "source": v["source"]} for v in c.get("voice") or []],
            "events": list(c.get("events") or []),
            "ui": ({"panel": True, "title": ((c.get("ui") or {}).get("settings") or {}).get("title") or ""}
                   if (c.get("ui") or {}).get("settings") else None),
            "connectors": [{"id": x["id"], "name": x["name"], "description": x["description"],
                            "triggers": [t["name"] for t in x["triggers"]], "perms_text": connector_perms_text(x["perms"]),
                            "callback_url": x["callback_url"]} for x in c.get("connectors") or []],
            "automations": [{"id": x["id"], "title": x.get("title") or x["id"], "when": _sched_text(x),
                             "run": (x.get("run") or {}).get("tool") or "schedule 事件"} for x in c.get("automations") or []],
            "runtime": bool(m.get("runtime"))}


def _sched_text(auto: dict) -> str:
    from .schedule import schedule_text
    return schedule_text(auto)


OVERRIDE_NAMES = {"persona": "人设", "front_task": "语音前台提示词"}


def summary_text(m: dict) -> str:
    s = summary(m)
    parts = []
    if s["tools"]:
        parts.append(f"{len(s['tools'])} 个工具")
    if s["commands"]:
        parts.append(f"{len(s['commands'])} 个语音命令")
    if s["skills"]:
        parts.append(f"{len(s['skills'])} 个技能")
    if s["prompts"]:
        parts.append(f"{s['prompts']} 段提示词")
    if s["rules"]:
        parts.append(f"{s['rules']} 条约定")
    if s.get("overrides"):
        parts.append("替换提示词（" + "、".join(f"{OVERRIDE_NAMES.get(o['target'], o['target'])}，优先级 {o['priority']}"
                                          for o in s["overrides"]) + "）")
    if s["cards"]:
        parts.append(f"{len(s['cards'])} 张卡片模板")
    if s["cardSets"]:
        parts.append(f"{len(s['cardSets'])} 套卡片")
    if s["services"]:
        parts.append(f"{len(s['services'])} 个服务")
    if s["theme"]:
        parts.append("1 个颜色主题")
    if s["settings"]:
        parts.append(f"{len(s['settings'])} 个设置")
    if s.get("idleActs"):
        parts.append(f"{len(s['idleActs'])} 个待机小动作（" + "、".join(x["name"] for x in s["idleActs"]) + "）")
    if s.get("voices"):
        parts.append(f"{len(s['voices'])} 个音色（" + "、".join(f"{v['name']}，许可 {v['license']}" for v in s["voices"]) + "）")
    if s.get("ui"):
        parts.append("自定义设置面板")
    if s.get("connectors"):
        parts.append(f"{len(s['connectors'])} 个连接器模板（" + "、".join(x["name"] for x in s["connectors"]) + "，你点「添加」才会创建）")
    if s.get("defaults"):
        parts.append(f"改 {len(s['defaults'])} 项内置设置的默认值（逐项同意）")
    if s.get("events"):
        parts.append(f"订阅 {len(s['events'])} 种事件（{'、'.join(s['events'])}）")
    if s.get("automations"):
        parts.append(f"{len(s['automations'])} 个自动化（" + "；".join(f"{x['title']}：{x['when']}" for x in s["automations"]) + "）")
    if s.get("runtime"):
        parts.append("插件代码（单独进程运行）")
    return " · ".join(parts) or "（没有贡献）"
