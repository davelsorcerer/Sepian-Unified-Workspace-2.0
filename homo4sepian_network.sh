#!/usr/bin/env bash
# homo4sepian_network.sh - the network manager for HoMo 4 Sepian.
#
# NetworkManager runs system-wide; this opens the graphical front end so
# Wi-Fi and connections can be managed from the labwc session, which has no
# panel or tray. Super+N calls it (homo4sepian-labwc/rc.xml).
set -u

cd "$(dirname "$0")" || exit 1
LOG="$PWD/logs/homo4sepian.log"
mkdir -p "$PWD/logs"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

if command -v gnome-control-center >/dev/null 2>&1; then
  log "opening the GNOME network panel"
  if gnome-control-center network >>"$LOG" 2>&1; then
    exit 0
  fi
  log "gnome-control-center network failed; trying nm-connection-editor"
fi

if command -v nm-connection-editor >/dev/null 2>&1; then
  log "opening nm-connection-editor"
  if nm-connection-editor >>"$LOG" 2>&1; then
    exit 0
  fi
  log "nm-connection-editor failed; trying nmtui"
fi

if command -v nmtui >/dev/null 2>&1; then
  for term in foot kgx gnome-terminal kitty alacritty xfce4-terminal xterm; do
    if command -v "$term" >/dev/null 2>&1; then
      log "opening nmtui in $term"
      case "$term" in
        gnome-terminal) exec "$term" -- nmtui ;;
        kitty)          exec "$term" nmtui ;;
        *)              exec "$term" -e nmtui ;;
      esac
    fi
  done
fi

log "no network manager UI found; install gnome-control-center or network-manager"
exit 1
