#!/usr/bin/env bash
# Start the Sepian image service on the model box, using the apps venv that
# already runs the other services (the venv has no system torch).
#
#     ./start_image_server.sh
#     SEPIAN_IMAGE_VENV=/some/other/venv ./start_image_server.sh
#     ADAM_IMAGE_TOKEN=secret ./start_image_server.sh   # optional shared secret
set -u

VENV="${SEPIAN_IMAGE_VENV:-$HOME/apps/venv}"
PY="$VENV/bin/python"
PORT="${SEPIAN_IMAGE_PORT:-8077}"
HERE="$(cd "$(dirname "$0")" && pwd)"
LOG="$HOME/image_server.log"

if [ ! -x "$PY" ]; then
  echo "No python at $PY" >&2
  echo "Set SEPIAN_IMAGE_VENV to the venv that has diffusers installed." >&2
  exit 1
fi

health() {
  if [ -n "${ADAM_IMAGE_TOKEN:-}" ]; then
    curl -s -m 2 -H "X-Image-Token: $ADAM_IMAGE_TOKEN" "http://127.0.0.1:$PORT/health"
  else
    curl -s -m 2 "http://127.0.0.1:$PORT/health"
  fi
}

if health >/dev/null 2>&1; then
  echo "already running on port $PORT"
  health; echo
  exit 0
fi

cd "$HERE" || exit 1
args=(adam_image_server.py --host 0.0.0.0 --port "$PORT")
if [ -n "${ADAM_IMAGE_TOKEN:-}" ]; then
  args+=(--token "$ADAM_IMAGE_TOKEN")
fi

nohup "$PY" "${args[@]}" >>"$LOG" 2>&1 &
echo "started pid $! — logging to $LOG"

for _ in $(seq 1 30); do
  if body="$(health 2>/dev/null)" && [ -n "$body" ]; then
    echo "healthy: $body"
    exit 0
  fi
  sleep 1
done

echo "no answer on port $PORT after 30s; last log lines:" >&2
tail -n 8 "$LOG" >&2
exit 1
