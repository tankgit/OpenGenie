#!/usr/bin/env python3
"""docs/11 §10 acceptance in one go: run every plugin test suite (headless, temp support folders, nothing on screen),
then print the ten acceptance items with the suites that cover them and whether those passed.

    core/.venv/bin/python scripts/plugin_acceptance.py                 # all suites (~3–5 min)
    core/.venv/bin/python scripts/plugin_acceptance.py --soak 60s      # + a short soak smoke (example plugin, chaos)
    core/.venv/bin/python scripts/plugin_soak.py --example             # the 24 h run (§9.3 exit criteria), separately

Exit code 0 when every suite passed. The detailed map (which section of which file) lives in docs/11 §10 and is
checked against the test files by core/tests/plugins_p25_e2e.py (map_checks).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / "core" / ".venv" / "bin" / "python"

SUITES = ["plugins_manifest_test", "plugins_e2e", "plugins_p1_e2e", "plugins_p2_e2e", "plugins_p23_e2e", "plugins_p24_e2e",
          "plugins_p24b_e2e", "plugins_p25_e2e", "toolbox_test"]
ITEMS = {
    1: ("清单校验", ["plugins_manifest_test", "plugins_e2e"]),
    2: ("安装审批", ["plugins_e2e"]),
    3: ("声明式工具：主机白名单、风险分级、L2、截断", ["plugins_e2e", "plugins_p2_e2e"]),
    4: ("前台命令、effect: front、冲突前缀", ["plugins_e2e"]),
    5: ("卡片包：槽位、card 工具、动作回调、预设、卸载清理", ["plugins_p1_e2e"]),
    6: ("主题", ["plugins_p1_e2e"]),
    7: ("更新：next/、批准、migrate、回滚、新权限", ["plugins_e2e", "plugins_p1_e2e", "plugins_p2_e2e"]),
    8: ("停用 / 卸载：贡献撤销、服务停止、数据", ["plugins_e2e", "plugins_p1_e2e", "plugins_p23_e2e"]),
    9: ("安全：卡片 origin、ctx.net、密钥、坏插件隔离、安全模式、自动停用", ["plugins_e2e", "plugins_p2_e2e", "plugins_p25_e2e"]),
    10: ("文档与示例：内置示例插件 validate", ["plugins_e2e", "plugins_p25_e2e"]),
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--soak", help="also run scripts/plugin_soak.py for this long (e.g. 60s) with --example --chaos")
    ap.add_argument("--only", help="comma-separated suite names")
    args = ap.parse_args()
    py = str(PY if PY.exists() else sys.executable)
    suites = args.only.split(",") if args.only else SUITES
    res: dict[str, tuple[bool, str, float]] = {}
    for name in suites:
        t0 = time.time()
        p = subprocess.run([py, str(ROOT / "core" / "tests" / f"{name}.py")], cwd=ROOT, capture_output=True, text=True)
        tail = (p.stdout.strip().splitlines() or [""])[-1] if p.returncode == 0 else \
            ((p.stdout + p.stderr).strip().splitlines() or ["?"])[-1]
        res[name] = (p.returncode == 0, tail, time.time() - t0)
        print(f"{'✓' if p.returncode == 0 else '✗'} {name:<24} {res[name][2]:6.1f}s  {tail}", flush=True)
    if args.soak:
        p = subprocess.run([py, str(ROOT / "scripts" / "plugin_soak.py"), "--duration", args.soak, "--example", "--chaos", "20",
                            "--report", "30"], cwd=ROOT, capture_output=True, text=True)
        ok = p.returncode == 0
        res["plugin_soak"] = (ok, "PASS" if ok else (p.stdout + p.stderr).strip()[-400:], 0)
        print(f"{'✓' if ok else '✗'} plugin_soak {args.soak}: {res['plugin_soak'][1]}", flush=True)
    print("\ndocs/11 §10")
    for n, (what, need) in ITEMS.items():
        st = [res[s][0] for s in need if s in res]
        mark = "✓" if st and all(st) and len(st) == len(need) else ("·" if not st else "✗")
        print(f"  {mark} {n:>2}. {what}  ← {', '.join(need)}")
    return 0 if all(r[0] for r in res.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
