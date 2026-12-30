"""Opt-in peer_fast helpers stay inert unless the new mode is selected."""
from __future__ import annotations

import os
import sys
import asyncio
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.skydive.fast import FastASRConfig, FastASRPool, ScreenshotDeduper, fast_mode_on  # noqa: E402
from genie_core.skydive import zh  # noqa: E402


class FastModeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.old = {k: os.environ.get(k) for k in (
            "GENIE_SKYDIVE", "GENIE_SKYDIVE_MODE", "SKYDIVE_ASR_WS_URL", "SKYDIVE_ASR_API_KEY",
        )}

    def tearDown(self) -> None:
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_mode_is_opt_in(self) -> None:
        os.environ.pop("GENIE_SKYDIVE", None)
        os.environ["GENIE_SKYDIVE_MODE"] = "peer_fast"
        self.assertFalse(fast_mode_on())
        os.environ["GENIE_SKYDIVE"] = "1,planner"
        self.assertTrue(fast_mode_on())
        os.environ["GENIE_SKYDIVE_MODE"] = ""
        self.assertFalse(fast_mode_on())

    def test_explicit_fun_asr_config_never_prints_or_needs_network(self) -> None:
        os.environ["GENIE_SKYDIVE"] = "1"
        os.environ["GENIE_SKYDIVE_MODE"] = "peer_fast"
        os.environ["SKYDIVE_ASR_WS_URL"] = "wss://us.ruiyumaas.com/api-ws/v1/inference"
        os.environ["SKYDIVE_ASR_API_KEY"] = "test-key"
        cfg = FastASRConfig.from_settings()
        self.assertIsNotNone(cfg)
        assert cfg is not None
        self.assertEqual(cfg.ws_url, "wss://us.ruiyumaas.com/api-ws/v1/inference")
        self.assertEqual(cfg.model, "fun-asr-realtime")

    def test_feishu_is_a_native_app_launch_target(self) -> None:
        self.assertEqual(zh.local_launch('打开飞书'), 'Feishu')
        self.assertEqual(zh.local_launch('启动 Lark'), 'Feishu')

    def test_browser_plus_button_new_tab_stays_on_navigation_path(self) -> None:
        self.assertFalse(zh.cua_action_forbidden('点击右上角的加号开一个新页签'))
        self.assertTrue(zh.cua_action_forbidden('点击右上角的加号开一个新页签，然后搜索今天的新闻'))

    def test_duplicate_screenshot_is_dropped_only_for_same_scope(self) -> None:
        gate = ScreenshotDeduper()
        self.assertFalse(gate.duplicate("front", "aGVsbG8="))
        self.assertTrue(gate.duplicate("front", "aGVsbG8="))
        self.assertFalse(gate.duplicate("window", "aGVsbG8="))
        self.assertFalse(gate.duplicate("front", "d29ybGQ="))

    def test_failed_standby_uses_backoff(self) -> None:
        class Broken:
            ready = False

            def start(self):
                raise RuntimeError("offline")

            def abort(self, wait_timeout=1.0):
                pass

        cfg = FastASRConfig("wss://example.test/asr", "key")
        pool = FastASRPool(cfg)
        pool._new_stream = lambda callback=None: Broken()
        asyncio.run(pool._connect_standby())
        self.assertGreater(pool._prewarm_retry_at, time.monotonic())
        retry_at = pool._prewarm_retry_at
        asyncio.run(pool.prewarm())
        self.assertEqual(pool._prewarm_retry_at, retry_at)


if __name__ == "__main__":
    unittest.main()
