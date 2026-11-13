#!/usr/bin/env bash
# Launch HoMo Browser as a standalone desktop app window.
#
# Reuses Sepian's running local web server and Cloudflare tunnel. If Sepian
# is not running, starts it with run_sepian.sh. The browser window has its own
# Chromium profile so HoMo bookmarks/history stay separate from a normal
# browser, and the local TLS certificate is only bypassed for the local
# fallback (the tunnel path uses a valid certificate).
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"
LOG="$ROOT/logs/homo_browser_launcher.log"
PORT="${SEPIAN_WEB_PORT:-8765}"
PROFILE="$HOME/.local/share/homo-browser/profile"
TOKEN_FILE="$HOME/sepian_server_mount/web_token"
mkdir -p "$ROOT/logs"

log() {
  printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"
}

show_error() {
  log "ERROR: $1"
  if [ -n "${DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
    zenity --error --title="HoMo Browser" --text="$1" --width=560 \
      >/dev/null 2>&1 || true
  else
    printf '%s\n' "$1" >&2
  fi
}

splash=""
cleanup_splash() {
  if [ -n "$splash" ] && kill -0 "$splash" 2>/dev/null; then
    kill "$splash" 2>/dev/null || true
    wait "$splash" 2>/dev/null || true
  fi
  splash=""
}
trap cleanup_splash EXIT

# The Sepian launcher passes its exact tokenised page here so the app window
# shows Sepian itself, not HoMo's start page. Without this option the normal
# HoMo start page (or a requested target) is used.
OPEN_PAGE=""
if [ "${1:-}" = "--page" ]; then
  OPEN_PAGE="${2:-}"
  case "$OPEN_PAGE" in
    http://*|https://*) ;;
    *)
      show_error "The Sepian page address is missing or not an http(s) URL."
      exit 1
      ;;
  esac
  shift 2
fi
TARGET="${1:-}"

# Do not let a double-click start two servers or two app windows at once.
if command -v flock >/dev/null 2>&1; then
  exec 9>"$ROOT/logs/launch_homo_browser.lock"
  if ! flock -n 9; then
    log "another HoMo launch is already in progress; ignored"
    exit 0
  fi
fi

web_ready() {
  local scheme code _
  for scheme in https http; do
    for _ in 1 2 3; do
      code="$(curl -k --connect-timeout 2 --max-time 3 -s -o /dev/null \
        -w '%{http_code}' "$scheme://127.0.0.1:$PORT/" 2>/dev/null || true)"
      case "$code" in
        200|401|403)
          WEB_SCHEME="$scheme"
          WEB_CODE="$code"
          return 0
          ;;
      esac
      sleep 0.4
    done
  done
  return 1
}

WEB_SCHEME=""
WEB_CODE=""

if ! web_ready; then
  if [ -n "${DISPLAY:-}" ] && command -v zenity >/dev/null 2>&1; then
    zenity --progress --pulse --no-cancel --title="HoMo Browser" \
      --text="Starting Sepian…" >/dev/null 2>&1 &
    splash=$!
  fi
  start_out="$(timeout 300 ./run_sepian.sh start 2>&1 9>&-)" || start_rc=$?
  start_rc="${start_rc:-0}"
  printf '%s\n' "$start_out" >> "$LOG"
  cleanup_splash
  if ! web_ready; then
    show_error "Sepian could not start.

See logs/sepian_web.log and logs/cloudflared.log."
    exit 1
  fi
  if [ "$start_rc" -ne 0 ]; then
    log "run_sepian returned $start_rc, but the web server is healthy"
  fi
fi

token=""
if [ -r "$TOKEN_FILE" ]; then
  token="$(tr -d '\r\n' < "$TOKEN_FILE" 2>/dev/null || true)"
fi
if [ -z "$token" ] && { [ "$WEB_CODE" = "401" ] || [ "$WEB_CODE" = "403" ]; }; then
  show_error "Sepian's web token is missing.

Expected: $TOKEN_FILE"
  exit 1
fi

encoded=""
if [ -n "$token" ]; then
  encoded="$(./venv/bin/python -c \
    'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' \
    "$token" 2>/dev/null || true)"
  if [ -z "$encoded" ]; then
    show_error "Could not prepare Sepian's web token for the browser."
    exit 1
  fi
fi

encoded_target=""
if [ -n "$TARGET" ]; then
  encoded_target="$(./venv/bin/python -c \
    'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' \
    "$TARGET" 2>/dev/null || true)"
  if [ -z "$encoded_target" ]; then
    show_error "Could not prepare the requested HoMo Browser address."
    exit 1
  fi
fi

# The quick tunnel has a valid public certificate, so prefer it. If it is not
# up, use the local TLS server in the isolated profile with certificate
# bypass; the app window only loads Sepian's own UI directly.
tunnel=""
tunnel_url="$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' \
  "$ROOT/logs/cloudflared.log" 2>/dev/null | tail -n 1 || true)"
if [ -n "$tunnel_url" ]; then
  tunnel_code="$(curl -s --connect-timeout 3 --max-time 6 -o /dev/null \
    -w '%{http_code}' "${tunnel_url%/}/homo" 2>/dev/null || true)"
  case "$tunnel_code" in
    200|401|403) tunnel="$tunnel_url" ;;
  esac
fi

use_local=""
source="tunnel"
if [ -n "$OPEN_PAGE" ]; then
  page="$OPEN_PAGE"
  source="Sepian launcher"
elif [ -n "$tunnel" ]; then
  page="${tunnel%/}/homo"
elif [ "$WEB_SCHEME" = "https" ]; then
  page="https://127.0.0.1:$PORT/homo"
  use_local="https"
  source="local https"
else
  page="http://127.0.0.1:$PORT/homo"
  use_local="http"
  source="local http"
fi
query=""
if [ -z "$OPEN_PAGE" ]; then
  if [ -n "$encoded" ]; then
    query="t=${encoded}"
  fi
  if [ -n "$encoded_target" ]; then
    [ -n "$query" ] && query="${query}&"
    query="${query}url=${encoded_target}"
  fi
  if [ -n "$query" ]; then
    page="${page}?${query}"
  fi
fi

browser=""
for candidate in chromium google-chrome chromium-browser; do
  if command -v "$candidate" >/dev/null 2>&1; then
    browser="$(command -v "$candidate")"
    break
  fi
done

if [ -z "$browser" ]; then
  if command -v xdg-open >/dev/null 2>&1; then
    setsid xdg-open "$page" >/dev/null 2>&1 9>&- &
    log "Chromium not found; opened HoMo in the default browser"
    exit 0
  fi
  show_error "Chromium or Google Chrome is needed for the HoMo app window."
  exit 1
fi

mkdir -p "$PROFILE"
args=(
  "--app=$page"
  "--user-data-dir=$PROFILE"
  "--class=HoMoBrowser"
  "--name=HoMoBrowser"
  "--window-size=1380,900"
  "--no-first-run"
  "--no-default-browser-check"
  "--disable-sync"
  "--password-store=basic"
  "--disable-features=TranslateUI"
  "--hide-crash-restore-bubble"
)
if [ "$use_local" = "https" ]; then
  # Only this isolated profile is launched with this flag. Prefer the tunnel
  # path above whenever it is available.
  args+=("--ignore-certificate-errors")
fi

setsid "$browser" "${args[@]}" >> "$LOG" 2>&1 9>&- &
log "opened HoMo Browser via $source"
exit 0
