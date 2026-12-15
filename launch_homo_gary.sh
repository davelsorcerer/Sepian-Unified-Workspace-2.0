#!/usr/bin/env bash
# Launch HoMo Gary - Gary the Crystal Grabber as a standalone desktop window.
#
# The game is one self-contained HTML file, so no web server, tunnel or
# Python is needed: it opens directly in a Chromium app window with its own
# profile, kept separate from the other HoMo app windows.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"
GAME="$ROOT/plugins/gary_the_crystal_grabber.html"
LOG="$ROOT/logs/homo_gary_launcher.log"
PROFILE="$HOME/.local/share/homo-gary/profile"
mkdir -p "$ROOT/logs"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

show_error() {
  log "ERROR: $1"
  if [ -n "${DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
    zenity --error --title="HoMo Gary" --text="$1" --width=560 \
      >/dev/null 2>&1 || true
  else
    printf '%s\n' "$1" >&2
  fi
}

if [ ! -f "$GAME" ]; then
  show_error "Gary the Crystal Grabber is missing.

Expected: $GAME"
  exit 1
fi

page="file://$GAME"

# Chromium gives a chrome-less app window; Firefox (the browser this
# machine ships) opens a normal window on the same file.
browser=""
for candidate in chromium google-chrome chromium-browser; do
  if command -v "$candidate" >/dev/null 2>&1; then
    browser="$(command -v "$candidate")"
    break
  fi
done

if [ -n "$browser" ]; then
  mkdir -p "$PROFILE"
  args=(
    "--app=$page"
    "--user-data-dir=$PROFILE"
    "--class=HomoGary"
    "--name=HomoGary"
    "--window-size=1280,820"
    "--no-first-run"
    "--no-default-browser-check"
    "--disable-sync"
    "--password-store=basic"
    "--disable-features=TranslateUI"
    "--autoplay-policy=no-user-gesture-required"
  )
  setsid "$browser" "${args[@]}" >> "$LOG" 2>&1 &
  log "opened Gary the Crystal Grabber in a Chromium app window"
  exit 0
fi

if command -v firefox >/dev/null 2>&1; then
  setsid firefox --new-window "$page" >> "$LOG" 2>&1 &
  log "opened Gary the Crystal Grabber in Firefox"
  exit 0
fi

if command -v xdg-open >/dev/null 2>&1; then
  setsid xdg-open "$page" >/dev/null 2>&1 &
  log "no browser found; opened Gary through xdg-open"
  exit 0
fi

show_error "No browser found, so the HoMo Gary window cannot open."
exit 1
