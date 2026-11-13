#!/usr/bin/env bash
# Start Sepian web (TLS) + exactly one cloudflared quick tunnel.
# Usage: ./run_sepian.sh [start|stop|status]
set -u
cd "$(dirname "$0")" || exit 1
LOG_DIR="logs"; mkdir -p "$LOG_DIR"
WEB_LOG="$LOG_DIR/sepian_web.log"; CF_LOG="$LOG_DIR/cloudflared.log"
WEB_PID="$LOG_DIR/sepian_web.pid"; CF_PID="$LOG_DIR/cloudflared.pid"
WEB_PORT="${SEPIAN_WEB_PORT:-8765}"

pid_alive() {
  local p="${1:-}"
  [ -n "$p" ] || return 1
  kill -0 "$p" 2>/dev/null || return 1
  # A zombie still answers kill -0 but is not serving anything.
  case "$(ps -o stat= -p "$p" 2>/dev/null)" in
    *Z*) return 1 ;;
  esac
  return 0
}

pid_cmdline() {
  local p="${1:-}"
  [ -n "$p" ] && [ -r "/proc/$p/cmdline" ] || return 1
  tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null
}

pid_is_web() {
  pid_alive "${1:-}" || return 1
  pid_cmdline "$1" | grep -q 'sepian_web\.py'
}

pid_is_cloudflared() {
  pid_alive "${1:-}" || return 1
  pid_cmdline "$1" | grep -q 'cloudflared'
}

pid_on_port() {
  command -v ss >/dev/null 2>&1 || return 0
  ss -ltnpH "sport = :$WEB_PORT" 2>/dev/null \
    | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' \
    | head -n 1
}

read_pid_file() {
  local file="${1:-}" p
  [ -f "$file" ] || return 1
  p="$(tr -dc '0-9' < "$file" 2>/dev/null | head -c 20)"
  [ -n "$p" ] || return 1
  printf '%s\n' "$p"
}

write_pid_file() {
  local file="${1:-}" p="${2:-}" tmp
  [ -n "$file" ] && [ -n "$p" ] || return 1
  tmp="${file}.tmp.$$"
  printf '%s\n' "$p" > "$tmp" && mv -f "$tmp" "$file"
}

stop_pid_value() {
  local p="${1:-}" _
  pid_alive "$p" || return 0
  kill "$p" 2>/dev/null || return 0
  for _ in $(seq 1 20); do
    pid_alive "$p" || break
    sleep 0.5
  done
  pid_alive "$p" && kill -9 "$p" 2>/dev/null || true
}

stop_recorded_pid() {
  local file="${1:-}" kind="${2:-}" p=""
  p="$(read_pid_file "$file" || true)"
  if [ -n "$p" ]; then
    case "$kind" in
      web)          pid_is_web "$p" && stop_pid_value "$p" ;;
      cloudflared)  pid_is_cloudflared "$p" && stop_pid_value "$p" ;;
    esac
  fi
  rm -f "$file"
}

stop_web() {
  local p=""
  stop_recorded_pid "$WEB_PID" web
  # Recover the process that actually owns the port when an earlier
  # duplicate launch overwrote the PID file and then died.
  p="$(pid_on_port)"
  if pid_is_web "$p"; then
    echo "stopping existing web listener $p"
    stop_pid_value "$p"
  fi
  rm -f "$WEB_PID"
}

pick_cert() {
  for d in certs tls; do
    if [ -f "$d/cert.pem" ] && [ -f "$d/key.pem" ] && \
       openssl x509 -in "$d/cert.pem" -noout -checkend 86400 >/dev/null 2>&1; then
      echo "$d"; return 0
    fi
  done
  return 1
}

