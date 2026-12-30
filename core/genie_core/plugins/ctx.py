"""The core side of `ctx` (docs/11 §4.4, §4.5, §7): what a code plugin may ask Genie for, checked here — the plugin's
process is never trusted with a boundary.

    ctx member            permission              what the core enforces
    storage.*             —                       data/storage.json of this plugin only; keys ≤ 200 chars, ≤ 1 MB total, atomic
    files.read / list     —                       this plugin's approved package files only (the hashed list; no .., no symlinks)
    settings.*            settings                plugin.<id>.* through the manager's checks; secrets never; get_system: a short allow-list
    secrets.get           secrets                 own `type: "secret"` settings from the Keychain (p_<id>_<key>); the user confirms once per
                                                  process; after a no, 30 s before it may ask again; values are never logged or stored by Genie
    secrets.shared        secrets:<name>          one entry of the user's 密钥库: the user confirms every time; 30 s after a no
    cards.*               cards                   spec origin forced to plugin:<id>:ctx; patch / close only this plugin's cards
    ask                   —                       the hub's question channel (card · voice · Feishu), with a timeout
    notify                notify                  the hub's notices / voice (静默模式: only recorded), ≤ 10 a minute
    tools.call            tools                   own tools, and a short list of built-ins (library / memory need their
                                                  permission); L2 or "动手前确认" ones are refused (the brain asks the user)
    connectors.*          connectors              send / invoke through the hub
    net.request           network:<host>          only listed hosts (every redirect hop checked), 10 s, response ≤ 200 KB, audited
    events.on             events:<topic> …        the topic must be one it may receive

Everything a plugin does that matters goes into its own log and Genie's journal (runtime.audit) — never a secret value.
Adapters (keychain, asker, notifier, shared_secret, connectors, tool_context) default to the real app / hub and are
replaced by fakes in tests.
"""
from __future__ import annotations

import asyncio
import collections
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from . import manifest as mf
from .registry import atomic_write
from .runtime import CtxError, Peer, event_permission

if TYPE_CHECKING:
    from .runtime import Runtime

log = logging.getLogger("genie.plugins")

STORE_MAX = 1024 * 1024
KEY_MAX = 200
FILE_MAX = mf.MAX_FILE
SPEC_MAX = 64 * 1024
NET_TIMEOUT = 10
NET_MAX = 200 * 1024
NET_REDIRECTS = 5
SECRET_COOLDOWN = 30
NOTIFY_RATE = (10, 60)                 # at most 10 notifications a minute per plugin
SYSTEM_READABLE = ("assistant.name", "behavior.language", "behavior.verbosity")
# Built-in tools a plugin may call through ctx.tools.call, and the permission each needs besides `tools`.
BUILTIN_FOR_PLUGINS: dict[str, str] = {
    "info_search": "library", "info_get": "library", "info_save": "library", "info_update": "library",
    "remember": "memory", "update_memory": "memory", "skill_list": "tools", "skill_read": "tools", "voice_list": "tools",
}
LEVELS = ("silent", "notify", "speak")

# method → (permission rule, usable during a migration (sync))
METHODS: dict[str, tuple[str | None, bool]] = {
    "storage.get": (None, True), "storage.set": (None, True), "storage.delete": (None, True), "storage.list": (None, True),
    "storage.clear": (None, True), "storage.rename": (None, True),
    "files.read": (None, True), "files.list": (None, True),
    "settings.get": ("settings", True), "settings.set": ("settings", True), "settings.get_system": ("settings", True),
    "events.on": ("@event", True),
    "secrets.get": ("secrets", False), "secrets.shared": ("@shared", False),
    "cards.show": ("cards", False), "cards.patch": ("cards", False), "cards.close": ("cards", False),
    "ask": (None, False), "notify": ("notify", False), "tools.call": ("tools", False),
    "connectors.send": ("connectors", False), "connectors.invoke": ("connectors", False),
    "net.request": ("@network", False),
}


class SecretDenied(Exception):
    """The user said no (or the check failed) when asked to unlock a secret."""


def account(pid: str, key: str) -> str:
    """The Keychain account of a plugin's own secret (service co.opengenie.vault)."""
    return f"p_{pid}_{key}"


def _s(p: dict, key: str, n: int, *, required: bool = True) -> str:
    v = p.get(key)
    if v is None or v == "":
        if required:
            raise CtxError("invalid", f"缺少 {key}", -32602)
        return ""
    if not isinstance(v, str):
        raise CtxError("invalid", f"{key} 应该是文字", -32602)
    if len(v) > n:
        raise CtxError("invalid", f"{key} 太长了（最多 {n} 字）", -32602)
    return v


