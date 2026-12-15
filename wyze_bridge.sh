#!/usr/bin/env bash
# The Wyze bridge that gives Sepian a real camera stream.
#
# wyze-sdk (what the /wyze page signs in with) can list cameras and switch
# them on or off, but Wyze's cloud API gives it no video. This runs
# IDisposable/docker-wyze-bridge 4.x, which speaks Wyze's P2P protocols
# (TUTK, Gwell) and falls back to Wyze's WebRTC backend for cameras whose
# firmware disabled TUTK. Wyze Cam v4 on 4.52.9.x does exactly that: the
# older Python bridge (mrlt8 2.10.3) connects, then dies with
# "IOTC_ER_TIMEOUT" and never publishes a frame.
#
# Each camera is republished as RTSP on 127.0.0.1:8554, which the Wyze
# page's Live button pulls (Sepian relays it to the browser as MJPEG).
#
# Talkback uses the same session. The image's go2rtc offers the Wyze audio
# track as recvonly, so there is no track to send speech on and a second KVS
# session stays silent. tools/go2rtc-wyze-talkback is go2rtc 1.9.14 with that
# m-line offered as sendrecv; it is mounted over the image's binary below.
# Rebuild it with tools/build_wyze_go2rtc.sh if it is missing.
#
#   ./wyze_bridge.sh login    asks for the Wyze password once, writes the env file
#   ./wyze_bridge.sh start    creates (or replaces) and starts the container
#   ./wyze_bridge.sh stop
#   ./wyze_bridge.sh restart
#   ./wyze_bridge.sh status
#   ./wyze_bridge.sh logs [lines]
#   ./wyze_bridge.sh update   pulls the newest image and recreates the container
#
# Credentials live in ~/sepian_server_mount/wyze_bridge.env (mode 0600):
#
#   WYZE_EMAIL=you@example.com
#   WYZE_PASSWORD=your-wyze-password
#   WYZE_API_ID=the-uuid-from-the-developer-console
#   WYZE_API_KEY=the-long-key-from-the-developer-console
#
# `login` copies the email, API ID and API key out of
# ~/sepian_server_mount/wyze_token.json (written when you signed in on the
# /wyze page) and only asks for the password. The API pair itself comes from
# developer-api-console.wyze.com.
#
# Only loopback ports are published, so nothing on the LAN can reach the
# bridge or its streams.
set -u

cd "$(dirname "$0")" || exit 1

NAME="sepian-wyze-bridge"
IMAGE="idisposablegithub365/wyze-bridge:latest"
ENV_FILE="${HOME}/sepian_server_mount/wyze_bridge.env"
TOKEN_FILE="${HOME}/sepian_server_mount/wyze_token.json"
VOLUME="sepian_wyze_bridge_config"

die() { printf '%s\n' "$*" >&2; exit 1; }

py() {
  if [ -x ./venv/bin/python ]; then ./venv/bin/python "$@"; else python3 "$@"; fi
}

require_docker() {
  command -v docker >/dev/null 2>&1 || die \
"docker is not installed. Install it once with:
  sudo apt-get install -y docker.io
  sudo systemctl enable --now docker
Then run this script again."
  docker info >/dev/null 2>&1 || die \
"docker is installed but not running (or this user cannot use it).
Try: sudo systemctl start docker
then: sudo usermod -aG docker \"$USER\"   # log out and back in once"
}

container_exists() {
  docker inspect "$NAME" >/dev/null 2>&1
}

create_container() {
  local mounts=()
  if [ -f tools/go2rtc-wyze-talkback ]; then
    mounts=(-v "$PWD/tools/go2rtc-wyze-talkback:/usr/local/bin/go2rtc:ro")
  fi
  docker volume create "$VOLUME" >/dev/null 2>&1 || true
  docker run -d --name "$NAME" --restart unless-stopped \
    -p 127.0.0.1:5080:5080 -p 127.0.0.1:1984:1984 -p 127.0.0.1:8554:8554 \
    -p 127.0.0.1:8888:8888 -p 127.0.0.1:8889:8889 \
    -p 127.0.0.1:8189:8189/udp \
    "${mounts[@]}" \
    -v "${VOLUME}:/config" \
    -v "${HOME}/sepian_server_mount/wyze_audio:/media/wyze_audio:ro" \
    --env-file "$ENV_FILE" \
    -e BRIDGE_AUTH=false \
    -e LOG_LEVEL=info \
    -e MODEL_OVERRIDES=HL_CAM4:is_webrtc=true \
    "$IMAGE" >/dev/null || die "could not create $NAME"
}

