#!/usr/bin/env bash
# Turn an Ubuntu/Debian laptop into the Shelburne Falls TURN relay.
#
# Fill in the values below, copy this folder to the laptop, then run:
#     sudo ./setup_coturn.sh
#
# It installs coturn, writes /etc/turnserver.conf from turnserver.conf beside
# this script, stops the laptop from sleeping when the lid closes, opens the
# firewall, and starts the service. It never prints the shared secret.
set -euo pipefail

# ---- fill these in --------------------------------------------------------
PUBLIC_IP="auto"            # "auto" looks it up; or paste the router's WAN IP
LAN_IP="10.0.0.245"         # this laptop's fixed address on your network
SHARED_SECRET=""            # openssl rand -hex 32, or leave empty and use secret.txt
REALM="turn.sepian6.com"    # the name players' browsers will use
# ---------------------------------------------------------------------------

MIN_PORT=49160
MAX_PORT=49200

HERE="$(cd "$(dirname "$0")" && pwd)"
CONF_SRC="$HERE/turnserver.conf"
CONF_DST=/etc/turnserver.conf

# A secret.txt beside this script is read when SHARED_SECRET above is empty,
# so the secret never has to be pasted into this file.
if [ -z "$SHARED_SECRET" ] && [ -s "$HERE/secret.txt" ]; then
  SHARED_SECRET="$(tr -d '[:space:]' < "$HERE/secret.txt")"
fi

die() { echo "setup: $*" >&2; exit 1; }
step() { echo "==> $*"; }

[ "$(id -u)" -eq 0 ] || die "run me with sudo"
[ -f "$CONF_SRC" ] || die "turnserver.conf must sit next to this script"
[ -n "$LAN_IP" ] || die "set LAN_IP at the top of this script"
[ -n "$SHARED_SECRET" ] || die "set SHARED_SECRET at the top (openssl rand -hex 32)"
[ "${#SHARED_SECRET}" -ge 24 ] || die "SHARED_SECRET is too short; use at least 24 characters"

if command -v ip >/dev/null 2>&1 && ! ip -4 addr show | grep -qw "$LAN_IP"; then
  echo "setup: warning: $LAN_IP is not on any interface right now." >&2
  echo "       Set it as a static/reserved address before calls will work." >&2
fi

if [ "$PUBLIC_IP" = "auto" ]; then
  step "looking up the public IP"
  PUBLIC_IP="$(curl -fsS --max-time 8 https://api.ipify.org || true)"
  [ -n "$PUBLIC_IP" ] || die "could not discover the public IP; set PUBLIC_IP by hand"
fi
case "$PUBLIC_IP" in
  *[!0-9.]*|"") die "PUBLIC_IP does not look like an IPv4 address" ;;
esac

step "installing coturn"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq coturn curl iproute2

step "keeping the lid open and the machine awake"
touch /etc/systemd/logind.conf
sed -i 's/^#\?HandleLidSwitch=.*/HandleLidSwitch=ignore/' /etc/systemd/logind.conf
sed -i 's/^#\?HandleLidSwitchExternalPower=.*/HandleLidSwitchExternalPower=ignore/' /etc/systemd/logind.conf
grep -q '^HandleLidSwitch=ignore' /etc/systemd/logind.conf || echo 'HandleLidSwitch=ignore' >> /etc/systemd/logind.conf
systemctl restart systemd-logind || true
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target >/dev/null 2>&1 || true

step "enabling the relay service"
touch /etc/default/coturn
sed -i 's/^#\?TURNSERVER_ENABLED=.*/TURNSERVER_ENABLED=1/' /etc/default/coturn
grep -q '^TURNSERVER_ENABLED=1' /etc/default/coturn || echo 'TURNSERVER_ENABLED=1' >> /etc/default/coturn

step "writing $CONF_DST"
old_umask="$(umask)"
umask 077
sed -e "s|__PUBLIC_IP__|$PUBLIC_IP|g" \
    -e "s|__LAN_IP__|$LAN_IP|g" \
    -e "s|__SHARED_SECRET__|$SHARED_SECRET|g" \
    -e "s|__REALM__|$REALM|g" \
    -e "s|__MIN_PORT__|$MIN_PORT|g" \
    -e "s|__MAX_PORT__|$MAX_PORT|g" \
    "$CONF_SRC" > "$CONF_DST"
umask "$old_umask"
chown root:turnserver "$CONF_DST" 2>/dev/null || chown root:root "$CONF_DST"
chmod 640 "$CONF_DST"
grep -q '__' "$CONF_DST" && die "a placeholder was left in $CONF_DST"

step "opening the firewall"
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow 3478/udp >/dev/null
  ufw allow 3478/tcp >/dev/null
  ufw allow "$MIN_PORT:$MAX_PORT"/udp >/dev/null
  echo "    ufw: 3478/udp, 3478/tcp and $MIN_PORT-$MAX_PORT/udp allowed"
else
  echo "    ufw is not active, so there is nothing to open here"
fi

step "starting coturn"
systemctl enable coturn >/dev/null 2>&1 || true
systemctl restart coturn
sleep 1
systemctl is-active --quiet coturn || die "coturn did not start; check: journalctl -u coturn -n 40"

step "checking the relay answers on its LAN address"
if command -v turnutils_stunclient >/dev/null 2>&1; then
  timeout 6 turnutils_stunclient -p 3478 "$LAN_IP" >/dev/null 2>&1 \
    && echo "    STUN answered on $LAN_IP:3478" \
    || echo "    warning: no STUN reply on $LAN_IP:3478 yet (journalctl -u coturn)"
fi

cat <<EOF

relay is running.
  public IP : $PUBLIC_IP
  LAN IP    : $LAN_IP
  realm     : $REALM
  ports     : 3478/udp, 3478/tcp, $MIN_PORT-$MAX_PORT/udp

next steps:
  1. On the router: reserve $LAN_IP for this laptop, then forward
     3478/udp, 3478/tcp and $MIN_PORT-$MAX_PORT/udp to it.
  2. In Cloudflare DNS add an A record "$REALM" -> $PUBLIC_IP, proxy OFF.
  3. On the game server create .turn.env:

     GARY_TURN_URL="turn:$REALM:3478?transport=udp,turn:$REALM:3478?transport=tcp"
     GARY_TURN_SECRET="<the same secret you used here>"
     GARY_TURN_TTL="3600"

     then: ./launch_shelburne_site.sh restart
EOF
