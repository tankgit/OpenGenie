"""The core → plugin event bus (docs/11 §4.3, §9.3 P2-3). Read-only, permission-filtered, fire-and-forget.

    emit(topic, data)                  from anywhere in the core: never blocks, never raises
    pm.emit_event(topic, data, only=…) the manager's delivery: active code plugins that list `topic` in
                                       contributes.events and hold its permission (runtime.event_permission)
    await shutdown(pm, timeout)        Genie quitting: lifecycle.shutdown to the running plugin-hosts, then stop them

Each plugin gets its events one after another on its own queue (runtime.Host); a failing or slow handler is a line
in that plugin's log, never an error in the core or someone else's plugin.

Topics and payloads (every payload also carries `topic` and `at`, epoch seconds — except schedule, whose `at` and
`scheduled_for` are local ISO times):

    task.finished       {task_id, status, say, origin}                                         events:tasks
    card.action         {card_id, origin, action, tool?, args?, status?} — the owning plugin only    cards
    connector.message   {connector_id, connector, kind, trigger, text}                         events:connectors
    connector.reply     {ask_id, connector, connector_id?, choice, label, text, by}            events:connectors
    settings.changed    {keys, values, source, scope: "genie"} — non-secret built-in keys       events:settings
                        (a plugin's own settings keep the settings.changed hook with scope "plugin")
    sense.changed       {sense, on, by, until}                                                 events:senses
    schedule            {automation, title, at, scheduled_for} — the owning plugin only         automations
    lifecycle.startup   {plugins} — once per genie-core start, when the app is connected        —
    lifecycle.shutdown  {} — before genie-core exits; only plugins whose process is running     —

Payloads are made JSON-safe and bounded here: strings ≤ 4000 characters, lists ≤ 50 items, nesting ≤ 5 levels.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .manager import PluginManager

log = logging.getLogger("genie.plugins")

MAX_TEXT = 4000
MAX_ITEMS = 50
MAX_DEPTH = 5
CONNECTOR_KINDS = ("notify", "ask", "status", "task", "result", "card", "context", "sync")   # not ping / triggers / secret …


def clip(v: Any, n: int = MAX_TEXT) -> str:
    s = "" if v is None else (v if isinstance(v, str) else str(v))
    return s if len(s) <= n else s[: n - 1] + "…"


def safe(v: Any, depth: int = 0) -> Any:
    """A JSON-safe, bounded copy."""
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    if isinstance(v, str):
        return clip(v)
    if depth >= MAX_DEPTH:
        return clip(repr(v), 200)
    if isinstance(v, dict):
        return {clip(k, 100): safe(x, depth + 1) for k, x in list(v.items())[:MAX_ITEMS]}
    if isinstance(v, (list, tuple, set)):
        return [safe(x, depth + 1) for x in list(v)[:MAX_ITEMS]]
    return clip(str(v), 400)


def payload(topic: str, data: dict | None) -> dict:
    out = safe(dict(data or {}))
    out.setdefault("at", time.time())
    out["topic"] = topic
    return out


def emit(topic: str, data: dict | None = None, *, only: str | None = None) -> list[str]:
    """Fire `topic` at the plugins that may have it. Returns the plugin ids it was queued for ([] when there is no
    plugin manager / loop yet). Never raises."""
    try:
        from .manager import peek
        pm = peek()
        if pm is None:
            return []
        return pm.emit_event(topic, data, only=only)
    except Exception:  # noqa: BLE001 — an event never hurts the place that emits it
        log.exception("plugins: emitting %s failed", topic)
        return []


def emit_card_action(pm: "PluginManager", origin: str, cid: Any, action: dict, result: dict | None) -> list[str]:
    """A user action on a plugin's card → card.action to that plugin only."""
    pid = origin.split(":")[1] if origin.startswith("plugin:") and origin.count(":") >= 1 else ""
    if not pid:
        return []
    act = {k: v for k, v in (action or {}).items() if k not in ("spec",)}
    data: dict[str, Any] = {"card_id": str(cid or ""), "origin": origin, "action": act}
    if isinstance(act.get("tool"), str):
        data["tool"] = act["tool"]
        data["args"] = (result or {}).get("args") if isinstance((result or {}).get("args"), dict) else act.get("args") or {}
    if result is not None and result.get("status"):
        data["status"] = result["status"]
    return pm.emit_event("card.action", data, only=pid)


async def shutdown(pm: "PluginManager", timeout: float = 1.5) -> None:
    """Genie is quitting: lifecycle.shutdown to every running plugin-host that listens (waited for ≤ timeout), the
    scheduler stops, then the processes stop (deactivate hook) — all of it best effort within about 2 × timeout."""
    sched = getattr(pm, "scheduler", None)
    if sched is not None:
        try:
            await asyncio.wait_for(sched.stop(), timeout)
        except Exception:  # noqa: BLE001
            pass
    rt = pm._runtime
    if rt is None:
        return
    waits = []
    for pid in pm.event_targets("lifecycle.shutdown"):
        h = rt.hosts.get(pid)
        if h is None or not h.alive():
            continue                      # not running: not worth starting a process just to say goodbye
        waits.append(rt.dispatch_event(pid, "lifecycle.shutdown", payload("lifecycle.shutdown", {}), wait=True))
    if waits:
        try:
            await asyncio.wait_for(asyncio.gather(*waits, return_exceptions=True), timeout)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass
    try:
        await asyncio.wait_for(rt.stop_all(), timeout)
    except (asyncio.TimeoutError, Exception):  # noqa: BLE001
        pass
    rt.kill_all_sync()
