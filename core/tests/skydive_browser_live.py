"""Real isolated Chrome; only loopback HTML, no desktop bridge, keyboard, microphone or output."""

import asyncio
import base64
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from genie_core.skydive import FastLane
from genie_core.skydive.browser import Browser, BrowserError, NeedsConfirmation

PAGE = """<!DOCTYPE html><meta charset=utf-8><title>test page</title><body style="height:3000px">
<button id="hit" onclick="this.textContent='CLICK '+(++count)">CLICK 0</button>
<button id="miss">No effect</button><button id="send">发送</button>
<input id="note"><input type="password" id="secret"><script>let count=0</script>
<div role="checkbox" aria-checked="false" id="check" onclick="setTimeout(()=>this.setAttribute('aria-checked','true'),520)">选项</div>
<label id="label"><input hidden type="checkbox" id="hidden">选择此项</label>
<dialog open style="top:200px"><button id="dismiss" onclick="this.parentNode.remove()">关闭</button></dialog>
<input id="format" type="tel" oninput="this.value=this.value.replace(/^(..)(.+)$/, '$1 $2')">""".encode()


async def serve(reader, writer, *, page=PAGE):
    try:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n\r\n" + page)
        await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        writer.close()


class NoDesktop:
    async def call(self, method, **params):
        assert method == "sys.status", method
        return {"hands": True}


async def main():
    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/"
    b = Browser()
    lane = FastLane(NoDesktop(), browser=b, record_metrics=False)
    tests = []

    async def case(name, call, pred=lambda r: r.get("verified"), error=None):
        t = time.monotonic()
        try:
            r = await call
            assert not error and pred(r), (name, r)
        except BrowserError as e:
            if not error or not isinstance(e, error):
                raise
        tests.append((name, round(1000 * (time.monotonic() - t), 1)))

    async with server:
        try:
            await case(
                "open", lane.try_text("打开 " + url), lambda o: o.status == "done" and o.meta["tier"] == "browser"
            )
            prof = Path(b.profile.name)
            await case("read", lane.web("browser.read"), lambda r: r["title"] == "test page")
            await case(
                "selectors",
                lane.web("read"),
                lambda r: {c["selector"] for c in r["controls"]} == {"#hit", "#miss", "#send", "#note", "#check", "#format", "#label", "#dismiss"},
            )
            await case("one tab", lane.web("tab", tab="next"), error=BrowserError)
            await case("click", lane.web("click", selector="#hit"))
            await case("read counter", lane.web("read"), lambda r: "CLICK 1" in r["text"])
            await case("type", lane.web("type", selector="#note", text="你好 Genie"))
            await case("miss", lane.web("click", selector="#miss"), error=BrowserError)
            await case("ambiguous", lane.web("click", selector="button"), error=BrowserError)
            await case("risky", lane.web("click", selector="#send"), error=NeedsConfirmation)
            await case("secure", lane.web("type", selector="#secret", text="test"), error=BrowserError)
            await case('delayed aria', lane.web('click', selector='#check'))
            await case('label checkbox', lane.web('click', selector='#label'))
            await case('read toggles', lane.web('read'), lambda r: [c['checked'] for c in r['controls']
                       if c['selector'] in ('#check', '#label')] == ['true', True])
            await case('formatted field', lane.web('type', selector='#format', text='1234'))
            await case('dialog removal', lane.web('click', selector='#dismiss'))
            await case(
                "scroll", lane.try_text("往下滚动"), lambda o: o.status == "done" and o.meta["tier"] == "browser"
            )
            await case("read y", lane.web("read"), lambda r: r["y"] == 360)
            await case(
                "screenshot",
                lane.web("screenshot"),
                lambda r: base64.b64decode(r["jpeg_b64"]).startswith(b"\xff\xd8"),
            )
            await case("new", lane.web("tab", tab="new"))
            await case("switch", lane.web("tab", tab="switch", index=1))
            await case("retained", lane.web("read"), lambda r: "CLICK 1" in r["text"] and r["y"] == 360)
            await case('close second', lane.web('tab', tab='switch', index=2))
            await case('close active', lane.web('tab', tab='close'))
            await case('remain on first', lane.web('read'), lambda r: 'CLICK 1' in r['text'])
            await case('keep last', lane.web('tab', tab='close'), error=BrowserError)
            await case("reject file", lane.web("open", url="file:///tmp/no"), error=BrowserError)
        finally:
            await b.close()
        assert not prof.exists()
    print(json.dumps({"passed": len(tests), "ms": tests}, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())
