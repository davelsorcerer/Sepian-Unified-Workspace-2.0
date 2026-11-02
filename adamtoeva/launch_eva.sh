#!/usr/bin/env bash
# ------------------------------------------------------------
# launch_eva.sh
#   Launches the Eva instance on the peer node named by EVA_HOST
# ------------------------------------------------------------
set -euo pipefail

WORKDIR="$(pwd)"
CERT_DIR="${WORKDIR}/certs"
CERT_FILE="${CERT_DIR}/cert.pem"
KEY_FILE="${CERT_DIR}/key.pem"
LOGDIR="${WORKDIR}/launch_logs"
SEPIANLINK_LOG="${LOGDIR}/eva_link.log"
SEPIANAI_LOG="${LOGDIR}/eva_ai.log"

VENV_PY="${WORKDIR}/venv/bin/python"
if [ ! -x "${VENV_PY}" ]; then
    echo "ERROR: venv python not found at ${VENV_PY}" >&2
    exit 1
fi
PY="${VENV_PY}"

info()  { echo -e "\e[35m[EVA-INFO]\e[0m $*"; }

mkdir -p "${LOGDIR}"

if [[ ! -f "${CERT_FILE}" || ! -f "${KEY_FILE}" ]]; then
    info "Generating TLS certificates for Eva..."
    mkdir -p "${CERT_DIR}"
    openssl req -newkey rsa:2048 -nodes \
        -keyout "${KEY_FILE}" \
        -x509 -days 1825 -sha256 \
        -out "${CERT_FILE}" \
        -subj "/C=US/ST=State/L=City/O=MyOrg/OU=Dev/CN=eva-node"
fi

info "Launching Eva Link server on port 8085..."
nohup "${PY}" sepian_link.py >"${SEPIANLINK_LOG}" 2>&1 &
SEPIANLINK_PID=$!

sleep 3

info "Launching Eva AI (sepianai.py)..."
nohup "${PY}" sepianai.py >"${SEPIANAI_LOG}" 2>&1 &
SEPIANAI_PID=$!

cat <<BANNER

=============================================================
💖  EVA NODE is up and running
-------------------------------------------------------------
🔗  EvaLink (WSS)    → ${XENON_URL:-wss://127.0.0.1:8085}
🤖  Eva App          → GUI window opened
🗒️  Logs:
   EvaLink → ${SEPIANLINK_LOG}
   EvaAI   → ${SEPIANAI_LOG}
=============================================================
BANNER

cleanup() {
    info "Shutting down Eva services..."
    [[ -n "${SEPIANAI_PID-}" ]] && kill "${SEPIANAI_PID}" 2>/dev/null
    [[ -n "${SEPIANLINK_PID-}" ]] && kill "${SEPIANLINK_PID}" 2>/dev/null
}
trap cleanup INT TERM

while true; do sleep 86400; done