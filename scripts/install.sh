#!/bin/bash
# Set up (or update) Book Randomiser:
#   1. create/refresh the "book-randomiser" conda env
#   2. install the app into it
#   3. build "Book Randomiser.app" in ~/Applications
# Re-run any time after changing the code.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ENV_NAME="book-randomiser"
APP="${APP_DIR:-$HOME/Applications}/Book Randomiser.app"

find_conda() {
  for c in "${CONDA_EXE:-}" \
           /opt/homebrew/Caskroom/miniconda/base/bin/conda \
           "$HOME/miniconda3/bin/conda" "$HOME/anaconda3/bin/conda" \
           "$HOME/miniforge3/bin/conda" /opt/miniconda3/bin/conda /opt/anaconda3/bin/conda; do
    if [ -n "$c" ] && [ -x "$c" ]; then echo "$c"; return; fi
  done
  echo "Couldn't find conda. Install Miniconda first, or set CONDA_EXE." >&2
  exit 1
}

CONDA="$(find_conda)"

if ! "$CONDA" env list | awk '{print $1}' | grep -qx "$ENV_NAME"; then
  echo "→ Creating conda env '$ENV_NAME'…"
  "$CONDA" env create -q -f "$REPO/environment.yml"
fi
PY="$("$CONDA" run -n "$ENV_NAME" python -c 'import sys; print(sys.executable)')"

echo "→ Installing Book Randomiser into the env…"
"$PY" -m pip install -q --upgrade "$REPO"

echo "→ Building ${APP}…"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# Running Python through a link inside the bundle makes macOS treat the window
# as "Book Randomiser" (name and icon in the Dock and menu bar), not "Python".
ln -s "$PY" "$APP/Contents/MacOS/python"

cat > "$APP/Contents/MacOS/BookRandomiser" <<'LAUNCHER'
#!/bin/bash
exec "$(dirname "$0")/python" -m book_randomiser "$@"
LAUNCHER
chmod +x "$APP/Contents/MacOS/BookRandomiser"

cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Book Randomiser</string>
  <key>CFBundleDisplayName</key><string>Book Randomiser</string>
  <key>CFBundleIdentifier</key><string>local.book-randomiser</string>
  <key>CFBundleVersion</key><string>1.0.0</string>
  <key>CFBundleShortVersionString</key><string>1.0.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>BookRandomiser</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST

"$PY" "$REPO/scripts/make_icon.py" "$APP/Contents/Resources/AppIcon.icns"
touch "$APP"

echo "✓ Done. Open it from Finder → Applications (in your home folder), or run:"
echo "  open \"$APP\""
