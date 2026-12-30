"""LivePilot-derived unified CUA engine for OpenGenie.

This module is the adapter boundary. The planning loop, AX observation, action semantics and
reflection guards live in ``livepilot_backend``. OpenGenie's existing bridge, progress card and
cancellation lifecycle remain outside it.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from types import SimpleNamespace

from .. import debug
from . import metrics
from .lane import Outcome, Step
from .livepilot_backend.bridge_io import BridgeExecutor, BridgeObserver
from .livepilot_backend.compat import Metrics, Task as LivePilotTask, TaskResult
from .livepilot_backend.llm import LLMClient
from .livepilot_backend.planner import Planner, PlannerHooks, planner_tools
from .work_memory import Dispatch, Request, WorkMemory, current, delegated_report

log = logging.getLogger("genie.skydive.livepilot")


class _OpenGenieOverlay:
    """Use the existing progress card and status channel without importing LivePilot's overlay UI."""

    def __init__(self, lane):
        self.lane = lane
        self.bridge = lane.bridge
        self._status_seq = 0

    def alive(self) -> bool:
        return True

    def set_hidden(self, _on: bool) -> None:
        # The existing Hands/Stage layer owns visibility. Screenshots are captured by the backend observer.
        return None

    def status(self, state: str, title: str, sub: str = "", clear: bool = False) -> None:
        progress = getattr(self.lane, "progress", None)
        if progress is not None:
            label = title
            if sub:
                label = f"{title} · {sub}"
            try:
                progress.stage(label[:100])
            except Exception:
                pass
        if state in {"working", "done", "error", "cancelled"}:
            # Keep the subtitle legible. Raw tool arguments and timing counters
            # belong to the debug console, not the desktop.
            if state == 'working' and sub.startswith('第'):
                step = sub.partition(' · ')[0]
                text = f"{step} · {title.removeprefix('正在执行：')}"
            elif state == 'working' and sub == '准备观察界面…':
                text = title
            elif state == 'working' and sub:
                text = '正在重新核对画面…'
            else:
                text = title
            if re.search(r'输入(?!框)|键入|粘贴|密码|验证码|密钥', text):
                text = '正在输入…' if state == 'working' else ''
            self._status_seq += 1
            seq = self._status_seq
            self.bridge.fire("ui.status", text=text[:140])
            if state in {"done", "error", "cancelled"} or clear:
                # ui.status is persistent in the Mist layer. Clear the terminal
                # line after a short readable pause, unless a newer action has
                # already written another status.
                loop = asyncio.get_running_loop()
                loop.call_later(1.6, self._clear_status_if_current, seq)

    def _clear_status_if_current(self, seq: int) -> None:
        if seq == self._status_seq:
            self.bridge.fire("ui.status", text="")

    def clear(self) -> None:
        self._status_seq += 1
        self.bridge.fire("ui.status", text="")

    def action(self, op: str = "", **kw) -> None:
        progress = getattr(self.lane, "progress", None)
        if progress is not None:
            try:
                progress.tool("act_" + op, kw)
            except Exception:
                pass
        # Keep the existing visual layer informed. The App decides how to animate this status.
        label = {
            'click': '正在点击', 'double_click': '正在双击', 'right_click': '正在打开菜单',
            'scroll': '正在浏览', 'move': '正在移动指针', 'drag': '正在拖动', 'type': '正在输入',
            'window_tile': '正在排列窗口', 'window_frame': '正在调整窗口', 'window_close': '正在关闭窗口',
            'window_min': '正在最小化窗口', 'window_fullscreen': '正在切换全屏', 'key': '正在使用键盘',
            'open': '正在打开', 'shell': '正在运行命令', 'box': '正在定位控件',
            'wait': f"等待界面响应 · {kw.get('seconds', 2)} 秒",
        }.get(op, '正在操作')
        # Reuse OpenGenie's existing Stage visuals while the LivePilot executor owns the
        # actual CGEvent/AX action. This keeps the ghost-hand / keycap language consistent
        # without routing the action through the legacy Freefall planner.
        if op in {"click", "double_click", "right_click", "scroll", "move"} and kw.get("x") is not None and kw.get("y") is not None:
            self.bridge.fire("show.hand", at=[float(kw["x"]), float(kw["y"])], ttl=0.65)
        elif op == "drag" and isinstance(kw.get("from"), (list, tuple)):
            pt = kw.get("from")
            if len(pt) >= 2:
                self.bridge.fire("show.hand", at=[float(pt[0]), float(pt[1])], ttl=0.8)
        elif op == "key" and kw.get("label"):
            self.bridge.fire("show.keycap", combo=str(kw["label"]), ttl=0.75)
        self._status_seq += 1
        self.bridge.fire("ui.status", text=label)


