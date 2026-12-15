#!/usr/bin/env bash
# Build go2rtc with the Wyze speaker backchannel (tools/go2rtc-wyze-backchannel.patch).
#
# The bridge image ships the official go2rtc 1.9.14 release, which offers the
# camera's audio track as recvonly. That is fine for watching, but it leaves
# go2rtc with no track it can send on, so "stream to camera" fails with
# "can't find consumer" and a separate aiortc session gets no media at all.
#
# This produces tools/go2rtc-wyze-talkback. wyze_bridge.sh bind-mounts it over
# /usr/local/bin/go2rtc when it creates the container.
#
#   ./tools/build_wyze_go2rtc.sh          build (needs Go 1.24+)
#   ./tools/build_wyze_go2rtc.sh --install  build, copy into the running
#                                          container and restart the bridge
set -euo pipefail

cd "$(dirname "$0")/.."
HERE="$PWD/tools"
VERSION="1.9.14"
OUT="$HERE/go2rtc-wyze-talkback"
NAME="sepian-wyze-bridge"

if ! command -v go >/dev/null 2>&1; then
  printf '%s\n' "Go is not installed. Install Go 1.24+ (https://go.dev/dl/) and rerun." >&2
  exit 1
fi

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
echo "Fetching go2rtc v$VERSION..."
curl -fsSL "https://github.com/AlexxIT/go2rtc/archive/refs/tags/v$VERSION.tar.gz" \
  | tar xz -C "$work" --strip-components=1

echo "Applying the Wyze backchannel patch..."
patch -d "$work" -p1 < "$HERE/go2rtc-wyze-backchannel.patch"

echo "Building..."
(cd "$work" && CGO_ENABLED=0 GOFLAGS=-mod=mod go build -trimpath -o "$OUT" .)
chmod +x "$OUT"
echo "Built $OUT"

if [ "${1:-}" = "--install" ]; then
  command -v docker >/dev/null 2>&1 || {
    echo "docker is not available; cannot install into $NAME." >&2
    exit 1
  }
  docker inspect "$NAME" >/dev/null 2>&1 || {
    echo "Container $NAME does not exist; run ./wyze_bridge.sh start." >&2
    exit 1
  }
  # Keep the image's binary so a rollback is one docker cp away.
  backup="$HOME/sepian_server_mount/go2rtc-original-$VERSION"
  if [ ! -f "$backup" ]; then
    docker cp "$NAME:/usr/local/bin/go2rtc" "$backup"
    echo "Saved the image's go2rtc to $backup"
  fi
  docker cp "$OUT" "$NAME:/usr/local/bin/go2rtc"
  docker restart "$NAME" >/dev/null
  echo "Installed into $NAME and restarted the bridge."
fi
