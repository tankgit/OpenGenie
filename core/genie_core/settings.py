"""User settings (docs/07): schema, store, effective values, prompt overrides and prompt assembly.

Precedence: default < an approved plugin default (docs/11 §4.2) < repo `.env` < process environment < `settings.json`
(what the user set in the settings window). Only keys the user changed are stored. Secrets never leave the core unmasked.
Plugin defaults live apart from the user's values (settings.json `_plugin_defaults`, per plugin): the user's own value
always wins, and a plugin being switched off, updated or removed never touches it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit

from . import config as config_mod
from . import memory as memory_mod

log = logging.getLogger("genie.settings")


class Invalid(ValueError):
    """A value the user entered does not fit (message is shown to the user, in Chinese)."""


# ---------------------------------------------------------------------------------------------------------- schema

@dataclass(frozen=True)
class Spec:
    key: str
    kind: str                     # str | url | secret | int | float | bool | choice | list | path
    default: Any
    label: str
    env: str | None = None
    choices: tuple = ()
    lo: float | None = None
    hi: float | None = None
    required: bool = False        # empty string not allowed
    env_parse: Callable[[str], Any] | None = None

    @property
    def secret(self) -> bool:
        return self.kind == "secret"


def _front_env(v: str) -> bool:
    return v.strip().lower() not in ("text", "off", "0", "false", "no")


_SPECS = [
    Spec("assistant.name", "str", "Genie", "助手名字", required=True),

    Spec("brain.protocol", "choice", "anthropic", "大脑 · 接口协议", env="GENIE_BRAIN_PROTOCOL",
         choices=("anthropic", "openai", "responses")),
    Spec("brain.base_url", "url", "", "大脑 · 接口地址", env="LLM_CENTER_BASE_URL"),
    Spec("brain.api_key", "secret", "", "大脑 · API Key", env="LLM_CENTER_API_KEY"),
    Spec("brain.model", "str", "", "大脑 · 模型", env="GENIE_BRAIN_MODEL"),
    Spec("brain.thinking", "choice", "disabled", "大脑 · 思考", env="GENIE_THINKING", choices=("disabled", "enabled")),
    Spec("brain.thinking_budget", "int", 2048, "大脑 · 思考预算", lo=1024, hi=32000),
    Spec("brain.temperature", "float", 0.3, "大脑 · 温度", env="GENIE_TEMPERATURE", lo=0, hi=2),
    Spec("brain.max_tokens", "int", 4096, "大脑 · 单次最大输出", lo=256, hi=64000),
    Spec("brain.max_steps", "int", 30, "大脑 · 最多步数", env="GENIE_MAX_STEPS", lo=1, hi=100),
    Spec("brain.timeout", "float", 90.0, "大脑 · 请求超时（秒）", lo=10, hi=600),
    Spec("brain.max_retries", "int", 2, "大脑 · 重试次数", lo=0, hi=10),
    Spec("brain.context_screenshot", "bool", True, "大脑 · 任务开始时附带截图"),

    Spec("front.discovery_host", "str", "", "兼容网关主机", env="GENIE_O5_DISCOVERY_HOST"),
    Spec("front.enabled", "bool", True, "前台 · 启用语音模型", env="GENIE_FRONT", env_parse=_front_env),
    Spec("front.url", "url", "", "前台 · 实时接口地址", env="O5_REALTIME_URL"),
    Spec("front.realtime_protocol", "choice", "auto", "前台 · 实时协议", env="O5_REALTIME_PROTOCOL", choices=("auto", "hosted", "map")),
    Spec("front.api_key", "secret", "", "前台 · API Key", env="O5_API_KEY"),
    Spec("front.mode", "choice", "omni", "前台 · 输入模式", env="O5_MODE", choices=("omni", "audio")),
    Spec("front.layout", "choice", "task_only", "前台 · 提示词布局", env="O5_LAYOUT", choices=("task_only", "sysalign")),
    Spec("front.profile_id", "str", "", "前台 · 模型版本", env="O5_PROFILE_ID"),
    Spec("front.protocol_version", "str", "", "前台 · 协议版本"),
    Spec("front.decoding_policy", "str", "constrained_decoding", "前台 · 解码策略", required=True),
    Spec("front.voice", "path", "", "前台 · 音色音频", env="O5_VOICE"),
    Spec("front.ref_audio", "path", "", "前台 · 参考音频", env="O5_REF_AUDIO"),
    Spec("front.frame_max_dim", "int", 1280, "前台 · 画面最大边长", lo=320, hi=2560),
    Spec("front.frame_quality", "float", 0.6, "前台 · 画面质量", lo=0.2, hi=0.95),
    Spec("front.vad_db", "float", -38.0, "前台 · 语音检测阈值（dBFS）", lo=-60, hi=-10),
    Spec("front.end_silence", "float", 0.7, "前台 · 句尾静音（秒）", lo=0.2, hi=3),
    Spec("front.max_backlog", "int", 6, "前台 · 最大积压单元", lo=1, hi=30),
    Spec("front.sleep_when_deaf", "bool", True, "前台 · 关掉「听」时断开语音模型"),

    Spec("asr.url", "url", "", "语音识别 · 接口地址", env="TTS_CENTER_URL"),
    Spec("asr.api_key", "secret", "", "语音识别 · API Key", env="TTS_CENTER_API_KEY"),
    Spec("asr.format", "choice", "transcriptions", "语音识别 · 协议", env="GENIE_ASR_FORMAT", choices=("transcriptions", "service")),
    Spec("asr.model", "str", "", "语音识别 · 模型", env="GENIE_ASR_MODEL"),
    Spec("asr.service", "int", 3, "语音识别 · 服务 ID", env="TTS_CENTER_ASR_SERVICE", lo=0, hi=9999),

    Spec("behavior.language", "choice", "auto", "行为 · 语言", choices=("auto", "zh", "en")),
    Spec("behavior.verbosity", "choice", "brief", "行为 · 话多话少", choices=("brief", "normal", "detailed")),
    Spec("behavior.only_when_called", "bool", False, "行为 · 叫名字才回应"),
    Spec("behavior.act_directly", "bool", False, "行为 · 直接动手"),
    Spec("behavior.confirm_all", "bool", False, "行为 · 动手前都先确认"),
    Spec("behavior.rules", "list", [], "行为 · 自定义规范"),
    Spec("behavior.rules_to_front", "bool", True, "行为 · 规范也告诉前台"),

    Spec("memory.enabled", "bool", True, "记忆 · 启用"),
    Spec("memory.auto", "bool", True, "记忆 · 允许自动记住"),
    Spec("memory.to_front", "bool", False, "记忆 · 也告诉前台"),
    Spec("library.enabled", "bool", True, "信息库 · 启用"),
    Spec("library.genie_saves", "bool", True, "信息库 · 允许它自己存"),
    Spec("vault.enabled", "bool", True, "信息库 · 密钥库（钥匙串 + 指纹）"),
    Spec("settings.self_manage", "bool", True, "设置 · 允许对话里换声音、改约定"),

    Spec("tools.self_manage", "bool", True, "工具 · 允许大脑管理工具和技能"),
    Spec("shell.allow", "choice", "read", "终端 · 不用问就能跑的命令", choices=("ask", "read", "write", "all")),
    Spec("shell.localhost", "bool", True, "终端 · 访问本机服务（localhost）不用问"),
    # docs/11 §7.6: every third-party plugin off at once (built-ins stay); GENIE_SAFE_MODE=1 forces it on as well
    Spec("plugins.safe_mode", "bool", False, "插件 · 安全模式（停用所有第三方插件）"),
    Spec("services.idle_stop", "int", 10, "卡片服务 · 没有卡片用多久后停掉（分钟）", lo=1, hi=1440),
    Spec("claude.enabled", "bool", True, "Claude Code · 让 Genie 交活给它"),
    Spec("claude.read_sessions", "bool", True, "Claude Code · 允许 Genie 读桌面版会话"),
    Spec("claude.permission_mode", "choice", "ask", "Claude Code · 权限",
         choices=("plan", "ask", "acceptEdits", "auto", "bypassPermissions", "default")),
    Spec("claude.allowed_tools", "str", "", "Claude Code · 直接放行的工具 / 命令（逗号分隔，如 Bash(git *), Bash(npm test)）"),
    Spec("claude.disallowed_tools", "str", "", "Claude Code · 一律不许的工具 / 命令"),
    Spec("claude.default_dir", "str", "", "Claude Code · 默认项目文件夹"),
    Spec("claude.model", "str", "", "Claude Code · 模型"),
    Spec("claude.path", "str", "", "Claude Code · 程序路径"),
    Spec("claude.timeout", "int", 1800, "Claude Code · 一轮最长（秒）", lo=60, hi=7200),
    Spec("claude.max_parallel", "int", 3, "Claude Code · 同时最多几个", lo=1, hi=8),
    Spec("claude.append_prompt", "str", "", "Claude Code · 额外交代"),
    Spec("feishu.enabled", "bool", True, "飞书 · 连接机器人"),
    Spec("feishu.remote", "choice", "full", "飞书 · 在飞书上能让它做什么", choices=("full", "look", "chat")),
    Spec("feishu.others", "choice", "relay", "飞书 · 别人发给机器人的消息", choices=("ignore", "relay", "answer")),
    Spec("feishu.relay", "choice", "away", "飞书 · 把要告诉你的事也发到飞书", choices=("off", "away", "always")),
    Spec("feishu.away_minutes", "int", 10, "飞书 · 多久没动电脑算离开（分钟）", lo=1, hi=240),

    Spec("connectors.enabled", "bool", True, "连接器 · 开放接入口"),
    Spec("connectors.port", "int", 47830, "连接器 · 端口", lo=1024, hi=65535),
    Spec("connectors.lan", "bool", False, "连接器 · 允许局域网访问"),
    # How connector messages reach you (docs/08): notify-level messages are spoken too unless this is off;
    # a message longer than one subtitle also opens a card with the full text.
    Spec("connectors.speak_notify", "bool", True, "连接器 · 念出通知"),
    Spec("connectors.card_over", "int", 60, "连接器 · 超过多少字另开卡片", lo=20, hi=2000),
]
if os.environ.get('GENIE_SKYDIVE', '').strip().lower() not in ('', '0', 'off', 'false'):
    _SPECS.append(Spec('front.cua_mode', 'choice', 'explore', '电脑操作方式', choices=('explore', 'off')))
    _SPECS.append(Spec('front.cua_screenshot', 'choice', 'always', '每步附截图', choices=('auto', 'always', 'off')))
    _SPECS.extend([
        Spec('skydive.decision_url', 'url', '', 'Skydive · 语义判别地址', env='SKYDIVE_DECISION_URL'),
        Spec('skydive.decision_key', 'secret', '', 'Skydive · 语义判别 Key', env='SKYDIVE_DECISION_KEY'),
        Spec('skydive.decision_timeout', 'float', 0.18, 'Skydive · 语义判别超时（秒）', env='SKYDIVE_DECISION_TIMEOUT', lo=0.05, hi=2),
        Spec('skydive.decision_threshold', 'float', 0.68, 'Skydive · 语义判别置信度', env='SKYDIVE_DECISION_THRESHOLD', lo=0.5, hi=0.99),
    ])
SCHEMA: dict[str, Spec] = {s.key: s for s in _SPECS}

MAX_RULES = 30
MAX_RULE_CHARS = 200


def _coerce(s: Spec, v: Any) -> Any:
    """Validate and normalise one value; raises Invalid with a user-facing message."""
    k = s.kind
    if k == "bool":
        if isinstance(v, bool):
            return v
        if isinstance(v, (int, float)) and v in (0, 1):
            return bool(v)
        if isinstance(v, str) and v.strip().lower() in ("true", "1", "on", "yes", "false", "0", "off", "no"):
            return v.strip().lower() in ("true", "1", "on", "yes")
        raise Invalid(f"{s.label}：应为开或关")
    if k in ("int", "float"):
        if isinstance(v, bool):
            raise Invalid(f"{s.label}：应为数字")
        try:
            n = float(v.strip()) if isinstance(v, str) else float(v)
        except (TypeError, ValueError):
            raise Invalid(f"{s.label}：应为数字") from None
        if n != n:   # NaN
            raise Invalid(f"{s.label}：应为数字")
        if k == "int":
            if n != int(n):
                raise Invalid(f"{s.label}：应为整数")
            n = int(n)
        if (s.lo is not None and n < s.lo) or (s.hi is not None and n > s.hi):
            lo = int(s.lo) if s.lo is not None and float(s.lo).is_integer() else s.lo
            hi = int(s.hi) if s.hi is not None and float(s.hi).is_integer() else s.hi
            raise Invalid(f"{s.label}：应在 {lo} 到 {hi} 之间")
        return n
    if k == "list":
        if isinstance(v, str):
            v = v.splitlines()
        if not isinstance(v, (list, tuple)):
            raise Invalid(f"{s.label}：应为文字列表")
        out = []
        for item in v:
            if not isinstance(item, str):
                raise Invalid(f"{s.label}：每一条都应是文字")
            item = item.strip()
            if not item:
                continue
            if len(item) > MAX_RULE_CHARS:
                raise Invalid(f"{s.label}：每条不超过 {MAX_RULE_CHARS} 字")
            out.append(item)
        if len(out) > MAX_RULES:
            raise Invalid(f"{s.label}：最多 {MAX_RULES} 条")
        return out
    # string-like
    if v is None:
        v = ""
    if not isinstance(v, (str, int, float)) or isinstance(v, bool):
        raise Invalid(f"{s.label}：应为文字")
    v = str(v).strip()
    if s.required and not v:
        raise Invalid(f"{s.label}：不能为空")
    if k == "choice":
        if v not in s.choices:
            raise Invalid(f"{s.label}：只能是 {' / '.join(s.choices)}")
    elif k == "url" and v:
        try:
            url = urlsplit(v)
            _ = url.port
        except ValueError:
            raise Invalid(f"{s.label}：地址格式不正确") from None
        if not url.hostname or url.username is not None or url.fragment or any(
                key.lower() in {'key', 'token', 'api_key', 'api-key', 'access_token', 'reconnect_token'}
                for key, _ in parse_qsl(url.query, keep_blank_values=True)):
            raise Invalid(f"{s.label}：请填写服务地址，密钥请单独填写")
        if s.key in ('brain.base_url', 'asr.url') and url.query:
            raise Invalid(f"{s.label}：请填写不带查询参数的服务地址")
        if s.key == "front.url":
            models = [value.strip() for key, value in parse_qsl(url.query, keep_blank_values=True) if key == 'model']
            if models and (len(models) != 1 or models[0] in ('', 'YOUR_MODEL_ID')):
                raise Invalid('请在实时接口地址中填写一个实际的模型 ID')
            if not re.match(r"^wss?://\S+$", v):
                raise Invalid(f"{s.label}：应以 wss:// 或 ws:// 开头")
        elif not re.match(r"^https?://\S+$", v):
            raise Invalid(f"{s.label}：应以 https:// 或 http:// 开头")
        if s.key in ('front.url', 'asr.url', 'brain.base_url') and url.scheme in ('http', 'ws') and url.hostname not in ('localhost', '127.0.0.1', '::1'):
            raise Invalid(f"{s.label}：远程服务请使用 https:// 或 wss://，本机可以使用 http:// 或 ws://")
        if s.key == "brain.base_url":
            v = config_mod.brain_root(v)
        else:
            v = v.rstrip("/") if s.key != "front.url" else v
    elif k == "path" and v and s.key == "front.voice" and str(v).startswith("plugin:"):
        from . import voices   # docs/11 §4.2: a plugin's voice; whether it is there now is checked when it is chosen
        if not voices.PLUGIN_RX.match(v):
            raise Invalid(f"{s.label}：插件音色 id 不对")
    elif k == "path" and v and s.key == "front.voice" and str(v).startswith("preset:"):
        from . import voices
        if voices.resolve(v) is None:
            raise Invalid(f"{s.label}：没有这个预设音色")
    elif k == "path" and v:
        v = str(Path(v).expanduser())
        if not Path(v).is_file():
            raise Invalid(f"{s.label}：找不到文件 {v}")
    elif k == "str" and s.key == "assistant.name" and len(v) > 20:
        raise Invalid(f"{s.label}：不超过 20 个字")
    return v


def mask(v: str) -> str:
    """`sk-…a1b2`: enough to recognise a key, never enough to use it."""
    if not v:
        return ""
    if len(v) <= 8:
        return "…" + v[-2:]
    return f"{v[:3]}…{v[-4:]}"


# ---------------------------------------------------------------------------------------------------------- prompts

PROMPTS: dict[str, tuple[str, str]] = {   # name → (default file under repo prompts/, title)
    "persona": ("persona.md", "人设"),
    "brain_system": ("brain_system.md", "大脑系统提示词"),
    "front_task": ("o5_task.md", "前台任务提示词（O5）"),
    "front_protocol": ("o5_protocol_v8_head.txt", "O5 协议头（高级）"),
}
PROMPT_VARS = ["{{name}}"]
REQUIRED_PROMPTS = {"brain_system", "front_task", "front_protocol"}
FRONT_PROMPTS = {"front_task", "front_protocol"}
OVERRIDABLE_PROMPTS = ("persona", "front_task")   # a plugin may replace these (prompts.override); never the safety ones


# ---------------------------------------------------------------------------------------------------------- store

def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


class Settings:
    def __init__(self, support: Path, repo: Path | None = None):
        self.dir = Path(support)
        self.repo = Path(repo or config_mod.REPO)
        self.path = self.dir / "settings.json"
        self.prompts_dir = self.dir / "prompts"
        self._lock = threading.RLock()
        self._env: dict[str, str] = {}
        self._user: dict[str, Any] = {}
        self._plugin: dict[str, Any] = {}     # plugin.<id>.<key> (docs/11 §4.2): kept as is, validated by the plugin manager
        self._pdefaults: dict[str, dict[str, Any]] = {}   # plugin id → {built-in key: approved default} (`_plugin_defaults`)
        self._values: dict[str, Any] = {}
        self._sources: dict[str, str] = {}
        self.reload()

    # ---- loading
    def reload(self) -> None:
        with self._lock:
            self._env = {**config_mod._load_dotenv(self.repo / ".env"), **os.environ}
            self._user = self._read()
            self._resolve()

    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(d, dict):
                return {}
            if d.get('front.cua_mode') in ('queue', 'front'):
                d['front.cua_mode'] = 'explore'
            self._plugin = {k: v for k, v in d.items() if k.startswith("plugin.")}
            pd = d.get(PLUGIN_DEFAULTS_KEY)
            self._pdefaults = ({str(pid): dict(vals) for pid, vals in pd.items() if isinstance(vals, dict)}
                               if isinstance(pd, dict) else {})
            return {k: v for k, v in d.items() if k in SCHEMA or k == 'front.cua_mode'}
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError) as e:
            log.warning("settings.json unreadable (%s); using defaults", e)
            return {}

    def _save(self) -> None:
        extra = {PLUGIN_DEFAULTS_KEY: self._pdefaults} if self._pdefaults else {}
        _atomic_write(self.path, json.dumps({**self._plugin, **extra, **self._user}, ensure_ascii=False, indent=2, sort_keys=True) + "\n")

    # ---- plugin settings (docs/11 §4.2): stored as plugin.<id>.<key>, never in snapshot() / settings.get
    def plugin_values(self, pid: str) -> dict[str, Any]:
        pre = f"plugin.{pid}."
        with self._lock:
            return {k[len(pre):]: v for k, v in self._plugin.items() if k.startswith(pre)}

    def set_plugin_values(self, pid: str, values: dict[str, Any]) -> None:
        """Already validated values; None removes the key (back to the plugin's default)."""
        with self._lock:
            for k, v in values.items():
                if v is None:
                    self._plugin.pop(f"plugin.{pid}.{k}", None)
                else:
                    self._plugin[f"plugin.{pid}.{k}"] = v
            self._save()

    def clear_plugin(self, pid: str) -> None:
        pre = f"plugin.{pid}."
        with self._lock:
            keys = [k for k in self._plugin if k.startswith(pre)]
            for k in keys:
                del self._plugin[k]
            if keys:
                self._save()

    # ---- plugin defaults for built-in settings (docs/11 §4.2): approved per item, owned by one plugin each
    def plugin_defaults(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {pid: dict(vals) for pid, vals in self._pdefaults.items()}

    def _pd_owner(self, key: str) -> tuple[str, Any] | None:
        """(plugin id, value) of the approved plugin default for a key; one owner (the smaller id if ever two)."""
        for pid in sorted(self._pdefaults):
            if key in self._pdefaults[pid]:
                return pid, self._pdefaults[pid][key]
        return None

    def set_plugin_defaults(self, applied: dict[str, dict[str, Any]]) -> set[str]:
        """Replace every plugin default at once ({plugin id: {key: value}}, only enabled plugins' approved items — the
        plugin manager decides). Returns the keys whose effective value changed. The user's own values are untouched."""
        clean = {pid: {k: v for k, v in vals.items() if k in SCHEMA and not SCHEMA[k].secret}
                 for pid, vals in (applied or {}).items()}
        clean = {pid: vals for pid, vals in clean.items() if vals}
        with self._lock:
            if clean == self._pdefaults:
                return set()
            before = self.values()
            self._pdefaults = clean
            self._resolve()
            self._save()
            return {k for k in SCHEMA if self._values[k] != before[k]}

    def _base(self, s: Spec) -> tuple[Any, str]:
        """Value and source without the user's own setting: environment, else an approved plugin default (if its value
        still fits — a bad one falls back quietly), else the built-in default."""
        raw = self._env.get(s.env) if s.env else None
        if raw is not None and raw.strip() != "":
            try:
                return (s.env_parse(raw) if s.env_parse else _coerce(s, raw)), "env"
            except Invalid as e:
                log.warning("ignoring %s from environment: %s", s.env, e)
        owner = self._pd_owner(s.key) if not s.secret else None
        if owner is not None:
            try:
                return _coerce(s, owner[1]), f"plugin:{owner[0]}"
            except Invalid as e:
                log.warning("ignoring plugin %s's default for %s: %s", owner[0], s.key, e)
        return (list(s.default) if isinstance(s.default, list) else s.default), "default"

    def _resolve(self) -> None:
        vals, srcs = {}, {}
        for key, s in SCHEMA.items():
            v, src = self._base(s)
            if key in self._user:
                try:
                    v, src = _coerce(s, self._user[key]), "user"
                except Invalid as e:
                    log.warning("ignoring stored %s: %s", key, e)
            vals[key], srcs[key] = v, src
        self._values, self._sources = vals, srcs

    # ---- reading
    def get(self, key: str) -> Any:
        v = self._values[key]
        return list(v) if isinstance(v, list) else v

    def values(self) -> dict[str, Any]:
        return {k: (list(v) if isinstance(v, list) else v) for k, v in self._values.items()}

    def snapshot(self) -> dict:
        """For `settings.get`: masked values, where each comes from, defaults, which secrets are set."""
        with self._lock:
            vals = self.values()
            secrets = {}
            for k, s in SCHEMA.items():
                if s.secret:
                    secrets[k] = bool(vals[k])
                    vals[k] = mask(vals[k])
            defaults = {k: (list(s.default) if isinstance(s.default, list) else s.default) for k, s in SCHEMA.items()}
            pdef = {}
            for k in SCHEMA:   # docs/11 §7.3: "此项默认值由插件 X 设置" — also while the user's own value overrides it
                owner = self._pd_owner(k)
                if owner is not None and not SCHEMA[k].secret:
                    pdef[k] = {"plugin": owner[0], "value": owner[1]}
            return {"values": vals, "sources": dict(self._sources), "defaults": defaults, "secrets": secrets,
                    "plugin_defaults": pdef}

    def _isolate_credentials(self, data: dict) -> None:
        """Never test or reconnect a saved key against a new service origin."""
        for url_key in ('front.url', 'brain.base_url', 'asr.url'):
            if url_key not in data:
                continue
            key = url_key.split('.')[0] + '.api_key'
            old, new = urlsplit(self._values[url_key]), urlsplit(data[url_key])
            if (old.scheme, old.netloc) != (new.scheme, new.netloc) and key not in data and self._values[key]:
                data[key] = ''

    def overlay(self, form: dict | None) -> dict[str, Any]:
        """Effective values with unsaved form values on top (masked secrets mean "the stored one")."""
        vals = {}
        for k, v in (form or {}).items():
            s = SCHEMA.get(k)
            if s is None:
                continue
            if s.secret:
                if v is None or v == mask(self._values[k]):
                    continue
                vals[k] = str(v).strip()
            else:
                vals[k] = _coerce(s, v)
        self._isolate_credentials(vals)
        return {**self.values(), **vals}

    # ---- writing
    def set(self, values: dict) -> set[str]:
        """Validate everything first, then apply. Returns the keys whose effective value changed."""
        if not isinstance(values, dict):
            raise Invalid("values 应为对象")
        with self._lock:
            plan: dict[str, Any] = {}          # key → new user value, or _REMOVE
            for k, v in values.items():
                s = SCHEMA.get(k)
                if s is None:
                    raise Invalid(f"未知设置项：{k}")
                if s.secret:
                    if v is None or (isinstance(v, str) and v == mask(self._values[k]) and v != ""):
                        continue                 # masked echo: unchanged
                    if not isinstance(v, str):
                        raise Invalid(f"{s.label}：应为文字")
                    v = v.strip()
                    if v == "":
                        # Clearing the voice credential must not silently reconnect
                        # using a different key inherited by this process. Reset
                        # remains the explicit way to restore environment defaults.
                        plan[k] = '' if k in ('front.api_key', 'brain.api_key', 'asr.api_key') else _REMOVE
                        continue
                    if any(c.isspace() for c in v):
                        raise Invalid(f"{s.label}：不能包含空格")
                    plan[k] = v
                else:
                    plan[k] = _coerce(s, v)
                    if k == "front.voice" and str(plan[k]).startswith("plugin:"):
                        from . import voices
                        if voices.resolve(plan[k]) is None:
                            raise Invalid(f"{s.label}：没有这个插件音色（插件停用或卸载了？）")
            self._isolate_credentials(plan)
            before = self.values()
            for k, v in plan.items():
                base, src = self._base(SCHEMA[k])
                # Retain explicit voice endpoints even if they equal the environment
                # today. A different launch environment must not move the saved key.
                if v is _REMOVE or (v == base and not SCHEMA[k].secret and k not in ('front.url', 'brain.base_url', 'asr.url') and not src.startswith("plugin:")):
                    self._user.pop(k, None)
                else:
                    self._user[k] = v
            self._resolve()
            changed = {k for k in SCHEMA if self._values[k] != before[k]}
            if plan:
                self._save()
            return changed

    def reset(self, keys: list) -> set[str]:
        if not isinstance(keys, list):
            raise Invalid("keys 应为列表")
        with self._lock:
            for k in keys:
                if k not in SCHEMA:
                    raise Invalid(f"未知设置项：{k}")
            before = self.values()
            touched = False
            resets = {k: self._base(SCHEMA[k])[0] for k in keys}
            self._isolate_credentials(resets)
            for k in resets.keys() - set(keys):
                self._user[k] = ''
                touched = True
            for k in keys:
                if k in self._user:
                    del self._user[k]
                    touched = True
            self._resolve()
            if touched:
                self._save()
            return {k for k in SCHEMA if self._values[k] != before[k]}

    # ---- prompts
    def prompt_default(self, name: str) -> str:
        if name not in PROMPTS:
            raise KeyError(name)
        p = self.repo / "prompts" / PROMPTS[name][0]
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def _override_path(self, name: str) -> Path:
        return self.prompts_dir / f"{name}.md"

    def prompt_modified(self, name: str) -> bool:
        return self._override_path(name).exists()

    def prompt_text(self, name: str) -> str:
        p = self._override_path(name)
        if p.exists():
            try:
                return p.read_text(encoding="utf-8")
            except OSError as e:
                log.warning("prompt override %s unreadable: %s", p, e)
        return self.prompt_default(name)

    def prompt_effective(self, name: str) -> tuple[str, str]:
        """(text, source) of the prompt actually used: the user's own edit always wins ("user"); else the winning
        plugin override for persona / front_task ("plugin:<id>", docs/11 §4.1); else the built-in default."""
        if self.prompt_modified(name):
            return self.prompt_text(name), "user"
        o = _plugin_override(name)
        if o is not None:
            return o["text"], f"plugin:{o['plugin']}"
        return self.prompt_default(name), "default"

    def set_prompt(self, name: str, text: str) -> None:
        if name not in PROMPTS:
            raise KeyError(name)
        if not isinstance(text, str):
            raise Invalid("提示词应为文字")
        if name in REQUIRED_PROMPTS and not text.strip():
            raise Invalid(f"{PROMPTS[name][1]}：不能为空")
        if len(text) > 60000:
            raise Invalid(f"{PROMPTS[name][1]}：太长了（不超过 60000 字）")
        with self._lock:
            # the same as the default: no file — unless a plugin overrides this prompt, then the user's "back to the
            # default text" is a choice of its own and must win over the plugin
            if text.strip() == self.prompt_default(name).strip() and _plugin_override(name) is None:
                self._override_path(name).unlink(missing_ok=True)
            else:
                _atomic_write(self._override_path(name), text)

    def reset_prompt(self, name: str) -> None:
        if name not in PROMPTS:
            raise KeyError(name)
        self._override_path(name).unlink(missing_ok=True)


_REMOVE = object()
PLUGIN_DEFAULTS_KEY = "_plugin_defaults"


# ---------------------------------------------------------------------------------------------------------- singleton

_store: Settings | None = None
_store_lock = threading.Lock()


def store() -> Settings:
    global _store
    with _store_lock:
        if _store is None:
            _store = Settings(config_mod.SUPPORT)
        return _store


def use_dir(support: Path, repo: Path | None = None) -> Settings:
    """Point settings and memory at another directory (tests)."""
    global _store
    with _store_lock:
        _store = Settings(support, repo)
    memory_mod.use_path(Path(support) / "memory.json")
    return _store


def get(key: str) -> Any:
    return store().get(key)


# ---------------------------------------------------------------------------------------------------------- assembly

def cua_mode() -> str:
    # A non-Skydive process has no mode setting. Keep the legacy lane for isolated callers.
    if 'front.cua_mode' not in SCHEMA:
        return 'queue'
    return 'off' if get('front.cua_mode') == 'off' else 'explore'


def chat_only() -> bool:
    # The classic (non-Skydive) launch remains independent of the product toggle.
    return 'front.cua_mode' in SCHEMA and cua_mode() == 'off'


def chat_prompt() -> str:
    return (f'你是{name()}，请直接与用户对话，简短回答问题。电脑操作已关闭。'
            '仅根据用户提供的内容和实际收到的画面作答。不要操作电脑或声称已经执行。用户要求操作时，提示在「设置 → 听与说 → 电脑操作」开启。')


def cua_screenshot() -> str:
    """Screenshot policy for the CUA planner: always (default) | auto | off."""
    if 'front.cua_screenshot' not in SCHEMA:
        return 'always'
    override = (os.environ.get('SKYDIVE_CUA_SCREENSHOT') or '').strip().lower()
    if override in ('auto', 'always', 'off'):
        return override
    value = get('front.cua_screenshot')
    return value if value in ('auto', 'always', 'off') else SCHEMA['front.cua_screenshot'].default


def name() -> str:
    return (get("assistant.name") or "Genie").strip() or "Genie"


def render(text: str) -> str:
    return text.replace("{{name}}", name())


def behavior_lines(target: str) -> list[str]:
    """Behaviour presets as short rule lines, then the user's own rules. target: brain | front."""
    st = store()
    lines: list[str] = []
    lang = st.get("behavior.language")
    if lang == "zh":
        lines.append("始终用中文和用户交流。")
    elif lang == "en":
        lines.append("始终用英文和用户交流（Always speak English with the user）。" if target == "front"
                     else "始终用英文和用户交流：finish 的 say、提问和卡片内容都用英文。")
    verb = st.get("behavior.verbosity")
    if verb == "normal":
        lines.append("回答可以稍微展开，两三句话，仍然先说结论。" if target == "front"
                     else "say 可以稍长（两句以内）；卡片可以多给一点关键细节。")
    elif verb == "detailed":
        lines.append("用户希望听得详细些：先说结论，再补充关键细节和理由；很长的内容仍交给屏幕。" if target == "front"
                     else "用户希望结果详细些：卡片里给出完整的细节和理由；say 仍是一句结论。")
    if target == "front" and st.get("behavior.only_when_called"):
        lines.append(f"只有用户叫你的名字（{name()}）时才回应；没叫名字就保持 listen。")
    if target == "brain":
        if st.get("behavior.act_directly"):
            lines.append("用户要做的事直接动手完成；“怎么做 X”也直接替用户做，而不是只指给他看。细节按常理选，少确认（L2/L3 规则不变）。")
        if st.get("behavior.confirm_all"):
            lines.append("动手操作电脑之前，先用 ask_user（risk 写 L1）一句话说明打算怎么做，用户同意后再做；同一个任务确认一次即可。")
    if target == "brain" or st.get("behavior.rules_to_front"):
        lines.extend(f"{r}（来自插件「{who}」）" for r, who in _plugin_rules())
        lines.extend(st.get("behavior.rules"))   # the user's own rules come last: they win
    return lines


def _plugins():
    """The plugin manager when plugins are in play in this process (docs/11), else None."""
    try:
        from .plugins import manager as plugins_mod
        return plugins_mod.peek()
    except Exception:  # noqa: BLE001
        log.exception("plugins unavailable")
        return None


def _plugin_rules() -> list[tuple[str, str]]:
    pm = _plugins()
    if pm is None:
        return []
    try:
        return pm.rules()
    except Exception:  # noqa: BLE001 — a broken plugin must not break the prompt
        log.exception("plugin rules failed")
        return []


def _plugin_override(name: str) -> dict | None:
    pm = _plugins()
    if pm is None:
        return None
    try:
        return pm.prompt_override(name)
    except Exception:  # noqa: BLE001 — a broken plugin must not break the prompt
        log.exception("plugin prompt override %s failed", name)
        return None


def _plugin_block(target: str) -> str:
    pm = _plugins()
    if pm is None:
        return ""
    try:
        return pm.prompt_block(target) if target != "front_commands" else pm.front_commands_block()
    except Exception:  # noqa: BLE001
        log.exception("plugin prompt block %s failed", target)
        return ""


def _memories(limit: int, clip: int | None = None) -> list[dict]:
    items = memory_mod.store().list()[:limit]
    if clip:
        items = [{**m, "text": m["text"] if len(m["text"]) <= clip else m["text"][:clip] + "…"} for m in items]
    return items


def brain_prompt() -> str:
    if chat_only():
        return chat_prompt()
    st = store()
    from .skydive.addendum import brain_minimal_on, skydive_on
    minimal = skydive_on() and brain_minimal_on()
    parts = [render(st.prompt_text("brain_system")).rstrip()]
    block = "" if minimal else _plugin_block("brain_system")   # docs/11 §4.1: signed plugin sections after the system prompt
    if block:
        parts.append(block)
    persona = render(st.prompt_effective("persona")[0]).strip()
    block = "" if minimal else _plugin_block("persona")
    if persona or block:
        parts.append("# 人设（与前台一致）\n" + "\n\n".join(x for x in (persona, block) if x))
    rules = behavior_lines("brain")
    if rules:
        parts.append("# 行为规范（用户设置，和上面冲突时以这里为准）\n" + "\n".join(f"- {r}" for r in rules))
    if st.get("memory.enabled") and not minimal:
        mems = _memories(60)
        if mems:
            parts.append("# 记忆（关于用户的长期信息，可能过时，以用户当下说的为准；过时的用 forget 删除）\n"
                         + "\n".join(f"- [{m['id']}] {m['text']}" for m in mems))
    if not minimal:
        try:   # docs/07 · 工具与技能: brain skills by name and purpose; the body is loaded with skill_read
            from . import skills as skills_mod
            block = skills_mod.brain_block(skills_mod.store())
            if block:
                parts.append(block)
        except Exception:  # noqa: BLE001 — a broken skill folder must not break the prompt
            logging.getLogger("genie.settings").exception("skills block failed")
    try:   # docs/12 · Skydive 快速通道: only when GENIE_SKYDIVE is on (otherwise byte-for-byte the original prompt)
        from .skydive.addendum import addendum_for
        sk = addendum_for("brain")
        if sk:
            parts.append(sk)
    except Exception:  # noqa: BLE001 — an addendum must never break the prompt
        logging.getLogger("genie.settings").exception("skydive addendum failed")
    return "\n\n".join(parts)


def front_prompt() -> str:
    """O5's task text: protocol head + task prompt, then a compact 补充规范 block (O5 is sensitive to prompt shape)."""
    if chat_only():
        return chat_prompt()
    st = store()
    from .skydive.addendum import compact_front_task, front_minimal_on, skydive_on
    minimal = skydive_on() and front_minimal_on()
    head = render(st.prompt_text("front_protocol"))
    task = render(compact_front_task() if minimal else st.prompt_effective("front_task")[0])
    extra: list[str] = []
    block = "" if minimal else _plugin_block("front_task")   # docs/11 §4.1: plugin pieces for the front (total capped at 1200 chars)
    if block:
        extra.append(block)
    rules = behavior_lines("front")
    if rules:
        extra.append("补充规范：\n" + "\n".join(f"- {r}" for r in rules))
    persona_text, persona_from = st.prompt_effective("persona")
    if persona_from != "default":   # the user's own persona, or a plugin's replacement of it
        persona = render(persona_text).strip()
        if persona:
            extra.append(f"人设（以此为准）：\n{persona}")
    if st.get("memory.enabled") and st.get("memory.to_front") and not minimal:
        mems = _memories(12, clip=80)
        if mems:
            extra.append("关于用户（记忆）：\n" + "\n".join(f"- {m['text']}" for m in mems))
    if not minimal:
        try:   # docs/07 · 工具与技能: front skills (their text) and front-scoped custom tools (called via delegate_task)
            from . import skills as skills_mod, toolbox as toolbox_mod
            for block in (skills_mod.front_block(skills_mod.store()), toolbox_mod.store().front_block()):
                if block:
                    extra.append(block)
        except Exception:  # noqa: BLE001
            logging.getLogger("genie.settings").exception("front skills/tools block failed")
    block = "" if minimal else _plugin_block("front_commands")   # docs/11 §4.1: plugin commands and front tools
    if block:
        extra.append(block)
    try:   # docs/12 · Skydive 快速通道: only when GENIE_SKYDIVE is on (otherwise the exact original text)
        from .skydive.addendum import addendum_for
        sk = addendum_for("front")
        if sk:
            from .skydive.addendum import action_prompt
            task = action_prompt(task, cua_mode())
            extra.append(sk)
    except Exception:  # noqa: BLE001
        logging.getLogger("genie.settings").exception("skydive addendum failed")
    text = f"{head}\n{task}"          # unchanged defaults give exactly the text O5 was tuned on
    if extra:
        text = text.rstrip() + "\n\n" + "\n".join(extra)
    return text
