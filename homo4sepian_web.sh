#!/usr/bin/env bash
# homo4sepian_web.sh - a fresh Sepian web session for every login.
#
# HoMo 4 Sepian is a session, not a window: opening it starts a new
# sepian_web.py and a new Cloudflare quick tunnel, then saves and emails the
# tokenised link. The previous server and tunnel are stopped first.
#
# start_homo_wayland.sh runs this in the background. It never blocks the
# desktop and never takes the session down: the view retries until the web
# server answers, and a failed tunnel is only a log line.
set -u

cd "$(dirname "$0")" || exit 0
ROOT="$PWD"
LOG="$ROOT/logs/homo4sepian.log"
LAUNCH_LOG="$ROOT/logs/launch_web.log"
TOKEN_FILE="$HOME/sepian_server_mount/web_token"
PY="$ROOT/venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3 || true)"
mkdir -p "$ROOT/logs"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

# One fresh start per login. The lock is closed for the long-lived web and
# tunnel processes, or they would hold it for the whole session.
exec 9>"$ROOT/logs/homo4sepian_web.lock"
if command -v flock >/dev/null 2>&1 && ! flock -n 9; then
  log "a fresh Sepian web start is already running; leaving it alone"
  exit 0
fi

log "starting a fresh Sepian web server and Cloudflare tunnel"
out="$(timeout 240 ./run_sepian.sh start 9>&- 2>&1)"
rc=$?

# The "lan" line contains the web token; keep it out of the launch log.
printf '%s\n' "$out" | grep -v '^lan ' >> "$LAUNCH_LOG" 2>/dev/null || true

url="$(printf '%s\n' "$out" \
  | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | tail -n 1 || true)"
if [ "$rc" -ne 0 ] || [ -z "$url" ]; then
  log "fresh Sepian web start failed (exit $rc); see $LAUNCH_LOG"
  exit 1
fi

token=""
if [ -r "$TOKEN_FILE" ]; then
  IFS= read -r token < "$TOKEN_FILE" || true
  token="${token%$'\r'}"
fi
if [ -z "$token" ] || [ -z "$PY" ]; then
  log "new tunnel $url is up, but the web token or python is missing; not emailing"
  exit 1
fi

encoded="$("$PY" -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$token" 2>/dev/null || true)"
if [ -z "$encoded" ]; then
  log "new tunnel $url is up, but the token could not be encoded; not emailing"
  exit 1
fi

page="${url%/}/?t=${encoded}"
if ./sepian_link.sh "$page" 9>&- >>"$LAUNCH_LOG" 2>&1; then
  log "new tunnel $url; tokenised link saved and passed to the mailer"
else
  log "new tunnel $url; tokenised link saved, email helper failed"
fi
exit 0
