#!/usr/bin/env bash
# homo_session.sh - the HoMo session itself, the thing a display manager starts
# instead of GNOME.
#
# It sets up the session environment, starts the pieces a desktop needs and
# hands the screen to start_homo_x11.sh (window manager, panel, Sepian
# Manager). When the manager closes, the daemons are stopped with it.
#
#   ./homo_session.sh                 # used by /usr/local/bin/homo-session
#   ./homo_session.sh --nested        # try it inside a window (Xephyr)
#   ./homo_session.sh --dry-run       # print what would start, start nothing
#
# D-Bus: under GDM the session bus already exists. Started from a plain tty it
# does not, so the script re-runs itself inside dbus-run-session.
set -u

SELF="$(readlink -f "${BASH_SOURCE[0]}")"
ROOT="$(cd "$(dirname "$SELF")" && pwd)"
VENV_PY="$ROOT/venv/bin/python"
[ -x "$VENV_PY" ] || VENV_PY="$(command -v python3 || true)"
SYSTEM_PY="/usr/bin/python3"
[ -x "$SYSTEM_PY" ] || SYSTEM_PY="${VENV_PY:-python3}"
LOG="$ROOT/logs/homo_session.log"
mkdir -p "$ROOT/logs"

DRY_RUN=0
PASSTHRU=()
for argument in "$@"; do
  case "$argument" in
    --dry-run) DRY_RUN=1 ;;
    *) PASSTHRU+=("$argument") ;;
  esac
done

export XDG_CURRENT_DESKTOP=HoMo
export XDG_SESSION_DESKTOP=homo
export XDG_SESSION_TYPE=x11
export DESKTOP_SESSION=homo

if [ -z "${VENV_PY:-}" ]; then
  echo "No python3 found for the HoMo session." >&2
  exit 1
fi

if [ "$DRY_RUN" = 1 ]; then
  cat <<EOF
HoMo session plan
  identity       XDG_CURRENT_DESKTOP=$XDG_CURRENT_DESKTOP  DESKTOP_SESSION=$DESKTOP_SESSION
  window manager $VENV_PY homo_wm.py --desktops 4
  panel          $VENV_PY homo_panel.py
  shell          $ROOT/start_homo_x11.sh ${PASSTHRU[*]+${PASSTHRU[*]}}
  notifications  $SYSTEM_PY homo_notify.py
  polkit agent   $SYSTEM_PY homo_polkit_agent.py
  session daemon $VENV_PY homo_session.py   (idle lock, media keys, autostart)
  autostart dir  ${XDG_CONFIG_HOME:-$HOME/.config}/autostart
  log            $LOG
EOF
  exit 0
fi

# A session bus is not optional: notifications, polkit and the keyring live on
# it. Under a display manager it is exported already; from a tty it is not.
if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ] && command -v dbus-run-session >/dev/null 2>&1; then
  exec dbus-run-session -- bash "$SELF" "$@"
fi

PIDS=()
start_daemon() {
  "$@" >>"$LOG" 2>&1 &
  PIDS+=("$!")
}
cleanup() {
  for pid in ${PIDS[@]+"${PIDS[@]}"}; do
    kill "$pid" 2>/dev/null
  done
  wait 2>/dev/null
}
trap cleanup EXIT
trap 'exit 0' INT TERM

if command -v gnome-keyring-daemon >/dev/null 2>&1; then
  # The secret service GNOME apps (browsers, mail) expect to find.
  eval "$(gnome-keyring-daemon --start --components=secrets 2>/dev/null)" || true
fi

# start_homo_x11.sh starts the display-dependent daemons (notifications, the
# polkit prompt, idle lock and media keys) once it knows the session display.
export HOMO_SESSION_DAEMONS=1
sleep 0.1
"$ROOT/start_homo_x11.sh" ${PASSTHRU[@]+"${PASSTHRU[@]}"}
status=$?
cleanup
exit "$status"
