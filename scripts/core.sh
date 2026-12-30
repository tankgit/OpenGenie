#!/bin/zsh
# Run genie-core (creates core/.venv on first use). Usage: scripts/core.sh [run|demo <name>|check]
set -euo pipefail
ROOT="${0:A:h:h}"
cd "$ROOT/core"
# Release app: scripts/package.sh puts a relocatable Python, the dependencies and precompiled bytecode next to this
# script inside the signed bundle. Run that runtime as-is; nothing may be written into the bundle.
if [[ -x "$ROOT/python/bin/python3" ]]; then
  unset PYTHONHOME PYTHONPYCACHEPREFIX
  export PYTHONPATH="$ROOT/core:$ROOT/site-packages" PYTHONDONTWRITEBYTECODE=1
  exec "$ROOT/python/bin/python3" -s -m genie_core "${@:-run}"
fi
if [[ ! -x .venv/bin/python ]]; then
  if command -v uv >/dev/null; then
    uv venv --python 3.12 .venv -q
    uv pip install --python .venv/bin/python -q "websockets>=13" "anthropic>=0.49" "httpx>=0.27" "pillow>=10" "pyobjc-framework-Cocoa>=13.1" "pyobjc-framework-Quartz>=13.1" "pyobjc-framework-ApplicationServices>=13.1"
  else
    python3 -m venv .venv
    .venv/bin/pip install -q "websockets>=13" "anthropic>=0.49" "httpx>=0.27" "pillow>=10" "pyobjc-framework-Cocoa>=13.1" "pyobjc-framework-Quartz>=13.1" "pyobjc-framework-ApplicationServices>=13.1"
  fi
fi
exec .venv/bin/python -m genie_core "${@:-run}"
