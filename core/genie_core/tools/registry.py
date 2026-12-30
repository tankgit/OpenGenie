"""Tool registry: definitions for the LLM + execution with risk policy and default visuals (04 §7)."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:
    from ..bridge import Bridge
    from ..conductor import Conductor
    from ..tasks import Task

log = logging.getLogger("genie.tools")


@dataclass
class ToolContext:
    bridge: "Bridge"
    task: "Task"
    conductor: "Conductor"


@dataclass
class ToolOutput:
    """Rich tool result: text plus optional JPEG images (base64)."""
    text: str
    images: list[str] = field(default_factory=list)
    is_error: bool = False


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


Handler = Callable[[ToolContext, dict], Awaitable[Any]]


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    handler: Handler
    risk: str = "L0"            # L0 read-only, L1 reversible UI, L2 consequential (needs ask_user), L3 forbidden
    lane: str = "serial"        # serial: runs in order; free: fire-and-forget visuals
    kind: str = "see"           # see | act | show | ui | coord
    available: Callable[[], bool] | None = None   # offered to the model only while this returns True

    def is_available(self) -> bool:
        return self.available is None or bool(self.available())

    def definition(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.schema}


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        # The toolbox (docs/07 · 工具与技能): custom tools appear here, switched-off built-ins disappear.
        self.dynamic: Callable[[], list[Tool]] | None = None
        self.disabled: Callable[[], set[str]] | None = None

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def _off(self) -> set[str]:
        try:
            return self.disabled() if self.disabled else set()
        except Exception:  # noqa: BLE001 — a broken toolbox file must not take the brain down
            log.exception("toolbox: reading disabled tools failed")
            return set()

    def _extra(self) -> list[Tool]:
        try:
            return [t for t in (self.dynamic() if self.dynamic else []) if t.name not in self._tools]
        except Exception:  # noqa: BLE001
            log.exception("toolbox: loading custom tools failed")
            return []

    def tool(self, name: str, description: str, properties: dict | None = None, required: list[str] | None = None,
             **kw: Any) -> Callable[[Handler], Handler]:
        def deco(fn: Handler) -> Handler:
            schema = {"type": "object", "properties": properties or {}}
            if required:
                schema["required"] = required
            self.add(Tool(name=name, description=description, schema=schema, handler=fn, **kw))
            return fn
        return deco

    def get(self, name: str) -> Tool | None:
        from ..settings import chat_only
        if chat_only():
            return self._tools.get(name) if name == 'finish' else None
        t = self._tools.get(name)
        if t is not None:
            return None if name in self._off() else t
        return next((x for x in self._extra() if x.name == name), None)

    def definitions(self) -> list[dict]:
        from ..settings import chat_only
        if chat_only():
            finish = self.get('finish')
            return [finish.definition()] if finish else []
        off = self._off()
        tools = [t for t in self._tools.values() if t.name not in off] + self._extra()
        return [t.definition() for t in tools if t.is_available()]

    def __iter__(self):
        """The built-in tools (all of them, switched off or not)."""
        return iter(self._tools.values())


def to_text(value: Any, limit: int = 14000) -> str:
    if isinstance(value, str):
        s = value
    else:
        s = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return s if len(s) <= limit else s[:limit] + f"…（已截断，共 {len(s)} 字符）"
