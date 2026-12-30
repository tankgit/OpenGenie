"""Small compatibility types for the LivePilot planner inside genie-core."""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field

from .. import metrics as skydive_metrics
from ..work_memory import Dispatch
from ...debug import trace
from ...tasks import Result as CoreResult

log = logging.getLogger("genie.skydive.livepilot")

_METRIC_TITLES = {
    "task_start": "后台任务开始", "task_done": "后台任务结束", "task_aborted": "后台任务中止",
    "engine_done": "后台引擎结束", "turn": "后台回合", "obs": "环境观察",
    "action": "后台动作", "reflect": "后台反思", "loop_detected": "检测到循环",
    "dup_blocked": "拦截重复动作", "context": "上下文状态",
}


@dataclass
class Task:
    id: str | int
    goal: str
    hints: list[str] = field(default_factory=list)
    context: list[dict] = field(default_factory=list)
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    state: str = "running"
    turns: int = 0
    actions: int = 0
    close_shortcuts_used: int = 0
    work: Dispatch | None = None
    plan: list[str] = field(default_factory=list)
    findings: list[str] = field(default_factory=list)
    effects: list[str] = field(default_factory=list)
    cards: list[str] = field(default_factory=list)
    card_transient: dict[str, bool] = field(default_factory=dict)
    misses: list[str] = field(default_factory=list)
    private: bool = False
    no_disk: bool = False
    wait_streak: int = 0
    drawing_card_id: str = ''
    card_observation: dict | None = None  # latest projection only, never copied to work history
    card_preview: str = field(default='', repr=False)  # single model turn, opt-in


@dataclass
class TaskResult:
    status: str = "done"
    say: str = ""
    detail: str = ""
    options: tuple[str, ...] = ()


class Metrics:
    """Adapter preserving the livepilot event names in Skydive's JSONL metrics."""
    def emit(self, kind: str, **kw) -> None:
        event = {"tier": "livepilot", "event": kind, **kw}
        try:
            skydive_metrics.record(event)
        except Exception:
            pass
        if kind in {"task_start", "task_done", "loop_detected", "action", "turn", "obs", "reflect"}:
            log.info("livepilot %s %s", kind, _brief(kw))
        if trace.key:
            status = str(kw.get("status") or "")
            level = ("error" if status in {"failed", "error"} else
                     "warn" if kind in {"loop_detected", "task_aborted", "dup_blocked"} or
                     (kind == "action" and kw.get("ok") is False) else "")
            preview = (kw.get("goal") or kw.get("detail") or kw.get("text") or kw.get("op") or
                       kw.get("status") or _brief(kw, 200))
            ms = kw.get("exec_ms") if isinstance(kw.get("exec_ms"), (int, float)) else None
            trace.emit("brain", _METRIC_TITLES.get(kind, "后台 · " + kind), event,
                       level=level, ms=ms, origin="metric", module="livepilot.planner",
                       preview=str(preview))


def _brief(value, limit: int = 420) -> str:
    try:
        import json
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def task_result_to_core(result: TaskResult) -> CoreResult:
    """Convert a planner result to the existing conductor Result shape."""
    status = str(result.status or "failed")
    if status in ("needs_input", "ask"):
        status = "need_input"
    return CoreResult(status, say=str(result.say or ""), facts=str(result.detail or ""), question_options=result.options)
