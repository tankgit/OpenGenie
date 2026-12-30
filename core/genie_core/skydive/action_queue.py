"""One serial stream of UI effects per voice command. No idle worker or polling.

Entries are addressable (id / status / text) so the front can manage the queue on the
user's behalf: list, pause, resume, delete, move (插队) and edit a queued task.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import itertools
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .. import pointing
from ..debug import dispatch, log_text, trace
from ..tasks import Result
from .metrics import queue_timing
from .work_memory import Dispatch

log = logging.getLogger('genie.skydive')
_dispatch_ids = itertools.count(1)


@dataclass
class Entry:
    id: int
    epoch: int
    run: Callable[[], Awaitable[Result]]
    future: asyncio.Future
    context: contextvars.Context
    at: float
    source: str
    kind: str
    independent: bool
    text: str = ''
    status: str = 'queued'          # queued | running | paused | done | failed | cancelled | needs_confirmation
    rebind: Callable[[str], Callable[[], Awaitable[Result]]] | None = None
    work: Dispatch | None = None

    def emit(self, title, data, **kwargs):
        # The worker may still have the first speaker's context when another
        # utterance or a typed request is dequeued. Use the enqueuer's context.
        if trace.key:
            self.context.run(trace.emit, 'route', title, data, origin='queue', module='action_queue', **kwargs)

    def describe(self) -> dict:
        return {"id": self.id, "status": self.status, "text": self.text, "source": self.source,
                "kind": self.kind, "age_ms": round((time.monotonic() - self.at) * 1000)}


class ActionQueue:
    """Enqueue synchronously, so a later ASR update cannot overtake an O5 call.

    A job owns the head until its model has reviewed the effect, including any
    corrective tool calls. No other job may interleave with those calls.
    """
    def __init__(self, epoch):
        self.epoch = epoch
        self.pending: deque[Entry] = deque()
        self.worker = self.running = None
        self.stopped = False
        self.blocked = None
        self._blocked_epoch = None
        self.paused = False
        self._resume = asyncio.Event()
        self._next_id = 1
        self._running_entry: Entry | None = None
        self._paused_entry: Entry | None = None
        self._deleted_running: Entry | None = None
        self._question_entry: Entry | None = None
        self._answer_event = asyncio.Event()

    def put(self, run, source, kind, independent=False, *, text='', rebind=None, work=None):
        future = asyncio.get_running_loop().create_future()
        entry = Entry(self._next_id, self.epoch, run, future, contextvars.copy_context(), time.monotonic(),
                      source, kind, independent, text=str(text or ''), rebind=rebind, work=work)
        if work:
            work.queue, work.entry_id = self, entry.id
        entry.context.run(dispatch.set, {'id': f'D{next(_dispatch_ids)}', 'queue_id': entry.id,
                                         'call_id': getattr(work, 'call', '')})
        self._next_id += 1
        if self.stopped:
            future.set_result(Result('cancelled'))
        elif len(self.pending) >= 64:
            self.stop()
            future.set_result(Result('failed', say='待执行的动作太多，已停止。'))
        else:
            self.pending.append(entry)
            if trace.key:
                entry.emit('动作入队', {'kind': kind, 'source': source, 'depth': len(self.pending),
                                     'epoch': entry.epoch, 'id': entry.id, 'goal': log_text(entry.text[:240], True)},
                           preview=kind)
            if not self.worker:
                self.worker = asyncio.create_task(self._drain())
        return future

    def stop(self, *, disconnected=False):
        if disconnected and self._running_entry and (work := self._running_entry.work):
            work.unfinished = work.remaining()
            work.disconnected = True
        self._paused_entry = None
        self._question_entry = None
        self._answer_event.set()
        self.stopped = True
        self.paused = False
        self._resume.set()
        while self.pending:
            item = self.pending.popleft()
            item.status = 'cancelled'
            item.emit('排队取消', {'id': item.id, 'status': 'cancelled'}, level='warn')
            if not item.future.done():
                item.future.set_result(Result('cancelled'))
        if self.running and self.running is not asyncio.current_task():
            self.running.cancel()

    # ------------------------------------------------------------------ queue management
    def refresh_label(self, work: Dispatch, text: str) -> None:
        """The reserved entry's argument was completed before its first action."""
        item = self._running_entry
        if not item or item.work is not work:
            item = self._pending_entry(work.entry_id) if work.entry_id is not None else None
        if item and item.work is work and not item.future.done():
            item.text = text

    def amend(self, text: str) -> bool:
        if self.stopped or self.blocked or not text.strip():
            return False
        item = self._running_entry or next(iter(self.pending), None)
        if not item or not item.work or item.future.done() or (item.work.record and item.status == 'running'):
            return False
        item.work.hints.append(text.strip())
        if refs := pointing.delegated.get():
            item.work.referents = refs
        return True

    @property
    def waiting_question(self) -> bool:
        return self._question_entry is not None and self.blocked is not None and self.blocked.status == 'need_input'

    def state(self) -> list[dict]:
        out: list[dict] = []
        if self._running_entry is not None:
            out.append(self._running_entry.describe())
        elif self._question_entry is not None:
            row = self._question_entry.describe()
            row["status"] = "needs_confirmation"
            out.append(row)
        for item in self.pending:
            if item.future.done():
                continue
            out.append(item.describe())
        return out

    def answer(self, text: str) -> asyncio.Future | None:
        """Resume the entry waiting on an act.ask result with the user's answer."""
        text = str(text or '').strip()
        item = self._question_entry
        if item is None or not text or self.stopped or self.blocked is None or self.blocked.status != 'need_input':
            return None
        if item.work is not None:
            item.work.hints.append('用户回答后台问题：' + text)
            item.work.blocked = False
            item.work.reported = False
            item.work.record = None
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        # The original future already delivered need_input to its watcher. Rebind the
        # same queue entry so its existing run closure keeps the task goal and context.
        item.future = future
        item.status = 'queued'
        if item.work is not None:
            setattr(future, 'livepilot_work', item.work)
        self._question_entry = None
        self.blocked = None
        self._blocked_epoch = None
        self.pending.appendleft(item)
        self._answer_event.set()
        item.emit('后台问题已收到用户回答', {'id': item.id})
        return future

    def _pending_entry(self, entry_id: int) -> Entry | None:
        for item in self.pending:
            if item.id == entry_id:
                return item
        return None

    def pause(self) -> list[dict]:
        """Hold the queue. A running entry is interrupted and kept at the head for resume()."""
        if self.stopped:
            return []
        self.paused = True
        self._resume.clear()
        item = self._running_entry
        if item is not None and not item.future.done():
            self._paused_entry = item
            item.status = 'paused'
            if self.running and self.running is not asyncio.current_task():
                self.running.cancel()
        return self.state()

    def resume(self) -> list[dict]:
        if self.stopped:
            return []
        self.paused = False
        self._resume.set()
        if not self.worker and (self.pending or self._running_entry is not None):
            self.worker = asyncio.create_task(self._drain())
        return self.state()

    def delete(self, entry_id: int) -> bool:
        item = self._pending_entry(entry_id)
        if item is not None:
            self.pending.remove(item)
            item.status = 'cancelled'
            item.emit('排队取消', {'id': item.id, 'status': 'cancelled'}, level='warn')
            if not item.future.done():
                item.future.set_result(Result('cancelled'))
            return True
        running = self._running_entry
        if running is not None and running.id == entry_id:
            self._paused_entry = None
            self._deleted_running = running
            if self.running and self.running is not asyncio.current_task():
                self.running.cancel()
            return True
        return False

    def move(self, entry_id: int, to='front') -> bool:
        """Move a queued entry: to='front' (插队到最前) | 'back' | 1-based position."""
        item = self._pending_entry(entry_id)
        if item is None:
            return False
        self.pending.remove(item)
        if to == 'front':
            self.pending.appendleft(item)
        elif to == 'back':
            self.pending.append(item)
        else:
            try:
                pos = int(to)
            except (TypeError, ValueError):
                pos = 1
            self.pending.insert(max(0, min(pos - 1, len(self.pending))), item)
        return True

    def edit(self, entry_id: int, text: str) -> bool:
        """Rewrite a queued entry's goal text (the entry must have been put with a rebind factory)."""
        text = str(text or '').strip()
        item = self._pending_entry(entry_id)
        if item is None or not text or item.rebind is None:
            return False
        item.text = text
        if item.work:
            item.work.hints.clear()
            item.work.early_app = ''
            item.work.correction = '队列目标已修改，只执行当前的新目标'
            item.work.referents = pointing.delegated.get() or ()
        item.run = item.rebind(text)
        if trace.key:
            item.emit('修改排队目标', {'id': item.id, 'goal': log_text(item.text[:240], True)})
        # The replacement may now depend on the previous action.
        item.independent = False
        return True

    async def _drain(self):
        try:
            while True:
                while self.paused and not self.stopped:
                    await self._resume.wait()
                    self._resume.clear()
                if self.stopped or not self.pending:
                    break
                item = self.pending.popleft()
                if item.future.done():
                    continue
                # A new utterance may already be queued when the old action fails.
                # Scope ordinary failures to the entry that produced them. Confirmation
                # and explicit stop remain barriers regardless of the utterance.
                if self.blocked and (self.blocked.status == 'need_input' or
                                     (not item.independent and item.epoch == self._blocked_epoch)):
                    item.status = self.blocked.status
                    if item.work:
                        item.work.blocked = True
                    log.info('queue blocked epoch=%d id=%d by_epoch=%s status=%s',
                             item.epoch, item.id, self._blocked_epoch, item.status)
                    item.emit('前置操作未完成，跳过关联动作',
                              {'epoch': item.epoch, 'id': item.id, 'status': item.status}, level='warn')
                    item.future.set_result(self.blocked)
                    continue
                self.blocked = None
                self._blocked_epoch = None
                start = time.monotonic()
                wait = (start - item.at) * 1000
                route_ref = f'Q{item.id}'
                item.emit('动作开始', {
                    'id': item.id, 'epoch': item.epoch, 'source': item.source, 'kind': item.kind,
                    'wait_ms': round(wait, 1), 'depth': len(self.pending),
                }, ref=route_ref, preview=item.kind)
                log.info('queue start epoch=%d source=%s kind=%s wait_ms=%.1f depth=%d id=%d',
                         item.epoch, item.source, item.kind, wait, len(self.pending), item.id)
                item.status = 'running'
                self._running_entry = item
                try:
                    item.context.run(queue_timing.set, (item.epoch, item.kind, item.at))
                    self.running = asyncio.create_task(item.run(), context=item.context)
                    result = await self.running
                    if not isinstance(result, Result):
                        raise ValueError('missing action receipt')
                except asyncio.CancelledError:
                    result = Result('cancelled')
                except Exception:
                    log.exception('voice action failed')
                    result = Result('failed', say='操作出错，已停止。')
                    result.queue_policy = 'stop'
                finally:
                    self.running = None
                    self._running_entry = None
                # Some engines translate CancelledError into a receipt. A drop or
                # rapid pause/resume still belongs to this item, never its tail.
                if self._deleted_running is item:
                    self._deleted_running = None
                    item.status = 'cancelled'
                    item.emit('动作结束', {
                        'id': item.id, 'epoch': item.epoch, 'kind': item.kind, 'status': 'cancelled',
                        'run_ms': round((time.monotonic() - start) * 1000, 1),
                    }, ref=route_ref, ms=round((time.monotonic() - start) * 1000, 1), level='warn',
                        preview='cancelled')
                    if not item.future.done():
                        item.future.set_result(Result('cancelled'))
                    continue
                if not self.stopped and self._paused_entry is item:
                    # pause() arrived after the entry returned: hold it at the head for resume()
                    self._paused_entry = None
                    item.status = 'paused'
                    run_ms = round((time.monotonic() - start) * 1000, 1)
                    item.emit('动作暂停', {
                        'id': item.id, 'epoch': item.epoch, 'kind': item.kind, 'status': 'paused', 'run_ms': run_ms,
                    }, ref=route_ref, ms=run_ms, level='warn', preview='paused')
                    self.pending.appendleft(item)
                    continue
                if self.stopped:
                    result = Result('cancelled')
                if result.status == 'need_input' and not self.stopped:
                    # Keep later entries queued until the user answers this question.
                    # The current future resolves so the front can surface the question,
                    # while the same Entry is rebound and requeued by answer().
                    self.blocked = result
                    self._blocked_epoch = item.epoch
                    self._question_entry = item
                    item.status = 'needs_confirmation'
                    run_ms = round((time.monotonic() - start) * 1000, 1)
                    item.emit('动作等待用户回答', {
                        'id': item.id, 'epoch': item.epoch, 'kind': item.kind,
                        'status': 'needs_confirmation', 'run_ms': run_ms,
                    }, ref=route_ref, ms=run_ms, level='warn', preview='needs_confirmation')
                    if not item.future.done():
                        item.future.set_result(result)
                    self._answer_event.clear()
                    log.info('queue waiting for answer epoch=%d id=%d', item.epoch, item.id)
                    await self._answer_event.wait()
                    if self.stopped:
                        break
                    continue
                policy = getattr(result, 'queue_policy', '')
                if policy == 'stop' and result.status == 'failed':
                    result.say = (result.say or '当前操作失败。')[:73] + '已停止后续操作。'
                if result.status == 'cancelled' or policy == 'stop':
                    self.stop()
                elif result.status != 'done' and policy != 'skip':
                    self.blocked = result
                    self._blocked_epoch = item.epoch
                item.status = result.status
                run_ms = round((time.monotonic() - start) * 1000, 1)
                item.emit('动作结束', {
                    'id': item.id, 'epoch': item.epoch, 'kind': item.kind, 'status': result.status,
                    'policy': policy or '', 'run_ms': run_ms,
                }, ref=route_ref, ms=run_ms,
                    level='error' if result.status == 'failed' else 'warn' if result.status in ('cancelled', 'need_input') else '',
                    preview=result.status)
                if not item.future.done():
                    item.future.set_result(result)
                log.info('queue end epoch=%d kind=%s status=%s policy=%s run_ms=%.1f id=%d',
                         item.epoch, item.kind, result.status, policy or '-', (time.monotonic()-start)*1000, item.id)
        finally:
            self.worker = None
