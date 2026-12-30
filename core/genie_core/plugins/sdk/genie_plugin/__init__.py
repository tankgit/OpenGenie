"""genie_plugin — the Python SDK for OpenGenie code plugins (docs/11 §4.5).

A plugin's `main.py` (the manifest's `runtime.entry`) imports only this package and the standard library:

    from genie_plugin import plugin

    @plugin.tool("weather_now")             # a `kind: "python"` tool of this plugin; sync or async, (ctx, args)
    async def weather_now(ctx, args):
        data = await ctx.net.get("https://api.weather.example/v1/now", params={"city": args["city"]})
        ctx.storage.set("last_city", args["city"])
        return {"temp": data["temp"]}

    @plugin.on("activate")                 # also "deactivate", "settings.changed", "task.finished" (P2-3) …
    def start(ctx):
        ctx.log.info("ready")

    @plugin.migrate                         # run once when the user approves an update; (ctx, from_version)
    def migrate(ctx, from_version):
        if from_version < "1.2.0":          # Version compares like versions, not like strings
            ctx.storage.rename("city", "last_city")

The plugin runs in its own process (`plugin-host`): it never sees Genie's code, files, tokens or other plugins.
Everything goes through `ctx`, which asks genie-core over JSON-RPC; the core checks the plugin's permissions on every
call. This package is pure stdlib and imports nothing from genie_core.
"""
from __future__ import annotations

import inspect
import re
from typing import Any, Callable

from .context import Context, GenieError, PermissionDenied, redact  # noqa: F401

__all__ = ["plugin", "Plugin", "Context", "GenieError", "PermissionDenied", "Version", "redact"]
__version__ = "1.0.0"

LIFECYCLE = ("activate", "deactivate", "migrate", "settings.changed")
_NAME_RX = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
_TOPIC_RX = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")


class Version(str):
    """A version string that compares as MAJOR.MINOR.PATCH (so "1.10.0" > "1.9.0")."""

    def _key(self) -> tuple:
        m = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-(.+))?", str(self).strip())
        if not m:
            return (0, 0, 0, 0, str(self))
        return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0), 0 if m.group(4) else 1, m.group(4) or "")

    @staticmethod
    def _other(o: Any) -> tuple:
        return (o if isinstance(o, Version) else Version(str(o)))._key()

    def __lt__(self, o: Any) -> bool:  # type: ignore[override]
        return self._key() < self._other(o)

    def __le__(self, o: Any) -> bool:  # type: ignore[override]
        return self._key() <= self._other(o)

    def __gt__(self, o: Any) -> bool:  # type: ignore[override]
        return self._key() > self._other(o)

    def __ge__(self, o: Any) -> bool:  # type: ignore[override]
        return self._key() >= self._other(o)

    def __eq__(self, o: Any) -> bool:
        return self._key() == self._other(o)

    def __ne__(self, o: Any) -> bool:
        return not self.__eq__(o)

    __hash__ = str.__hash__


class Plugin:
    """What main.py registers: tool handlers, event / lifecycle handlers and migrations."""

    def __init__(self) -> None:
        self.tools: dict[str, Callable] = {}
        self.events: dict[str, list[Callable]] = {}
        self.migrations: list[Callable] = []

    def tool(self, name: str | Callable | None = None) -> Callable:
        """@plugin.tool("ns_name") — the handler of one of the manifest's `kind: "python"` tools: (ctx, args)."""
        def deco(fn: Callable, _name: str | None = None) -> Callable:
            n = _name or fn.__name__
            if not _NAME_RX.match(n):
                raise ValueError(f"tool name {n!r}: lowercase letters, digits and _ only")
            if n in self.tools:
                raise ValueError(f"tool {n} is registered twice")
            self.tools[n] = fn
            return fn
        if callable(name):                 # bare @plugin.tool: the function's name
            return deco(name)
        return lambda fn: deco(fn, name)

    def on(self, topic: str) -> Callable:
        """@plugin.on("activate" | "deactivate" | "settings.changed" | an event topic) — (ctx) or (ctx, event)."""
        if not isinstance(topic, str) or not _TOPIC_RX.match(topic):
            raise ValueError(f"bad event topic {topic!r}")

        def deco(fn: Callable) -> Callable:
            self.events.setdefault(topic, []).append(fn)
            return fn
        return deco

    event = on

    def migrate(self, fn: Callable | None = None) -> Callable:
        """@plugin.migrate (or @plugin.migrate()) — (ctx, from_version), run when an update is approved."""
        def deco(f: Callable) -> Callable:
            self.migrations.append(f)
            return f
        return deco(fn) if callable(fn) else deco

    def topics(self) -> list[str]:
        return sorted(t for t in self.events if t not in LIFECYCLE)

    def describe(self) -> dict:
        return {"tools": sorted(self.tools), "events": self.topics(),
                "lifecycle": sorted(t for t in self.events if t in LIFECYCLE), "migrate": bool(self.migrations)}


def call_flex(fn: Callable, *args: Any) -> Any:
    """Call a handler with as many of (ctx, args / event / from_version) as it takes."""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args)
    params = list(sig.parameters.values())
    if any(p.kind == p.VAR_POSITIONAL for p in params):
        return fn(*args)
    n = sum(1 for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD))
    return fn(*args[:n])


plugin = Plugin()
