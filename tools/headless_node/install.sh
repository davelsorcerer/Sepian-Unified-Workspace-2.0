#!/usr/bin/env bash
# Install a headless Sepian node on a Debian/Ubuntu computer.
#
# The node runs the SUL peer server (port 9999 by default) and forwards the
# person detector's signal over SUL to Adam. It can also serve the CPU-only
# Ollama models (embeddings, supervisor, camera vision) and join Wi-Fi
# without a screen. No GUI and no GPU are needed. Run from this folder or
# from the SEPIAN-NODE partition on the USB stick:
#
#   sudo bash install.sh [--name Eva] [--port 9999] [--camera 0]
#                        [--hostname sepian-node] [--with-detector]
#                        [--wifi-ssid NAME --wifi-password PASS]
#                        [--no-ollama]
#   sudo bash install.sh --uninstall
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="/opt/sepian-node"
ETC="/etc/sepian-node.conf"
DATA="/var/lib/sepian-node"
SERVICE_USER="sepian-node"
NODE_NAME="Eva"
SUL_PORT="9999"
CAMERA="0"
NODE_HOSTNAME="sepian-node"
FLAG_NAME=0
FLAG_PORT=0
FLAG_CAMERA=0
WITH_DETECTOR=0
UNINSTALL=0
INSTALL_OLLAMA=1
WIFI_SSID=""
WIFI_PASSWORD=""

usage() {
    cat <<'EOF'
Usage: sudo bash install.sh [options]

  --name NAME            SUL node name (default: Eva)
  --port PORT            SUL listening port (default: 9999)
  --hostname NAME        LAN/mDNS hostname (default: sepian-node)
  --camera INDEX         camera index for the person detector (default: 0)
  --with-detector        enable and start the person detector now
  --wifi-ssid NAME       join this Wi-Fi now and at boot (no screen needed)
  --wifi-password PASS   password for --wifi-ssid (omit for an open network)
  --no-ollama            skip Ollama and the CPU model downloads
  --uninstall            remove the node services and files (face profiles stay)
  -h, --help             show this help

By default the installer also installs Ollama and pulls the CPU-only models
nomic-embed-text, qwen3:4b-instruct and moondream:latest. The wired Ethernet
port uses DHCP automatically when it is on the same switch as Adam.
EOF
}

while [ $# -gt 0 ]; do
    case "$1" in
        --name) [ $# -ge 2 ] || { echo "--name needs a value" >&2; exit 2; }
                NODE_NAME="$2"; FLAG_NAME=1; shift 2;;
        --port) [ $# -ge 2 ] || { echo "--port needs a value" >&2; exit 2; }
                SUL_PORT="$2"; FLAG_PORT=1; shift 2;;
        --hostname) [ $# -ge 2 ] || { echo "--hostname needs a value" >&2; exit 2; }
                    NODE_HOSTNAME="$2"; shift 2;;
        --camera) [ $# -ge 2 ] || { echo "--camera needs a value" >&2; exit 2; }
                  CAMERA="$2"; FLAG_CAMERA=1; shift 2;;
        --with-detector) WITH_DETECTOR=1; shift;;
        --wifi-ssid) [ $# -ge 2 ] || { echo "--wifi-ssid needs a value" >&2; exit 2; }
                     WIFI_SSID="$2"; shift 2;;
        --wifi-password) [ $# -ge 2 ] || { echo "--wifi-password needs a value" >&2; exit 2; }
                         WIFI_PASSWORD="$2"; shift 2;;
        --no-ollama) INSTALL_OLLAMA=0; shift;;
        --uninstall) UNINSTALL=1; shift;;
        -h|--help) usage; exit 0;;
        *) echo "Unknown option: $1" >&2; usage >&2; exit 2;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "Run this as root: sudo bash \"$0\" $*" >&2
    exit 1
fi

if [ "$UNINSTALL" = 1 ]; then
    echo "Removing the Sepian headless node..."
    systemctl disable --now sepian-person-detector.service 2>/dev/null || true
    systemctl disable --now sepian-node-sul.service 2>/dev/null || true
    rm -f /etc/systemd/system/sepian-person-detector.service \
          /etc/systemd/system/sepian-node-sul.service
    systemctl daemon-reload 2>/dev/null || true
    rm -rf "$PREFIX"
    rm -f "$ETC" /usr/local/sbin/sepian-node-wifi
    echo "Removed. Kept $DATA (face profiles), the $SERVICE_USER user and Ollama."
    exit 0
fi

