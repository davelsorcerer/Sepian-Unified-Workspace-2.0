#!/usr/bin/env bash
# Install HoMo Browser's icon, applications-menu entry, and Desktop shortcut.
# User-level only: no sudo, and no changes to the existing Sepian launcher.
set -eu

ROOT="$(cd "$(dirname "$0")" && pwd)"
DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || printf '%s' "$HOME/Desktop")"
APP_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
TEMPLATE="$ROOT/desktop/homo-browser.desktop.in"
APP_FILE="$APP_DIR/homo-browser.desktop"
DESK_FILE="$DESKTOP_DIR/HoMo Browser.desktop"
ICON_FILE="$ICON_DIR/homo-browser.png"

mkdir -p "$APP_DIR" "$DESKTOP_DIR" "$ICON_DIR"
chmod +x "$ROOT/launch_homo_browser.sh"

sed "s|@PROJECT_DIR@|$ROOT|g" "$TEMPLATE" > "$APP_FILE"
chmod 755 "$APP_FILE"

install -m 644 "$ROOT/web/homo-mark.png" "$ICON_FILE"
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
printf 'Installed icon:              %s\n' "$ICON_FILE"
