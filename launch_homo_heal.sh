#!/usr/bin/env bash
# Launch HoMo Heal - Image Editor as a standalone desktop window.
#
# Unlike the other HoMo apps this one needs no web server and no tunnel: it
# is a local Tk/Pillow editor, so it opens directly with the project venv.
# Any argument is passed through, so `./launch_homo_heal.sh base.png over.png`
# opens a pair straight away.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"
mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/homo_heal.log"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

show_error() {
  log "ERROR: $1"
  if [ -n "${DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
    zenity --error --title="HoMo Heal" --text="$1" --width=560 \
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
  show_error "No python3 found, so HoMo Heal cannot start."
  exit 1
fi

if ! "$PY" -c "import PIL, tkinter" >/dev/null 2>&1; then
  show_error "HoMo Heal needs Pillow and tkinter.
Install them for: $PY"
  exit 1
fi

log "starting ($PY) $*"
exec "$PY" "$ROOT/homo_heal.py" "$@"
