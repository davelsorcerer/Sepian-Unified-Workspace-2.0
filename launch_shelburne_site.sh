#!/usr/bin/env bash
# Publish the Shelburne Falls game at https://shelburne.sepian6.com.
#
# Two pieces have to be up at the same time:
#   * gary_presence_server.py on 127.0.0.1:46080, serving exactly the game page
#     plus /presence, /roster, /wheel and /garden;
#   * the named Cloudflare tunnel "gary", whose ingress sends
#     shelburne.sepian6.com to that port (see ~/.cloudflared/config.yml).
#
# If either one is down Cloudflare answers the visitor with "error code: 1033",
# which means "this hostname's tunnel has no live connection".
#
# Both are started with setsid + nohup, so they keep running after the terminal
# or agent that launched them goes away. Use this script instead of starting
# them from an interactive shell.
set -u

cd "$(dirname "$0")" || exit 1
ROOT="$PWD"

# This script runs the live site, never a test. A stray GARY_ROSTER_FILE is
# exactly how a test run once swapped the public roster, so refuse it outright
# and pin the server to the live roster whatever the environment says.
LIVE_ROSTER="$HOME/.shelburne-roster.json"
if [ -n "${GARY_ROSTER_FILE:-}" ] && [ "$GARY_ROSTER_FILE" != "$LIVE_ROSTER" ]; then
  echo "refusing: GARY_ROSTER_FILE=$GARY_ROSTER_FILE" >&2
  echo "this script always runs the live site; unset GARY_ROSTER_FILE (tests start the server directly)" >&2
  exit 2
fi
export GARY_ROSTER_FILE="$LIVE_ROSTER"
# Optional video relay (TURN) for calls between strict networks. Put
# GARY_TURN_URL, GARY_TURN_USER and GARY_TURN_PASS in .turn.env; the server
# hands them to browsers through /ice and never writes them into the game.
if [ -f "$ROOT/.turn.env" ]; then
  . "$ROOT/.turn.env"
  export GARY_TURN_URL GARY_TURN_USER GARY_TURN_PASS GARY_TURN_SECRET GARY_TURN_TTL
  export GARY_CF_TURN_KEY GARY_CF_TURN_TOKEN GARY_CF_TURN_TTL GARY_CF_TURN_API
fi
# The Sepian cent store: STRIPE_SECRET_KEY (and STRIPE_WEBHOOK_SECRET) live in
# .store.env, never in the game page or the roster. GARY_APP_ORIGIN pins the
# address Stripe sends a buyer back to when the public host differs from Host.
if [ -f "$ROOT/.store.env" ]; then
  . "$ROOT/.store.env"
  export STRIPE_SECRET_KEY STRIPE_WEBHOOK_SECRET GARY_APP_ORIGIN
fi
GAME="$ROOT/plugins/gary_the_crystal_grabber.html"
# The 3D sequel (three.js is vendored in web/shelburne)
GAME3D="$ROOT/plugins/shelburne_falls_your_videogame.html"
WEB="$ROOT/web/shelburne"
PORT=46080
HOSTNAME_SITE="shelburne.sepian6.com"
TUNNEL="gary"
CLOUDFLARED="${CLOUDFLARED:-$HOME/.local/bin/cloudflared}"

SERVER_PID="$ROOT/logs/shelburne-server.pid"
SERVER_LOG="$ROOT/logs/shelburne-server.log"
TUNNEL_PID="$ROOT/logs/shelburne-tunnel.pid"
TUNNEL_LOG="$ROOT/logs/shelburne-tunnel.log"

mkdir -p "$ROOT/logs" "$WEB"

