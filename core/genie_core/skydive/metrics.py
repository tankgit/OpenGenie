"""Metrics for the Skydive fast lane (docs/12): one JSON line per handled request.

Fields: t (epoch), tier (instant | planner | browser), text (clipped), app, status, handled, lines, actions, ok, errors,
acts_ms (total time spent inside act.* bridge calls), first_action_ms (request start → first act.* call
returned), total_ms, turns (planner), cancelled, batches/batch_actions/max_batch/single_actions/cut (safe batches),
dispatch_ms (into executor call), first_line_ms (first planner action line), verified (count),
look_ms/llm_first_ms/llm_ms (planner: observation, model first chunk, model stream total). Written to `GENIE_SKYDIVE_METRICS` or
`~/Library/Application Support/OpenGenie/skydive-metrics.jsonl`; never raises.
"""
from __future__ import annotations

import json
import logging
import os
import time
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path.home() / "Library/Application Support/OpenGenie/skydive-metrics.jsonl"


@dataclass
class VoiceTiming:
    """Join VAD and first verified mutation in either order. No audio, text or page data."""
    epoch: int
    end: float | None = None
    effect: float | None = None
    source: str = ''
    route: str = ''

    def speech_end(self, last_frame: float):
        if self.end is None:
            self.end = last_frame
            self._emit()

    def verified(self, source: str, route: str):
        if self.effect is None:
            self.effect = time.monotonic()
            self.source, self.route = source, route
            self._emit()

    def _emit(self):
        if self.effect is not None and self.end is not None:
            logging.getLogger('genie.skydive').info(
                'first_effect epoch=%d source=%s route=%s speech_end_to_verified_ms=%.1f',
                self.epoch, self.source, self.route, (self.effect - self.end) * 1000)


# Child planner/tool jobs inherit the initiating turn, even if another utterance has started.
voice_timing: ContextVar[tuple[VoiceTiming, str] | None] = ContextVar('skydive_voice_timing', default=None)
queue_timing: ContextVar[tuple[int, str, float] | None] = ContextVar('skydive_queue_timing', default=None)


def verified_action(route: str):
    if item := queue_timing.get():
        epoch, kind, at = item
        logging.getLogger('genie.skydive').info('queue effect epoch=%d kind=%s route=%s enqueue_to_verified_ms=%.1f',
                                                epoch, kind, route, (time.monotonic()-at)*1000)
    if current := voice_timing.get():
        clock, source = current
        clock.verified(source, route)


def path() -> Path:
    return Path(os.environ.get("GENIE_SKYDIVE_METRICS") or DEFAULT_PATH)


def record(event: dict) -> None:
    try:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps({"t": round(time.time(), 3), **event}, ensure_ascii=False)
        with p.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001 — metrics must never break the lane
        pass


def summary(lines: list[str]) -> dict:
    """Aggregate a list of JSONL texts: counts by tier/status, success rate, latency percentiles."""
    rows = []
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        try:
            rows.append(json.loads(ln))
        except ValueError:
            continue
    out: dict = {"n": len(rows)}
    if not rows:
        return out
    tiers: dict[str, int] = {}
    statuses: dict[str, int] = {}
    for r in rows:
        tiers[r.get("tier", "?")] = tiers.get(r.get("tier", "?"), 0) + 1
        statuses[r.get("status", "?")] = statuses.get(r.get("status", "?"), 0) + 1
    out["tiers"] = tiers
    out["statuses"] = statuses
    done = sum(1 for r in rows if r.get("status") == "done")

    def pct(key: str) -> dict | None:
        vals = sorted(float(r[key]) for r in rows if isinstance(r.get(key), (int, float)))
        if not vals:
            return None
        def q(p: float) -> float:
            i = min(len(vals) - 1, max(0, int(round(p * (len(vals) - 1)))))
            return round(vals[i], 1)
        return {"n": len(vals), "p50": q(0.5), "p90": q(0.9), "max": round(vals[-1], 1)}

    out["success_rate"] = round(done / len(rows), 3)
    out["first_action_ms"] = pct("first_action_ms")
    out["total_ms"] = pct("total_ms")
    for k in ("look_ms", "llm_first_ms", "first_line_ms", "dispatch_ms", "llm_ms"):   # planner latency breakdown (docs/12 §14.8)
        v = pct(k)
        if v is not None:
            out[k] = v
    out["actions"] = sum(int(r.get("actions") or 0) for r in rows)
    out["errors"] = sum(int(r.get("errors") or 0) for r in rows)
    # Safe batches (docs/12): how many batches ran, how many actions were inside them, how many single steps and cuts.
    out["batches"] = sum(int(r.get("batches") or 0) for r in rows)
    out["batch_actions"] = sum(int(r.get("batch_actions") or 0) for r in rows)
    out["max_batch"] = max((int(r.get("max_batch") or 0) for r in rows), default=0)
    out["single_actions"] = sum(int(r.get("single_actions") or 0) for r in rows)
    out["cuts"] = sum(int(r.get("cut") or 0) for r in rows)
    return out
