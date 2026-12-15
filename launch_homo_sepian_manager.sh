#!/usr/bin/env bash
# Launch HoMo Sepian Manager - the small desktop that shows Sepian, its
# plugins, a shell, and the display/network/service controls.
#
# It is a local Tk window like HoMo Heal, so it needs no server and no
# tunnel: it talks to Sepian on 127.0.0.1:8765 when Sepian is running, and
# simply reports "Stopped" when it is not.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"
mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/homo_sepian_manager.log"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

show_error() {
  log "ERROR: $1"
  if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
    zenity --error --title="HoMo Sepian Manager" --text "$1" --width=560 \
      >/dev/null 2>&1 || true
  else
    printf '%s\n' "$1" >&2
  fi
}

PY="$ROOT/venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="$(command -v python3 || true)"
fi
if [ -z "${PY:-}" ]; then
  show_error "No python3 found, so HoMo Sepian Manager cannot start."
  exit 1
fi
if ! "$PY" -c "import tkinter" >/dev/null 2>&1; then
  show_error "HoMo Sepian Manager needs tkinter.
Install it for: $PY"
  exit 1
fi

# One window at a time, like the other HoMo plugins.
exec 9>"$ROOT/logs/homo_sepian_manager.lock"
if ! command -v flock >/dev/null 2>&1 || ! flock -n 9; then
  if command -v wmctrl >/dev/null 2>&1; then
    wmctrl -a "HoMo Sepian Manager" >/dev/null 2>&1 && exit 0
  fi
fi

log "starting ($PY)"
exec "$PY" "$ROOT/homo_sepian_manager.py" "$@"
