#!/usr/bin/env bash
# Build the self-contained SEPIAN-NODE folder for the USB stick.
#
#   bash tools/headless_node/pack.sh /path/to/destination
#
# Copies the installer, units, Wi-Fi helper, SUL server, Adam helper and the
# CPU-only person detector files. The destination folder is what install.sh
# expects to sit in.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
DEST="${1:-}"
if [ -z "$DEST" ]; then
    echo "Usage: bash pack.sh DESTINATION_FOLDER" >&2
    exit 2
fi

mkdir -p "$DEST/plugins" "$DEST/units" "$DEST/bin"
install -m 755 "$HERE/install.sh" "$DEST/install.sh"
install -m 644 "$HERE/README.md" "$DEST/README.md"
install -m 755 "$HERE/point_adam.py" "$DEST/point_adam.py"
install -m 755 "$HERE/bin/sepian-node-wifi" "$DEST/bin/sepian-node-wifi"
install -m 644 "$HERE/units/"*.service "$DEST/units/"

install -m 644 "$REPO/eva_sul_server.py" "$REPO/sepian_sul.py" \
    "$REPO/face_recognizer.py" "$DEST/"
install -m 644 "$REPO/plugins/__init__.py" \
    "$REPO/plugins/person_detector.py" "$REPO/plugins/hand_session.py" \
    "$DEST/plugins/"
install -m 644 "$REPO/plugins/haarcascade_frontalface_default(1).xml" \
    "$REPO/plugins/face_detection_yunet_2023mar.onnx" "$DEST/plugins/"

echo "Packed SEPIAN-NODE node setup into $DEST"
du -sh "$DEST"
