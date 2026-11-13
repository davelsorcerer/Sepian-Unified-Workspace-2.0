#!/usr/bin/env bash
set -euo pipefail
umask 022

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this installer as root (use the admin approval prompt)." >&2
  exit 1
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STAMP="$(date +%Y%m%d-%H%M%S)"
BK="/var/backups/homo-os/auth-logo/$STAMP"

install -d -m 700 "$BK"
cp -a /usr/share/pixmaps/debian-logo.png "$BK/debian-logo.png"
if [ -L /etc/alternatives/vendor-logos ]; then
  readlink /etc/alternatives/vendor-logos > "$BK/vendor-logos.link"
fi

install -d -m 755 /usr/local/share/homo-os/vendor-logos
install -m 644 "$HERE/vendor/"* /usr/local/share/homo-os/vendor-logos/
install -m 644 "$HERE/debian-logo.png" /usr/share/pixmaps/debian-logo.png

if update-alternatives --list vendor-logos >/dev/null 2>&1; then
  :
fi
update-alternatives --install \
  /usr/share/images/vendor-logos vendor-logos \
  /usr/local/share/homo-os/vendor-logos 100 \
  --slave /usr/share/icons/vendor/64x64/emblems/emblem-vendor.png \
    emblem-vendor-64 /usr/local/share/homo-os/vendor-logos/emblem-vendor-64.png \
  --slave /usr/share/icons/vendor/128x128/emblems/emblem-vendor.png \
    emblem-vendor-128 /usr/local/share/homo-os/vendor-logos/emblem-vendor-128.png \
  --slave /usr/share/icons/vendor/256x256/emblems/emblem-vendor.png \
    emblem-vendor-256 /usr/local/share/homo-os/vendor-logos/emblem-vendor-256.png \
  --slave /usr/share/icons/vendor/scalable/emblems/emblem-vendor.svg \
    emblem-vendor-scalable /usr/local/share/homo-os/vendor-logos/emblem-vendor.svg \
  --slave /usr/share/icons/vendor/64x64/emblems/emblem-vendor-symbolic.png \
    emblem-vendor-symbolic-64 /usr/local/share/homo-os/vendor-logos/emblem-vendor-symbolic-64.png \
  --slave /usr/share/icons/vendor/128x128/emblems/emblem-vendor-symbolic.png \
    emblem-vendor-symbolic-128 /usr/local/share/homo-os/vendor-logos/emblem-vendor-symbolic-128.png \
  --slave /usr/share/icons/vendor/256x256/emblems/emblem-vendor-symbolic.png \
    emblem-vendor-symbolic-256 /usr/local/share/homo-os/vendor-logos/emblem-vendor-symbolic-256.png \
  --slave /usr/share/icons/vendor/scalable/emblems/emblem-vendor-symbolic.svg \
    emblem-vendor-symbolic-scalable /usr/local/share/homo-os/vendor-logos/emblem-vendor-symbolic.svg \
  --slave /usr/share/icons/vendor/64x64/emblems/emblem-vendor-white.png \
    emblem-vendor-white-64 /usr/local/share/homo-os/vendor-logos/emblem-vendor-white-64.png \
  --slave /usr/share/icons/vendor/128x128/emblems/emblem-vendor-white.png \
    emblem-vendor-white-128 /usr/local/share/homo-os/vendor-logos/emblem-vendor-white-128.png \
  --slave /usr/share/icons/vendor/256x256/emblems/emblem-vendor-white.png \
    emblem-vendor-white-256 /usr/local/share/homo-os/vendor-logos/emblem-vendor-white-256.png \
  --slave /usr/share/icons/vendor/scalable/emblems/emblem-vendor-white.svg \
    emblem-vendor-white-scalable /usr/local/share/homo-os/vendor-logos/emblem-vendor-white.svg
update-alternatives --set vendor-logos /usr/local/share/homo-os/vendor-logos

printf '%s\n' "$BK" > /var/backups/homo-os/auth-logo/LATEST

cmp -s "$HERE/debian-logo.png" /usr/share/pixmaps/debian-logo.png
readlink -f /usr/share/images/vendor-logos | grep -q '^/usr/local/share/homo-os/vendor-logos$'
test -s /usr/local/share/homo-os/vendor-logos/logo-64.png
test -s /usr/local/share/homo-os/vendor-logos/logo-text-version-64.png

printf '\nHoMo OS authentication logo installed.\n'
printf 'Backup: %s\n' "$BK"
printf 'No restart is needed; the next sudo/polkit prompt should use the new mark.\n'
printf 'Rollback: %s\n' "$HERE/rollback-auth-logo.sh"
