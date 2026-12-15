#!/usr/bin/env bash
# Start Sepian web (TLS) + exactly one cloudflared tunnel.
#
# Sepian is published at https://sepian6.com through the named "gary" tunnel,
# whose ingress (~/.cloudflared/config.yml) routes sepian6.com and
# www.sepian6.com to this web port, and shelburne.sepian6.com to the game box.
# The hostname never changes, which is what the Android app and the emailed
# link depend on. A quick tunnel is only the fallback for a machine that has
# not run `cloudflared tunnel login` yet; its trycloudflare address is new on
# every start, so nothing can bookmark it.
#
# Usage: ./run_sepian.sh [start|stop|status]
set -u
cd "$(dirname "$0")" || exit 1
LOG_DIR="logs"; mkdir -p "$LOG_DIR"
WEB_LOG="$LOG_DIR/sepian_web.log"; CF_LOG="$LOG_DIR/cloudflared.log"
WEB_PID="$LOG_DIR/sepian_web.pid"; CF_PID="$LOG_DIR/cloudflared.pid"
WEB_PORT="${SEPIAN_WEB_PORT:-8765}"
TUNNEL_NAME="${SEPIAN_TUNNEL_NAME:-gary}"
PUBLIC_HOST="${SEPIAN_PUBLIC_HOST:-sepian6.com}"

# GDM starts a session with a bare PATH (/usr/local/bin:/usr/bin:/bin), so a
# cloudflared installed in ~/.local/bin is invisible there. Resolve it once;
# without this the quick tunnel fails and no fresh link is emailed.
CLOUDFLARED="${CLOUDFLARED:-}"
[ -n "$CLOUDFLARED" ] || CLOUDFLARED="$(command -v cloudflared 2>/dev/null || true)"
if [ -z "$CLOUDFLARED" ] && [ -x "$HOME/.local/bin/cloudflared" ]; then
  CLOUDFLARED="$HOME/.local/bin/cloudflared"
fi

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

named_tunnel_ready() {
  # `cloudflared tunnel run` needs the account certificate from
  # `cloudflared tunnel login` and the ingress config; without both it exits
  # instead of publishing anything, so check before choosing that path.
  [ -n "${TUNNEL_NAME:-}" ] || return 1
  [ -r "$HOME/.cloudflared/cert.pem" ] || return 1
  [ -r "$HOME/.cloudflared/config.yml" ] || return 1
  return 0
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
    # The person detector is spawned by the app, not by this script, so it
    # survives a restart as an orphan and keeps holding the only camera node.
    # The bracket keeps the pattern from matching this script's own command
    # line (and killing the shell that is running it).
    pkill -f "[p]erson_detector.py" 2>/dev/null || true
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
    if named_tunnel_ready; then
      if [ -n "$cf_pid" ]; then
        echo "public https://$PUBLIC_HOST"
      else
        echo "public https://$PUBLIC_HOST (down: no tunnel connection, visitors get error 1033)"
      fi
    else
      grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$CF_LOG" 2>/dev/null | tail -1
    fi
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

if [ -z "$CLOUDFLARED" ]; then
  echo "cloudflared not found on PATH or in ~/.local/bin; cannot open a tunnel" >&2
  exit 1
fi

stop_recorded_pid "$CF_PID" cloudflared
stop_web
# A person detector left over from a previous run keeps the only camera node
# open, so the new app's detector dies in a restart loop. Clear it on start as
# well as on stop; the bracket stops the pattern matching this shell.
pkill -f "[p]erson_detector.py" 2>/dev/null || true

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

# This box is the webserver for the house, so listen on every interface by
# default; the token gate still applies to anything that is not loopback.
# Set SEPIAN_WEB_HOST=127.0.0.1 to go back to loopback-only.
setsid ./venv/bin/python sepian_web.py --host "${SEPIAN_WEB_HOST:-0.0.0.0}" "${TLS_ARGS[@]}"   >> "$WEB_LOG" 2>&1 8>&- &
new_web=$!
# Record it before the readiness wait, so a logout during startup can stop it.
write_pid_file "$WEB_PID" "$new_web"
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

# Keep the previous connector log; the readiness wait below must only see
# lines from the run it just started.
mv -f "$CF_LOG" "$CF_LOG.1" 2>/dev/null || true
if named_tunnel_ready; then
  # The named tunnel: its ingress config already names every hostname and
  # upstream, so the only argument is which tunnel to run.
  setsid "$CLOUDFLARED" --no-autoupdate tunnel run "$TUNNEL_NAME" \
    > "$CF_LOG" 2>&1 8>&- &
  new_cf=$!
  write_pid_file "$CF_PID" "$new_cf"
  url="https://$PUBLIC_HOST"
  for _ in $(seq 1 60); do
    pid_alive "$new_cf" || break
    grep -q 'Registered tunnel connection' "$CF_LOG" && break
    sleep 1
  done
  # A registered connector is not a served site: Cloudflare answers 530/
  # "error code: 1033" until the edge has the route, so wait for the hostname
  # itself to answer. 401/403 is the token gate doing its job.
  public_code=""
  for _ in $(seq 1 30); do
    public_code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 6 "$url/" 2>/dev/null || true)"
    case "$public_code" in
      2??|3??|401|403) break ;;
    esac
    sleep 1
  done
  echo "public $url http=${public_code:-unknown}"
else
  setsid "$CLOUDFLARED" tunnel --url "$SCHEME://127.0.0.1:$WEB_PORT" --no-tls-verify --no-autoupdate \
    > "$CF_LOG" 2>&1 8>&- &
  new_cf=$!
  write_pid_file "$CF_PID" "$new_cf"
  url=""
  for _ in $(seq 1 60); do
    pid_alive "$new_cf" || break
    url=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$CF_LOG" | tail -1)
    [ -n "$url" ] && break
    sleep 1
  done
fi

lan=$(hostname -I 2>/dev/null | awk '{print $1}')
lan_token=$(cat "$HOME/sepian_server_mount/web_token" 2>/dev/null || printf '<token>')
[ -n "$lan" ] && echo "lan    $SCHEME://$lan:$WEB_PORT/?t=$lan_token"

# Record the newest public link for the page's TV/phone block. The desktop
# launcher also calls sepian_link.sh (which adds the email), but a start from
# the terminal has to keep the file current too or the page shows a dead URL.
if [ -n "$url" ] && [ -n "$lan_token" ] && [ "$lan_token" != "<token>" ]; then
  encoded=$(./venv/bin/python -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$lan_token" 2>/dev/null || true)
  if [ -n "$encoded" ]; then
    ( umask 077; printf '%s\n' "${url%/}/?t=${encoded}" > "$HOME/sepian_server_mount/last_link.txt" ) || true
  fi
fi

if pid_alive "$new_cf"; then
  write_pid_file "$CF_PID" "$new_cf"
  echo "tunnel pid=$new_cf url=$url"
else
  rm -f "$CF_PID"
  echo "tunnel failed to start; see $CF_LOG" >&2
  exit 1
fi
