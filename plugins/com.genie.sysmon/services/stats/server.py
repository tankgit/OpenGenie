"""系统状态服务（内置插件 com.genie.sysmon）：只用 Python 标准库，只听 127.0.0.1。

    GET /health   → ok
    GET /stats    → {"cpu": "23%", "cpu_pct": 23, "mem": "61%", "mem_pct": 61, "mem_text": "9.8 / 16 GB",
                     "battery": "87% · 充电中", "disk": "48%", "disk_text": "230 / 494 GB 可用", "uptime": "3 天 4 小时",
                     "load": "1.92 1.75 1.60", "at": "14:03:22"}

Genie 给它 PORT / HOST 环境变量（docs/02 §7.13）；卡片用 svc://sysmon-stats/stats 访问。读不到的项写成 "—"。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CACHE: dict = {"at": 0.0, "data": {}}


def run(*argv: str) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def cpu() -> int | None:
    """CPU use: the 1-minute load average over the number of cores (a cheap, steady estimate)."""
    try:
        load = os.getloadavg()[0]
        return max(0, min(100, round(100 * load / (os.cpu_count() or 1))))
    except OSError:
        return None


def memory() -> tuple[int | None, str]:
    total = run("sysctl", "-n", "hw.memsize").strip()
    vm = run("vm_stat")
    if not total.isdigit() or not vm:
        return None, "—"
    page = int((re.search(r"page size of (\d+)", vm) or [0, 16384])[1])
    pages = {k.strip(): int(v.strip().rstrip(".")) for k, v in re.findall(r"^([^:]+):\s+(\d+)\.?$", vm, re.M)}
    used = (pages.get("Pages active", 0) + pages.get("Pages wired down", 0) + pages.get("Pages occupied by compressor", 0)) * page
    tot = int(total)
    return round(100 * used / tot), f"{used / 2**30:.1f} / {tot / 2**30:.0f} GB"


def battery() -> str:
    out = run("pmset", "-g", "batt")
    m = re.search(r"(\d+)%;\s*([^;]+);", out)
    if not m:
        return "—（没有电池）" if "InternalBattery" not in out else "—"
    state = {"charging": "充电中", "discharging": "用电池", "charged": "已充满", "finishing charge": "快充满",
             "AC attached": "接着电源"}.get(m.group(2).strip(), m.group(2).strip())
    return f"{m.group(1)}% · {state}"


def uptime() -> str:
    out = run("sysctl", "-n", "kern.boottime")
    m = re.search(r"sec = (\d+)", out)
    if not m:
        return "—"
    s = int(time.time()) - int(m.group(1))
    d, h, mi = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return f"{d} 天 {h} 小时" if d else f"{h} 小时 {mi} 分"


def stats() -> dict:
    if time.time() - CACHE["at"] < 2:   # cards poll every few seconds; the numbers don't need to be fresher
        return CACHE["data"]
    c = cpu()
    mp, mt = memory()
    du = shutil.disk_usage("/")
    disk_pct = round(100 * du.used / du.total)
    try:
        load = " ".join(f"{x:.2f}" for x in os.getloadavg())
    except OSError:
        load = "—"
    data = {"cpu": f"{c}%" if c is not None else "—", "cpu_pct": c or 0, "mem": f"{mp}%" if mp is not None else "—",
            "mem_pct": mp or 0, "mem_text": mt, "battery": battery(), "disk": f"{disk_pct}%", "disk_pct": disk_pct,
            "disk_text": f"{du.free / 2**30:.0f} / {du.total / 2**30:.0f} GB 可用", "uptime": uptime(), "load": load,
            "at": time.strftime("%H:%M:%S")}
    CACHE.update(at=time.time(), data=data)
    return data


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        if path == "/health":
            body, ctype = b"ok", "text/plain"
        elif path == "/stats":
            body, ctype = json.dumps(stats(), ensure_ascii=False).encode(), "application/json; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a) -> None:   # quiet: Genie keeps the service log for errors
        pass


if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost", "::1"):
        host = "127.0.0.1"   # never listen beyond this Mac
    port = int(os.environ.get("PORT", "0"))
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"sysmon stats on http://{host}:{srv.server_address[1]}", flush=True)
    srv.serve_forever()
