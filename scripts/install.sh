#!/bin/bash
# Set up (or update) Book Randomiser:
#   1. create/refresh the "book-randomiser" conda env
#   2. install the app into it
#   3. build "Book Randomiser.app" in ~/Applications
# Re-run any time after changing the code. If the app is already installed it
# says so and asks before overwriting; pass --yes (-y) to skip the question.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
ENV_NAME="book-randomiser"
BUNDLE_ID="local.book-randomiser"
APP="${APP_DIR:-$HOME/Applications}/Book Randomiser.app"
VERSION="$(sed -n 's/^version *= *"\(.*\)"/\1/p' "$REPO/pyproject.toml" | head -n 1)"

ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    -y|--yes) ASSUME_YES=1 ;;
    *) echo "Unknown option: $arg (the only option is --yes)" >&2; exit 2 ;;
  esac
done

# Every copy of the app on this Mac, old or new: found by bundle id through
# Spotlight, plus the usual folders in case Spotlight hasn't indexed them.
find_installs() {
  {
    mdfind "kMDItemCFBundleIdentifier == '$BUNDLE_ID'" 2>/dev/null || true
    for p in "$APP" "$HOME/Applications/Book Randomiser.app" "/Applications/Book Randomiser.app"; do
      if [ -d "$p" ]; then echo "$p"; fi
    done
  } | { grep -v '/\.Trash/' || true; } | sort -u
}

describe_install() {
  local version when
  version="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$1/Contents/Info.plist" 2>/dev/null || echo "unknown")"
  when="$(stat -f '%Sm' -t '%d %b %Y' "$1" 2>/dev/null || echo "unknown date")"
  echo "  • $1 (version $version, installed $when)"
}

INSTALLS="$(find_installs)"
if [ -n "$INSTALLS" ]; then
  echo "Book Randomiser is already installed on this Mac:"
  while IFS= read -r p; do describe_install "$p"; done <<< "$INSTALLS"
  if [ -d "$APP" ]; then
    question="Overwrite the install at $APP with version $VERSION?"
  else
    question="Install another copy (version $VERSION) at $APP?"
  fi
  if grep -qvxF "$APP" <<< "$INSTALLS"; then
    echo "Copies in other places will be left as they are."
  fi
  if [ "$ASSUME_YES" -eq 1 ]; then
    echo "$question Yes (--yes)."
  else
    printf '%s [y/N] ' "$question"
    read -r reply || reply=""
    case "$reply" in
      [yY]|[yY][eE][sS]) ;;
      *) echo "Okay, nothing has been changed."; exit 0 ;;
    esac
  fi
fi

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

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Book Randomiser</string>
  <key>CFBundleDisplayName</key><string>Book Randomiser</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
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
