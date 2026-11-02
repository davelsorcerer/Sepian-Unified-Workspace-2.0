#!/usr/bin/env bash
# Start Sepian web (TLS) + exactly one cloudflared quick tunnel.
# Usage: ./run_sepian.sh [start|stop|status]
set -u
cd "$(dirname "$0")" || exit 1
LOG_DIR="logs"; mkdir -p "$LOG_DIR"
WEB_LOG="$LOG_DIR/sepian_web.log"; CF_LOG="$LOG_DIR/cloudflared.log"
WEB_PID="$LOG_DIR/sepian_web.pid"; CF_PID="$LOG_DIR/cloudflared.pid"

pick_cert() {
  for d in certs tls; do
    if [ -f "$d/cert.pem" ] && [ -f "$d/key.pem" ] && \
       openssl x509 -in "$d/cert.pem" -noout -checkend 86400 >/dev/null 2>&1; then
      echo "$d"; return 0
    fi
  done
  return 1
}

stop_pid() {
  [ -f "$1" ] || return 0
  local p; p=$(cat "$1")
  if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
    kill "$p" 2>/dev/null
    for _ in $(seq 1 20); do kill -0 "$p" 2>/dev/null || break; sleep 0.5; done
    kill -0 "$p" 2>/dev/null && kill -9 "$p" 2>/dev/null
  fi
  rm -f "$1"
}

case "${1:-start}" in
  stop)   stop_pid "$CF_PID"; stop_pid "$WEB_PID"; echo stopped; exit 0 ;;
  status)
    [ -f "$WEB_PID" ] && { p=$(cat "$WEB_PID"); kill -0 "$p" 2>/dev/null && echo "web    $p up" || echo "web    stale"; }
    [ -f "$CF_PID" ]  && { p=$(cat "$CF_PID");  kill -0 "$p" 2>/dev/null && echo "tunnel $p up" || echo "tunnel stale"; }
    grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$CF_LOG" 2>/dev/null | tail -1
    exit 0 ;;
esac

stop_pid "$CF_PID"; stop_pid "$WEB_PID"

if D=$(pick_cert); then
  SCHEME=https; CURL_TLS=-k
  TLS_ARGS=(--tls-cert "$D/cert.pem" --tls-key "$D/key.pem")
  echo "tls: $D/cert.pem"
else
  SCHEME=http; CURL_TLS=; TLS_ARGS=()
  echo "tls: none available -- serving plain http"
fi

setsid ./venv/bin/python sepian_web.py "${TLS_ARGS[@]}" >> "$WEB_LOG" 2>&1 &
echo $! > "$WEB_PID"
code=""
for _ in $(seq 1 45); do
  code=$(curl $CURL_TLS -s -o /dev/null -w '%{http_code}' "$SCHEME://127.0.0.1:8765/" 2>/dev/null || true)
  [ -n "$code" ] && [ "$code" != "000" ] && break
  sleep 1
done
echo "web    pid=$(cat "$WEB_PID") $SCHEME http=$code (401 = token gate, correct)"

setsid cloudflared tunnel --url "$SCHEME://127.0.0.1:8765" --no-tls-verify --no-autoupdate \
  > "$CF_LOG" 2>&1 &
echo $! > "$CF_PID"
url=""
for _ in $(seq 1 30); do
  url=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$CF_LOG" | tail -1)
  [ -n "$url" ] && break
  sleep 1
done
echo "tunnel pid=$(cat "$CF_PID") url=$url"
