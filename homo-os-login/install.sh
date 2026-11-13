#!/usr/bin/env bash
set -euo pipefail
umask 022

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this installer as root (use the admin approval prompt)." >&2
  exit 1
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ASSETS="$HERE/assets"
THEME_DEST=/usr/share/gnome-shell/gnome-shell-theme.gresource
THEME_ORIGINAL=/var/backups/homo-os/gnome-shell-theme.original.gresource
STAMP="$(date +%Y%m%d-%H%M%S)"
BK="/var/backups/homo-os/$STAMP"

install -d -m 700 /var/backups/homo-os
install -d -m 700 "$BK"

backup_path() {
  local src="$1" name="$2"
  if [ -e "$src" ] || [ -L "$src" ]; then
    cp -a "$src" "$BK/$name"
    printf '  backup %s\n' "$src"
  fi
}

printf '%s\n' 'Backing up current files…'
backup_path /etc/gdm3/greeter.dconf-defaults greeter.dconf-defaults
backup_path "$THEME_DEST" gnome-shell-theme.gresource
backup_path /etc/issue issue
backup_path /etc/issue.net issue.net
backup_path /var/lib/gdm3/.config/monitors.xml monitors.xml

# /etc/os-release is normally a symlink into /usr/lib.  Preserve both the
# target content and the link destination so rollback can restore the symlink
# exactly rather than accidentally overwriting a package file.
if [ -L /etc/os-release ]; then
  readlink /etc/os-release > "$BK/os-release.link"
  cp -L /etc/os-release "$BK/os-release"
  printf '  backup /etc/os-release (symlink -> %s)\n' "$(cat "$BK/os-release.link")"
elif [ -e /etc/os-release ]; then
  cp -a /etc/os-release "$BK/os-release"
  printf '  backup /etc/os-release\n'
fi

# Keep a pristine copy of the package-provided theme. Re-running the installer
# must not append the HoMo CSS to an already-branded resource repeatedly.
if [ ! -f "$THEME_ORIGINAL" ]; then
  install -m 644 "$THEME_DEST" "$THEME_ORIGINAL"
fi
if gresource list "$THEME_DEST" | grep -q '^/org/gnome/shell/theme/homo-login-background.png$'; then
  THEME_SRC="$THEME_ORIGINAL"
else
  THEME_SRC="$THEME_DEST"
fi

printf '%s\n' 'Installing HoMo OS artwork…'
install -d -m 755 /usr/local/share/homo-os
install -m 644 "$ASSETS/homo-logo.png" /usr/local/share/homo-os/homo-logo.png
install -m 644 "$ASSETS/homo-login-background.png" /usr/local/share/homo-os/homo-login-background.png

printf '%s\n' 'Installing GDM greeter settings…'
install -m 644 "$HERE/gdm/greeter.dconf-defaults" /etc/gdm3/greeter.dconf-defaults

printf '%s\n' 'Building the branded GDM Shell theme…'
"$HERE/build-theme.sh" "$THEME_SRC" "$BK/gnome-shell-theme.new.gresource"
install -m 644 "$BK/gnome-shell-theme.new.gresource" "$THEME_DEST"

printf '%s\n' 'Installing GDM portrait monitor configuration…'
install -d -m 700 -o Debian-gdm -g Debian-gdm /var/lib/gdm3/.config
install -m 600 -o Debian-gdm -g Debian-gdm \
  "$HERE/gdm/monitors.xml" /var/lib/gdm3/.config/monitors.xml

printf '%s\n' 'Installing HoMo OS release identity…'
rm -f /etc/os-release
install -m 644 "$HERE/branding/os-release" /etc/os-release
install -m 644 "$HERE/branding/issue" /etc/issue
install -m 644 "$HERE/branding/issue.net" /etc/issue.net

printf '%s\n' 'Compiling the GDM dconf database…'
/usr/share/gdm/generate-config

printf '%s\n' "$BK" > /var/backups/homo-os/LATEST

# Fail loudly if any essential installed artifact is missing.
test -s /usr/local/share/homo-os/homo-logo.png
test -s /usr/local/share/homo-os/homo-login-background.png
test -s "$THEME_DEST"
gresource list "$THEME_DEST" | grep -q '^/org/gnome/shell/theme/homo-login-background.png$'
grep -q '^PRETTY_NAME="HoMo OS' /etc/os-release

printf '\nHoMo OS greeter installed.\n'
printf 'Backup: %s\n' "$BK"
printf 'Nothing has restarted. To apply the login screen, reboot or run:\n'
printf '  systemctl restart gdm    # this logs out the current session\n'
printf 'Rollback: %s\n' "$HERE/rollback.sh"