case "${1:-start}" in
  login)
    [ -r "$TOKEN_FILE" ] || die \
"No $TOKEN_FILE yet. Open Sepian's Wyze page (/wyze) and sign in once — it
saves the account email, API ID and API key there, and this script reuses them."
    creds=$(py - "$TOKEN_FILE" <<'PY'
import json, sys
with open(sys.argv[1]) as fh:
    data = json.load(fh)
for key in ("email", "key_id", "api_key"):
    print(str(data.get(key) or "").replace("\n", " "))
PY
) || die "Could not read $TOKEN_FILE."
    { IFS= read -r email; IFS= read -r api_id; IFS= read -r api_key; } <<<"$creds"
    [ -n "$email" ] && [ -n "$api_id" ] && [ -n "$api_key" ] || die \
"$TOKEN_FILE is missing the account email, the API ID or the API key.
Sign in on Sepian's /wyze page again, then rerun this."
    password=""
    if [ -r "$ENV_FILE" ]; then
      password=$(sed -n 's/^WYZE_PASSWORD=//p' "$ENV_FILE" | head -n 1)
    fi
    printf 'Wyze password for %s (Enter keeps the saved one): ' "$email"
    IFS= read -rs typed || true
    printf '\n'
    [ -n "${typed:-}" ] && password="$typed"
    [ -n "$password" ] || die "No password entered."
    umask 077
    {
      printf 'WYZE_EMAIL=%s\n' "$email"
      printf 'WYZE_PASSWORD=%s\n' "$password"
      printf 'WYZE_API_ID=%s\n' "$api_id"
      printf 'WYZE_API_KEY=%s\n' "$api_key"
    } >"$ENV_FILE" || die "could not write $ENV_FILE"
    chmod 600 "$ENV_FILE"
    echo "Saved $ENV_FILE (0600)."
    echo "Next: ./wyze_bridge.sh start"
    ;;
  start)
    require_docker
    [ -f "$ENV_FILE" ] || die \
"No Wyze credentials yet. Run ./wyze_bridge.sh login first — it asks for the
Wyze password once and reuses the API ID/key Sepian already saved."
    if container_exists; then
      current=$(docker inspect --format '{{.Config.Image}}' "$NAME" 2>/dev/null)
      if [ "$current" = "$IMAGE" ]; then
        docker start "$NAME" >/dev/null || die "could not start $NAME"
        echo "Wyze bridge started."
        exit 0
      fi
      echo "Replacing the old bridge ($current): that build cannot stream this"
      echo "camera's firmware, which needs Wyze's WebRTC path."
      docker rm -f "$NAME" >/dev/null || die "could not remove the old $NAME"
    fi
    create_container
    echo "Wyze bridge created."
    echo "  Web UI:  http://127.0.0.1:5080"
    echo "  go2rtc:  http://127.0.0.1:1984 (loopback only)"
    echo "  RTSP:    rtsp://127.0.0.1:8554/<camera_name>"
    echo "  HLS:     http://127.0.0.1:8888/<camera_name>"
    echo "Streaming starts a few seconds after launch (WebRTC fallback included)."
    echo "Press Live in Sepian's Wyze page; ./wyze_bridge.sh logs shows progress."
    ;;
  update)
    require_docker
    docker pull "$IMAGE" >/dev/null || die "could not pull $IMAGE"
    [ -f "$ENV_FILE" ] || die "No $ENV_FILE. Run ./wyze_bridge.sh login first."
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    create_container
    echo "Wyze bridge updated and recreated."
    ;;
  stop)
    require_docker
    container_exists || die "$NAME does not exist yet."
    docker stop "$NAME" >/dev/null && echo "Wyze bridge stopped."
    ;;
  restart)
    require_docker
    container_exists || die "$NAME does not exist yet."
    docker restart "$NAME" >/dev/null && echo "Wyze bridge restarted."
    ;;
  status)
    require_docker
    container_exists || die "$NAME does not exist yet."
    docker ps -a --filter "name=^/${NAME}$" \
      --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}'
    [ -f "$ENV_FILE" ] && echo "credentials: $ENV_FILE" \
      || echo "credentials: missing (run ./wyze_bridge.sh login)"
    ;;
  logs)
    require_docker
    container_exists || die "$NAME does not exist yet."
    docker logs --tail "${2:-80}" "$NAME"
    ;;
  *)
    printf '%s\n' "usage: $0 {login|start|stop|restart|status|logs|update}" >&2
    exit 2
    ;;
esac
