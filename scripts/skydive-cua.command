#!/bin/zsh
# One entry point for the current checkout. No launchd job, installation or process replacement.
set -euo pipefail
ROOT=${0:A:h:h}
APP="${OPENGENIE_APP:-$ROOT/build/OpenGenie.app}"
MODE="${GENIE_SKYDIVE_MODE:-peer_fast}"
PY="$ROOT/core/.venv/bin/python"
case ${1:-} in
  --status|'') ;;
  *) echo 'Usage: scripts/skydive-cua.command [--status]' >&2; exit 2 ;;
esac

# Ask the live bridge AND the Core (test role, never takes the event stream).
# A copied log, stale lock file or a process with the right name is not proof.
check_mode() {
  [[ -x "$PY" && -f "$HOME/Library/Application Support/OpenGenie/bridge.json" ]] || return 1
  PYTHONPATH="$ROOT/core" "$PY" - "$APP" "$ROOT" <<'PY'
import asyncio, json, subprocess, sys
from pathlib import Path
from genie_core.bridge import Bridge
from genie_core.config import SUPPORT

async def check():
    app, root = map(Path, sys.argv[1:])
    b = Bridge(SUPPORT / 'bridge.json', role='test')
    await b.connect(wait=False)
    try:
        s = b.status
        if not s.get('core_managed') or not s.get('core_connected'):
            return False
        pid, core = s['app_pid'], s['core_pid']
        exe = subprocess.check_output(['ps', '-p', str(pid), '-o', 'comm='], text=True).strip()
        if Path(exe).resolve() != (app / 'Contents/MacOS/OpenGenie').resolve():
            return False
        runtime = (await b.call('settings.call', method='core.status', timeout=2))['result']['runtime']
        if (runtime['parent_pid'], runtime['pid']) != (pid, core):
            return False
        chat = runtime.get('cua_mode') == 'off'
        if runtime['dry_run'] or (runtime['planner'], runtime['livepilot']) != (not chat, not chat):
            return False
        cwd = subprocess.check_output(['lsof', '-a', '-p', str(core), '-d', 'cwd', '-Fn'], text=True)
        if f'n{root}/core' not in cwd.splitlines():
            return False
        label = '电脑操作已关闭，聊天模式' if chat else 'LivePilot'
        print(f'{label} 已连接。App {pid} → Core {core}，Bridge {json.loads(b.info_path.read_text())["port"]}。')
        return True
    finally:
        await b.close()

try:
    sys.exit(0 if asyncio.run(asyncio.wait_for(check(), 3)) else 1)
except (OSError, ValueError, KeyError, subprocess.SubprocessError):
    sys.exit(1)
PY
}
if check_mode 2>/dev/null; then exit 0; fi
if launchctl print "gui/$UID/local.codex.genie-skydive" >/dev/null 2>&1; then
  echo '检测到旧版 launchd 保活任务 local.codex.genie-skydive。请核实并卸载旧任务，不要只结束 Python 进程。' >&2
  exit 1
fi
if [[ ${1:-} == --status ]]; then echo '本分支 LivePilot 未连接。'; exit 1; fi
if [[ ! -x "$APP/Contents/MacOS/OpenGenie" || ! -x "$PY" ||
      "$(plutil -extract OpenGenieRepo raw -o - "$APP/Contents/Info.plist" 2>/dev/null)" != "$ROOT" ]]; then
  echo "找不到匹配当前仓库的开发版或 Python 环境。请检查 $APP 和 core/.venv。" >&2
  exit 1
fi
if pgrep -x -u "$UID" OpenGenie >/dev/null; then
  echo '已有 Genie 正在启动或运行其他版本。请等它连上，或从菜单退出后再切换。' >&2
  exit 1
fi
open --env GENIE_SKYDIVE=1,planner --env GENIE_SKYDIVE_MODE="$MODE" --env GENIE_SKYDIVE_ENGINE=livepilot --env OPENGENIE_NO_CORE=0 "$APP"
for _ in {1..30}; do
  if check_mode 2>/dev/null; then exit 0; fi
  sleep .35
done
echo '未核实本分支 CUA 启动成功。请检查 ~/Library/Logs/OpenGenie/{app,core}.log。' >&2
exit 1
