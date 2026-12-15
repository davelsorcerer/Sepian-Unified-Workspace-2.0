#!/usr/bin/env bash
# homo4sepian_session.sh - HoMo 4 Sepian, the Wayland session.
#
# The display manager starts this instead of GNOME. It sets the session
# identity, makes sure a session bus and a keyring exist, then hands the
# screen to labwc with start_homo_wayland.sh as its session command. labwc
# exits when that script returns, so closing the manager ends the session
# and gives the login screen back.
#
#   ./homo4sepian_session.sh            # what homo4sepian.desktop runs
#   ./homo4sepian_session.sh --dry-run  # print the plan, start nothing
#
# The X11 session (homo_session.sh -> start_homo_x11.sh) is untouched and
# still available at the login screen; the choice is per login.
set -u

SELF="$(readlink -f "${BASH_SOURCE[0]}")"
ROOT="$(cd "$(dirname "$SELF")" && pwd)"
LOG="$ROOT/logs/homo4sepian.log"
mkdir -p "$ROOT/logs"

DRY_RUN=0
for argument in "$@"; do
  case "$argument" in
    --dry-run) DRY_RUN=1 ;;
    -h|--help)
      sed -n '2,13p' "$0"
      exit 0
      ;;
  esac
done

export XDG_CURRENT_DESKTOP=HoMo4Sepian
export XDG_SESSION_DESKTOP=homo4sepian
export XDG_SESSION_TYPE=wayland
export DESKTOP_SESSION=homo4sepian

if ! command -v labwc >/dev/null 2>&1; then
  echo "labwc is not installed; HoMo 4 Sepian needs it as the compositor." >&2
  echo "Install it with: sudo apt-get install labwc" >&2
  exit 1
fi

if [ "$DRY_RUN" = 1 ]; then
  cat <<EOF
HoMo 4 Sepian session plan
  identity       XDG_CURRENT_DESKTOP=$XDG_CURRENT_DESKTOP
  compositor     labwc -C "$ROOT/homo4sepian-labwc" -S "$ROOT/start_homo_wayland.sh"
  desktop        $ROOT/start_homo_wayland.sh
  log            $LOG
EOF
  exit 0
fi

# A session bus is not optional: notifications, polkit and the keyring live
# on it. Under a display manager it is exported already; from a tty it is not.
if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ] && command -v dbus-run-session >/dev/null 2>&1; then
  exec dbus-run-session -- bash "$SELF" "$@"
fi

if command -v gnome-keyring-daemon >/dev/null 2>&1; then
  # The secret service browsers and mail clients expect to find.
  eval "$(gnome-keyring-daemon --start --components=secrets 2>/dev/null)" || true
fi

printf '%s starting labwc for HoMo 4 Sepian\n' "$(date '+%F %T')" >> "$LOG"
# The session's own rc.xml holds the relaunch/terminal/exit shortcuts, so
# the HoMo session does not inherit whatever ~/.config/labwc holds.
exec labwc -C "$ROOT/homo4sepian-labwc" -S "$ROOT/start_homo_wayland.sh" \
  >> "$LOG" 2>&1
