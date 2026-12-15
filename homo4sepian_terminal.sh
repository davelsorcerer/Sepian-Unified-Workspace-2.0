#!/usr/bin/env bash
# homo4sepian_terminal.sh - open a terminal on the HoMo 4 Sepian desktop.
#
# Used by the Super+Return shortcut and by the fallback panel's Terminal
# button, so both pick the same emulator.
set -u

for term in foot kgx gnome-terminal kitty alacritty xfce4-terminal xterm; do
  if command -v "$term" >/dev/null 2>&1; then
    exec "$term"
  fi
done

echo "No terminal emulator found (install xterm or gnome-terminal)." >&2
exit 1
