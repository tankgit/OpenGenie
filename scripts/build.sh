#!/bin/zsh
# Build OpenGenie.app with swiftc (SwiftPM in some CLT installs is broken; this needs only the compiler).
#
#   scripts/build.sh [release|debug]
#
# env: VERSION, BUILD_NUMBER          CFBundleShortVersionString / CFBundleVersion (default 1.0.0 / 28)
#      OPENGENIE_OUT_DIR             where to write OpenGenie.app (default build/)
#      OPENGENIE_DEV_LIVEPILOT=1     explicitly opt a dev bundle into LivePilot on Finder launches
#      OPENGENIE_DIST=1              distribution build for scripts/package.sh: no OpenGenieRepo key (the app then
#                                    uses the core bundled in Resources/genie) and no local signing (package.sh signs)
set -euo pipefail
ROOT="${0:A:h:h}"
APP_SRC="$ROOT/apps/macos"
OUT="${OPENGENIE_OUT_DIR:-$ROOT/build}"
CONFIG="${1:-release}"
VERSION="${VERSION:-1.0.0}"
BUILD_NUMBER="${BUILD_NUMBER:-28}"
DIST="${OPENGENIE_DIST:-0}"

# Pick an SDK that matches the compiler (newest SDKs can be built by a newer Swift than the installed one).
if [[ -z "${SDKROOT:-}" ]]; then
  for sdk in /Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk /Library/Developer/CommandLineTools/SDKs/MacOSX26.sdk "$(xcrun --show-sdk-path)"; do
    if [[ -d "$sdk" ]]; then export SDKROOT="$sdk"; break; fi
  done
fi

mkdir -p "$OUT"
OPT=(-O)
[[ "$CONFIG" == "debug" ]] && OPT=(-Onone -g)
SOURCES=("${(@f)$(find "$APP_SRC/Sources/OpenGenie" -name '*.swift' | sort)}")
# Distribution builds compile relative paths so #filePath literals don't carry this checkout's path (or user name).
if [[ "$DIST" == 1 ]]; then cd "$ROOT"; SOURCES=(${SOURCES#$ROOT/}); fi

echo "› compiling ($CONFIG) with SDK $SDKROOT"
GUARD="$APP_SRC/Sources/AudioGuard"
if [[ "$DIST" == 1 ]]; then GUARD="${GUARD#$ROOT/}"; fi
clang -target arm64-apple-macos14.0 -isysroot "$SDKROOT" -fobjc-arc -fobjc-exceptions \
  -I "$GUARD/include" -c "$GUARD/AudioGuard.m" -o "$OUT/AudioGuard.o"
swiftc "${OPT[@]}" -swift-version 5 -target arm64-apple-macos14.0 -sdk "$SDKROOT" \
  -I "$GUARD/include" "$OUT/AudioGuard.o" \
  -module-name OpenGenie \
  "${SOURCES[@]}" \
  -framework AppKit -framework Metal -framework MetalKit -framework QuartzCore \
  -framework ScreenCaptureKit -framework WebKit -framework Carbon -framework ApplicationServices \
  -framework AVFoundation -framework AVFAudio -framework Vision -framework Network \
  -framework LocalAuthentication -framework Security -framework CoreImage \
  -o "$OUT/OpenGenie"

# Assemble the .app bundle (permissions attach to the bundle identity).
APP="$OUT/OpenGenie.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$OUT/OpenGenie" "$APP/Contents/MacOS/OpenGenie"
cp -R "$APP_SRC/web" "$APP/Contents/Resources/web"
# App icon (generated from assets/brand/app-icon-art.png by scripts/make-icons.py)
[[ -f "$APP_SRC/Resources/AppIcon.icns" ]] && cp "$APP_SRC/Resources/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
# Dev builds point the app at this checkout; distribution builds must not carry a local path.
REPO_KEY=""
if [[ "$DIST" != 1 ]]; then
  REPO_KEY="  <key>OpenGenieRepo</key><string>$ROOT</string>
"
fi
if [[ "$DIST" == 1 || "${OPENGENIE_DEV_LIVEPILOT:-0}" == 1 ]]; then
  REPO_KEY+="  <key>OpenGenieLivePilot</key><true/>
"
fi
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>co.opengenie.app</string>
  <key>CFBundleName</key><string>OpenGenie</string>
  <key>NSHumanReadableCopyright</key><string>Copyright © 2026 Yao Liu (Tank, @tankgit)</string>
  <key>CFBundleDisplayName</key><string>OpenGenie</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleExecutable</key><string>OpenGenie</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundleVersion</key><string>$BUILD_NUMBER</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
$REPO_KEY  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>NSMicrophoneUsageDescription</key><string>Genie 需要听见你说话。</string>
  <key>NSAppleEventsUsageDescription</key><string>Genie 需要控制其他应用来替你完成操作。</string>
</dict></plist>
PLIST

# Built-in plugins (docs/11 §5) must pass the same validator as any plugin; package.sh bundles them into
# Resources/genie/plugins (dev builds read them from this checkout). Skipped when there is no core venv.
if [[ -x "$ROOT/core/.venv/bin/python" ]]; then
  (cd "$ROOT/core" && .venv/bin/python - "$ROOT/plugins" <<'PY'
import sys
from pathlib import Path
from genie_core.plugins import manifest as mf
bad = 0
for d in sorted(p for p in Path(sys.argv[1]).iterdir() if (p / mf.MANIFEST).is_file()):
    try:
        m = mf.validate_dir(d, source="builtin")
        print(f"› built-in plugin {m['id']} {m['version']}{' (on by default)' if m['defaultEnabled'] else ''}")
    except mf.ManifestError as e:
        bad += 1
        print(f"✗ built-in plugin {d.name}: {e}", file=sys.stderr)
sys.exit(1 if bad else 0)
PY
  ) || { echo "✗ a built-in plugin does not validate" >&2; exit 1; }
fi

if [[ "$DIST" == 1 ]]; then
  echo "› built $APP (unsigned distribution build; scripts/package.sh signs it)"
  exit 0
fi

# A checkout never guesses a distribution team from the login keychain.
IDENTITY="${OPENGENIE_SIGN_IDENTITY:-}"
if [[ -z "$IDENTITY" ]]; then
  IDENTITY=-
  if security find-identity -p codesigning 2>/dev/null | grep -q '"OpenGenie Dev"'; then IDENTITY='OpenGenie Dev'; fi
fi
codesign --force --sign "$IDENTITY" --identifier co.opengenie.app "$APP"
codesign --verify --strict "$APP"
echo "› built $APP (local signing: $IDENTITY)"
