"""Showcase of the free-form UI on the live app, with screenshots (Genie's own windows included).

    core/.venv/bin/python core/tests/ui_showcase.py        # writes /tmp/genie-ui/*.jpg
"""
from __future__ import annotations

import asyncio
import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genie_core.bridge import Bridge  # noqa: E402
from genie_core.config import SUPPORT  # noqa: E402

OUT = Path("/tmp/genie-ui")

PARTICLES = """
<canvas id=c></canvas>
<script>
const c = document.getElementById('c'), x = c.getContext('2d');
const W = c.width = innerWidth * 2, H = c.height = innerHeight * 2;
c.style.width = innerWidth + 'px'; c.style.height = innerHeight + 'px';
const cols = ['#7C8CFF', '#5EE6C8', '#C48BFF', '#FFB48A'];
const P = Array.from({length: 260}, (_, i) => ({
  a: Math.random() * Math.PI * 2, r: 80 + Math.random() * Math.min(W, H) * .42,
  s: (.002 + Math.random() * .004) * (Math.random() < .5 ? 1 : -1), z: 2 + Math.random() * 5, c: cols[i % 4]}));
let t = 0;
(function f() {
  t++; x.clearRect(0, 0, W, H);
  for (const p of P) {
    p.a += p.s; const k = 1 + .08 * Math.sin(t / 40 + p.r);
    const px = W / 2 + Math.cos(p.a) * p.r * k * 1.5, py = H / 2 + Math.sin(p.a) * p.r * k * .8;
    x.globalAlpha = .55 + .45 * Math.sin(t / 20 + p.r); x.fillStyle = p.c;
    x.shadowColor = p.c; x.shadowBlur = 18; x.fillRect(Math.round(px / 6) * 6, Math.round(py / 6) * 6, p.z * 2, p.z * 2);
  }
  x.globalAlpha = 1; x.shadowBlur = 40; x.fillStyle = '#fff8ee'; x.font = '600 120px -apple-system, PingFang SC';
  x.textAlign = 'center'; x.globalAlpha = Math.min(1, t / 40); x.fillText('任务完成', W / 2, H / 2 + 40);
  requestAnimationFrame(f);
})();
</script>"""

CLOCK = """
<div style="font: 200 64px/1 ui-rounded, -apple-system; letter-spacing: -2px; color: #fff;
  text-shadow: 0 0 24px #7C8CFF, 0 0 60px #C48BFF" id=t></div>
<div style="font: 500 13px -apple-system, PingFang SC; color: #5EE6C8; letter-spacing: 3px; text-align: right">专注 · 剩余</div>
<script>let s = 25 * 60; const t = document.getElementById('t');
(function f(){ t.textContent = String(Math.floor(s/60)).padStart(2,'0') + ':' + String(s%60).padStart(2,'0'); s--; setTimeout(f, 1000); })();</script>"""


async def shot(b: Bridge, name: str) -> None:
    r = await b.call("see.screenshot", include_self=True, max_dim=1600, timeout=20)
    (OUT / f"{name}.jpg").write_bytes(base64.b64decode(r["jpeg_b64"]))
    print("  shot", name)


async def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    b = Bridge(SUPPORT / "bridge.json", role="test")
    await b.connect(wait=False)

    print("1 · subtitle on flowing light")
    await b.call("voice.text", text="好，我把三份报告的要点整理好了，放在右边。")
    await asyncio.sleep(2.2)
    await shot(b, "1-mist")

    print("2 · choice chips under the subtitle")
    await b.call("ui.choices", id="demo-q", prompt="要把总结发给张三吗？",
                 items=[{"label": "发送", "confirm": True}, {"label": "先不发", "confirm": False}])
    await asyncio.sleep(1.2)
    await shot(b, "2-chips")
    await b.call("ui.choices_clear", id="demo-q")

    print("3 · card whose buttons move under the subtitle")
    r = await b.call("ui.card", card={
        "kind": "panel", "title": "三份报告要点", "sigil": "doc",
        "blocks": [{"type": "list", "items": ["Q3 营收 128 万，环比 +21%", "华东区贡献最大，占 38%", "退货率降到 2.1%"]},
                   {"type": "actions", "items": [{"label": "插入到文档", "insert": "Q3 营收 128 万"}, {"label": "复制", "copy": "要点"},
                                                 {"label": "再详细些", "say": "再详细些"}]}],
        "source": [{"label": "3 个 PDF"}]})
    await asyncio.sleep(1.8)
    await shot(b, "3-card-chips")

    print("4 · borderless widget")
    w = await b.call("ui.card", card={"kind": "widget", "position": {"align": "bottom-right"},
                                      "blocks": [{"type": "canvas", "html": CLOCK, "height": 110, "width": 230}], "ttl": 20})
    await asyncio.sleep(1.5)
    await shot(b, "4-widget")

    print("5 · full-screen canvas")
    f = await b.call("ui.card", card={"kind": "fullscreen", "ttl": 6,
                                      "blocks": [{"type": "canvas", "html": PARTICLES, "fill": True}]})
    await asyncio.sleep(2.0)
    await shot(b, "5-fullscreen")
    await asyncio.sleep(1)
    for cid in (r.get("id"), w.get("id"), f.get("id")):
        if cid:
            await b.call("ui.card_close", id=cid)
    await b.close()


if __name__ == "__main__":
    asyncio.run(main())
