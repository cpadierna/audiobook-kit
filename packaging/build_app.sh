#!/bin/bash
# Build a self-contained "Audiobook Kit.app" and a .dmg for Apple Silicon Macs.
#
#   bash packaging/build_app.sh          # -> dist/AudiobookKit-<version>.dmg
#
# Needs: macOS on Apple Silicon, `uv` (brew install uv), curl, unzip. GitHub Actions runs
# this same script on every version tag (see .github/workflows/release.yml).
#
# What goes inside the app:
#   Contents/Resources/python/   a portable Python 3.12 (python-build-standalone, via uv)
#                                with Audiobook Kit and all its packages installed
#   Contents/Resources/bin/      static ffmpeg + ffprobe (Martin Riedl's builds)
#   Contents/MacOS/AudiobookKit  a tiny launcher script
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
say() { printf "\033[1m==> %s\033[0m\n" "$1"; }

[ "$(uname -s)" = Darwin ] && [ "$(uname -m)" = arm64 ] || { echo "Build this on an Apple Silicon Mac."; exit 1; }
command -v uv >/dev/null || { echo "Needs uv: brew install uv"; exit 1; }

VERSION="${VERSION:-$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml | head -1)}"
PY_VERSION="3.12"
FFMPEG_BUILD="1795207104_9.1"        # pinned: https://ffmpeg.martin-riedl.de (macOS arm64 release 9.1)
FFMPEG_BASE="https://ffmpeg.martin-riedl.de/download/macos/arm64/$FFMPEG_BUILD"

OUT="$ROOT/dist"
APP="$OUT/Audiobook Kit.app"
RES="$APP/Contents/Resources"
rm -rf "$OUT"
mkdir -p "$APP/Contents/MacOS" "$RES/bin"

# --- 1. Portable Python -------------------------------------------------------
say "Getting Python $PY_VERSION"
export UV_PYTHON_INSTALL_DIR="$OUT/.uv-python"
uv python install "$PY_VERSION"
PYROOT="$(dirname "$(dirname "$(readlink -f "$(uv python find "$PY_VERSION")")")")"
cp -R "$PYROOT" "$RES/python"
PY="$RES/python/bin/python3"
# uv marks its Pythons "externally managed" so pip won't touch them; this copy is ours.
find "$RES/python/lib" -maxdepth 2 -name EXTERNALLY-MANAGED -delete

say "Installing Audiobook Kit and its packages"
"$PY" -m pip install --quiet --no-cache-dir --upgrade pip
"$PY" -m pip install --quiet --no-cache-dir "${ROOT}[mlx,app]"

# --- 2. ffmpeg + ffprobe -----------------------------------------------------
for tool in ffmpeg ffprobe; do
  say "Getting $tool ($FFMPEG_BUILD)"
  curl -fsSL -o "$OUT/$tool.zip" "$FFMPEG_BASE/$tool.zip"
  want="$(curl -fsSL "$FFMPEG_BASE/$tool.zip.sha256" | awk '{print $1}')"
  got="$(shasum -a 256 "$OUT/$tool.zip" | awk '{print $1}')"
  [ -n "$want" ] && [ "$want" = "$got" ] || { echo "Checksum mismatch for $tool ($got vs $want)"; exit 1; }
  unzip -o -q "$OUT/$tool.zip" -d "$RES/bin"
  chmod +x "$RES/bin/$tool"
  rm "$OUT/$tool.zip"
done

# --- 3. Icon, Info.plist, launcher -------------------------------------------
say "Assembling the app"
ICONSET="$OUT/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) assets/icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$RES/AppIcon.icns"
rm -rf "$ICONSET"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Audiobook Kit</string>
  <key>CFBundleDisplayName</key><string>Audiobook Kit</string>
  <key>CFBundleIdentifier</key><string>io.github.cpadierna.audiobook-kit</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>AudiobookKit</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>LSArchitecturePriority</key><array><string>arm64</string></array>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST

cat > "$APP/Contents/MacOS/AudiobookKit" <<'LAUNCH'
#!/bin/bash
# Everything the app needs is inside the bundle; nothing is installed on the Mac.
C="$(cd "$(dirname "$0")/.." && pwd)"
export PATH="$C/Resources/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export ABK_ICON="$C/Resources/AppIcon.icns"
CERTS="$(ls "$C"/Resources/python/lib/python3*/site-packages/certifi/cacert.pem 2>/dev/null | head -1)"
[ -n "$CERTS" ] && export SSL_CERT_FILE="$CERTS"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
mkdir -p "$HOME/Audiobooks/.work"
exec "$C/Resources/python/bin/python3" -m abk.app >> "$HOME/Audiobooks/.work/app.log" 2>&1
LAUNCH
chmod +x "$APP/Contents/MacOS/AudiobookKit"

# --- 4. Trim + check ---------------------------------------------------------
find "$RES/python" -name "__pycache__" -type d -prune -exec rm -rf {} +
rm -rf "$RES/python/lib/python3"*/test "$RES/python/lib/python3"*/idlelib "$RES/python/lib/python3"*/tkinter

say "Checking the bundle"
"$PY" -c "import abk.app, abk.lookup, abk.readalong, webview, mlx_whisper, flask, rapidfuzz, certifi; print('imports ok')"
"$RES/bin/ffprobe" -hide_banner -version | head -1 || true
"$RES/bin/ffmpeg" -hide_banner -encoders 2>/dev/null | grep -E " aac(_at)? " || true   # aac_at if Apple's encoder is built in

if [ "${SKIP_TESTS:-0}" != 1 ]; then
  say "Running the tests with the bundled Python + ffmpeg"
  "$PY" -m pip install --quiet --no-cache-dir --target "$OUT/.testdeps" pytest
  ( cd "$OUT" && PATH="$RES/bin:$PATH" PYTHONPATH="$OUT/.testdeps" "$PY" -m pytest -q "$ROOT/tests" -p no:cacheprovider )
  rm -rf "$OUT/.testdeps"
  find "$RES/python" -name "__pycache__" -type d -prune -exec rm -rf {} +
fi

# --- 5. Sign (ad hoc) and package ---------------------------------------------
say "Signing (ad hoc: free, no Apple account)"
codesign --force --deep --sign - "$APP" || echo "warning: ad-hoc signing failed; the app should still open via Open Anyway"

say "Making the .dmg"
STAGE="$OUT/dmg"
mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
DMG="$OUT/AudiobookKit-$VERSION.dmg"
hdiutil create -quiet -volname "Audiobook Kit" -srcfolder "$STAGE" -ov -format UDZO "$DMG"
rm -rf "$STAGE" "$UV_PYTHON_INSTALL_DIR"

say "Done: $DMG ($(du -h "$DMG" | cut -f1))"
