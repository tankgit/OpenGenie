"""Choreographed demos that exercise the app without the LLM — for checking visuals and hands quickly.

    python -m genie_core demo windows   # frame every window, numbered
    python -m genie_core demo point     # frame + arrow + underline what the pointer is over
    python -m genie_core demo cards     # card gallery with streaming updates, then dissolve
    python -m genie_core demo mist      # Genie speaks
    python -m genie_core demo hands     # opens TextEdit, types, tiles and undoes (asks first)
    python -m genie_core demo tour      # windows → point → cards → mist
"""
from __future__ import annotations

import asyncio

from .bridge import Bridge, BridgeError


async def windows(b: Bridge) -> None:
    ws = (await b.call("see.windows")).get("windows", [])[:9]
    for i, w in enumerate(ws, 1):
        await b.call("show.frame", target={"win": w["win"]}, number=i, key=f"demo{i}",
                     hue="tide" if i == 1 else "ion", marching=i == 1, ttl=7)
        await asyncio.sleep(0.12)
    await b.call("ui.say", text=f"屏幕上有 {len(ws)} 个窗口，按从前到后编了号。")
    await asyncio.sleep(7.5)


async def point(b: Bridge) -> None:
    r = await b.call("see.pointer")
    ref = r.get("referent")
    if not ref:
        await b.call("ui.say", text="指针下面没有东西。")
        return
    t = ref["target"]
    await b.call("show.frame", target=t, label=ref["label"], key="demo-pt", hue="tide", ttl=5)
    await b.call("show.point", target=t, ttl=5)
    await b.call("show.underline", target=t, ttl=5)
    await b.call("ui.say", text=f"你指的是：{ref['label']}")
    await asyncio.sleep(5.5)


async def cards(b: Bridge) -> None:
    r = await b.call("ui.card", card={
        "kind": "panel", "title": "季度销售", "sigil": "chart",
        "blocks": [{"type": "metric", "label": "三月", "value": "128", "unit": "万", "delta": "+21%", "trend": "up"}],
        "source": [{"label": "演示数据"}]})
    cid = r["id"]
    await asyncio.sleep(1.0)
    await b.call("ui.card_patch", id=cid, ops=[{"op": "append", "block": {
        "type": "chart", "mark": "bar", "x": "m", "y": "v",
        "data": [{"m": "1月", "v": 96}, {"m": "2月", "v": 106}, {"m": "3月", "v": 128}]}}])
    await asyncio.sleep(0.7)
    await b.call("ui.card_patch", id=cid, ops=[{"op": "append", "block": {
        "type": "list", "items": ["三月环比增长 21%", "华东贡献最大，占 38%", "退货率降到 2.1%"]}}])
    await asyncio.sleep(0.6)
    await b.call("ui.card_patch", id=cid, ops=[{"op": "append", "block": {
        "type": "actions", "items": [{"label": "复制", "copy": "三月 128 万，环比 +21%"}, {"label": "再详细些", "say": "再详细些"}]}}])
    t = await b.call("ui.card", card={"kind": "glimpse", "title": "整理桌面截图", "sigil": "task",
                                      "blocks": [{"type": "steps", "items": [{"label": "找到 23 张截图", "state": "done"},
                                                                             {"label": "按日期分组", "state": "active"},
                                                                             {"label": "移动到「截图」", "state": "todo"}]}]})
    await asyncio.sleep(1.6)
    await b.call("ui.card_patch", id=t["id"], ops=[{"op": "replace", "at": 0, "block": {
        "type": "steps", "items": [{"label": "找到 23 张截图", "state": "done"}, {"label": "按日期分组", "state": "done"},
                                   {"label": "移动到「截图」", "state": "active"}]}}])
    await asyncio.sleep(1.4)
    await b.call("ui.card_patch", id=t["id"], ops=[{"op": "status", "value": "done"}])
    await asyncio.sleep(1.2)
    await b.call("ui.card_close", id=t["id"])
    await asyncio.sleep(4)
    await b.call("ui.card_close", id=cid)


async def mist(b: Bridge) -> None:
    await b.call("ui.say", text="你好，我是 Genie。按住 ⌥ 指给我看，双击 ⌥ 告诉我要做什么，按 Esc 随时叫停。")
    await asyncio.sleep(8)


async def hands(b: Bridge) -> None:
    st = await b.call("sys.status")
    if not st.get("ax"):
        print("需要先在 系统设置 › 隐私与安全性 › 辅助功能 里允许 OpenGenie。")
        return
    if input("这个演示会打开“文本编辑”、输入文字并移动窗口。继续？[y/N] ").strip().lower() != "y":
        return
    await b.call("hands.begin_task")
    try:
        r = await b.call("act.open", app="TextEdit")
        await asyncio.sleep(0.8)
        await b.call("act.key", combo="cmd+n")
        await asyncio.sleep(0.8)
        await b.call("act.type", text="你好，我是 Genie。\n这是用像素和光写下的第一行字。")
        front = await b.call("see.frontmost")
        win = (front.get("window") or {}).get("win") or (r.get("window") or {}).get("win")
        if win:
            await b.call("act.window_frame", win=win, layout="left")
            await asyncio.sleep(0.6)
            await b.call("act.window_frame", win=win, layout="right-third")
            await asyncio.sleep(0.6)
            await b.call("act.undo", n=1)
        await b.call("ui.say", text="打开、输入、摆放、撤回，都做完了。")
    except BridgeError as e:
        print(f"中断：{e}")
    finally:
        await b.call("hands.end_task")
    await asyncio.sleep(3)


DEMOS = {"windows": windows, "point": point, "cards": cards, "mist": mist, "hands": hands}


async def run(b: Bridge, name: str) -> None:
    if name == "tour":
        for n in ("windows", "point", "cards", "mist"):
            await DEMOS[n](b)
        return
    if name not in DEMOS:
        raise SystemExit(f"unknown demo {name!r}; choose from {', '.join([*DEMOS, 'tour'])}")
    await DEMOS[name](b)