for f in eva_sul_server.py sepian_sul.py face_recognizer.py \
         plugins/__init__.py plugins/person_detector.py plugins/hand_session.py \
         "plugins/haarcascade_frontalface_default(1).xml" \
         plugins/face_detection_yunet_2023mar.onnx \
         bin/sepian-node-wifi \
         units/sepian-node-sul.service \
         units/sepian-person-detector.service; do
    if [ ! -f "$HERE/$f" ]; then
        echo "Missing setup file: $HERE/$f" >&2
        echo "Copy the whole SEPIAN-NODE folder, not just install.sh." >&2
        exit 1
    fi
done

if ! command -v apt-get >/dev/null 2>&1; then
    echo "This setup needs a Debian or Ubuntu system (apt-get not found)." >&2
    exit 1
fi

echo "== 1/7 Install packages =="
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends \
    python3 python3-opencv python3-onnxruntime python3-numpy \
    openssh-server ca-certificates avahi-daemon iproute2 curl
if ! command -v nmcli >/dev/null 2>&1; then
    apt-get install -y -qq --no-install-recommends network-manager
fi

echo "== 2/7 Create the service user, folders, hostname and mDNS =="
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$DATA" --create-home \
            --shell /usr/sbin/nologin "$SERVICE_USER"
fi
if getent group video >/dev/null 2>&1; then
    usermod -aG video "$SERVICE_USER"
fi
install -d -m 755 "$PREFIX" "$PREFIX/plugins" "$PREFIX/units"
install -d -m 755 "$DATA" "$DATA/face_profiles" "$DATA/logs"
chown -R "$SERVICE_USER:$SERVICE_USER" "$DATA"

if [ -n "$NODE_HOSTNAME" ]; then
    if command -v hostnamectl >/dev/null 2>&1; then
        hostnamectl set-hostname "$NODE_HOSTNAME" >/dev/null 2>&1 || true
    fi
    echo "$NODE_HOSTNAME" > /etc/hostname
    if grep -q '^127\.0\.1\.1' /etc/hosts 2>/dev/null; then
        sed -i "s|^127\.0\.1\.1.*|127.0.1.1\t$NODE_HOSTNAME|" /etc/hosts
    else
        printf '127.0.1.1\t%s\n' "$NODE_HOSTNAME" >> /etc/hosts
    fi
fi
systemctl enable --now avahi-daemon >/dev/null 2>&1 || true

echo "== 3/7 Copy the node files =="
install -m 644 "$HERE/eva_sul_server.py" "$HERE/sepian_sul.py" \
    "$HERE/face_recognizer.py" "$PREFIX/"
install -m 644 "$HERE/plugins/__init__.py" \
    "$HERE/plugins/person_detector.py" "$HERE/plugins/hand_session.py" \
    "$PREFIX/plugins/"
install -m 644 "$HERE/plugins/haarcascade_frontalface_default(1).xml" \
    "$HERE/plugins/face_detection_yunet_2023mar.onnx" "$PREFIX/plugins/"
install -m 755 "$HERE/bin/sepian-node-wifi" /usr/local/sbin/sepian-node-wifi

echo "== 4/7 Write the settings =="
if [ ! -f "$ETC" ]; then
    cat > "$ETC" <<'EOF'
# Sepian headless node settings. Both services read this file.
# Node name announced on the SUL link (Adam labels this peer with it).
SEPIAN_NODE_NAME=Eva
SUL_PORT=9999
SUL_BIND=0.0.0.0
# Camera and face recognition for the person detector (CPU only).
SEPIAN_CAM_INDEX=0
SEPIAN_FACE_DEVICE=cpu
# A headless box has no hand mouse; the detector keeps the camera itself.
SEPIAN_PERSON_HANDOFF=0
# Local CPU model for SUL approval checks and peer relay (when Ollama is on).
OLLAMA_MODEL=qwen3:4b-instruct
SUL_LLM_URL=http://127.0.0.1:11434/api/generate
EOF
    chmod 644 "$ETC"
fi
set_conf() {
    local key="$1" value="$2"
    if grep -q "^${key}=" "$ETC"; then
        sed -i "s|^${key}=.*|${key}=${value}|" "$ETC"
    else
        echo "${key}=${value}" >> "$ETC"
    fi
}
[ "$FLAG_NAME" = 1 ] && set_conf SEPIAN_NODE_NAME "$NODE_NAME"
[ "$FLAG_PORT" = 1 ] && set_conf SUL_PORT "$SUL_PORT"
[ "$FLAG_CAMERA" = 1 ] && set_conf SEPIAN_CAM_INDEX "$CAMERA"

# Read back the effective values (a reinstall may have kept the old file).
NODE_NAME="$(grep -m1 '^SEPIAN_NODE_NAME=' "$ETC" | cut -d= -f2- || true)"
SUL_PORT="$(grep -m1 '^SUL_PORT=' "$ETC" | cut -d= -f2- || true)"
CAMERA="$(grep -m1 '^SEPIAN_CAM_INDEX=' "$ETC" | cut -d= -f2- || true)"
NODE_NAME="${NODE_NAME:-Eva}"
SUL_PORT="${SUL_PORT:-9999}"
CAMERA="${CAMERA:-0}"

