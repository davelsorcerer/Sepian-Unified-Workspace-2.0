#!/usr/bin/env bash
# homo4sepian_ctl.sh - talk to the running HoMo 4 Sepian session.
#
# The session script watches two files in $XDG_RUNTIME_DIR/homo4sepian; this
# is what the labwc shortcuts call, so a key works whether Sepian's view or
# the fallback panel has the keyboard.
#
#   homo4sepian_ctl.sh relaunch   # restart Sepian's view
#   homo4sepian_ctl.sh exit       # end the session (back to the login screen)
set -u

STATE="${XDG_RUNTIME_DIR:-/tmp}/homo4sepian"
mkdir -p "$STATE" || exit 1

case "${1:-}" in
  relaunch)
    : >"$STATE/relaunch"
    # Closing the fallback panel lets the session script see the request at
    # once; it relaunches the view on the next loop.
    pkill -f homo4sepian_fallback.py 2>/dev/null
    ;;
  exit)
    : >"$STATE/exit"
    pkill -f homo4sepian_fallback.py 2>/dev/null
    pkill -f homo_sepian_view.py 2>/dev/null
    ;;
  *)
    echo "usage: $(basename "$0") relaunch|exit" >&2
    exit 2
    ;;
esac
