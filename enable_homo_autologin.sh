#!/bin/bash
# enable_homo_autologin.sh - make HoMo the session a display manager starts.
#
# Run as root (it writes /etc/gdm3 and the AccountsService user record):
#
#   sudo ./enable_homo_autologin.sh          # configure and switch in 45 s
#   sudo ./enable_homo_autologin.sh --now    # switch after 10 s instead
#
# It backs up anything it replaces, then restarts gdm so the new settings are
# read; gdm then signs the target user in with HoMo, with no GNOME session
# anywhere. The target user is $SUDO_USER when run with sudo, else the current
# user.
set -u

TARGET_USER="${SUDO_USER:-$(id -un)}"
TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
[ -n "$TARGET_HOME" ] || TARGET_HOME="/home/$TARGET_USER"
CONF=/etc/gdm3/custom.conf
ACCOUNT="/var/lib/AccountsService/users/$TARGET_USER"
STAMP="$(date +%Y%m%d-%H%M%S)"
DELAY=45
[ "${1:-}" = "--now" ] && DELAY=10

if [ "$(id -u)" != 0 ]; then
  echo "This script writes system configuration; run it as root." >&2
  exit 1
fi

# 1. GDM signs the user in without showing the greeter.
[ -f "$CONF" ] && cp -a "$CONF" "$CONF.before-homo-$STAMP"
cat > "$CONF" <<EOF
[daemon]
# Added for HoMo: sign in straight away, and the session chosen for this user
# (AccountsService Session=homo) is the one that runs.
AutomaticLoginEnable=true
AutomaticLogin=$TARGET_USER
EOF

# 2. The session that user gets: the HoMo desktop entry in /usr/share/xsessions.
mkdir -p /var/lib/AccountsService/users
[ -f "$ACCOUNT" ] && cp -a "$ACCOUNT" "$ACCOUNT.before-homo-$STAMP"
[ -s "$ACCOUNT" ] || printf '[User]\n' > "$ACCOUNT"
/usr/bin/python3 - "$ACCOUNT" <<'PY'
import pathlib
import re
import sys

path = pathlib.Path(sys.argv[1])
text = path.read_text()
if not re.search(r"^\[User\]", text, re.M):
    text = "[User]\n" + text
if re.search(r"^Session=.*$", text, re.M):
    text = re.sub(r"^Session=.*$", "Session=homo", text, count=1, flags=re.M)
else:
    text = re.sub(r"^\[User\]\s*$", "[User]\nSession=homo", text, count=1, flags=re.M)
path.write_text(text)
PY
chmod 644 "$ACCOUNT"
chown root:root "$ACCOUNT"

# 3. Older GDM builds read the session from ~/.dmrc; harmless elsewhere.
printf '[Desktop Entry]\nSession=homo\n' > "$TARGET_HOME/.dmrc"
chown "$TARGET_USER:$TARGET_USER" "$TARGET_HOME/.dmrc"

echo "gdm will now sign $TARGET_USER in with the HoMo session."
echo "  $CONF"
sed -n '1,8p' "$CONF"
echo "  $ACCOUNT (Session=homo)"

# 4. Let the message on screen finish, then hand the seat to the new session.
#    Restarting gdm makes it read the new configuration; the session it was
#    running (GNOME) goes away with it, so nothing of GNOME is left behind.
setsid bash -c "sleep $DELAY; systemctl restart gdm; sleep 8; \
  loginctl terminate-session 2 >/dev/null 2>&1 || true" \
  >/tmp/homo-switch.log 2>&1 </dev/null &
echo "switching in ${DELAY}s; progress in /tmp/homo-switch.log"
