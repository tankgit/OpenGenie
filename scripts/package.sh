#!/bin/zsh
# Builds a self-contained, Developer ID-signed and notarized release as build/public/OpenGenie-<version>.dmg
# (the app plus an Applications shortcut to drag it onto). Distribution builds use an explicitly selected Developer ID.
#
# The app carries genie-core in Contents/Resources/genie, so it needs nothing from this checkout at runtime:
#   core/genie_core, prompts/, scripts/core.sh, assets/voices/ (the O5 reference voice),
#   python/        relocatable CPython 3.12 (python-build-standalone, trimmed),
#   site-packages/ the core's dependencies (core/pyproject.toml),
# all precompiled to bytecode (unchecked-hash), so nothing is installed, compiled or written into the bundle later.
#
#   scripts/package.sh
#
# env (never loaded from an internal release profile):
#   VERSION, BUILD_NUMBER  CFBundleShortVersionString / CFBundleVersion (default 1.0.0 / 28)
#   OPENGENIE_PERSONAL_TEAM_ID  Team ID of the personal Developer ID Application certificate
#   OPENGENIE_LOCAL_TEST=1     isolated ad-hoc build for testing only
#   OPENGENIE_NOTARY_PROFILE    personal notarytool keychain profile
#   PYTHON_DIST            python-build-standalone install to bundle (default: uv's managed CPython 3.12)
set -euo pipefail

ROOT="${0:A:h:h}"
export VERSION="${VERSION:-1.0.0}" BUILD_NUMBER="${BUILD_NUMBER:-28}"
OUT="$ROOT/build/public/dist"                      # never build/OpenGenie.app: that is the dev app with the user's permissions
APP="$OUT/OpenGenie.app"
GENIE="$APP/Contents/Resources/genie"
DMG="$ROOT/build/public/OpenGenie-$VERSION.dmg"
ENTITLEMENTS="$ROOT/scripts/OpenGenie.entitlements"
if [[ -z "${PYTHON_DIST:-}" ]]; then
  managed="$(uv python find --managed-python 3.12)"
  PYTHON_DIST="${managed:h:h}"
fi
PYTHON_DIST="${PYTHON_DIST:A}"
PYVER=3.12
if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ || ! "$BUILD_NUMBER" =~ ^[0-9]+$ ]]; then
  echo 'Invalid version or build number' >&2; exit 1
fi
TS=(--timestamp)
RUNTIME=(--options runtime)
if [[ "${OPENGENIE_LOCAL_TEST:-0}" == 1 ]]; then
  SIGN_IDENTITY=-
  NOTARY_PROFILE=''
  OUT="$ROOT/build/public/local"
  DMG="$ROOT/build/public/OpenGenie-$VERSION-local-only.dmg"
  APP="$OUT/OpenGenie.app"
  GENIE="$APP/Contents/Resources/genie"
  TS=()
  # Ad-hoc Python and native extensions have no team for Library Validation.
  RUNTIME=()
else
  TEAM="${OPENGENIE_PERSONAL_TEAM_ID:?Specify your personal Developer ID team}"
  [[ "$TEAM" =~ ^[A-Z0-9]{10}$ ]] || { echo 'Expected a ten-character team ID' >&2; exit 1; }
  SIGN_IDENTITY=$(security find-identity -v -p codesigning | awk -v team="($TEAM)" '
    /"Developer ID Application: / && index($0, team "\"") {print $2}')
  [[ "$SIGN_IDENTITY" =~ ^[A-F0-9]{40}$ ]] || { echo 'Expected exactly one matching Developer ID Application identity and private key' >&2; exit 1; }
  NOTARY_PROFILE="${OPENGENIE_NOTARY_PROFILE:?Specify the personal notarytool keychain profile}"
