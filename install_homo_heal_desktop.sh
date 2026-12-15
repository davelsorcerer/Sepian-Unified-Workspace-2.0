#!/usr/bin/env bash
# Install HoMo Heal's applications-menu entry and Desktop shortcut.
# User-level only: no sudo and no changes to the other HoMo apps.
set -eu

ROOT="$(cd "$(dirname "$0")" && pwd)"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -n "$DESKTOP_DIR" ] || DESKTOP_DIR="$HOME/Desktop"
APP_DIR="$HOME/.local/share/applications"
APP_FILE="$APP_DIR/homo-heal.desktop"
DESK_FILE="$DESKTOP_DIR/HoMo Heal.desktop"

mkdir -p "$APP_DIR" "$DESKTOP_DIR"
chmod +x "$ROOT/launch_homo_heal.sh" "$ROOT/homo_heal.py" 2>/dev/null || true

cat > "$APP_FILE" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=HoMo Heal
GenericName=Image Editor
Comment=Edit a base image with an invisible-background overlay
Exec="$ROOT/launch_homo_heal.sh"
Path=$ROOT
Icon=applications-graphics
Terminal=false
Categories=Graphics;2DGraphics;
Keywords=image;editor;overlay;transparent;heal;homo;
StartupNotify=true
EOF

chmod 755 "$APP_FILE"
install -m 755 "$APP_FILE" "$DESK_FILE"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi
if command -v gio >/dev/null 2>&1; then
  gio set "$DESK_FILE" metadata::trusted true >/dev/null 2>&1 || true
fi

printf 'Installed applications entry: %s\n' "$APP_FILE"
printf 'Installed desktop shortcut:   %s\n' "$DESK_FILE"
