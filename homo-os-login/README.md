# HoMo OS login screen

A custom **GDM 3.48 / GNOME Shell 48** greeter for Debian 13 (trixie).

The existing desktop is Debian + GNOME on Xorg, and the portrait rotation lives
in `~davel/.config/monitors.xml`. GDM does **not** read the user's monitor file,
which is why the login screen stayed horizontal. This project gives GDM its own
portrait `monitors.xml` and brands the greeter with the existing HOMO OS neon-red
identity.

## What it installs

- `/usr/local/share/homo-os/homo-logo.png` — neon human mark, raised above the wordmark by transparent bottom spacing
- `/usr/local/share/homo-os/homo-login-background.png` — 1080×1920 portrait greeter background
- `/etc/gdm3/greeter.dconf-defaults` — HoMo banner, logo, and greeter background fallback
- `/usr/share/gnome-shell/gnome-shell-theme.gresource` — Shell theme with the HoMo
  login background and accessible dark form/button overrides
- `/var/lib/gdm3/.config/monitors.xml` — GDM-only portrait rotation of HDMI-0
- `/etc/os-release` — HoMo OS identity while keeping `ID=debian` for apt
- `/etc/issue` and `/etc/issue.net` — HoMo OS console identity

Every system file is backed up under `/var/backups/homo-os/<timestamp>/`.

## Build the artwork

The source image is `source/homooslogo.png`; the generated files are reproducible:

```bash
venv/bin/python ./homo-os-login/generate-assets.py
```

## Install

The installer needs root because it writes GDM and system identity files. It
does **not** restart GDM or log you out.

```bash
sudo ./homo-os-login/install.sh
```

Then reboot, or restart GDM deliberately:

```bash
sudo systemctl restart gdm    # logs out the current session
```

## Rollback

```bash
sudo ./homo-os-login/rollback.sh
```

Rollback restores the most recent backup recorded in
`/var/backups/homo-os/LATEST`. It also does not restart GDM.

## Notes

- GDM 48 no longer has a loose `gdm3.css`; Debian ships the Shell theme as a
  compiled `gnome-shell-theme.gresource`. The installer extracts that resource,
  appends `gdm/homo-login.css`, adds the background asset, and recompiles it.
- A `gnome-shell` package update can replace the resource. Re-run
  `install.sh` afterwards; the script keeps a pristine copy at
  `/var/backups/homo-os/gnome-shell-theme.original.gresource` so the CSS is not
  appended twice.
- The login rotation is deliberately GDM-only. Your desktop rotation remains
  controlled by your own `monitors.xml`.
- The login screen is a GDM/Shell surface, not an HTML page. It cannot show a
  web preview; it is visible after GDM restarts.

## Authentication-prompt logo

The sudo/polkit prompt uses Debian's distributor artwork, not the GDM logo.
Replace it and the `vendor-logos` alternatives with the HoMo human mark:

```bash
venv/bin/python ./homo-os-login/auth-logo/generate-auth-logos.py
sudo ./homo-os-login/auth-logo/install-auth-logo.sh
```

This backs up `/usr/share/pixmaps/debian-logo.png` and the previous
`vendor-logos` alternative under `/var/backups/homo-os/auth-logo/`. The next
authentication prompt uses the new image; no restart is required. Roll back
with `rollback-auth-logo.sh`.
