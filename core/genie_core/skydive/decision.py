"""Optional low-latency semantic routing through the Jev/Laya decision API.

The decision service returns structured choices. It never produces user-facing text and
never executes a computer action. Skydive keeps the local matcher as the fast path and
uses this module only when a URL and key are configured.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .. import settings
from ..debug import trace

log = logging.getLogger("genie.skydive.decision")

ROUTE_ACTION = "action"
ROUTE_VISUAL = "visual_question"
ROUTE_CONVERSATION = "conversation"
SCOPE_ATOMIC = "atomic"
SCOPE_DELEGATED = "delegated"
SCOPE_NONE = "none"


@dataclass(frozen=True)
class Decision:
    route: str
    scope: str
    confidence: float
    probabilities: dict[str, float] = field(default_factory=dict)
    latency_ms: float = 0.0
    model: str = ""

    @property
    def is_action(self) -> bool:
        return self.route == ROUTE_ACTION

    @property
    def should_silence(self) -> bool:
        return self.is_action and self.confidence >= 0.60


class LayaDecision:
    """One request at a time, bounded by a short timeout and safe failure."""

    def __init__(self, url: str, key: str, *, timeout: float = 0.18, threshold: float = 0.68):
        self.url = url.rstrip("/")
        if not self.url.endswith("/v1/systemone"):
            self.url += "/v1/systemone"
        self.key = key
        self.timeout = max(0.05, min(float(timeout), 2.0))
        self.threshold = max(0.5, min(float(threshold), 0.99))

    @classmethod
    def from_settings(cls) -> "LayaDecision | None":
        """Build only when Skydive decision settings are present.

        The environment fallback keeps this usable in a trial process whose settings
        schema was loaded before a new optional field was introduced.
        """
        def value(key: str, env: str, default: Any = "") -> Any:
            try:
                result = settings.get(key)
            except (KeyError, AttributeError):
                result = None
            return result if result not in (None, "") else os.environ.get(env, default)

        url = str(value("skydive.decision_url", "SKYDIVE_DECISION_URL", "") or "").strip()
        key = str(value("skydive.decision_key", "SKYDIVE_DECISION_KEY", "") or "").strip()
        if not url or not key:
            return None
        timeout = value("skydive.decision_timeout", "SKYDIVE_DECISION_TIMEOUT", 0.18)
        threshold = value("skydive.decision_threshold", "SKYDIVE_DECISION_THRESHOLD", 0.68)
        try:
            return cls(url, key, timeout=float(timeout), threshold=float(threshold))
        except (TypeError, ValueError):
            log.warning("invalid Laya decision settings, semantic gate disabled")
            return None

    @staticmethod
    def _questions() -> dict[str, dict[str, Any]]:
        return {
            "route": {
                "type": "choice",
                "instructions": "用户这句话的主要意图是什么？",
                "criteria": {
                    ROUTE_ACTION: "要求助手实际操作电脑界面、打开应用、滚动、点击、输入、搜索、保存或完成电脑任务",
                    ROUTE_VISUAL: "询问当前屏幕或网页中看得见的内容、文字、按钮、颜色、数量或位置",
                    ROUTE_CONVERSATION: "普通聊天、知识问答、解释、翻译或其他不需要操作电脑的请求",
                },
            },
            "scope": {
                "type": "choice",
                "instructions": "如果是电脑操作，它属于哪种范围？",
                "criteria": {
                    SCOPE_ATOMIC: "一个低风险原子动作，目标清楚，可直接快速执行",
                    SCOPE_DELEGATED: "需要看界面、探索、多步、跨应用、搜索内容或目标尚未确定，应交给后台",
                    SCOPE_NONE: "不是电脑操作",
                },
            },
        }

    @staticmethod
    def _answer_choice(answer: Any, default: str) -> tuple[str, float, dict[str, float]]:
        if not isinstance(answer, dict):
            return default, 0.0, {}
        choice = answer.get("choice") or answer.get("label") or answer.get("value") or default
        probabilities = answer.get("probabilities") or {}
        if not isinstance(probabilities, dict):
            probabilities = {}
        try:
            confidence = float(answer.get("confidence") or answer.get("x_jev_confidence") or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        return str(choice), max(0.0, min(confidence, 1.0)), {
            str(k): float(v) for k, v in probabilities.items()
            if isinstance(k, str) and isinstance(v, (int, float))
        }

    async def classify(self, text: str, *, partial: bool = False) -> Decision | None:
        text = (text or "").strip()
        if not text:
            return None
        started = time.monotonic()
        payload = {
            "state": {
                "transcript": text,
                "partial": bool(partial),
                "language": "zh",
            },
            "questions": self._questions(),
        }
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(
                    self.url,
                    headers={"Authorization": f"Bearer {self.key}"},
                    json=payload,
                )
            if response.status_code < 200 or response.status_code >= 300:
                log.info("Laya decision HTTP %s", response.status_code)
                return None
            data = response.json()
            answers = data.get("answers") or {}
            route, route_confidence, route_probs = self._answer_choice(
                answers.get("route"), ROUTE_CONVERSATION
            )
            scope, scope_confidence, _ = self._answer_choice(
                answers.get("scope"), SCOPE_NONE
            )
            confidence = min(route_confidence, scope_confidence or route_confidence)
            latency_ms = (time.monotonic() - started) * 1000
            result = Decision(
                route=route,
                scope=scope,
                confidence=confidence,
                probabilities=route_probs,
                latency_ms=latency_ms,
                model=str((data.get("routing") or {}).get("model") or ""),
            )
            trace.emit("decision", "Laya 语义判别", {
                "route": result.route,
                "scope": result.scope,
                "confidence": round(result.confidence, 3),
                "partial": bool(partial),
            }, ms=latency_ms, preview=f"{result.route}/{result.scope}")
            return result
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
            log.info("Laya decision unavailable: %s", type(exc).__name__)
            trace.emit("decision", "Laya 语义判别失败", type(exc).__name__, level="warn",
                       ms=(time.monotonic() - started) * 1000)
            return None
