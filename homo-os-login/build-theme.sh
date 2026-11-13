#!/usr/bin/env bash
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ORIG="${1:-/usr/share/gnome-shell/gnome-shell-theme.gresource}"
OUT="${2:-$HERE/build/gnome-shell-theme.gresource}"

if ! command -v gresource >/dev/null 2>&1; then
  echo "gresource is required" >&2
  exit 1
fi
if ! command -v glib-compile-resources >/dev/null 2>&1; then
  echo "glib-compile-resources is required" >&2
  exit 1
fi
if [ ! -f "$ORIG" ]; then
  echo "missing Shell theme: $ORIG" >&2
  exit 1
fi
if [ ! -f "$HERE/assets/homo-login-background.png" ]; then
  echo "missing background; run generate-assets.py first" >&2
  exit 1
fi

WORK="$(mktemp -d "${TMPDIR:-/tmp}/homo-gdm-theme.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
THEME="$WORK/theme"
mkdir -p "$THEME"

while IFS= read -r resource; do
  [ -n "$resource" ] || continue
  rel="${resource#/org/gnome/shell/theme/}"
  mkdir -p "$THEME/$(dirname "$rel")"
  gresource extract "$ORIG" "$resource" > "$THEME/$rel"
done < <(gresource list "$ORIG")

cp "$HERE/assets/homo-login-background.png" "$THEME/homo-login-background.png"

# GDM can load the light, dark or high-contrast Shell stylesheet depending on
# the greeter's accessibility settings.  Apply the login override to all three.
for css in gnome-shell-light.css gnome-shell-dark.css gnome-shell-high-contrast.css; do
  test -f "$THEME/$css"
  printf '\n' >> "$THEME/$css"
  cat "$HERE/gdm/homo-login.css" >> "$THEME/$css"
done

{
  printf '%s\n' '<?xml version="1.0" encoding="UTF-8"?>'
  printf '%s\n' '<gresources>'
  printf '%s\n' '  <gresource prefix="/org/gnome/shell/theme">'
  (cd "$THEME" && find . -type f ! -name '*.xml' -printf '    <file>%P</file>\n' | LC_ALL=C sort)
  printf '%s\n' '  </gresource>'
  printf '%s\n' '</gresources>'
} > "$THEME/manifest.xml"

glib-compile-resources \
  --sourcedir="$THEME" \
  --target="$OUT" \
  "$THEME/manifest.xml"

test -s "$OUT"
gresource list "$OUT" | grep -q '^/org/gnome/shell/theme/homo-login-background.png$'
gresource list "$OUT" | grep -q '^/org/gnome/shell/theme/gnome-shell-light.css$'
printf 'built %s from %s\n' "$OUT" "$ORIG"