case "${1:-start}" in
  stop)
    stop_recorded_pid "$CF_PID" cloudflared
    stop_web
    echo stopped
    exit 0
    ;;
  status)
    web_pid=""
    p="$(read_pid_file "$WEB_PID" || true)"
    if [ -n "$p" ] && pid_is_web "$p"; then
      web_pid="$p"
    fi
    if [ -n "$web_pid" ]; then
      echo "web    $web_pid up"
    else
      p="$(pid_on_port)"
      if pid_is_web "$p"; then
        write_pid_file "$WEB_PID" "$p"
        echo "web    $p up (recovered PID file)"
      else
        rm -f "$WEB_PID"
        echo "web    stale"
      fi
    fi

    cf_pid=""
    p="$(read_pid_file "$CF_PID" || true)"
    if [ -n "$p" ] && pid_is_cloudflared "$p"; then
      cf_pid="$p"
    fi
    if [ -n "$cf_pid" ]; then
      echo "tunnel $cf_pid up"
    else
      rm -f "$CF_PID"
      echo "tunnel stale"
    fi
    grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$CF_LOG" 2>/dev/null | tail -1
    exit 0
    ;;
esac

# Serialize starts: two launchers racing to bind the same port is how the
# PID file used to end up pointing at the loser.
if command -v flock >/dev/null 2>&1; then
  LOCK="$LOG_DIR/run_sepian.lock"
  exec 8>"$LOCK"
  if ! flock -n 8; then
    echo "another run_sepian start is already in progress" >&2
    exit 1
  fi
fi

stop_recorded_pid "$CF_PID" cloudflared
stop_web

# If something that is not Sepian holds the port, do not record or kill it.
p="$(pid_on_port)"
if [ -n "$p" ]; then
  echo "port $WEB_PORT is held by non-Sepian PID $p" >&2
  exit 1
fi

if D=$(pick_cert); then
  SCHEME=https; CURL_TLS=-k
  TLS_ARGS=(--tls-cert "$D/cert.pem" --tls-key "$D/key.pem")
  echo "tls: $D/cert.pem"
else
  SCHEME=http; CURL_TLS=; TLS_ARGS=()
  echo "tls: none available -- serving plain http"
fi

setsid ./venv/bin/python sepian_web.py "${TLS_ARGS[@]}" >> "$WEB_LOG" 2>&1 8>&- &
new_web=$!
code=""
for _ in $(seq 1 120); do
  pid_alive "$new_web" || break
  code=$(curl $CURL_TLS --connect-timeout 2 --max-time 3 -s -o /dev/null -w '%{http_code}' "$SCHEME://127.0.0.1:$WEB_PORT/" 2>/dev/null || true)
  [ -n "$code" ] && [ "$code" != "000" ] && break
  sleep 1
done

if ! pid_alive "$new_web"; then
  # The new process lost the race but an existing listener may be healthy.
  p="$(pid_on_port)"
  if pid_is_web "$p"; then
    write_pid_file "$WEB_PID" "$p"
    echo "web    pid=$p $SCHEME http=${code:-unknown} (existing listener)"
  else
    rm -f "$WEB_PID"
    echo "web    failed to start; see $WEB_LOG" >&2
    exit 1
  fi
else
  write_pid_file "$WEB_PID" "$new_web"
  echo "web    pid=$new_web $SCHEME http=${code:-unknown} (401 = token gate, correct)"
fi

setsid cloudflared tunnel --url "$SCHEME://127.0.0.1:$WEB_PORT" --no-tls-verify --no-autoupdate \
  > "$CF_LOG" 2>&1 8>&- &
new_cf=$!
url=""
for _ in $(seq 1 60); do
  pid_alive "$new_cf" || break
  url=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$CF_LOG" | tail -1)
  [ -n "$url" ] && break
  sleep 1
done

if pid_alive "$new_cf"; then
  write_pid_file "$CF_PID" "$new_cf"
  echo "tunnel pid=$new_cf url=$url"
else
  rm -f "$CF_PID"
  echo "tunnel failed to start; see $CF_LOG" >&2
  exit 1
fi
