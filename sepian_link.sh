#!/usr/bin/env bash
# Record the current Sepian link and email it through plugins.gmail_plugin when
# a Gmail App Password is configured. The sender and recipient come from
# plugins/plugin_config.json. Never prompts: a missing or invalid password is
# logged and skipped, so a launch can't be blocked by a dialog.
set -u
cd "$(dirname "$0")" || exit 1

LOG="logs/launch_web.log"
GMAIL_ADDRESS="${SEPIAN_GMAIL_ADDRESS:-}"
GMAIL_PASSWORD_FILE="$HOME/sepian_server_mount/gmail_app_password"
LINK_FILE="$HOME/sepian_server_mount/last_link.txt"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

page="${1:-}"
if [ -z "$page" ]; then
  log "link: no page given"
  exit 1
fi

# The newest link always lands on disk, so the TV side can read it even when
# mail is not set up. It carries the web token, so keep it private.
mkdir -p "$(dirname "$LINK_FILE")" 2>/dev/null
if ( umask 077; printf '%s\n' "$page" > "$LINK_FILE" ); then
  chmod 600 "$LINK_FILE" 2>/dev/null || true
else
  log "link: could not write $LINK_FILE"
fi

if [ ! -s "$GMAIL_PASSWORD_FILE" ] || [ ! -r "$GMAIL_PASSWORD_FILE" ]; then
  log "link: no Gmail App Password; skipped email (saved to $LINK_FILE)"
  exit 0
fi

secret="$(tr -d '[:space:]' < "$GMAIL_PASSWORD_FILE" 2>/dev/null || true)"
if [ "${#secret}" -ne 16 ]; then
  log "link: stored Gmail password is ${#secret} characters, not 16; skipped email"
  exit 0
fi
unset secret
chmod 600 "$GMAIL_PASSWORD_FILE" 2>/dev/null || true

out="$(printf '%s\n' "$page" | timeout 45 ./venv/bin/python -m plugins.gmail_plugin --url-stdin 2>&1)"
rc=$?
if [ "$rc" -eq 0 ]; then
  log "link: emailed to ${GMAIL_ADDRESS:-the configured Gmail recipient}"
  exit 0
fi
log "link: Gmail send failed (exit $rc)"
printf '%s\n' "$out" | tail -n 1 | sed -E 's#https?://[^ ]+#[link]#g' >> "$LOG"
exit 0
