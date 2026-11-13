#!/usr/bin/env bash
set -euo pipefail
umask 022

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this rollback as root (use the admin approval prompt)." >&2
  exit 1
fi

BK="${1:-$(cat /var/backups/homo-os/LATEST 2>/dev/null || true)}"
if [ -z "$BK" ] || [ ! -d "$BK" ]; then
  echo "No HoMo OS backup found. Pass the backup directory explicitly." >&2
  exit 1
fi
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

printf 'Restoring from %s\n' "$BK"

if [ -f "$BK/greeter.dconf-defaults" ]; then
  install -m 644 "$BK/greeter.dconf-defaults" /etc/gdm3/greeter.dconf-defaults
fi
if [ -f "$BK/gnome-shell-theme.gresource" ]; then
  install -m 644 "$BK/gnome-shell-theme.gresource" \
    /usr/share/gnome-shell/gnome-shell-theme.gresource
fi
if [ -f "$BK/issue" ]; then
  install -m 644 "$BK/issue" /etc/issue
fi
if [ -f "$BK/issue.net" ]; then
  install -m 644 "$BK/issue.net" /etc/issue.net
fi

if [ -s "$BK/os-release.link" ]; then
  rm -f /etc/os-release
  ln -s "$(cat "$BK/os-release.link")" /etc/os-release
elif [ -f "$BK/os-release" ]; then
  install -m 644 "$BK/os-release" /etc/os-release
fi

if [ -f "$BK/monitors.xml" ]; then
  install -d -m 700 -o Debian-gdm -g Debian-gdm /var/lib/gdm3/.config
  install -m 600 -o Debian-gdm -g Debian-gdm \
    "$BK/monitors.xml" /var/lib/gdm3/.config/monitors.xml
else
  rm -f /var/lib/gdm3/.config/monitors.xml
fi

/usr/share/gdm/generate-config

printf '\nRollback complete. Reboot or run:\n'
printf '  systemctl restart gdm    # this logs out the current session\n'
