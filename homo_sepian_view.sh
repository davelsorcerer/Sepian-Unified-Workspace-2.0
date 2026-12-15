#!/usr/bin/env bash
# Show Sepian's own web interface full screen: the desktop's main screen.
#
# F2 (or Escape) gives the screen back to HoMo Sepian Manager and its menus.
#
#   ./homo_sepian_view.sh              # full screen
#   ./homo_sepian_view.sh --windowed   # in a normal window
#
# Sepian's view needs GTK3 + WebKitGTK, which live in the system python rather
# than the project venv, so this runs /usr/bin/python3 on purpose.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"
mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/homo_sepian_view.log"

PY=""
for candidate in /usr/bin/python3 python3; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c "import gi; gi.require_version('WebKit2','4.1'); from gi.repository import WebKit2" >/dev/null 2>&1; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  printf '%s\n' "WebKitGTK is missing: install gir1.2-webkit2-4.1 (and gtk3)." >> "$LOG"
  printf '%s\n' "WebKitGTK is missing: install gir1.2-webkit2-4.1 (and gtk3)." >&2
  exit 1
fi

# One Sepian screen at a time.
exec 9>"$ROOT/logs/homo_sepian_view.lock"
if command -v flock >/dev/null 2>&1 && ! flock -n 9; then
  printf '%s\n' "$(date '+%F %T') another Sepian view is already open" >> "$LOG"
  exit 0
fi

# The radeon driver on this laptop wedges when WebKit passes frames through
# DMA-BUF: a full-screen view froze the whole desktop seconds after login.
# WebKit's fallback path costs a copy per frame and keeps the screen alive.
export WEBKIT_DISABLE_DMABUF_RENDERER=1

exec "$PY" "$ROOT/homo_sepian_view.py" "$@" 9>&-
