#!/usr/bin/env bash
# Start the HoMo X11 session.
#
#   ./start_homo_x11.sh                 # window manager + Sepian Manager
#   ./start_homo_x11.sh --greeter       # ask for the password first
#   ./start_homo_x11.sh --nested        # try it in a window, replacing nothing
#   ./start_homo_x11.sh --nested --greeter
#
# The session is the window manager, the panel along the bottom (open windows,
# desktops, clock, the HoMo menu) and HoMo Sepian Manager full screen behind it
# with the system menus. Only HoMo plugins launch from it. Closing the manager
# (F2) ends the session, and the window manager and panel are stopped with it.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"
PY="$ROOT/venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || true)"
SYSTEM_PY="/usr/bin/python3"
[ -x "$SYSTEM_PY" ] || SYSTEM_PY="$PY"
mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/homo_session.log"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

NESTED=0
GREETER=0
for argument in "$@"; do
  case "$argument" in
    --nested) NESTED=1 ;;
    --greeter) GREETER=1 ;;
    -h|--help)
      sed -n '2,11p' "$0"
      exit 0
      ;;
  esac
done

if [ -z "${PY:-}" ]; then
  echo "No python3 found." >&2
  exit 1
fi

XEPHYR_PID=""
cleanup() {
  [ -n "$XEPHYR_PID" ] && kill "$XEPHYR_PID" 2>/dev/null
  return 0
}
trap cleanup EXIT

if [ "$NESTED" = 1 ]; then
  if ! command -v Xephyr >/dev/null 2>&1; then
    echo "Xephyr is needed for --nested (install xserver-xephyr)." >&2
    exit 1
  fi
  DISPLAY_NUMBER=""
  for number in 2 4 6 8 10; do
    if [ ! -e "/tmp/.X11-unix/X$number" ]; then
      DISPLAY_NUMBER=":$number"
      break
    fi
  done
  if [ -z "$DISPLAY_NUMBER" ]; then
    echo "No free display number for the nested server." >&2
    exit 1
  fi
  Xephyr "$DISPLAY_NUMBER" -screen 1280x800 -ac -br -noreset \
    >"$ROOT/logs/xephyr.log" 2>&1 &
  XEPHYR_PID=$!
  sleep 2
  export DISPLAY="$DISPLAY_NUMBER"
  log "nested session on $DISPLAY_NUMBER (Xephyr pid $XEPHYR_PID)"
fi

if [ -z "${DISPLAY:-}" ]; then
  echo "No X display. Run this from an X session, or pass --nested." >&2
  exit 1
fi

if [ "$GREETER" = 1 ]; then
  log "showing the login greeter on $DISPLAY"
  "$PY" "$ROOT/homo_greeter.py"
  status=$?
  if [ "$status" -ne 0 ]; then
    log "greeter exited $status; no session started"
    exit "$status"
  fi
  log "greeter accepted the password"
fi

log "starting HoMo Window Manager on $DISPLAY"
"$PY" "$ROOT/homo_wm.py" --desktops 4 >>"$LOG" 2>&1 &
WM_PID=$!
sleep 1.5

# The panel is part of the desktop, not of an app: it owns the bottom of the
# screen, lists every window and switches desktops.
log "starting the HoMo panel"
"$PY" "$ROOT/homo_panel.py" >>"$LOG" 2>&1 &
PANEL_PID=$!
sleep 1

# The session daemons run on *this* display: notifications, the polkit prompt,
# and idle lock / media keys. Starting them here (rather than in
# homo_session.sh) means a --nested session grabs its own keys instead of the
# outer desktop's.
DAEMON_PIDS=()
start_daemon() {
  "$@" >>"$LOG" 2>&1 &
  DAEMON_PIDS+=("$!")
}
if [ "${HOMO_SESSION_DAEMONS:-0}" = 1 ]; then
  start_daemon "$SYSTEM_PY" "$ROOT/homo_notify.py"
  start_daemon "$SYSTEM_PY" "$ROOT/homo_polkit_agent.py"
  start_daemon "$PY" "$ROOT/homo_session.py"
  log "session daemons started on $DISPLAY"
fi

# A short chime when the session appears, so a silent desktop is obvious.
for player in pw-play paplay; do
  if command -v "$player" >/dev/null 2>&1 && [ -r "$ROOT/web/audio/welcome-homo-os.mp3" ]; then
    "$player" "$ROOT/web/audio/welcome-homo-os.mp3" >/dev/null 2>&1 &
    break
  fi
done

log "starting HoMo Sepian Manager (the desktop)"
"$ROOT/launch_homo_sepian_manager.sh" &
APP_PID=$!

# Sepian itself is the main screen: its own web UI, animated head and all, in
# a full-screen window that F2 gives back to the desktop menus.
web_code="$(curl -sk --max-time 3 -o /dev/null -w '%{http_code}' \
  "http://127.0.0.1:${SEPIAN_WEB_PORT:-8765}/" 2>/dev/null || true)"
case "$web_code" in
  200|401|403) log "Sepian web server already up ($web_code)" ;;
  *)
    log "starting Sepian in the background"
    ( setsid ./run_sepian.sh start >>"$LOG" 2>&1 < /dev/null & )
    ;;
esac
sleep 1
"$ROOT/homo_sepian_view.sh" >>"$LOG" 2>&1 &
VIEW_PID=$!
log "Sepian screen started (pid $VIEW_PID)"

# The manager owns the session: when it closes, so does everything else.
wait "$APP_PID"
manager_status=$?
log "manager closed (status $manager_status); stopping the Sepian screen and the window manager"
kill "$VIEW_PID" 2>/dev/null
for pid in ${DAEMON_PIDS[@]+"${DAEMON_PIDS[@]}"}; do kill "$pid" 2>/dev/null; done
kill "$PANEL_PID" 2>/dev/null
kill "$WM_PID" 2>/dev/null
wait "$WM_PID" 2>/dev/null
log "session ended"
