"""Generic UI-first shell fallback policy checks."""
from __future__ import annotations

import asyncio
from unittest.mock import patch
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.skydive.livepilot_backend.bridge_io import BridgeExecutor  # noqa: E402
from genie_core.tools import shell as shell_tool  # noqa: E402


class Bridge:
    async def call(self, method, **params):
        if method == "sys.status":
            return {"locked": False, "hands": True, "ax": True, "screen": True}
        if method == "see.frontmost":
            return {"app": "Finder", "pid": 1, "window": {"win": 7, "title": "Downloads"}}
        if method == "act.click":
            return {"ok": True, "observed": {"front_app": "Finder"}}
        raise AssertionError((method, params))


@patch.object(shell_tool.settings, 'get', {"shell.allow": "read", "behavior.confirm_all": False,
                                           "shell.localhost": True}.get)
async def main() -> None:
    executor = BridgeExecutor(SimpleNamespace(bridge=Bridge()))
    readable = SimpleNamespace(trusted=True, n_elements=20, has_image=True, pid=1)

    blocked = await executor.execute(
        {"op": "shell", "command": "find ~/Downloads -iname '*.pdf'"},
        obs=readable,
        task=SimpleNamespace(goal="总结下载目录 PDF 文件的元数据"),
    )
    assert not blocked["ok"] and "先用 AX" in blocked["error"], blocked

    fallback_task = SimpleNamespace(goal="总结下载目录 PDF 文件的元数据", ui_action_failed=True)
    recovered = await executor.execute(
        {"op": "click", "x": 100, "y": 100},
        obs=readable, task=fallback_task,
    )
    assert recovered["ok"] and fallback_task.ui_action_failed is False, recovered

    # A genuine UI failure still permits one shell fallback.
    fallback_task.ui_action_failed = True
    fallback = await executor.execute(
        {"op": "shell", "command": "printf generic-shell-fallback"},
        obs=readable, task=fallback_task,
    )
    assert fallback["ok"] and "generic-shell-fallback" in fallback.get("feedback", ""), fallback

    allowed = await executor.execute(
        {"op": "shell", "command": "printf generic-shell-ok"},
        obs=readable,
        task=SimpleNamespace(goal="用户明确要求在终端运行命令"),
    )
    assert allowed["ok"] and "generic-shell-ok" in allowed.get("feedback", ""), allowed

    async def failed_execute(command, cwd, timeout):
        return "exit 1 · 10ms · /tmp\npermission denied"

    with patch.object(shell_tool, "_execute") as execute:
        guarded = await executor.execute(
            {"op": "shell", "command": "osascript -e 'tell application \"System Events\" to get name'"},
            obs=readable,
            task=SimpleNamespace(goal="用户明确要求在终端运行命令"),
        )
        assert not guarded["ok"] and "需要用户确认" in guarded["error"], guarded
        execute.assert_not_called()
    with patch.object(shell_tool, "_execute", failed_execute):
        failed = await executor.execute(
            {"op": "shell", "command": "ls ./missing"}, obs=readable,
            task=SimpleNamespace(goal="用户明确要求在终端运行命令"),
        )
    assert not failed["ok"] and "exit 1" in failed["error"], failed
    print("shell policy checks passed")


if __name__ == "__main__":
    asyncio.run(main())
