"""The next planner turn receives bounded before/after AX and screenshot context."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.skydive.livepilot_backend.compat import Metrics, Task  # noqa: E402
from genie_core.skydive.livepilot_backend.observe import Observation  # noqa: E402
from genie_core.skydive.livepilot_backend.planner import Planner, PlannerHooks  # noqa: E402


def main() -> None:
    planner = Planner(
        object(), object(), object(), Metrics(), PlannerHooks(),
        cfg=SimpleNamespace(screenshot="always", image_min_elements=8),
        system_path=Path(__file__).resolve().parents[2] / "prompts" / "backend_system_livepilot.md",
    )
    before = Observation(
        app_name="Finder", window_title="before.pdf", screen_w=1512, screen_h=982,
        screenshot=b"before-image", shot_w=10, shot_h=10, image_reason="always",
        ax_text='AXButton "Open" @10,20,40,20', ax_sig="before",
    )
    current = Observation(
        app_name="Preview", window_title="after.pdf", screen_w=1512, screen_h=982,
        screenshot=b"after-image", shot_w=10, shot_h=10, image_reason="always",
        ax_text='AXButton "Share" @20,30,40,20', ax_sig="after",
    )
    messages = planner.build_messages(
        Task("compare-1", "打开 PDF 后继续操作"), current, ["- (1) open /tmp/before.pdf → ok"],
        False, diff="前台 Finder → Preview；AX 元素变化", before_obs=before,
    )
    content = messages[0]["content"]
    images = [x for x in content if x.get("type") == "image"]
    text = "\n".join(x.get("text", "") for x in content if x.get("type") == "text")
    assert len(images) == 2, content
    assert "上一步动作前的观察" in text
    assert "当前动作后的真实状态" in text
    assert "before.pdf" in text and "after.pdf" in text
    assert "AXButton \"Open\"" in text and "AXButton \"Share\"" in text
    assert images[0]["source"]["data"] != images[1]["source"]["data"]
    print("observation comparison checks passed")


if __name__ == "__main__":
    main()