class LivePilotEngine:
    def __init__(self, lane, cfg):
        self.lane = lane
        self.bridge = lane.bridge
        self.cfg = cfg
        self._cancel_event = asyncio.Event()
        self._task_counter = 0
        self.memory = WorkMemory()
        self._closed = False

        planner_cfg = SimpleNamespace(
            screenshot=_env("GENIE_SKYDIVE_LP_SCREENSHOT", "") or _cua_screenshot(),
            image_min_elements=int(_env("GENIE_SKYDIVE_LP_IMAGE_MIN_ELEMENTS", "8")),
            jpeg_quality=int(_env("GENIE_SKYDIVE_LP_JPEG_QUALITY", "70")),
            ax_max_elements=int(_env("GENIE_SKYDIVE_LP_AX_MAX_ELEMENTS", "180")),
            max_turns=int(_env("GENIE_SKYDIVE_LP_TURNS", _env("GENIE_SKYDIVE_PLANNER_TURNS", "30"))),
            idle_observe=True,
        )
        self.planner_cfg = planner_cfg
        self.overlay = _OpenGenieOverlay(lane)
        # The core process has no Accessibility / Screen-Recording trust (TCC lives in the App), so both
        # observation and actions go through the App bridge instead of direct pyobjc/CGEvent calls.
        self.observer = BridgeObserver(planner_cfg, self.bridge, overlay=self.overlay)
        self.executor = BridgeExecutor(self, overlay=self.overlay, observer=self.observer)
        self.llm = self._client(cfg)
        self.metrics = Metrics()
        self.planner = Planner(self.llm, self.observer, self.executor, self.metrics,
                               hooks=PlannerHooks(overlay=self.overlay, checkpoint=lambda t: self.memory.checkpoint(t)),
                               cfg=planner_cfg,
                               system_path=str(__import__("pathlib").Path(__file__).resolve().parents[3] / "prompts" / "backend_system_livepilot.md"))
        self.current: LivePilotTask | None = None
        self._prewarm_task: asyncio.Task | None = None

    @staticmethod
    def _client(cfg) -> LLMClient:
        base_url = str(getattr(cfg, "llm_base_url", "") or "")
        api_key = str(getattr(cfg, "llm_api_key", "") or "")
        protocol = getattr(cfg, "llm_protocol", "anthropic")
        # Chat completion limits also cover non-visible reasoning tokens.
        limit = int(getattr(cfg, "max_tokens", 4096)) if protocol in ('openai', 'responses') else 768
        return LLMClient(base_url, api_key, str(getattr(cfg, "model", "")), protocol=protocol,
                         thinking="disabled", max_tokens=limit, first_timeout=8.0,
                         timeout=max(20.0, float(getattr(cfg, "request_timeout", 90.0) or 90.0)))

    def reconfigure(self, cfg) -> None:
        # Do not forward an existing task's screenshot history to a different provider.
        self.cancel()
        if self._prewarm_task and not self._prewarm_task.done():
            self._prewarm_task.cancel()
        old = self.llm
        self.cfg = cfg
        self.llm = self.planner.llm = self._client(cfg)
        asyncio.get_running_loop().create_task(old.close())

    @property
    def busy(self) -> bool:
        return self.current is not None and not self.current.cancel_event.is_set()

    def cancel(self) -> None:
        self._cancel_event.set()
        if self.current is not None:
            self.current.cancel_event.set()
        self._cancel_event = asyncio.Event()

    def _schedule_card_cleanup(self, task: LivePilotTask, status: str) -> None:
        """Remove only task-scoped LivePilot cards after a readable terminal pause."""
        if status not in {"done", "failed", "cancelled"}:
            return
        ids = [cid for cid, transient in task.card_transient.items() if transient]
        if not ids:
            return
        delay = 0.0 if status == "cancelled" else (3.5 if status == "done" else 6.0)
        loop = asyncio.get_running_loop()
        for cid in ids:
            if delay <= 0:
                self.bridge.fire("ui.card_close", id=cid)
            else:
                loop.call_later(delay, lambda cid=cid: self.bridge.fire("ui.card_close", id=cid))

    async def prewarm(self) -> None:
        """Warm the exact LivePilot system/tool prefix without blocking a voice task."""
        if not self.llm.api_key or not self.llm.model or not self.llm.base_url:
            return
        if self._prewarm_task is not None and not self._prewarm_task.done():
            return
        async def run():
            try:
                out = await self.llm.prewarm(self.planner.system, planner_tools())
                log.info("livepilot planner prewarm ok=%s ms=%s", out.get("ok"), out.get("ms"))
            except Exception as exc:
                log.info("livepilot planner prewarm skipped error=%s", type(exc).__name__)
        self._prewarm_task = asyncio.create_task(run(), name="livepilot_planner_prewarm")

    async def _open_app(self, task: LivePilotTask, app: str, *, offline: bool = False) -> TaskResult:
        # Both the provisional prefix and the offline fallback are restricted to
        # exact foreground launches. Never send partial speech to the planner.
        from .. import settings
        from ..bridge import BridgeError
        from ..tools import ToolError
        from .native import launch
        if task.cancel_event.is_set():
            return TaskResult('cancelled')
        if (self.lane.dry_run or task.hints or settings.cua_mode() == 'front' or settings.get('behavior.confirm_all')
                or not settings.get('behavior.act_directly')):
            if offline:
                return TaskResult('failed', say='后台模型连接失败，未执行操作。', detail='model_connection_failed')
            return TaskResult('failed', detail='等待正式委派')
        started = time.perf_counter()
        try:
            await launch(self.bridge, app, task.cancel_event.is_set)
        except (BridgeError, ToolError) as exc:
            if offline:
                return TaskResult('failed', say='后台模型连接失败，本机也未能核实应用窗口。', detail=exc.code)
            return TaskResult('failed', detail='未核实应用窗口，等待正式委派')
        task.actions = 1
        self.observer.invalidate()
        task.effects.append('已核实应用进程和前台窗口')
        metrics.verified_action('livepilot.open.offline' if offline else 'livepilot.open')
        if offline:
            self.metrics.emit('action', task=task.id, op='open', route='offline', ok=True, verified=True,
                              exec_ms=round((time.perf_counter() - started) * 1000, 1))
            self.metrics.emit('task_done', task=task.id, status='done', turns=task.turns, actions=task.actions)
        return TaskResult('done')

    async def run(self, text: str, *, hints: list[str] | None = None) -> Outcome:
        self._task_counter += 1
        work = current.get() or Dispatch(Request(text, final=True))
        work.hints.extend(hints or [])
        task = LivePilotTask(id=f"lp-{self._task_counter}", goal=text, work=work,
                             cancel_event=self._cancel_event)
        # ActionQueue rebinds the same Dispatch after an ask answer. Share the
        # card ledger so a resumed planner can patch and clean up earlier cards.
        task.cards = work.cards
        task.card_transient = work.card_transient
        task.drawing_card_id = work.drawing_card_id
        self.current = task
        debug_token = debug.task.set(task.id)
        started = time.perf_counter()
        try:
            self.memory.start(task)
            self.metrics.emit('context', task=task.id, history=len(task.context), pending=len(work.remaining()))
            offline_launch = False
            debug.trace.emit('route', '选择执行方式', {
                'engine': 'local' if work.early_app else 'livepilot', 'task': task.id,
                'reason': '首段已明确指定应用，先尝试本机打开' if work.early_app else '由 LivePilot 观察界面并规划操作',
            }, origin='route', module='livepilot')
            if work.early_app:
                result = await self._open_app(task, work.early_app)
            else:
                result = await self.planner.run(task)
                if (result.status == 'failed' and result.detail == 'model_connection_failed'
                        and not task.actions and not task.hints and not work.disconnected):
                    from .early_open import split_open
                    app, rest = split_open(text)
                    # O5 can omit a qualifier such as “在后台”. A conflicting
                    # transcript must never turn that into a foreground launch.
                    original = work.request.original.strip()
                    if app and not rest and (not original or split_open(original) == (app, '')):
                        debug.trace.emit('route', '切换执行方式', {
                            'engine': 'local', 'task': task.id, 'reason': '模型连接失败，目标是明确的单步打开应用',
                        }, level='warn', origin='route', module='livepilot')
                        result = await self._open_app(task, app, offline=True)
                        offline_launch = result.status == 'done'
            status = str(result.status or "failed")
            if status == "cancelled":
                out_status = "cancelled"
            elif status == "done":
                out_status = "done"
            elif status in {"needs_input", "need_input", "ask"}:
                out_status = "needs_confirmation"
            else:
                out_status = "failed"
            detail = str(result.detail or "")
            say = str(result.say or '')
            if detail == 'model_connection_failed':
                self.metrics.emit('task_done', task=task.id, status=out_status, detail=detail,
                                  turns=task.turns, actions=task.actions)
            if (out_status == 'done' and not say and not task.cards
                    and delegated_report(' '.join([text, *task.hints]), work.request.original)):
                say = '、'.join(task.findings)[:1800]
                if not say:
                    out_status, detail = 'failed', '没有返回可展示的结果'
                    say = '没能取得可展示的结果。'
            state = 'need_input' if out_status == 'needs_confirmation' else out_status
            self.memory.finish(task, 'interrupted' if work.disconnected else state, say, detail)
            self._schedule_card_cleanup(task, out_status)
            self.metrics.emit("engine_done", task=task.id, status=out_status,
                              elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
            return Outcome(True, out_status, say=say,
                           meta={"engine": "livepilot", "turns": task.turns, "actions": task.actions,
                                 **({'fallback': 'verified_local_open'} if offline_launch else {}),
                                 "detail": detail, "question_options": result.options if state == 'need_input' else ()})
        except asyncio.CancelledError:
            self.memory.finish(task, 'interrupted' if work.disconnected else 'cancelled')
            return Outcome(True, "cancelled", meta={"engine": "livepilot"})
        except Exception as exc:
            self.memory.finish(task, 'failed', detail=type(exc).__name__)
            log.exception("livepilot engine failed")
            return Outcome(True, "failed", say="操作失败，已停下。",
                           meta={"engine": "livepilot", "detail": f"{type(exc).__name__}: {exc}"})
        finally:
            debug.task.reset(debug_token)
            # Planner failure/cancellation can return before emitting a terminal
            # overlay status. Always remove the last live operation subtitle.
            self.overlay.clear()
            if self.current is task:
                self.current = None
            # A native group can detect a takeover between RPCs without an
            # external cancel() call. Never poison the next independent task.
            if self._cancel_event is task.cancel_event and task.cancel_event.is_set():
                self._cancel_event = asyncio.Event()


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _cua_screenshot() -> str:
    try:
        from .. import settings
        return settings.cua_screenshot()
    except Exception:
        return "always"
