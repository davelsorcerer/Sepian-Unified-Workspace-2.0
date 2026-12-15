#!/usr/bin/env bash
# start_homo_wayland.sh - the HoMo 4 Sepian desktop inside labwc.
#
# labwc owns the screen: windows, focus, decorations, shortcuts. This script
# adds the Sepian session on top of it: a fresh Sepian web server and
# Cloudflare tunnel, then Sepian's own web UI full screen in a WebKit window.
#
# The Tk desktop app (sepianai.py) is deliberately NOT started, and neither
# is the Tk HoMo Sepian Manager: the web UI is the desktop here. homo_wm.py
# must not run under labwc either - two window managers would fight over
# every frame; labwc is already the compositor.
#
# Fallback: a dead view must not take the session with it. When the view
# exits with an error - or dies within a few seconds of starting - labwc
# stays up and homo4sepian_fallback.py appears with Relaunch / Terminal /
# Exit, plus the session shortcuts (see homo4sepian-labwc/rc.xml):
#
#   Super+Return       a terminal
#   Super+Shift+R, F5  relaunch the view
#   Super+Shift+Q      end the session
#
# A clean exit (F2 or Escape in the view) after it has been up a moment does
# end the session, because that is the user asking to leave.
#
# The script is labwc's --session command: returning from it exits labwc.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"
PY="$ROOT/venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || true)"
SYSTEM_PY="/usr/bin/python3"
[ -x "$SYSTEM_PY" ] || SYSTEM_PY="${PY:-python3}"
mkdir -p "$ROOT/logs"
LOG="$ROOT/logs/homo4sepian.log"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

if [ -z "${PY:-}" ]; then
  log "no python3 found; the Sepian desktop cannot start"
  exit 1
fi

STATE="${XDG_RUNTIME_DIR:-/tmp}/homo4sepian"
mkdir -p "$STATE" || STATE="/tmp/homo4sepian-$$"
EXIT_FLAG="$STATE/exit"
RELAUNCH_FLAG="$STATE/relaunch"
mkdir -p "$STATE"
rm -f "$EXIT_FLAG" "$RELAUNCH_FLAG"

log "compositor up: WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-?} DISPLAY=${DISPLAY:-none}"

# labwc does not read GNOME's monitors.xml, so put the TV in portrait and the
# laptop beside it before any window opens; otherwise the desktop comes up
# landscape and spans both screens the wrong way.
"$ROOT/homo4sepian_outputs.sh" >>"$LOG" 2>&1

PANEL_PID=""
VIEW_PID=""
WEB_LAUNCHER_PID=""
DAEMON_PIDS=()
start_daemon() {
  "$@" >>"$LOG" 2>&1 &
  DAEMON_PIDS+=("$!")
}
# kill -0 succeeds for a zombie, and a killed child stays one until it is
# reaped by wait; the process state is what actually says "gone". Without
# this the supervisor sat in the poll loop forever on a crashed view.
view_alive() {
  local state
  state="$(ps -o stat= -p "$1" 2>/dev/null)"
  [ -n "$state" ] || return 1
  case "$state" in *Z*) return 1 ;; esac
  return 0
}

# gnome-keyring-daemon is started before labwc and, like the web server,
# outlives the compositor unless it is stopped. Kill only daemons in this
# login's cgroup, so a concurrent session's keyring is left alone.
stop_session_keyring() {
  local scope pid
  scope="$(sed -n 's/.*\(session-[0-9][0-9]*\.scope\).*/\1/p' "/proc/$$/cgroup" 2>/dev/null | head -n 1)"
  [ -n "$scope" ] || return 0
  for pid in $(pgrep -f '[/]usr/bin/gnome-keyring-daemon' 2>/dev/null || true); do
    grep -qF "$scope" "/proc/$pid/cgroup" 2>/dev/null && kill "$pid" 2>/dev/null
  done
  return 0
}

cleanup() {
  [ -n "$VIEW_PID" ] && kill "$VIEW_PID" 2>/dev/null
  [ -n "$PANEL_PID" ] && kill "$PANEL_PID" 2>/dev/null
  for pid in ${DAEMON_PIDS[@]+"${DAEMON_PIDS[@]}"}; do
    kill "$pid" 2>/dev/null
  done
  # The web server and Cloudflare tunnel are started in their own session so
  # a slow tunnel never delays the desktop. Left behind, they keep this login
  # session open after labwc exits and GDM then will not start another one on
  # the seat, so they are stopped with the session that started them.
  if [ -n "$WEB_LAUNCHER_PID" ]; then
    if kill -0 "$WEB_LAUNCHER_PID" 2>/dev/null; then
      kill -- "-$WEB_LAUNCHER_PID" 2>/dev/null || true
    fi
    "$ROOT/run_sepian.sh" stop >>"$LOG" 2>&1 || true
  fi
  stop_session_keyring
  rm -f "$EXIT_FLAG" "$RELAUNCH_FLAG"
  return 0
}
trap cleanup EXIT INT TERM

