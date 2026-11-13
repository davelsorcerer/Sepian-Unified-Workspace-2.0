#!/usr/bin/env bash
# Install the per-user login autostart that plays Adam's welcome clip.
# User-level only: no root or system files are changed.
set -eu

ROOT="$(cd "$(dirname "$0")" && pwd)"
AUTOSTART_DIR="$HOME/.config/autostart"
TEMPLATE="$ROOT/desktop/homo-welcome.desktop.in"
APP_FILE="$AUTOSTART_DIR/homo-welcome.desktop"
MP3="$ROOT/web/audio/welcome-homo-os.mp3"
WAV="$ROOT/web/audio/welcome-homo-os.wav"

if [ ! -s "$MP3" ] && [ ! -s "$WAV" ]; then
  printf 'Welcome audio is missing: %s\n' "$MP3" >&2
  exit 1
fi

mkdir -p "$AUTOSTART_DIR"
chmod +x "$ROOT/welcome_homo.sh"

sed "s|@PROJECT_DIR@|$ROOT|g" "$TEMPLATE" > "$APP_FILE"
chmod 644 "$APP_FILE"

printf 'Installed login welcome autostart: %s\n' "$APP_FILE"
printf 'Audio: %s\n' "$MP3"