is_alive() {
  [ -f "$1" ] || return 1
  local pid
  pid="$(cat "$1" 2>/dev/null)"
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

local_ok() {
  curl -fsS -m 3 -o /dev/null "http://127.0.0.1:$PORT/" 2>/dev/null
}

public_ok() {
  curl -fsS -m 10 -o /dev/null "https://$HOSTNAME_SITE/" 2>/dev/null
}

start_server() {
  if is_alive "$SERVER_PID"; then
    echo "server: already running (pid $(cat "$SERVER_PID"))"
    return 0
  fi
  if local_ok; then
    echo "server: port $PORT already answered, leaving it alone"
    return 0
  fi
  if [ ! -f "$GAME" ]; then
    echo "server: missing $GAME" >&2
    return 1
  fi
  # Serve a dedicated folder that holds only the game, never the plugins
  # directory itself, so no other tooling is published.
  ln -sfn "$GAME" "$WEB/gary_the_crystal_grabber.html"
  [ -f "$GAME3D" ] && ln -sfn "$GAME3D" "$WEB/shelburne_falls_your_videogame.html"
  setsid nohup python3 "$ROOT/plugins/gary_presence_server.py" "$PORT" "$WEB" \
    >>"$SERVER_LOG" 2>&1 </dev/null &
  echo $! >"$SERVER_PID"

  for _ in $(seq 1 40); do
    if local_ok; then
      echo "server: started (pid $(cat "$SERVER_PID")) on http://127.0.0.1:$PORT"
      return 0
    fi
    sleep 0.25
  done
  echo "server: did not answer on port $PORT, see $SERVER_LOG" >&2
  return 1
}

start_tunnel() {
  if is_alive "$TUNNEL_PID"; then
    echo "tunnel: already running (pid $(cat "$TUNNEL_PID"))"
    return 0
  fi
  if [ ! -x "$CLOUDFLARED" ]; then
    echo "tunnel: cloudflared not found at $CLOUDFLARED" >&2
    return 1
  fi
  setsid nohup "$CLOUDFLARED" --no-autoupdate tunnel run "$TUNNEL" \
    >>"$TUNNEL_LOG" 2>&1 </dev/null &
  echo $! >"$TUNNEL_PID"
  echo "tunnel: started (pid $(cat "$TUNNEL_PID")) for $TUNNEL"
}

case "${1:-start}" in
  start)
    start_server || exit 1
    start_tunnel || exit 1
    for _ in $(seq 1 30); do
      if public_ok; then
        echo "site: https://$HOSTNAME_SITE is answering"
        exit 0
      fi
      sleep 1
    done
    echo "site: https://$HOSTNAME_SITE not answering yet; the tunnel may still be" >&2
    echo "      connecting. Check $TUNNEL_LOG, then run: $0 status" >&2
    exit 1
    ;;
  stop)
    for f in "$TUNNEL_PID" "$SERVER_PID"; do
      if is_alive "$f"; then
        pid="$(cat "$f")"
        kill "$pid" 2>/dev/null && echo "stopped pid $pid ($(basename "$f" .pid))"
        sleep 0.5
      fi
      rm -f "$f"
    done
    ;;
  restart)
    "$0" stop
    exec "$0" start
    ;;
  status)
    if local_ok; then
      echo "server: up on http://127.0.0.1:$PORT"
    else
      echo "server: DOWN (nothing answering on port $PORT)"
    fi
    if [ -x "$CLOUDFLARED" ] && "$CLOUDFLARED" tunnel info "$TUNNEL" 2>/dev/null | grep -q "linux_"; then
      echo "tunnel: connected to Cloudflare edge"
    else
      echo "tunnel: DOWN (no active connection for $TUNNEL)"
    fi
    if public_ok; then
      echo "site: https://$HOSTNAME_SITE is answering"
      exit 0
    fi
    echo "site: https://$HOSTNAME_SITE is NOT answering (visitors see error 1033)"
    exit 1
    ;;
  release)
    # Free a name whose ownership proof was lost (a cleared browser, a new
    # device, a fresh salt). The next browser that signs in with that name
    # claims it again, with whatever proof it can offer.
    name="${2:-}"
    if [ -z "$name" ]; then
      echo "usage: $0 release \"Character Name\"" >&2
      exit 2
    fi
    roster="${GARY_ROSTER_FILE:-$HOME/.shelburne-roster.json}"
    "$0" stop
    python3 - "$name" "$roster" <<'PY'
import json, os, sys
name = " ".join(sys.argv[1].split()).lower()
path = sys.argv[2]
data = json.load(open(path, encoding="utf-8"))
owners = data.get("owners") or {}
if name not in owners:
    print("release: that name had no recorded owner, nothing to free")
else:
    owners.pop(name)
    # Every trace of the old owner goes with it: the old per-device proof and
    # the record of a takeover, so the next sign-in claims a clean name.
    (data.get("legacy") or {}).pop(name, None)
    (data.get("taken") or {}).pop(name, None)
    data["portable"] = [k for k in (data.get("portable") or []) if k != name]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)
    print("release: " + name + " is free; the next sign-in claims it")
PY
    "$0" start
    ;;
  *)
    echo "usage: $0 {start|stop|restart|status|release \"Name\"}" >&2
    exit 2
    ;;
esac
