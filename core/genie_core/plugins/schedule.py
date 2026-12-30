"""Plugin automations (docs/11 §4.3 `contributes.automations`, §9.3 P2-3): one core-owned asyncio scheduler.

    parse_cron(expr)                    → Cron (5 fields; ValueError with a Chinese message)
    parse_at(text)                      → a one-shot local datetime ("YYYY-MM-DD HH:MM" / "YYYY-MM-DDTHH:MM")
    next_run(auto, after, last, values) → the next due time (epoch seconds) or None
    Scheduler(pm, path=…, now=…)        → start() / stop() / refresh() / tick(); owned by genie-core (__main__.serve)

Schedules (all local wall-clock time of this Mac):

    every: "minute"            the next whole minute, then every minute
    every: "hour"              the next whole hour (HH:00), then every hour
    every: "day",  at: "HH:MM" every day at HH:MM (at defaults to 09:00)
    every: "week", at, weekday every week on weekday (0 = Monday … 6 = Sunday, default 0) at HH:MM (default 09:00)
    every: <seconds ≥ 30>      every N seconds, counted from the last run (the first run N seconds after it is set up)
    cron: "m h dom mon dow"    standard 5 fields: *, numbers, lists a,b, ranges a-b, steps */n and a-b/n;
                               dow 0–7 with 0 and 7 = Sunday (cron's convention, not `weekday`'s); when both dom and
                               dow are restricted a day matches either (classic cron); granularity is one minute
    at: "YYYY-MM-DD HH:MM"     once. Rejected when it is already past at install / validate time. Missed while Genie
                               was not running → marked expired and logged, never fired late.

`at` for day / week may also be "{{settings.<key>}}" (a string / choice setting of the plugin's own): changing that
setting reschedules the automation; a value that isn't HH:MM leaves it unscheduled with a line in the plugin log.

Missed runs are never replayed: after a restart a regular schedule simply waits for its next future occurrence; an
`every: N` interval continues from its last run on the N-second grid. While Genie runs, a run found more than
10 minutes late (the Mac was asleep) is skipped and logged as `skipped: late` (a one-shot: `expired`), then the
automation is rescheduled from now.

What a due automation does (run):

    {"tool": "<ns>_x", "args": {…}}   one of the plugin's own tools, run by the core directly (works without a runtime;
                                      a python tool of a code plugin wakes its plugin-host). Arg strings may contain
                                      {{settings.<key>}} (non-secret) and {{date}} / {{time}} / {{datetime}}. The same
                                      checks as any call: prepare_args, effective risk — an L2 call (or an "act" tool
                                      while 动手前都先确认 is on) is refused, automations have nobody to confirm with.
    {"event": true} or no run         code plugins: the `schedule` event goes to the plugin's own handler
                                      {automation, title, at, scheduled_for}.

Conditions and quiet: `condition.when: "idle"` skips while the brain is busy with a task; `skip_if: ["muted"]` skips
while Genie may not make a sound (the speak sense off) or is in 静默模式; `"meeting"` skips while the app reports a
meeting (best effort: genie-core has no meeting signal of its own yet, so this is False unless a `meeting` probe is
set). 静默模式 always wins whatever the automation says (docs/11: 静默模式只记不弹): the run is skipped and only
recorded — no card, no speech, no notification, no tool call.

Every outcome (`ran` · `skipped: muted` · `skipped: silent` · `skipped: busy` · `skipped: meeting` ·
`skipped: needs confirmation` · `failed: …` · `expired`) is one line in the plugin's log and Genie's journal.

State (last run / next due / one-shot fired) lives in Support/plugins/automations.json (0600, atomic). Only one
scheduler per support folder fires: it holds an flock on automations.lock; a second one stays passive.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

if TYPE_CHECKING:
    from .manager import PluginManager

log = logging.getLogger("genie.plugins")

EVERY_NAMES = ("minute", "hour", "day", "week")
MIN_INTERVAL = 30
DEFAULT_AT = "09:00"
HHMM_RX = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
AT_RX = re.compile(r"^(\d{4})-(\d{2})-(\d{2})[ T]([01]\d|2[0-3]):([0-5]\d)$")
SETTING_REF_RX = re.compile(r"^\{\{\s*settings\.([a-z][a-z0-9_]*)\s*\}\}$")
TEMPLATE_RX = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")
TEMPLATE_WORDS = ("date", "time", "datetime")
CRON_SEARCH_DAYS = 366 * 5
GRACE = 600.0                       # a run due more than 10 minutes ago (the Mac slept) is skipped, not run late          # leap-day schedules still find their next day


# ---------------------------------------------------------------------------------------------------- cron

@dataclass(frozen=True)
class Cron:
    minutes: frozenset
    hours: frozenset
    days: frozenset
    months: frozenset
    weekdays: frozenset            # cron convention: 0 = Sunday … 6 = Saturday (7 folded into 0)
    dom_any: bool
    dow_any: bool

    def day_ok(self, d: dt.date) -> bool:
        if d.month not in self.months:
            return False
        dom = d.day in self.days
        dow = (d.isoweekday() % 7) in self.weekdays
        if self.dom_any and self.dow_any:
            return True
        if self.dom_any:
            return dow
        if self.dow_any:
            return dom
        return dom or dow

    def next_after(self, after: dt.datetime) -> dt.datetime | None:
        start = (after + dt.timedelta(minutes=1)).replace(second=0, microsecond=0)
        day = start.date()
        hours, minutes = sorted(self.hours), sorted(self.minutes)
        for i in range(CRON_SEARCH_DAYS):
            d = day + dt.timedelta(days=i)
            if not self.day_ok(d):
                continue
            for h in hours:
                for m in minutes:
                    cand = dt.datetime(d.year, d.month, d.day, h, m)
                    if cand >= start:
                        return cand
        return None


_CRON_FIELDS = (("分钟", 0, 59), ("小时", 0, 23), ("日", 1, 31), ("月", 1, 12), ("星期", 0, 7))


def _cron_field(text: str, name: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in text.split(","):
        if not part:
            raise ValueError(f"cron 的{name}字段有空项")
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                raise ValueError(f"cron 的{name}字段步长要写正整数（如 */5）")
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1)
            if not (x.isdigit() and y.isdigit()):
                raise ValueError(f"cron 的{name}字段看不懂：{part}")
            a, b = int(x), int(y)
            if a > b:
                raise ValueError(f"cron 的{name}字段范围要从小到大：{part}")
        elif part.isdigit():
            a = b = int(part)
            if step != 1:      # "5/10" means 5-hi/10 in most crons
                b = hi
        else:
            raise ValueError(f"cron 的{name}字段看不懂：{part}")
        if a < lo or b > hi:
            raise ValueError(f"cron 的{name}字段要在 {lo}–{hi} 之间（现在是 {part}）")
        out.update(range(a, b + 1, step))
    return out


def parse_cron(expr: Any) -> Cron:
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError("cron 要写 5 段：分 时 日 月 星期（如 \"30 8 * * 1-5\"）")
    parts = expr.split()
    if len(parts) != 5:
        raise ValueError(f"cron 要正好 5 段：分 时 日 月 星期（现在是 {len(parts)} 段）")
    sets = [_cron_field(p, *f) for p, f in zip(parts, _CRON_FIELDS)]
    wd = frozenset(x % 7 for x in sets[4])
    c = Cron(frozenset(sets[0]), frozenset(sets[1]), frozenset(sets[2]), frozenset(sets[3]), wd,
             dom_any=parts[2] == "*", dow_any=parts[4] == "*")
    if c.next_after(dt.datetime(2000, 1, 1)) is None and c.next_after(dt.datetime.now()) is None:
        raise ValueError(f"cron「{expr}」永远不会触发（日期不存在）")
    return c


# ---------------------------------------------------------------------------------------------------- the rest

def parse_hhmm(text: Any) -> tuple[int, int] | None:
    m = HHMM_RX.match(text.strip()) if isinstance(text, str) else None
    return (int(m.group(1)), int(m.group(2))) if m else None


def parse_at(text: Any) -> dt.datetime | None:
    m = AT_RX.match(text.strip()) if isinstance(text, str) else None
    if not m:
        return None
    y, mo, d, h, mi = (int(x) for x in m.groups())
    try:
        return dt.datetime(y, mo, d, h, mi)
    except ValueError:
        return None


def resolve_at(auto: dict, values: dict | None) -> tuple[int, int] | None:
    """The HH:MM of a day / week schedule (a {{settings.key}} reference read now)."""
    at = auto.get("at") or DEFAULT_AT
    ref = SETTING_REF_RX.match(at)
    if ref:
        at = (values or {}).get(ref.group(1))
    return parse_hhmm(at)


def next_run(auto: dict, after: float, last: float | None = None, values: dict | None = None) -> float | None:
    """When `auto` is next due strictly after `after` (epoch seconds; local wall clock). None: never (any more)."""
    now = dt.datetime.fromtimestamp(after)
    kind = auto.get("kind")
    if kind == "interval":
        n = int(auto["every"])
        if last is None or last > after:
            return after + n
        k = int((after - last) // n) + 1     # the next point on its grid; missed points are skipped, not replayed
        return last + k * n
    if kind == "every":
        unit = auto["every"]
        if unit == "minute":
            return (now.replace(second=0, microsecond=0) + dt.timedelta(minutes=1)).timestamp()
        if unit == "hour":
            return (now.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1)).timestamp()
        hm = resolve_at(auto, values)
        if hm is None:
            return None
        cand = now.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
        if unit == "day":
            if cand <= now:
                cand += dt.timedelta(days=1)
            return _local_ts(cand)
        wd = int(auto.get("weekday", 0))
        cand += dt.timedelta(days=(wd - cand.weekday()) % 7)
        if cand <= now:
            cand += dt.timedelta(days=7)
        return _local_ts(cand)
    if kind == "cron":
        nxt = parse_cron(auto["cron"]).next_after(now)
        return _local_ts(nxt) if nxt else None
    if kind == "at":
        when = parse_at(auto["at"])
        return _local_ts(when) if when and when.timestamp() > after else None
    return None


def _local_ts(d: dt.datetime) -> float:
    return d.timestamp()   # naive → this Mac's local time zone (DST included)


def schedule_text(auto: dict) -> str:
    """A schedule in a few Chinese words (settings page / CLI)."""
    kind = auto.get("kind")
    if kind == "interval":
        n = int(auto["every"])
        return f"每 {n // 60} 分钟" if n % 60 == 0 else f"每 {n} 秒"
    if kind == "every":
        unit = auto["every"]
        if unit == "minute":
            return "每分钟"
        if unit == "hour":
            return "每小时整点"
        at = auto.get("at") or DEFAULT_AT
        if unit == "day":
            return f"每天 {at}"
        return f"每周{'一二三四五六日'[int(auto.get('weekday', 0))]} {at}"
    if kind == "cron":
        return f"cron {auto['cron']}"
    if kind == "at":
        return f"一次：{auto['at']}"
    return "?"


def render(value: Any, values: dict, now: float) -> Any:
    """Arg templates at run time: {{settings.key}} (a whole-string reference keeps the setting's type), {{date}},
    {{time}}, {{datetime}} (local)."""
    if isinstance(value, dict):
        return {k: render(v, values, now) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, values, now) for v in value]
    if not isinstance(value, str):
        return value
    d = dt.datetime.fromtimestamp(now)
    words = {"date": d.strftime("%Y-%m-%d"), "time": d.strftime("%H:%M"), "datetime": d.strftime("%Y-%m-%d %H:%M")}
    full = SETTING_REF_RX.match(value)
    if full:
        return values.get(full.group(1), "")

    def sub(m: re.Match) -> str:
        w = m.group(1)
        if w.startswith("settings."):
            v = values.get(w[9:], "")
            return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        return words.get(w, m.group(0))
    return TEMPLATE_RX.sub(sub, value)


def signature(auto: dict) -> str:
    return hashlib.sha1(json.dumps(auto, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------------------------------- scheduler

@dataclass
class Entry:
    pid: str
    auto: dict
    sig: str
    next: float | None = None
    running: bool = False

    @property
    def key(self) -> str:
        return f"{self.pid}/{self.auto['id']}"


class Scheduler:
    """Owned by genie-core: start() after the plugins are loaded, stop() before it exits. Tests drive tick(now)."""

    def __init__(self, pm: "PluginManager", path: Path | None = None, *, now: Callable[[], float] = time.time):
        self.pm = pm
        self.path = Path(path) if path else pm.reg.root / "automations.json"
        self.now = now
        self.entries: dict[str, Entry] = {}
        self.state: dict[str, dict] = {}
        self.conductor: Any = None                                   # its active() tasks: busy or idle
        self.senses: Callable[[], Awaitable[dict]] | None = None     # {"silent", "speak"}; default: the hub's view
        self.meeting: Callable[[], Awaitable[bool]] | None = None    # best effort; none by default
        self.passive = False
        self.max_sleep = 30.0
        self.grace = GRACE
        self._lock_fd: int | None = None
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self._listener = self.refresh
        self._load()

    # ------------------------------------------------------------------ state on disk
    def _load(self) -> None:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
            items = d.get("items") if isinstance(d, dict) else None
            self.state = {k: v for k, v in (items or {}).items() if isinstance(v, dict)}
        except (OSError, ValueError):
            self.state = {}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        data = json.dumps({"version": 1, "items": self.state}, ensure_ascii=False, indent=1)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, data.encode("utf-8"))
        finally:
            os.close(fd)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def _take_lock(self) -> bool:
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._lock_fd = fd
        return True

    def _drop_lock(self) -> None:
        if self._lock_fd is not None:
            try:
                os.close(self._lock_fd)   # closing releases the flock
            except OSError:
                pass
            self._lock_fd = None

    # ------------------------------------------------------------------ lifecycle
    def start(self, run_loop: bool = True) -> None:
        """Hold the lock, follow plugin changes, and (run_loop) fire automations on time. Tests pass run_loop=False and
        drive tick(now) with their own clock."""
        if not self._take_lock():
            self.passive = True
            log.warning("plugins: another scheduler holds %s — automations stay passive here", self.path.with_suffix(".lock"))
        if self._listener not in self.pm.listeners:
            self.pm.listeners.append(self._listener)
        self.pm.scheduler = self
        self.refresh()
        if not self.passive and run_loop:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            self._wake = asyncio.Event()
            self._task = loop.create_task(self._loop())

    async def stop(self) -> None:
        if self._listener in self.pm.listeners:
            self.pm.listeners.remove(self._listener)
        t, self._task = self._task, None
        if t is not None:
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._drop_lock()
        if getattr(self.pm, "scheduler", None) is self:
            self.pm.scheduler = None

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — the scheduler never dies of one bad automation
                log.exception("plugins: scheduler tick failed")
            due = [e.next for e in self.entries.values() if e.next is not None]
            wait = min([max(0.2, d - self.now()) for d in due] + [self.max_sleep])
            assert self._wake is not None
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), wait)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------ what is scheduled
    def refresh(self) -> None:
        """Plugins changed (enabled / disabled / updated / uninstalled / settings): rebuild the timetable."""
        now = self.now()
        seen: set[str] = set()
        dirty = False
        for pid, a in list(self.pm.active.items()):
            values = None
            for auto in a.c.get("automations") or []:
                key = f"{pid}/{auto['id']}"
                seen.add(key)
                if values is None:
                    try:
                        values = a.settings()
                    except Exception:  # noqa: BLE001
                        values = {}
                sig = signature({**auto, "_at": resolve_at(auto, values) if auto.get("kind") == "every" else None})
                e = self.entries.get(key)
                if e is not None and e.sig == sig:
                    e.auto = auto
                    continue
                st = self.state.setdefault(key, {})
                e = Entry(pid, auto, sig)
                self.entries[key] = e
                dirty |= self._plan(e, st, now, values)
        for key in list(self.entries):
            if key not in seen:
                del self.entries[key]          # a plugin switched off / removed / the automation gone: its timer stops
        for key in list(self.state):
            pid = key.split("/", 1)[0]
            if pid not in self.pm.active and self.pm.reg.get(pid) is None and pid not in getattr(self.pm, "_builtins", {}):
                del self.state[key]            # uninstalled: forget its history too
                dirty = True
        if dirty and not self.passive:
            self._save()
        if self._wake is not None:
            self._wake.set()

    def _plan(self, e: Entry, st: dict, now: float, values: dict) -> bool:
        auto = e.auto
        if auto["kind"] == "at":
            if st.get("fired") or st.get("expired"):
                e.next = None
                return False
            when = parse_at(auto["at"])
            if when is None or when.timestamp() <= now:
                st.update(expired=True, outcome="expired", next=None)
                e.next = None
                self._audit(e, f"one-shot {auto['at']} was missed (Genie wasn't running) — expired, not run late")
                return True
            e.next = when.timestamp()
        else:
            e.next = next_run(auto, now, st.get("last"), values)
            if e.next is None and auto["kind"] == "every":
                self._audit(e, f"not scheduled: at「{auto.get('at')}」isn't HH:MM — fix the setting")
        changed = st.get("next") != e.next or st.get("sig") != e.sig
        st.update(next=e.next, sig=e.sig)
        return changed

    def next_for(self, pid: str) -> dict[str, float | None]:
        return {e.auto["id"]: e.next for e in self.entries.values() if e.pid == pid}

    def info(self, pid: str) -> list[dict]:
        out = []
        for key, e in self.entries.items():
            if e.pid != pid:
                continue
            st = self.state.get(key) or {}
            out.append({"id": e.auto["id"], "next": e.next, "last": st.get("last"), "outcome": st.get("outcome"),
                        "runs": st.get("runs", 0)})
        return out

    # ------------------------------------------------------------------ running
    async def tick(self, now: float | None = None) -> list[tuple[str, str]]:
        """Run whatever is due at `now` (default the clock). Returns [(key, outcome)]."""
        if self.passive:
            return []
        now = self.now() if now is None else now
        due = sorted((e for e in self.entries.values() if e.next is not None and e.next <= now and not e.running),
                     key=lambda e: e.next or 0)
        out = []
        for e in due:
            out.append((e.key, await self._fire(e, now)))
        return out

    async def _fire(self, e: Entry, now: float) -> str:
        st = self.state.setdefault(e.key, {})
        scheduled = e.next or now
        e.running = True
        # bookkeeping first: whatever happens next, this slot is used up (no double firing)
        st["last"] = now
        if e.auto["kind"] == "at":
            st["fired"] = True
            e.next = None
        else:
            a = self.pm.active.get(e.pid)
            e.next = next_run(e.auto, now, now, a.settings() if a else {})
        st["next"] = e.next
        self._save()
        try:
            if now - scheduled > self.grace:   # the Mac slept / Genie was stuck: not run late, just recorded
                outcome = "expired" if e.auto["kind"] == "at" else f"skipped: late ({int((now - scheduled) // 60)} min)"
                if e.auto["kind"] == "at":
                    st["expired"] = True
            else:
                outcome = await self._run(e, now, scheduled)
        except Exception as err:  # noqa: BLE001 — logged, never fatal
            log.exception("plugins: automation %s failed", e.key)
            outcome = f"failed: {type(err).__name__}: {err}"[:300]
            self._report(e, False, outcome)
        finally:
            e.running = False
        st["outcome"] = outcome
        st["runs"] = int(st.get("runs", 0)) + (1 if outcome == "ran" else 0)
        self._save()
        self._audit(e, outcome)
        return outcome

    async def _quiet(self) -> dict:
        if self.senses is not None:
            return await self.senses()
        try:
            from ..connectors import hub
            return await hub()._senses()
        except Exception:  # noqa: BLE001
            return {"silent": False, "speak": True}

    def _busy(self) -> bool:
        c = self.conductor
        if c is None:
            try:
                from ..connectors import hub
                c = hub().conductor
            except Exception:  # noqa: BLE001
                c = None
        if c is None:
            return False
        try:
            return bool(c.active())
        except Exception:  # noqa: BLE001
            return False

    async def _run(self, e: Entry, now: float, scheduled: float) -> str:
        from . import contributions as contrib
        a = self.pm.active.get(e.pid)
        if a is None:
            return "skipped: plugin off"
        auto = e.auto
        cond = auto.get("condition") or {}
        senses = await self._quiet()
        if senses.get("silent"):
            return "skipped: silent"                 # 静默模式只记不弹 — always, whatever the automation says
        skip = cond.get("skip_if") or []
        if "muted" in skip and not senses.get("speak", True):
            return "skipped: muted"
        if "meeting" in skip and self.meeting is not None and await self.meeting():
            return "skipped: meeting"
        if cond.get("when") == "idle" and self._busy():
            return "skipped: busy"
        run = auto.get("run") or {"event": True}
        if run.get("event"):
            data = {"automation": auto["id"], "title": auto.get("title") or auto["id"],
                    "at": dt.datetime.fromtimestamp(now).isoformat(timespec="seconds"),
                    "scheduled_for": dt.datetime.fromtimestamp(scheduled).isoformat(timespec="seconds")}
            got = self.pm.emit_event("schedule", data, only=e.pid)
            return "ran" if got else "skipped: not subscribed"
        spec = a.tool(run["tool"])
        if spec is None:
            self._report(e, False, f"no tool {run['tool']}")
            return f"failed: no tool {run['tool']}"
        values = a.settings()
        try:
            args = contrib.prepare_args(spec, render(run.get("args") or {}, values, now), values)
        except contrib.PluginToolError as err:   # its own declared args don't fit its own tool: the plugin's fault
            self._report(e, False, str(err))
            return f"failed: {err}"
        if contrib.front_blocked(spec, args, values):
            return "skipped: needs confirmation"
        try:
            await contrib.run_tool(a, spec, args)
        except contrib.PluginToolError as err:
            return f"failed: {str(err)[:200]}"
        return "ran"

    def _report(self, e: Entry, good: bool, err: str = "") -> None:
        """Automation failures that never reached a tool call (those report themselves) count for supervision."""
        fn = getattr(self.pm, "report", None)
        if fn is not None:
            try:
                fn(e.pid, good, f"automation {e.auto['id']}", err)
            except Exception:  # noqa: BLE001
                log.exception("plugins: supervision report failed")

    def _audit(self, e: Entry, outcome: str) -> None:
        text = f"automation {e.auto['id']}: {outcome}"
        try:
            self.pm.runtime.audit(e.pid, text)
        except Exception:  # noqa: BLE001
            log.info("plugin %s: %s", e.pid, text)