fi
[[ -x "$PYTHON_DIST/bin/python$PYVER" ]] || { echo "✗ No Python $PYVER at $PYTHON_DIST (uv python install 3.12)" >&2; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

# Submits a file to Apple's notary service and waits for the verdict; on rejection saves the log next to the dmg.
notarize() {
  local result notary_status id
  result="$(xcrun notarytool submit "$1" --keychain-profile "$NOTARY_PROFILE" --wait --output-format json)"
  id="$(jq -r '.id' <<<"$result")"
  notary_status="$(jq -r '.status' <<<"$result")"
  echo "› ${1:t} submission $id $notary_status"
  if [[ "$notary_status" != "Accepted" ]]; then
    xcrun notarytool log "$id" --keychain-profile "$NOTARY_PROFILE" "$ROOT/build/notary-$id.json" >/dev/null 2>&1 || true
    echo "✗ Notarization of ${1:t} $notary_status (log: build/notary-$id.json)" >&2
    exit 1
  fi
}

sign() {  # sign <path> [codesign args…]
  codesign --force "${RUNTIME[@]}" "${TS[@]}" --sign "$SIGN_IDENTITY" "${@:2}" "$1"
}

# ---------------------------------------------------------------------------------------------- app
OPENGENIE_DIST=1 OPENGENIE_OUT_DIR="$OUT" "$ROOT/scripts/build.sh" release

# ---------------------------------------------------------------------------------------------- genie-core
echo "› bundling genie-core"
mkdir -p "$GENIE/core" "$GENIE/scripts" "$GENIE/assets/voices"
rsync -a --exclude '__pycache__' --exclude '*.py[co]' --exclude 'tests' --exclude 'test_*.py' --exclude '.DS_Store' \
  "$ROOT/core/genie_core/" "$GENIE/core/genie_core/"
rsync -a --exclude '.DS_Store' "$ROOT/prompts/" "$GENIE/prompts/"
# Built-in plugins (docs/11 §5): read in place from Resources/genie/plugins (plugins/manager.py _builtin_dir()); read-only,
# can be switched off, never uninstalled. Official presets (defaultEnabled) start on, the example starts off.
rsync -a --exclude '.DS_Store' --exclude '__pycache__' --exclude '*.py[co]' "$ROOT/plugins/" "$GENIE/plugins/"
cp "$ROOT/scripts/core.sh" "$GENIE/scripts/core.sh"
# Only the documented external datasets. Never glob a developer's private voice clips.
for voice in zh-female-calm zh-female-bright zh-male-deep zh-male-young; do
  cp "$ROOT/assets/voices/$voice.wav" "$GENIE/assets/voices/"
done
cp "$ROOT/assets/voices/VOICES-NOTICE.txt" "$ROOT/assets/voices/Apache-2.0.txt" "$GENIE/assets/voices/"
cp "$ROOT/core/genie_core/skydive/_freefall/LICENSE" "$GENIE/Freefall-LICENSE.txt"
[[ ! -f "$ROOT/LICENSE" ]] || cp "$ROOT/LICENSE" "$GENIE/LICENSE"
echo "› voices: $(ls "$GENIE/assets/voices" | tr '\n' ' ')"

# ---------------------------------------------------------------------------------------------- python runtime
echo "› bundling Python $PYVER from ${PYTHON_DIST:t}"
PYROOT="$GENIE/python"
PY="$PYROOT/bin/python3"
export PYTHONDONTWRITEBYTECODE=1   # helper runs of the staged Python (and uv's queries) must not leave stray .pyc files
mkdir -p "$PYROOT/bin" "$PYROOT/lib"
cp "$PYTHON_DIST/bin/python$PYVER" "$PY"       # statically linked; libpython*.dylib is only for embedding
rsync -aL \
  --exclude '__pycache__' --exclude '*.py[co]' --exclude '/test/' --exclude 'tests/' \
  --exclude '/idlelib/' --exclude '/tkinter/' --exclude '/turtledemo/' --exclude '/turtle.py' --exclude '/ensurepip/' \
  --exclude '/lib2to3/' --exclude '/pydoc_data/' --exclude '/config-*/' --exclude '/site-packages/*' \
  --exclude '/lib-dynload/_tkinter*' --exclude '.DS_Store' \
  "$PYTHON_DIST/lib/python$PYVER/" "$PYROOT/lib/python$PYVER/"
# uv rewrites the build prefix to its install path; put back python-build-standalone's neutral one.
SYSCONFIG=("$PYROOT/lib/python$PYVER"/_sysconfigdata_*.py)
"$PY" -I - "$PYTHON_DIST" "${SYSCONFIG[@]}" <<'EOF'
import sys
prefix, files = sys.argv[1], sys.argv[2:]
for f in files:
    s = open(f, encoding="utf-8").read()
    open(f, "w", encoding="utf-8").write(s.replace(prefix, "/install"))
EOF

# ---------------------------------------------------------------------------------------------- dependencies
echo "› installing dependencies"
DEPS=("${(@f)$("$PY" -I -c 'import sys, tomllib; print("\n".join(tomllib.load(open(sys.argv[1], "rb"))["project"]["dependencies"]))' "$ROOT/core/pyproject.toml")}")
CONSTRAINTS=()
if [[ -x "$ROOT/core/.venv/bin/python" ]] && command -v uv >/dev/null; then
  # Ship the versions the dev environment runs with.
  uv pip freeze --python "$ROOT/core/.venv/bin/python" 2>/dev/null | grep -v -e '^-e' -e ' @ ' > "$STAGE/constraints.txt" || true
  [[ -s "$STAGE/constraints.txt" ]] && CONSTRAINTS=(--constraint "$STAGE/constraints.txt")
fi
if command -v uv >/dev/null; then
  uv pip install -q --python "$PY" --target "$GENIE/site-packages" --link-mode=copy "${CONSTRAINTS[@]}" "${DEPS[@]}"
else
  "$PYTHON_DIST/bin/python$PYVER" -m pip install -q --no-compile --no-cache-dir --target "$GENIE/site-packages" "${DEPS[@]}"
fi
rm -rf "$GENIE/site-packages/bin"
find "$GENIE/site-packages" -name '__pycache__' -type d -prune -exec rm -rf {} +

# ---------------------------------------------------------------------------------------------- bytecode
echo "› precompiling bytecode"
# unchecked-hash: the signed bundle is immutable, so skip the mtime check (copies need not preserve mtimes).
# -s/-p record /Applications/… instead of this checkout as the source path.
"$PY" -I -m compileall -q -f -j0 --invalidation-mode unchecked-hash -s "$OUT" -p /Applications \
  "$PYROOT/lib/python$PYVER" "$GENIE/site-packages" "$GENIE/core"

# ---------------------------------------------------------------------------------------------- checks
INFO="$APP/Contents/Info.plist"
if /usr/libexec/PlistBuddy -c 'Print :OpenGenieRepo' "$INFO" >/dev/null 2>&1 || grep -q "/Users/" "$INFO"; then
  echo "✗ Info.plist carries a local path" >&2; exit 1
fi
if [[ -n "$(find "$APP" -name '.env*' -print -quit)" ]]; then
  echo "✗ a .env file ended up in the bundle" >&2; exit 1
fi

# ---------------------------------------------------------------------------------------------- signing
echo "› signing with ${SIGN_IDENTITY%% \(*}"
xattr -cr "$APP"
# Inside-out: every Mach-O in the bundled runtime first, then the app itself (which seals Resources).
find "$GENIE" -type f \( -name '*.so' -o -name '*.dylib' -o -perm -u+x \) -print0 | while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q 'Mach-O'; then
    sign "$f" --identifier "co.opengenie.app.${f:t:r:r}" || exit 1
  fi
done
sign "$APP" --identifier co.opengenie.app --entitlements "$ENTITLEMENTS"
codesign --verify --deep --strict "$APP"
# A valid bundle seal does not prove Python can load its signed native extensions.
mkdir -p "$STAGE/home"
env -i HOME="$STAGE/home" PATH=/usr/bin:/bin LANG=en_US.UTF-8 "$GENIE/scripts/core.sh" --help >/dev/null
env -i HOME="$STAGE/home" PATH=/usr/bin:/bin LANG=en_US.UTF-8 PYTHONPATH="$GENIE/core:$GENIE/site-packages" \
  GENIE_SKYDIVE='1,planner' GENIE_SKYDIVE_MODE=peer_fast "$PY" -sB - <<'PYTHON'
from genie_core import settings, config
from genie_core.o5.client import O5Config
from genie_core.asr import ASR
from genie_core.skydive.livepilot_engine import LivePilotEngine
from PIL import Image
import Quartz, AppKit
values = settings.store().values()
assert not config.load().has_llm and not O5Config.from_settings() and not ASR.from_values(values)
assert not any(values[k] for k in ('front.url','brain.base_url','asr.url','brain.model','brain.api_key','front.api_key','asr.api_key'))
print('› clean install: embedded runtime, native imports and empty provider defaults verified')
PYTHON
if [[ "$SIGN_IDENTITY" != '-' ]]; then
  codesign -dv --verbose=4 "$APP" 2>&1 | grep -Fx "TeamIdentifier=$TEAM" >/dev/null || exit 1
fi

# ---------------------------------------------------------------------------------------------- notarize + dmg
# Staple the app itself too, so a copy dragged out of the dmg passes Gatekeeper even offline.
if [[ -n "${NOTARY_PROFILE:-}" ]]; then
  echo "› notarizing the app…"
  ditto -c -k --keepParent "$APP" "$STAGE/app.zip"
  notarize "$STAGE/app.zip"
  rm "$STAGE/app.zip"
  xcrun stapler staple -q "$APP"
fi
mkdir "$STAGE/dmg"
ditto "$APP" "$STAGE/dmg/OpenGenie.app"
ln -s /Applications "$STAGE/dmg/Applications"

echo "› creating dmg…"
rm -f "$DMG"
hdiutil create -volname "OpenGenie" -srcfolder "$STAGE/dmg" -fs HFS+ -format UDZO -imagekey zlib-level=9 -ov "$DMG" >/dev/null
codesign --force "${TS[@]}" --sign "$SIGN_IDENTITY" "$DMG"

if [[ -n "${NOTARY_PROFILE:-}" ]]; then
  echo "› notarizing the dmg…"
  notarize "$DMG"
  xcrun stapler staple -q "$DMG"
  xcrun stapler validate "$DMG"
  spctl --assess --type execute --verbose "$APP"
fi

codesign --verify --strict "$DMG"
echo "✓ packaged $DMG ($(du -h "$DMG" | cut -f1), sha256 $(shasum -a 256 "$DMG" | cut -d' ' -f1))"