# Notifications and the polkit prompt are GTK3, so they are Wayland-native.
if [ "${HOMO4SEPIAN_DAEMONS:-1}" = 1 ]; then
  start_daemon "$SYSTEM_PY" "$ROOT/homo_notify.py"
  start_daemon "$SYSTEM_PY" "$ROOT/homo_polkit_agent.py"
  log "notification and polkit daemons started"
fi

if [ "${HOMO4SEPIAN_PANEL:-0}" = 1 ]; then
  "$PY" "$ROOT/homo_panel.py" >>"$LOG" 2>&1 &
  PANEL_PID=$!
  log "panel started (pid $PANEL_PID) - X11 EWMH only, expect no strut"
fi

# A short chime when the session appears, so a silent desktop is obvious.
for player in pw-play paplay; do
  if command -v "$player" >/dev/null 2>&1 && [ -r "$ROOT/web/audio/welcome-homo-os.mp3" ]; then
    "$player" "$ROOT/web/audio/welcome-homo-os.mp3" >/dev/null 2>&1 &
    break
  fi
done

# Every login is a new Sepian session: stop the previous web server and
# quick tunnel, start a new pair, then save and email the new tokenised
# link. It runs in the background; the view retries until the server
# answers, so a slow tunnel never holds up the desktop.
log "starting a fresh Sepian web session and Cloudflare tunnel"
setsid "$ROOT/homo4sepian_web.sh" >>"$LOG" 2>&1 < /dev/null &
WEB_LAUNCHER_PID=$!

while :; do
  if [ -e "$EXIT_FLAG" ]; then
    log "exit requested; ending the session"
    break
  fi

  log "starting Sepian's web UI full screen from the local server"
  "$ROOT/homo_sepian_view.sh" --local >>"$LOG" 2>&1 &
  VIEW_PID=$!
  started=$(date +%s)
  relaunching=0

  # Poll rather than wait, so a shortcut is honoured while the view is up.
  while view_alive "$VIEW_PID"; do
    if [ -e "$EXIT_FLAG" ]; then
      log "exit requested; closing the view"
      kill "$VIEW_PID" 2>/dev/null
      break
    fi
    if [ -e "$RELAUNCH_FLAG" ]; then
      log "relaunch requested; restarting the view"
      rm -f "$RELAUNCH_FLAG"
      relaunching=1
      kill "$VIEW_PID" 2>/dev/null
      break
    fi
    sleep 0.5
  done

  wait "$VIEW_PID" 2>/dev/null
  view_status=$?
  elapsed=$(( $(date +%s) - started ))

  if [ -e "$EXIT_FLAG" ]; then
    log "exit requested; ending the session"
    break
  fi
  if [ "$relaunching" = 1 ] || [ -e "$RELAUNCH_FLAG" ]; then
    rm -f "$RELAUNCH_FLAG"
    continue
  fi
  if [ "$view_status" -eq 0 ] && [ "$elapsed" -ge 3 ]; then
    log "Sepian view closed after ${elapsed}s; ending the session"
    break
  fi

  # The view died or never came up. Keep the compositor and offer a way back.
  reason="Sepian's view exited with status $view_status after ${elapsed}s"
  log "$reason; keeping labwc up and showing the fallback"
  "$SYSTEM_PY" "$ROOT/homo4sepian_fallback.py" --reason "$reason" \
    >>"$LOG" 2>&1
  fallback_status=$?

  if [ -e "$EXIT_FLAG" ]; then
    log "exit requested from the fallback"
    break
  fi
  if [ -e "$RELAUNCH_FLAG" ]; then
    rm -f "$RELAUNCH_FLAG"
    log "relaunch requested from the fallback"
    continue
  fi
  case "$fallback_status" in
    0) log "fallback asked for a relaunch" ; continue ;;
    *) log "fallback ended the session ($fallback_status)" ; break ;;
  esac
done

cleanup
trap - EXIT INT TERM
log "session ended"
exit 0
