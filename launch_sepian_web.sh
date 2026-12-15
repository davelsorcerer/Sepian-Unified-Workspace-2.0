#!/usr/bin/env bash
# One-click launcher for the Sepian browser interface.
#
# Restarts sepian_web.py with a fresh Cloudflare quick tunnel, reads the
# saved web token, and opens the tokenised page in the HoMo Browser app
# window (falling back to the default browser if Chromium is unavailable).
# Designed for a GNOME .desktop entry, so failures are shown with zenity
# rather than a terminal that nobody sees.
set -u

cd "$(dirname "$0")" || exit 1
mkdir -p logs
LOG="logs/launch_web.log"
LOCK="logs/launch_web.lock"
GMAIL_PASSWORD_FILE="$HOME/sepian_server_mount/gmail_app_password"
GMAIL_ADDRESS="davelsorcerer@gmail.com"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

splash=""
cleanup_splash() {
  if [ -n "$splash" ] && kill -0 "$splash" 2>/dev/null; then
    kill "$splash" 2>/dev/null || true
    wait "$splash" 2>/dev/null || true
  fi
  splash=""
}

show_error() {
  cleanup_splash
  log "ERROR: $1"
  if command -v zenity >/dev/null 2>&1; then
    zenity --error --title="Sepian Web" --text="$1" --width=600 >/dev/null 2>&1 || true
  elif command -v xmessage >/dev/null 2>&1; then
    xmessage -center "$1" >/dev/null 2>&1 || true
  else
    printf '%s\n' "$1" >&2
  fi
}

show_warning() {
  log "WARNING: $1"
  if command -v zenity >/dev/null 2>&1; then
    zenity --warning --title="Sepian Web" --text="$1" --timeout=12 \
      >/dev/null 2>&1 9>&- &
  elif command -v xmessage >/dev/null 2>&1; then
    xmessage -center "$1" >/dev/null 2>&1 9>&- &
  fi
}

wait_for_local_web() {
  log "web not ready yet; waiting up to 60s"
  local deadline=$((SECONDS + 60))
  local code base
  while [ "$SECONDS" -lt "$deadline" ]; do
    for base in https://127.0.0.1:8765 http://127.0.0.1:8765; do
      code="$(curl -k --max-time 2 -s -o /dev/null -w '%{http_code}' "$base/" 2>/dev/null || true)"
      case "$code" in
        2??|401|403) web_code="$code"; return 0 ;;
      esac
    done
    sleep 1
  done
  return 1
}

trap cleanup_splash EXIT

exec 9>"$LOCK"
if ! flock -n 9; then
  log "another launch is already running; ignored"
  exit 0
fi

if command -v zenity >/dev/null 2>&1; then
  zenity --progress --pulse --no-cancel --title="Sepian Web" \
    --text="Starting the web server and the Cloudflare tunnel…" \
    >/dev/null 2>&1 9>&- &
  splash=$!
fi

# fd 9 is closed for the child: the long-lived web/tunnel processes must not
# inherit the launch lock, or every later click would look like a duplicate.
out="$(timeout 240 ./run_sepian.sh 9>&- 2>&1)"
rc=$?
printf '%s\n' "$out" >> "$LOG"

# sepian6.com is the named tunnel's fixed address; a trycloudflare URL only
# appears when no named tunnel is configured on this machine.
url="$(printf '%s\n' "$out" | grep -oE 'https://([a-z0-9-]+\.trycloudflare\.com|(www\.)?sepian6\.com)' | tail -n 1 || true)"
web_code="$(printf '%s\n' "$out" | sed -n 's/.*http=\([0-9][0-9][0-9]\).*/\1/p' | tail -n 1 || true)"

if [ "$rc" -ne 0 ]; then
  show_error "Sepian Web could not start (launcher exit $rc).

$(printf '%s\n' "$out" | tail -n 8)"
  exit 1
fi

case "$web_code" in
  2??|401|403) ;;
  *)
    if ! wait_for_local_web; then
      show_error "Sepian's local web server did not come up (HTTP ${web_code:-unknown}).
See logs/sepian_web.log."
      exit 1
    fi
    ;;
esac

if [ -z "$url" ]; then
  show_error "Cloudflare did not return a tunnel URL.
See logs/cloudflared.log."
  exit 1
fi

token="${SEPIAN_WEB_TOKEN:-}"
if [ -z "$token" ] && [ -r "$HOME/sepian_server_mount/web_token" ]; then
  IFS= read -r token < "$HOME/sepian_server_mount/web_token" || true
fi
token="${token%$'\r'}"
if [ -z "$token" ]; then
  show_error "The Sepian web token is missing.

Expected: ~/sepian_server_mount/web_token"
  exit 1
fi

encoded="$(./venv/bin/python -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$token" 2>/dev/null)" || encoded=""
if [ -z "$encoded" ]; then
  show_error "Could not prepare the Sepian web token for the browser."
  exit 1
fi

page="${url%/}/?t=${encoded}"
page_code=""
for _ in $(seq 1 60); do
  page_code="$(curl -k --max-time 5 -s -o /dev/null -w '%{http_code}' "$page" 2>/dev/null || true)"
  [ "$page_code" = "200" ] && break
  sleep 1
done
if [ "$page_code" != "200" ]; then
  show_error "The Cloudflare tunnel is up, but the page did not load (HTTP ${page_code:-unknown}).

$url"
  exit 1
fi

cleanup_splash
# Use HoMo Browser's standalone Chromium window and profile by default. The
# launcher accepts the exact tokenised page, so the window shows Sepian's
# chat UI rather than HoMo's start page. It falls back to xdg-open itself.
if ! ./launch_homo_browser.sh --page "$page" >/dev/null 2>&1; then
  show_error "The page is ready, but HoMo Browser could not be opened.

Open: $url
Token: ~/sepian_server_mount/web_token"
  exit 1
fi

log "opened ${url} in HoMo Browser with the saved token"
# Record the new link and email it when Gmail is set up. This never prompts:
# the old password dialog turned every launch into a question, so the link
# email is now unconditional and one-time setup moved to set_gmail_password.sh.
./sepian_link.sh "$page" >/dev/null 2>&1 || log "link helper failed"
exit 0
