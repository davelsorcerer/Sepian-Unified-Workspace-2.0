#!/usr/bin/env bash
set -euo pipefail
umask 022

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this repair as root (use the admin approval prompt)." >&2
  exit 1
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
install -d -m 755 /usr/local/share/homo-os/vendor-logos
install -m 644 "$HERE/vendor/"* /usr/local/share/homo-os/vendor-logos/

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

update-alternatives --query vendor-logos | grep -q '^Slaves:'
test -L /usr/share/icons/vendor/64x64/emblems/emblem-vendor.png
printf 'vendor-logos repaired with HoMo emblem slaves.\n'
