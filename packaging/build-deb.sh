#!/bin/bash
# Build an installable .deb from this tree.
#
# debhelper is not required: the payload and metadata are assembled by hand and
# handed to dpkg-deb. Run from anywhere; the result lands in dist/.
#
#   ./packaging/build-deb.sh
#   dpkg-deb --info     dist/sepian_2.0.0-1_all.deb
#   dpkg-deb --contents dist/sepian_2.0.0-1_all.deb
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(dirname "$here")"

name=sepian
version=2.0.0
rev=1
arch=all
maintainer="Davel Sorcerer <270237626+davelsorcerer@users.noreply.github.com>"
out="$root/dist"
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT

pkg="$stage/${name}_${version}-${rev}_${arch}"
appdir="$pkg/usr/share/$name"

mkdir -p "$pkg/DEBIAN" "$appdir" \
         "$pkg/usr/bin" \
         "$pkg/usr/share/applications" \
         "$pkg/usr/share/pixmaps" \
         "$pkg/usr/share/doc/$name" \
         "$pkg/usr/share/man/man1" \
         "$pkg/usr/lib/systemd/user" \
         "$pkg/usr/lib/modprobe.d" \
         "$pkg/usr/lib/modules-load.d"

# --- payload ---------------------------------------------------------------
# Everything the app loads, minus machine-specific state and secrets: no VCS,
# no venv (its absolute paths would be wrong), no tests, no TLS material, no
# logs, and no plugin_config.json (that carries live tokens).
tar -C "$root" -cf - \
    --exclude='./.git' \
    --exclude='./.gitignore' \
    --exclude='./venv' \
    --exclude='./tests' \
    --exclude='./dist' \
    --exclude='./packaging' \
    --exclude='./docs' \
    --exclude='./certs' \
    --exclude='./tls' \
    --exclude='./.freebuff' \
    --exclude='./.cloud-attachments' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='*.pyo' \
    --exclude='*.log' \
    --exclude='./*.pem' \
    --exclude='./*.key' \
    --exclude='./plugin_config.json' \
    --exclude='./plugins/plugin_config.json' \
    . | tar -C "$appdir" -xf -

# Sanitised config template: identical keys, every credential blanked. Values
# are never printed.
python3 - "$root/plugins/plugin_config.json" "$appdir/plugin_config.example.json" <<'PY'
import json, re, sys

src, dst = sys.argv[1], sys.argv[2]
SECRET = re.compile(r"(token|secret|password|passwd|api_?key|^key$)", re.I)


def scrub(obj):
    if isinstance(obj, dict):
        return {
            k: ("" if isinstance(v, str) and SECRET.search(k) else scrub(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    return obj


try:
    with open(src, encoding="utf-8") as fh:
        cfg = json.load(fh)
except Exception as exc:                     # missing or malformed: ship empty
    print(f"warning: no usable {src} ({exc}); shipping an empty template")
    cfg = {}

with open(dst, "w", encoding="utf-8") as fh:
    json.dump(scrub(cfg), fh, indent=2, sort_keys=True)
    fh.write("\n")
print(f"template: {dst} (credential values blanked)")
PY

install -m 0755 "$here/sepian.sh"                           "$pkg/usr/bin/sepian"
install -m 0755 "$here/sepian-web.sh"                       "$pkg/usr/bin/sepian-web"
install -m 0644 "$here/sepian.desktop"                      "$pkg/usr/share/applications/sepian.desktop"
install -m 0644 "$appdir/web/icons/icon-512.png"            "$pkg/usr/share/pixmaps/sepian.png"
install -m 0644 "$here/sepian-web.service"                  "$pkg/usr/lib/systemd/user/sepian-web.service"
install -m 0644 "$here/sepian-virtualcam.conf"              "$pkg/usr/lib/modprobe.d/sepian-virtualcam.conf"
install -m 0644 "$here/sepian-aloop.conf"                   "$pkg/usr/lib/modules-load.d/sepian-aloop.conf"
install -m 0644 "$root/README.md"                           "$pkg/usr/share/doc/$name/README.md"
install -m 0644 "$root/LICENSE"                             "$pkg/usr/share/doc/$name/copyright"
install -m 0644 "$here/sepian.1"                            "$pkg/usr/share/man/man1/sepian.1"
install -m 0644 "$here/sepian-web.1"                        "$pkg/usr/share/man/man1/sepian-web.1"
gzip -9n "$pkg/usr/share/man/man1/sepian.1" "$pkg/usr/share/man/man1/sepian-web.1"

# Generated so the timestamp is always a valid RFC 2822 date.
{
    printf '%s (%s) unstable; urgency=medium\n\n' "$name" "${version}-${rev}"
    printf '  * Local package build.\n\n'
    printf ' -- %s  %s\n' "$maintainer" "$(date -R)"
} | gzip -9n > "$pkg/usr/share/doc/$name/changelog.Debian.gz"

# --- control and checksums -------------------------------------------------
sed -e "s/@VERSION@/${version}-${rev}/" -e "s/@ARCH@/${arch}/" \
    "$here/control" > "$pkg/DEBIAN/control"

# dpkg expects 0755 for directories and 0644 for files; the build umask is
# often 0775, so normalise both and then restore the executable bits.
find "$pkg" -type d -exec chmod 0755 {} +
find "$pkg" -type f -exec chmod 0644 {} +
chmod 0755 "$pkg/usr/bin/sepian" "$pkg/usr/bin/sepian-web"
if [ -d "$appdir/adamtoeva" ]; then
    chmod 0755 "$appdir"/adamtoeva/*.sh
fi

( cd "$pkg" && find . -path ./DEBIAN -prune -o -type f -print0 \
    | xargs -0 md5sum | sed 's| \./| |' > DEBIAN/md5sums )

# --- build -----------------------------------------------------------------
mkdir -p "$out"
deb="$out/${name}_${version}-${rev}_${arch}.deb"
rm -f "$deb"
fakeroot dpkg-deb --build --root-owner-group "$pkg" "$deb"
printf 'built %s (%s)\n' "$deb" "$(du -h "$deb" | cut -f1)"
