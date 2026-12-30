"""Optional Jev/Laya semantic gate tests. No network or desktop."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.config import Config
from genie_core.conductor import Conductor
from genie_core.o5.front import O5Front
from genie_core.skydive import FastLane
from genie_core.skydive.decision import Decision, LayaDecision
from genie_core.tasks import Result
from skydive_mvp_test import FakeBridge


class FakeResponse:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class FakeHTTPClient:
    response = FakeResponse({
        "answers": {
            "route": {"choice": "action", "confidence": 0.91,
                      "probabilities": {"action": 0.91, "visual_question": 0.05, "conversation": 0.04}},
            "scope": {"choice": "delegated", "confidence": 0.88},
        },
        "routing": {"model": "multilingual"},
    })
    calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


class TestConductor(Conductor):
    def add_dialog(self, *args):
        pass


class DecisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_laya_choice_response_is_normalized(self):
        FakeHTTPClient.calls.clear()
        gate = LayaDecision("https://laya.example.test", "unit-test", timeout=.2)
        with patch("genie_core.skydive.decision.httpx.AsyncClient", return_value=FakeHTTPClient()):
            result = await gate.classify("帮我把网页往下弄一下", partial=True)
        self.assertEqual(result.route, "action")
        self.assertEqual(result.scope, "delegated")
        self.assertGreaterEqual(result.confidence, .88)
        url, kwargs = FakeHTTPClient.calls[-1]
        self.assertEqual(url, "https://laya.example.test/v1/systemone")
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer unit-test"})
        self.assertTrue(kwargs["json"]["state"]["partial"])
        self.assertEqual(set(kwargs["json"]["questions"]), {"route", "scope"})

    async def test_laya_failure_is_safe(self):
        response = SimpleNamespace(status_code=503, json=lambda: {"detail": "busy"})
        client = FakeHTTPClient()
        client.response = response
        gate = LayaDecision("https://laya.example.test", "unit-test")
        with patch("genie_core.skydive.decision.httpx.AsyncClient", return_value=client):
            self.assertIsNone(await gate.classify("打开 Finder", partial=True))

    async def test_semantic_action_can_flush_without_blocking_transcript(self):
        class FakeSemantic:
            threshold = .68

            async def classify(self, text, *, partial=False):
                await asyncio.sleep(0)
                return Decision("action", "delegated", .93)

        b = FakeBridge()
        f = O5Front(None, b)
        c = TestConductor(Config(), b, None, f)
        f.conductor = c
        c.skydive = FastLane(b, record_metrics=False)
        f.client = SimpleNamespace()
        with patch.object(LayaDecision, "from_settings", return_value=FakeSemantic()):
            turn = f._voice_turn = None
            turn = f._turn()
            turn.begin()
            await turn.transcript("把这个页面调整一下", False)
            self.assertFalse(turn.silent)
            await asyncio.sleep(.02)
            self.assertTrue(turn.silent)
            self.assertIn("voice.flush", [method for method, _ in b.fired])
            turn.stop()


if __name__ == "__main__":
    unittest.main()
