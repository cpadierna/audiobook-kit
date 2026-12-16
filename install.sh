#!/bin/bash
# One-time setup for Audiobook Kit. Safe to run again (e.g. after moving this folder
# or pulling new code); it only fixes what's missing.
#
#   ./install.sh
#
# Makes:  ~/Audiobooks/{Inbox,Library,Originals}
#         ~/Applications/Audiobook Kit.app   (double-click to open)
set -euo pipefail
cd "$(dirname "$0")"
KIT="$(pwd)"
say() { printf "\033[1m==> %s\033[0m\n" "$1"; }

# --- tools ---------------------------------------------------------------
if ! command -v brew >/dev/null 2>&1; then
  [ -x /opt/homebrew/bin/brew ] && eval "$(/opt/homebrew/bin/brew shellenv)" || {
    echo "Homebrew isn't installed. Get it from https://brew.sh, then run this again."; exit 1; }
fi
command -v ffmpeg >/dev/null 2>&1 || { say "Installing ffmpeg"; brew install ffmpeg; }
PY="$(brew --prefix)/bin/python3.12"
[ -x "$PY" ] || { say "Installing Python 3.12"; brew install python@3.12; }

# --- Python environment (rebuilt if this folder was moved) ----------------
if ! .venv/bin/python -c "import sys" >/dev/null 2>&1; then
  say "Creating Python environment"
  rm -rf .venv
  "$PY" -m venv .venv
fi
say "Installing Python packages (first time takes a minute)"
.venv/bin/python -m pip install -q --upgrade pip
.venv/bin/python -m pip install -q -e '.[mlx,app,dev]'

# --- folders -------------------------------------------------------------
mkdir -p "$HOME/Audiobooks/Inbox" "$HOME/Audiobooks/Library" "$HOME/Audiobooks/Originals"

# --- the .app ------------------------------------------------------------
say "Building ~/Applications/Audiobook Kit.app"
APP="$HOME/Applications/Audiobook Kit.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

ICONSET="$(mktemp -d)/AppIcon.iconset"
mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s assets/icon.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) assets/icon.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Audiobook Kit</string>
  <key>CFBundleDisplayName</key><string>Audiobook Kit</string>
  <key>CFBundleIdentifier</key><string>local.audiobook-kit</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>AudiobookKit</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST

cat > "$APP/Contents/MacOS/AudiobookKit" <<LAUNCH
#!/bin/bash
# Apps started from Finder don't get your shell's PATH, so add Homebrew (for ffmpeg).
export PATH="/opt/homebrew/bin:/usr/local/bin:\$PATH"
export ABK_ICON="$APP/Contents/Resources/AppIcon.icns"
mkdir -p "\$HOME/Audiobooks/.work"
exec "$KIT/.venv/bin/python" -m abk.app >> "\$HOME/Audiobooks/.work/app.log" 2>&1
LAUNCH
chmod +x "$APP/Contents/MacOS/AudiobookKit"
xattr -dr com.apple.quarantine "$APP" 2>/dev/null || true

say "Done"
echo "Audiobook Kit is in ~/Applications (drag it to your Dock if you like)."
echo "Drop books into ~/Audiobooks/Inbox."
open "$APP"