echo "== 5/7 Install and enable the services =="
install -m 644 "$HERE/units/sepian-node-sul.service" /etc/systemd/system/
install -m 644 "$HERE/units/sepian-person-detector.service" /etc/systemd/system/
systemctl daemon-reload

# A node runs without a screen or desktop login.
systemctl set-default multi-user.target >/dev/null 2>&1 || true
systemctl enable --now ssh >/dev/null 2>&1 || \
    systemctl enable --now sshd >/dev/null 2>&1 || true

systemctl enable --now sepian-node-sul.service
if [ "$WITH_DETECTOR" = 1 ]; then
    systemctl enable --now sepian-person-detector.service
else
    systemctl disable --now sepian-person-detector.service >/dev/null 2>&1 || true
fi

echo "== 6/7 Wi-Fi (optional) =="
if [ -n "$WIFI_SSID" ]; then
    echo "Joining Wi-Fi '$WIFI_SSID'..."
    if ! /usr/local/sbin/sepian-node-wifi "$WIFI_SSID" "$WIFI_PASSWORD"; then
        echo "Warning: Wi-Fi setup failed now; after fixing the adapter, run:" >&2
        echo "  sudo sepian-node-wifi \"$WIFI_SSID\" \"<password>\"" >&2
    fi
else
    echo "Wired Ethernet on the switch uses DHCP automatically."
    echo "To join Wi-Fi later without a screen: sudo sepian-node-wifi SSID PASSWORD"
fi

echo "== 7/7 Ollama CPU models, firewall and summary =="
if [ "$INSTALL_OLLAMA" = 1 ]; then
    if ! command -v ollama >/dev/null 2>&1; then
        echo "Installing Ollama..."
        curl -fsSL https://ollama.com/install.sh | sh
    fi
    mkdir -p /etc/systemd/system/ollama.service.d
    cat > /etc/systemd/system/ollama.service.d/sepian-node.conf <<'EOF'
[Service]
# Reachable on the LAN so Adam can use the node's CPU models.
Environment="OLLAMA_HOST=0.0.0.0:11434"
Environment="OLLAMA_KEEP_ALIVE=30m"
Environment="OLLAMA_MAX_LOADED_MODELS=2"
Environment="OLLAMA_NUM_PARALLEL=1"
EOF
    systemctl daemon-reload
    systemctl enable --now ollama
    for _ in $(seq 1 30); do
        if curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
    for model in nomic-embed-text qwen3:4b-instruct moondream:latest; do
        echo "Pulling $model ..."
        ollama pull "$model"
    done
else
    echo "Ollama skipped (--no-ollama)."
fi

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow "${SUL_PORT}/tcp" >/dev/null
    if [ "$INSTALL_OLLAMA" = 1 ]; then
        ufw allow 11434/tcp >/dev/null
        echo "ufw: opened tcp/$SUL_PORT and tcp/11434"
    else
        echo "ufw: opened tcp/$SUL_PORT"
    fi
else
    echo "No active ufw firewall; make sure tcp/$SUL_PORT and tcp/11434 are reachable on the LAN."
fi

IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
MDNS="${NODE_HOSTNAME:-sepian-node}.local"
cat <<EOF

Sepian headless node is installed.
  Node name    : $NODE_NAME
  Hostname     : $MDNS (and ${IP:-<LAN IP>})
  SUL server   : port $SUL_PORT  (sepian-node-sul.service)
  SSH          : enabled
  Boot target  : multi-user.target (no desktop)
  Data folder  : $DATA

The person detector signal is pushed to Adam over the SUL link as soon as
Adam connects to this node (nothing to configure here for that).

On Adam, run from the Sepian workspace:
  python3 tools/headless_node/point_adam.py \\
      --node-url http://${MDNS}:11434 --sul-host ${MDNS} --restart

That moves embeddings, the supervisor model and camera vision to this
node, and points the SUL link here so the person detector signal arrives.

Person detector (CPU only):
  sudo systemctl stop sepian-person-detector
  sudo -u $SERVICE_USER python3 $PREFIX/plugins/person_detector.py \\
      --enroll David --face-dir $DATA/face_profiles --camera ${CAMERA}
  sudo systemctl enable --now sepian-person-detector
  journalctl -u sepian-person-detector -f

Wi-Fi without a screen (if not wired):
  sudo sepian-node-wifi --scan
  sudo sepian-node-wifi "Wi-Fi name" "password"
  sudo sepian-node-wifi --status

Detector signal file on this node: $DATA/sepian_person_signal
Ollama on this node: http://${MDNS}:11434
EOF
