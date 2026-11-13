#!/usr/bin/env bash
set -euo pipefail
umask 022

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this rollback as root (use the admin approval prompt)." >&2
  exit 1
fi

BK="${1:-$(cat /var/backups/homo-os/auth-logo/LATEST 2>/dev/null || true)}"
if [ -z "$BK" ] || [ ! -d "$BK" ]; then
  echo "No authentication-logo backup found." >&2
  exit 1
fi

if [ -f "$BK/debian-logo.png" ]; then
  install -m 644 "$BK/debian-logo.png" /usr/share/pixmaps/debian-logo.png
fi

if [ -s "$BK/vendor-logos.link" ]; then
  update-alternatives --set vendor-logos "$(cat "$BK/vendor-logos.link")"
else
  update-alternatives --auto vendor-logos || true
fi
update-alternatives --remove \
  vendor-logos /usr/local/share/homo-os/vendor-logos || true

printf '\nHoMo OS authentication-logo rollback complete.\n'