def _json_size(v: Any) -> int:
    try:
        return len(json.dumps(v, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise CtxError("invalid", "值要能存成 JSON（文字、数字、列表、对象）", -32602) from None


# ---------------------------------------------------------------------------------------------------- adapters

class BridgeKeychain:
    """Plugin secrets in the app's Keychain (service co.opengenie.vault), through the bridge: store / delete need no
    unlock; reveal asks the user (Touch ID / password) with a reason that names the plugin."""

    def __init__(self, bridge: Callable[[], Any]):
        self._bridge = bridge

    def _b(self) -> Any:
        b = self._bridge()
        if b is None or not getattr(getattr(b, "connected", None), "is_set", lambda: False)():
            raise CtxError("unavailable", "现在拿不到钥匙串（App 还没连上）")
        return b

    async def exists(self, acct: str) -> bool:
        from ..bridge import BridgeError
        try:
            return bool((await self._b().call("vault.exists", id=acct)).get("exists"))
        except BridgeError:
            return False

    async def reveal(self, acct: str, reason: str) -> str:
        from ..bridge import BridgeError
        try:
            r = await self._b().call("vault.reveal", id=acct, reason=reason)
        except BridgeError as e:
            if e.code == "denied":
                raise SecretDenied(e.message) from None
            raise CtxError(e.code, e.message) from None
        return str(r.get("value") or "")

    async def store(self, acct: str, value: str, label: str) -> None:
        from ..bridge import BridgeError
        try:
            await self._b().call("vault.store", id=acct, value=value, label=label)
        except BridgeError as e:
            raise CtxError(e.code, f"存进钥匙串失败：{e.message}") from None

    async def delete(self, acct: str) -> None:
        from ..bridge import BridgeError
        try:
            await self._b().call("vault.delete", id=acct)
        except BridgeError as e:
            raise CtxError(e.code, e.message) from None


async def _hub_ask(peer: Peer, question: str, options: list[dict], risk: str, timeout: float) -> dict | None:
    from ..connectors import hub
    h = hub()
    if h.bridge is None:
        raise CtxError("unavailable", "现在没法问用户（Genie 还没准备好）")
    who = f"插件「{peer.a.name}」"
    q = f"{who}问：{question}" + ("（有后果的操作）" if risk == "L2" else "")
    return await h._claude_ask(None, q, options, "", free_text=not options, waiting="", cid="genie", who=who, timeout=timeout)


async def _hub_notify(peer: Peer, text: str, level: str, title: str) -> str:
    from ..connectors import hub
    h = hub()
    c = {"id": f"plugin:{peer.pid}", "name": f"插件「{peer.a.name}」", "perms": {"speak": True, "wake": True, "ask": False}}
    return await h._present(c, level, title, text)


async def _vault_shared(peer: Peer, name: str, why: str) -> str:
    from ..connectors import hub
    from ..tools import vault
    from ..tools.registry import ToolError
    h = hub()
    if h.bridge is None:
        raise CtxError("unavailable", "现在拿不到密钥（Genie 还没准备好）")
    if not vault._on():
        raise CtxError("vault_off", "用户关掉了密钥库（设置 › 信息库）")
    try:
        item = vault.find(name)
        return await vault.hand_over(h.bridge, item, f"插件「{peer.a.name}」", why)
    except ToolError as e:
        if e.code == "denied":
            raise SecretDenied(e.message) from None
        raise CtxError(e.code, e.message) from None


class HubConnectors:
    def find(self, to: str) -> dict | None:
        from ..connectors import hub
        return hub().store.find(to)

    def send(self, cid: str, text: str, sender: str) -> dict:
        from ..connectors import hub
        return hub().send(cid, text, sender=sender)

    async def invoke(self, cid: str, trigger: str, args: dict, wait: float) -> dict:
        from ..connectors import hub
        return await hub().invoke(cid, trigger, args, wait)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None   # every hop is checked against the allow-list by hand


def split_host(netloc: str) -> tuple[str, str | None] | None:
    """`host[:port]` / `[v6][:port]` → (host, port), lowercased, brackets and a trailing dot dropped; None when malformed."""
    netloc = netloc.strip().lower()
    if not netloc or "@" in netloc:
        return None
    if netloc.startswith("["):
        end = netloc.find("]")
        if end < 0:
            return None
        host, rest = netloc[1:end], netloc[end + 1:]
        try:
            ipaddress.IPv6Address(host.split("%")[0])
        except ValueError:
            return None
        if rest and not rest.startswith(":"):
            return None
        port = rest[1:] if rest else None
    elif netloc.count(":") > 1:
        return None   # IPv6 must be bracketed: [::1] / [::1]:8080
    else:
        host, _, port = netloc.partition(":")
        port = port if ":" in netloc else None
        host = host.rstrip(".")
    if port is not None and not (port.isdigit() and 0 < int(port) < 65536):
        return None
    if not host:
        return None
    return host, (str(int(port)) if port is not None else None)


def _loopback(host: str) -> bool:
    """This Mac's own addresses: localhost / *.localhost, loopback, unspecified, link-local (v4, v6, v4-mapped).
    Anything malformed counts as local too (refused under network:*)."""
    sp = split_host(host)
    if sp is None:
        return True
    h = sp[0]
    if h == "localhost" or h.endswith(".localhost"):
        return True
    ip = _as_ip(h)
    if ip is None:
        return False
    if ip.is_loopback or ip.is_unspecified or ip.is_link_local:
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is None and ip in ipaddress.ip_network("::/96") and ip != ipaddress.IPv6Address("::"):
            ip = ipaddress.IPv4Address(int(ip))   # deprecated IPv4-compatible ::a.b.c.d
    return ip.is_loopback or ip.is_unspecified or ip.is_link_local


def host_allowed(host: str, perms: set[str]) -> bool:
    """`network:<host>` (any port) or `network:<host>:<port>` (IPv6 as `network:[::1]` / `network:[::1]:8080`);
    `network:*` is any public host — this Mac's own addresses (localhost, 127.x, ::1, link-local) need to be listed
    explicitly."""
    sp = split_host(host)
    if sp is None:
        return False
    h, port = sp
    for p in perms:
        if not p.startswith("network:") or p == "network:*":
            continue
        allowed = split_host(p[8:])
        if allowed is None:
            continue
        ah, aport = allowed
        if _same_host(ah, h) and (aport is None or aport == port):
            return True
    return "network:*" in perms and not _loopback(host)


_INET_ATON_RX = re.compile(r"^(0x[0-9a-f]*|[0-9]+)(\.(0x[0-9a-f]*|[0-9]+)){0,3}$")


def _as_ip(h: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address a literal host means to the resolver — including the short / hex / decimal IPv4 forms that
    inet_aton accepts (127.1, 0x7f000001, 2130706433, 0), so they can't slip past the loopback check."""
    try:
        return ipaddress.ip_address(h.split("%")[0])
    except ValueError:
        pass
    if _INET_ATON_RX.match(h):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(h))
        except OSError:
            return None
    return None


def _same_host(a: str, b: str) -> bool:
    if a == b:
        return True
    ia, ib = _as_ip(a), _as_ip(b)
    return ia is not None and ia == ib


def _fetch(url: str, method: str, headers: dict, body: bytes | None, timeout: float, perms: set[str], limit: int) -> dict:
    deadline = time.monotonic() + timeout
    hops = 0
    while True:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc or "@" in parts.netloc:
            raise CtxError("invalid", "只能访问 http:// 或 https:// 网址（不能带账号密码）", -32602)
        host = parts.netloc.lower()
        if not host_allowed(host, perms):
            sp = split_host(host)
            need = (f"[{sp[0]}]" if ":" in sp[0] else sp[0]) if sp else host
            raise CtxError("forbidden", f"插件没有访问 {host} 的权限（清单 permissions 里要有 network:{need}）")
        left = deadline - time.monotonic()
        if left <= 0:
            raise CtxError("timeout", f"网络请求超过 {timeout:g} 秒")
        handlers: list[Any] = [_NoRedirect()]
        if _loopback(host):
            handlers.append(urllib.request.ProxyHandler({}))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            resp = opener.open(req, timeout=left)
            status = resp.status
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308) and e.headers.get("Location"):
                hops += 1
                if hops > NET_REDIRECTS:
                    raise CtxError("redirects", "重定向次数太多") from None
                url = urllib.parse.urljoin(url, e.headers["Location"])
                if e.code == 303 or (e.code in (301, 302) and method not in ("GET", "HEAD")):
                    method, body = "GET", None
                continue
            resp, status = e, e.code
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", e)
            raise CtxError("network", f"请求失败：{reason}") from None
        try:
            raw = resp.read(limit + 1)
        except (socket.timeout, TimeoutError, OSError) as e:
            raise CtxError("network", f"读取响应失败：{e}") from None
        finally:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
        if len(raw) > limit:
            raise CtxError("too_big", f"响应超过 {limit // 1024} KB 上限")
        ctype = resp.headers.get("Content-Type", "") if resp.headers else ""
        text = raw.decode("utf-8", "replace")
        out: dict[str, Any] = {"status": status, "url": url, "headers": {"content-type": ctype}, "text": text, "bytes": len(raw)}
        if "json" in ctype.lower() or text[:1] in ("{", "["):
            try:
                out["json"] = json.loads(text)
            except ValueError:
                pass
        return out


# ---------------------------------------------------------------------------------------------------- the capabilities

class Capabilities:
    def __init__(self, rt: "Runtime"):
        self.rt = rt
        self.keychain: Any = BridgeKeychain(lambda: rt.pm.bridge)
        self.asker: Callable[..., Awaitable[dict | None]] = _hub_ask
        self.notifier: Callable[..., Awaitable[str]] = _hub_notify
        self.shared_secret: Callable[..., Awaitable[str]] = _vault_shared
        self.connectors: Any = HubConnectors()
        self.tool_context: Callable[[Peer], Any] | None = None
        self.net_limit = NET_MAX
        self.net_timeout = NET_TIMEOUT
        self._store_lock = threading.RLock()
        self._notified: dict[str, collections.deque] = {}

    @property
    def pm(self) -> Any:
        return self.rt.pm

    # ------------------------------------------------------------------ dispatch
    def _check(self, peer: Peer, method: str, params: dict) -> tuple[str | None, bool]:
        spec = METHODS.get(method)
        if spec is None:
            raise CtxError("unknown_method", f"没有这个 ctx 方法：{method}", -32601)
        rule, sync_ok = spec
        perms = peer.perms
        if rule is None:
            return rule, sync_ok
        if rule == "@network":
            return rule, sync_ok   # per host, in net_request
        if rule == "@shared":
            name = str(params.get("name") or "")
            if f"secrets:{name}" not in perms:
                raise CtxError("forbidden", f"插件没有声明权限 secrets:{name}，不能用密钥库里的「{name}」")
            return rule, sync_ok
        if rule == "@event":
            return rule, sync_ok   # per topic, in events_on
        if rule not in perms:
            raise CtxError("forbidden", f"插件没有声明权限 {rule}（{mf.permission_text(rule)[0]}），不能用 ctx.{method.split('.')[0]}")
        return rule, sync_ok

    async def handle(self, peer: Peer, method: str, params: dict) -> Any:
        _, sync_ok = self._check(peer, method, params)
        fn = getattr(self, "m_" + method.replace(".", "_"))
        if sync_ok:
            return fn(peer, params)
        if peer.migrating:
            raise CtxError("unavailable", f"迁移时不能用 ctx.{method}")
        return await fn(peer, params)

    def handle_sync(self, peer: Peer, method: str, params: dict) -> Any:
        """Only the quick members (a migration runs outside the event loop)."""
        _, sync_ok = self._check(peer, method, params)
        if not sync_ok:
            raise CtxError("unavailable", f"迁移时不能用 ctx.{method}（只能用 storage / files / settings / log）")
        return getattr(self, "m_" + method.replace(".", "_"))(peer, params)

    # ------------------------------------------------------------------ storage
    def _store_path(self, peer: Peer) -> Path:
        return self.pm.reg.data_dir(peer.pid) / "storage.json"

    def _load(self, peer: Peer) -> dict:
        p = self._store_path(peer)
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            self.rt.plugin_log(peer.pid, f"storage.json unreadable ({e}); starting empty")
            return {}

    def _save(self, peer: Peer, data: dict) -> None:
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if len(text.encode("utf-8")) > STORE_MAX:
            raise CtxError("too_big", f"插件存储超过 {STORE_MAX // 1024} KB 上限（大数据请用 ctx.storage.path() 存文件）")
        atomic_write(self._store_path(peer), text)

    @staticmethod
    def _key(p: dict, name: str = "key") -> str:
        k = _s(p, name, KEY_MAX)
        if any(ord(ch) < 32 for ch in k):
            raise CtxError("invalid", "键名里不能有控制字符", -32602)
        return k

    def m_storage_get(self, peer: Peer, p: dict) -> dict:
        k = self._key(p)
        with self._store_lock:
            d = self._load(peer)
        return {"found": k in d, "value": d.get(k)}

    def m_storage_set(self, peer: Peer, p: dict) -> dict:
        k = self._key(p)
        if "value" not in p:
            raise CtxError("invalid", "缺少 value", -32602)
        _json_size(p["value"])
        with self._store_lock:
            d = self._load(peer)
            d[k] = p["value"]
            self._save(peer, d)
        return {"ok": True}

    def m_storage_delete(self, peer: Peer, p: dict) -> dict:
        k = self._key(p)
        with self._store_lock:
            d = self._load(peer)
            hit = k in d
            if hit:
                d.pop(k)
                self._save(peer, d)
        return {"deleted": hit}

    def m_storage_list(self, peer: Peer, p: dict) -> dict:
        pre = _s(p, "prefix", KEY_MAX, required=False)
        with self._store_lock:
            d = self._load(peer)
        return {"keys": sorted(k for k in d if k.startswith(pre))}

    def m_storage_clear(self, peer: Peer, p: dict) -> dict:
        with self._store_lock:
            self._save(peer, {})
        self.rt.plugin_log(peer.pid, "storage cleared")
        return {"ok": True}

    def m_storage_rename(self, peer: Peer, p: dict) -> dict:
        old, new = self._key(p, "old"), self._key(p, "new")
        with self._store_lock:
            d = self._load(peer)
            if old not in d:
                return {"renamed": False}
            d[new] = d.pop(old)
            self._save(peer, d)
        return {"renamed": True}

    # ------------------------------------------------------------------ files (the approved package, read-only)
    def _pkg_files(self, peer: Peer) -> list[str]:
        return [f["path"] for f in peer.a.manifest.get("files") or []]

    def m_files_read(self, peer: Peer, p: dict) -> dict:
        rel = _s(p, "path", 400).strip()
        if rel.startswith("./"):
            rel = rel[2:]
        if not mf._rel_ok(rel):
            raise CtxError("forbidden", f"路径不安全：{rel}（只能读插件包里的文件）")
        if rel not in self._pkg_files(peer):
            raise CtxError("not_found", f"插件包里没有 {rel}")
        root = peer.a.root
        cur = root
        for part in PurePosixPath(rel).parts:
            cur = cur / part
            if cur.is_symlink():
                raise CtxError("forbidden", f"{rel} 是符号链接，不能读")
        try:
            if root.resolve() not in cur.resolve().parents or not cur.is_file():
                raise CtxError("forbidden", f"{rel} 不在插件包里")
            if cur.stat().st_size > FILE_MAX:
                raise CtxError("too_big", f"{rel} 太大了")
            return {"path": rel, "text": cur.read_text(encoding="utf-8")}
        except UnicodeDecodeError:
            raise CtxError("invalid", f"{rel} 不是 UTF-8 文本文件") from None
        except OSError as e:
            raise CtxError("not_found", f"读不了 {rel}：{e}") from None

    def m_files_list(self, peer: Peer, p: dict) -> dict:
        d = _s(p, "dir", 400, required=False).strip().strip("/")
        if d and not mf._rel_ok(d):
            raise CtxError("forbidden", f"路径不安全：{d}")
        files = self._pkg_files(peer)
        return {"files": sorted(f for f in files if not d or f.startswith(d + "/"))[:500]}

    # ------------------------------------------------------------------ settings
    def _schema(self, peer: Peer) -> dict:
        return {s["key"]: s for s in peer.a.c.get("settings") or []}

    def m_settings_get(self, peer: Peer, p: dict) -> dict:
        schema = self._schema(peer)
        values = self.pm.settings_values(peer.pid)
        key = p.get("key")
        if key in (None, ""):
            return {"values": {k: v for k, v in values.items() if schema.get(k, {}).get("type") != "secret"}}
        key = _s(p, "key", 64)
        s = schema.get(key)
        if s is None:
            raise CtxError("not_found", f"这个插件没有设置项 {key}")
        if s["type"] == "secret":
            raise CtxError("secret", f"{key} 是密钥：用 ctx.secrets.get(\"{key}\")")
        return {"found": True, "value": values.get(key)}

    def m_settings_set(self, peer: Peer, p: dict) -> dict:
        from .manager import PluginError
        key = _s(p, "key", 64)
        if "value" not in p:
            raise CtxError("invalid", "缺少 value", -32602)
        s = self._schema(peer).get(key)
        if s is not None and s["type"] == "secret":
            raise CtxError("secret", f"{key} 是密钥：只能由用户在设置页填，插件不能写")
        try:
            r = self.pm.settings_set(peer.pid, {key: p["value"]})
        except PluginError as e:
            raise CtxError("invalid", str(e), -32602) from None
        return {"ok": True, "value": r["values"].get(key), "changed": key in r.get("changed", [])}

    def m_settings_get_system(self, peer: Peer, p: dict) -> dict:
        from .. import settings
        key = _s(p, "key", 64)
        if key not in SYSTEM_READABLE:
            raise CtxError("forbidden", f"插件只能读这些 Genie 设置：{'、'.join(SYSTEM_READABLE)}")
        return {"value": settings.get(key)}

    # ------------------------------------------------------------------ events
    def m_events_on(self, peer: Peer, p: dict) -> dict:
        topic = _s(p, "topic", 64)
        miss = event_permission(topic, peer.perms)
        if miss:
            raise CtxError("forbidden", f"收不到 {topic} 事件：需要权限 {miss}")
        from .runtime import LIFECYCLE_TOPICS, declared_events
        if topic not in LIFECYCLE_TOPICS and topic not in declared_events(peer.a):
            raise CtxError("forbidden", f"收不到 {topic} 事件：要先在清单 contributes.events 里声明")
        return {"ok": True}

    # ------------------------------------------------------------------ secrets
    def _secret_keys(self, peer: Peer) -> list[dict]:
        return [s for s in peer.a.c.get("settings") or [] if s["type"] == "secret"]

    def _cooldown(self, at: float) -> None:
        wait = SECRET_COOLDOWN - (time.time() - at)
        if wait > 0:
            raise CtxError("cooldown", f"用户刚拒绝过，{int(wait) + 1} 秒内不能再要")

    async def m_secrets_get(self, peer: Peer, p: dict) -> dict:
        key = _s(p, "key", 64)
        declared = {s["key"]: s for s in self._secret_keys(peer)}
        if key not in declared:
            raise CtxError("not_declared", f"{key} 不是这个插件声明的密钥（type: \"secret\" 的设置项）；"
                                           "用户密钥库里的条目用 ctx.secrets.shared(name)")
        self._cooldown(peer.secret_denied_at)
        kc = self.keychain
        wanted = [key] if peer.secrets_unlocked else list(declared)   # once per process: all of them in one go
        present = [k for k in wanted if await kc.exists(account(peer.pid, k))]
        values: dict[str, Any] = {k: None for k in wanted}
        try:
            for k in present:
                label = declared[k]["label"]
                reason = (f"插件「{peer.a.name}」启动后要用它的密钥「{label}」（这次运行期间有效）" if not peer.secrets_unlocked
                          else f"插件「{peer.a.name}」要用它的密钥「{label}」")
                values[k] = await kc.reveal(account(peer.pid, k), reason)
        except SecretDenied:
            peer.secret_denied_at = time.time()
            self.rt.audit(peer.pid, f"secret {key}: the user said no")
            raise CtxError("denied", "用户没有同意（取消了或验证没通过）；30 秒内不要再要") from None
        if present:
            peer.secrets_unlocked = True
        self.rt.audit(peer.pid, f"secrets unlocked for this process: {', '.join(present) or '（都还没填）'}")
        return {"values": values}

    async def m_secrets_shared(self, peer: Peer, p: dict) -> dict:
        name = _s(p, "name", 80)
        why = _s(p, "why", 80, required=False)
        self._cooldown(peer.shared_denied.get(name, 0))
        try:
            value = await self.shared_secret(peer, name, why)
        except SecretDenied:
            peer.shared_denied[name] = time.time()
            self.rt.audit(peer.pid, f"shared secret 「{name}」: the user said no")
            raise CtxError("denied", "用户没有同意；30 秒内不要再要") from None
        self.rt.audit(peer.pid, f"shared secret 「{name}」 handed over" + (f" ({why})" if why else ""))
        return {"value": value}

    # ------------------------------------------------------------------ cards
    def _owns(self, peer: Peer, cid: str) -> bool:
        o = self.pm.card_origins.get(cid) or ""
        return o.startswith(f"plugin:{peer.pid}:")

    async def m_cards_show(self, peer: Peer, p: dict) -> dict:
        from .contributions import PluginToolError
        spec = p.get("spec")
        if not isinstance(spec, dict):
            raise CtxError("invalid", "spec 应该是 GenieUI 卡片对象", -32602)
        if _json_size(spec) > SPEC_MAX:
            raise CtxError("too_big", f"卡片太大了（上限 {SPEC_MAX // 1024} KB）")
        mine = f"plugin:{peer.pid}:"
        o = spec.get("origin")
        if o is not None and not (isinstance(o, str) and o.startswith(mine)):
            raise CtxError("forbidden", "卡片的 origin 由 Genie 填，插件不能冒充别的来源")
        cid = p.get("id")
        if cid is not None:
            if not isinstance(cid, str) or not self._owns(peer, cid):
                raise CtxError("forbidden", "只能更新这个插件自己的卡片")
        spec = {**spec, "origin": o if isinstance(o, str) else f"plugin:{peer.pid}:ctx"}
        try:
            new = await self.pm.show_spec(spec, cid)
        except PluginToolError as e:
            raise CtxError("unavailable", str(e)) from None
        self.rt.audit(peer.pid, f"card {new} shown", journal=False)
        return {"id": new}

    async def m_cards_patch(self, peer: Peer, p: dict) -> dict:
        cid = _s(p, "id", 120)
        ops = p.get("ops")
        if not isinstance(ops, list) or not ops or len(ops) > 50:
            raise CtxError("invalid", "ops 应该是 1–50 个操作的列表", -32602)
        if _json_size(ops) > SPEC_MAX or '"origin"' in json.dumps(ops, ensure_ascii=False):
            raise CtxError("forbidden", "不能通过 patch 改卡片的来源，或一次改太多")
        if not self._owns(peer, cid):
            raise CtxError("forbidden", "只能修改这个插件自己的卡片")
        await self._bridge_call(peer, "ui.card_patch", id=cid, ops=ops)
        return {"ok": True}

    async def m_cards_close(self, peer: Peer, p: dict) -> dict:
        cid = _s(p, "id", 120)
        if not self._owns(peer, cid):
            raise CtxError("forbidden", "只能关掉这个插件自己的卡片")
        await self._bridge_call(peer, "ui.card_close", id=cid)
        self.pm.card_origins.pop(cid, None)
        return {"ok": True}

    async def _bridge_call(self, peer: Peer, method: str, **kw: Any) -> Any:
        from ..bridge import BridgeError
        b = self.pm.bridge
        if b is None or not getattr(getattr(b, "connected", None), "is_set", lambda: False)():
            raise CtxError("unavailable", "App 还没连上")
        try:
            return await b.call(method, **kw)
        except BridgeError as e:
            raise CtxError(e.code, e.message) from None

    # ------------------------------------------------------------------ ask / notify
    async def m_ask(self, peer: Peer, p: dict) -> dict:
        q = _s(p, "question", 600)
        risk = p.get("risk") or "L1"
        if risk not in ("L0", "L1", "L2"):
            raise CtxError("invalid", "risk 只能是 L0 / L1 / L2", -32602)
        opts: list[dict] = []
        raw = p.get("options") or []
        if not isinstance(raw, list) or len(raw) > 4:
            raise CtxError("invalid", "options 最多 4 个", -32602)
        for i, o in enumerate(raw):
            if isinstance(o, str):
                o = {"id": o, "label": o}
            if not isinstance(o, dict) or not str(o.get("label") or o.get("id") or "").strip():
                raise CtxError("invalid", "options 每项写成文字或 {id, label}", -32602)
            label = str(o.get("label") or o.get("id"))[:24]
            opts.append({"id": str(o.get("id") or label)[:48] or str(i + 1), "label": label, **({"danger": True} if o.get("danger") else {})})
        if risk == "L2" and not opts:
            opts = [{"id": "yes", "label": "允许"}, {"id": "no", "label": "不允许", "danger": True}]
        try:
            timeout = float(p.get("timeout") or 120)
        except (TypeError, ValueError):
            timeout = 120.0
        timeout = max(10.0, min(timeout, 900.0))
        ans = await self.asker(peer, q, opts, risk, timeout)
        answered = bool(ans) and not ans.get("expired")
        self.rt.audit(peer.pid, f"asked the user ({risk}): {q[:60]} → {'answered' if answered else 'no answer'}")
        if not answered:
            return {"answered": False}
        return {"answered": True, "choice": ans.get("choice"), "label": ans.get("label"), "text": ans.get("text") or ""}

    async def m_notify(self, peer: Peer, p: dict) -> dict:
        text = _s(p, "text", 2000)
        title = _s(p, "title", 80, required=False)
        level = p.get("level") or "notify"
        if level not in LEVELS:
            raise CtxError("invalid", f"level 只能是 {' / '.join(LEVELS)}", -32602)
        n, window = NOTIFY_RATE
        q = self._notified.setdefault(peer.pid, collections.deque())
        now = time.monotonic()
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= n:
            raise CtxError("rate_limited", f"通知太频繁了（每分钟最多 {n} 条）")
        q.append(now)
        how = await self.notifier(peer, text, level, title)
        self.rt.audit(peer.pid, f"notify ({level}) → {how}: {text[:60]}", journal=False)
        return {"ok": True, "delivered": how}

    # ------------------------------------------------------------------ tools
    async def m_tools_call(self, peer: Peer, p: dict) -> dict:
        from .. import settings
        from . import contributions as contrib
        name = _s(p, "name", 64)
        args = p.get("args") or {}
        if not isinstance(args, dict):
            raise CtxError("invalid", "args 应该是对象", -32602)
        a = peer.a
        spec = a.tool(name)
        if spec is not None:   # one of its own tools: the same checks as the brain's path, minus asking
            values = a.settings()
            try:
                args = contrib.prepare_args(spec, args, values)
            except contrib.PluginToolError as e:
                raise CtxError("invalid", str(e), -32602) from None
            if contrib.effective_risk(spec, args, values) == "L2":
                raise CtxError("needs_confirmation", f"{name} 是 L2（有后果的）工具：插件不能直接调用，先用 ctx.ask 问用户，再交给大脑去做")
            if contrib.needs_act_confirm(spec) and settings.get("behavior.confirm_all"):
                raise CtxError("needs_confirmation", "用户设置了“动手前都先确认”：插件不能自己调用会动手的工具")
            nested = spec["kind"] == "python" and bool(a.manifest.get("runtime"))
            try:
                if nested:
                    out = await self.rt.call_tool(a, spec, args, nested=True)
                else:
                    out = await contrib.run_tool(a, spec, args)
            except contrib.PluginToolError as e:
                raise CtxError("tool_failed", str(e)) from None
            self.rt.audit(peer.pid, f"ctx.tools.call {name} (own)", journal=False)
            return {"result": out}
        owner = self.pm.tool_names().get(name)
        if owner is not None:
            raise CtxError("forbidden", f"{name} 是插件 {owner} 的工具：插件只能调用自己的工具")
        need = BUILTIN_FOR_PLUGINS.get(name)
        if need is None:
            raise CtxError("forbidden", f"插件不能调用内置工具 {name}（能调用的：{'、'.join(sorted(BUILTIN_FOR_PLUGINS))}）")
        if need not in peer.perms:
            raise CtxError("forbidden", f"调用 {name} 需要权限 {need}（{mf.permission_text(need)[0]}）")
        t = self.pm.registry_get(name) if self.pm.registry_get else None
        if t is None or not t.is_available():
            raise CtxError("unavailable", f"现在用不了 {name}")
        if t.risk not in ("L0", "L1"):
            raise CtxError("needs_confirmation", f"{name} 是 {t.risk}：插件不能直接调用")
        from ..tools.registry import ToolError
        tctx = self._tool_ctx(peer)
        try:
            out = await t.handler(tctx, args)
        except ToolError as e:
            raise CtxError(e.code, e.message) from None
        self.rt.audit(peer.pid, f"ctx.tools.call {name} (built-in)")
        from ..tools.registry import to_text
        return {"result": out if isinstance(out, (dict, list, str, int, float, bool)) or out is None else to_text(out)}

    def _tool_ctx(self, peer: Peer) -> Any:
        """A task of its own for a built-in tool: no L2 grants, nothing confirmed — require_l2 always refuses."""
        if self.tool_context is not None:
            return self.tool_context(peer)
        from ..tasks import Task
        from ..tools.registry import ToolContext
        conductor = None
        try:
            from ..connectors import hub
            conductor = hub().conductor
        except Exception:  # noqa: BLE001
            pass
        return ToolContext(bridge=self.pm.bridge, task=Task(id=f"plugin-{peer.pid}", text="", origin="plugin"), conductor=conductor)

    # ------------------------------------------------------------------ connectors
    def _connector(self, to: str) -> dict:
        c = self.connectors.find(to)
        if c is None:
            raise CtxError("not_found", f"没有叫「{to}」的连接器")
        return c

    async def m_connectors_send(self, peer: Peer, p: dict) -> dict:
        c = self._connector(_s(p, "to", 80))
        text = _s(p, "text", 2000)
        msg = self.connectors.send(c["id"], text, f"plugin:{peer.pid}")
        self.rt.audit(peer.pid, f"connector message to {c.get('name')}")
        return {"ok": True, "id": (msg or {}).get("id")}

    async def m_connectors_invoke(self, peer: Peer, p: dict) -> dict:
        from ..connectors.store import ConnectorError
        c = self._connector(_s(p, "to", 80))
        trigger = _s(p, "trigger", 48)
        args = p.get("args") or {}
        if not isinstance(args, dict):
            raise CtxError("invalid", "args 应该是对象", -32602)
        try:
            wait = max(1.0, min(float(p.get("wait") or 60), 120.0))
        except (TypeError, ValueError):
            wait = 60.0
        try:
            r = await self.connectors.invoke(c["id"], trigger, args, wait)
        except ConnectorError as e:
            raise CtxError("invalid", str(e)) from None
        self.rt.audit(peer.pid, f"connector invoke {c.get('name')}.{trigger} → {r.get('status')}")
        return r

    # ------------------------------------------------------------------ network
    async def m_net_request(self, peer: Peer, p: dict) -> dict:
        method = str(p.get("method") or "GET").upper()
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
            raise CtxError("invalid", "method 只能是 GET / POST / PUT / PATCH / DELETE / HEAD", -32602)
        url = _s(p, "url", 4000)
        params = p.get("params")
        if params:
            if not isinstance(params, dict):
                raise CtxError("invalid", "params 应该是对象", -32602)
            q = urllib.parse.urlencode({str(k): v if isinstance(v, str) else json.dumps(v, ensure_ascii=False) for k, v in params.items()})
            url += ("&" if "?" in url else "?") + q
        headers: dict[str, str] = {}
        for k, v in (p.get("headers") or {}).items() if isinstance(p.get("headers"), dict) else ():
            k = str(k)
            if k.lower() in ("host", "content-length", "connection", "transfer-encoding") or not re.match(r"^[A-Za-z0-9-]{1,64}$", k):
                continue
            headers[k] = str(v)[:4000]
        headers.setdefault("User-Agent", f"OpenGenie-plugin/{peer.pid}")
        body: bytes | None = None
        if p.get("json") is not None:
            body = json.dumps(p["json"], ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        elif p.get("data") is not None:
            body = str(p["data"]).encode("utf-8")
        if body is not None and len(body) > NET_MAX:
            raise CtxError("too_big", f"请求体超过 {NET_MAX // 1024} KB")
        try:
            timeout = min(float(p.get("timeout") or self.net_timeout), float(self.net_timeout))
        except (TypeError, ValueError):
            timeout = float(self.net_timeout)
        parts = urllib.parse.urlsplit(url)
        where = f"{method} {parts.scheme}://{parts.netloc}{parts.path}"[:200]   # never the query (keys live there)
        t0 = time.monotonic()
        try:
            r = await asyncio.to_thread(_fetch, url, method, headers, body, timeout, peer.perms, self.net_limit)
        except CtxError as e:
            self.rt.audit(peer.pid, f"net {where} refused/failed: {e.code}")
            raise
        self.rt.audit(peer.pid, f"net {where} → {r['status']} ({r['bytes']} B, {1000 * (time.monotonic() - t0):.0f} ms)")
        r.pop("bytes", None)
        return r


# ---------------------------------------------------------------------------------------------------- settings page

async def set_secret(pm: Any, pid: str, key: str, value: str) -> None:
    """The user typed a plugin secret on its settings page: into the Keychain (empty → removed), never settings.json."""
    caps = pm.runtime.get_caps()
    s = next((x for x in pm._schema(pid) if x["key"] == key and x["type"] == "secret"), None)
    if s is None:
        raise CtxError("not_found", f"这个插件没有密钥设置项 {key}")
    acct = account(pid, key)
    if value:
        await caps.keychain.store(acct, value, f"插件 {pid} · {s['label']}")
    else:
        await caps.keychain.delete(acct)
    pm.reg.log(pid, f"secret {key} {'saved to' if value else 'removed from'} the Keychain")


async def secret_status(pm: Any, pid: str) -> dict[str, bool]:
    caps = pm.runtime.get_caps()
    out = {}
    for s in pm._schema(pid):
        if s["type"] == "secret":
            try:
                out[s["key"]] = bool(await caps.keychain.exists(account(pid, s["key"])))
            except CtxError:
                out[s["key"]] = False
    return out


def forget_secrets(pm: Any, pid: str, keys: list[str]) -> None:
    """Uninstall: the plugin's own Keychain entries go too (docs/11 §6.5), in the background. Without the app right
    now they stay behind (logged) — unreadable to anyone but OpenGenie, and no plugin claims them any more."""
    if not keys:
        return
    caps = pm.runtime.get_caps()

    async def go() -> None:
        for k in keys:
            try:
                await caps.keychain.delete(account(pid, k))
                pm.reg.log(pid, f"secret {k} removed from the Keychain")
            except Exception as e:  # noqa: BLE001
                log.info("plugin %s: removing secret %s failed: %s", pid, k, e)
    try:
        asyncio.get_running_loop().create_task(go())
    except RuntimeError:
        try:
            asyncio.run(go())
        except Exception:  # noqa: BLE001
            log.info("plugin %s: secrets not removed (no app)", pid)
