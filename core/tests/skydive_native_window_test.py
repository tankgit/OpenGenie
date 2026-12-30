"""Native window operations and LivePilot subtitle cleanup."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.skydive.livepilot_backend.bridge_io import BridgeExecutor  # noqa: E402
from genie_core.skydive.livepilot_engine import _OpenGenieOverlay  # noqa: E402


class Bridge:
    def __init__(self):
        self.calls = []
        self.fired = []

    async def call(self, method, **params):
        self.calls.append((method, params))
        if method == "sys.status":
            return {"locked": False, "hands": True}
        if method == "see.frontmost":
            return {"pid": 42, "app": "Preview", "window": {"win": 1234, "title": "file.pdf"}}
        if method == "act.window_frame":
            return {"ok": True, "verified": True, "frame": [756, 8, 748, 966]}
        raise AssertionError((method, params))

    def fire(self, method, **params):
        self.fired.append((method, params))


async def main() -> None:
    bridge = Bridge()
    engine = SimpleNamespace(bridge=bridge)
    executor = BridgeExecutor(engine)
    result = await executor.execute({"op": "window_frame", "layout": "right"}, task=SimpleNamespace(goal="把 PDF 放到右边"))
    assert result["ok"] and result["op"] == "window_frame", result
    assert bridge.calls[-1] == ("act.window_frame", {"win": 1234, "layout": "right", "skydive": True}), bridge.calls

    overlay = _OpenGenieOverlay(SimpleNamespace(bridge=bridge, progress=None))
    overlay.status("working", "正在执行：移动窗口")
    assert bridge.fired[-1] == ("ui.status", {"text": "正在执行：移动窗口"})
    overlay.status("done", "已完成")
    await asyncio.sleep(1.7)
    assert bridge.fired[-1] == ("ui.status", {"text": ""}), bridge.fired
    print("native window and subtitle checks passed")


if __name__ == "__main__":
    asyncio.run(main())
