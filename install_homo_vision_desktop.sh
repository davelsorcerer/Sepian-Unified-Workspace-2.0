#!/usr/bin/env bash
# Install HoMo Vision's icon, applications-menu entry, and Desktop shortcut.
# User-level only: no sudo, and no changes to Sepian, HoMo Browser, HoMo Coder
# or HoMo File Roller.
set -eu

ROOT="$(cd "$(dirname "$0")" && pwd)"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
[ -n "$DESKTOP_DIR" ] || DESKTOP_DIR="$HOME/Desktop"
APP_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
ICON_PNG_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
TEMPLATE="$ROOT/desktop/homo-vision.desktop.in"
APP_FILE="$APP_DIR/homo-vision.desktop"
DESK_FILE="$DESKTOP_DIR/HoMo Vision.desktop"
ICON_FILE="$ICON_DIR/homo-vision.svg"
ICON_PNG_FILE="$ICON_PNG_DIR/homo-vision.png"

mkdir -p "$APP_DIR" "$DESKTOP_DIR" "$ICON_DIR" "$ICON_PNG_DIR"
chmod +x "$ROOT/launch_homo_vision.sh"

sed "s|@PROJECT_DIR@|$ROOT|g" "$TEMPLATE" > "$APP_FILE"
chmod 755 "$APP_FILE"

install -m 644 "$ROOT/web/vision-mark.svg" "$ICON_FILE"
install -m 644 "$ROOT/web/vision-mark.png" "$ICON_PNG_FILE"
install -m 755 "$APP_FILE" "$DESK_FILE"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
  gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" \
    >/dev/null 2>&1 || true
fi
# GNOME's desktop icons extension otherwise shows a warning and may not let
# the shortcut launch on a double-click.
if command -v gio >/dev/null 2>&1; then
  gio set "$DESK_FILE" metadata::trusted true >/dev/null 2>&1 || true
fi

printf 'Installed applications entry: %s\n' "$APP_FILE"
printf 'Installed desktop shortcut:   %s\n' "$DESK_FILE"
printf 'Installed icon:              %s\n' "$ICON_PNG_FILE"
