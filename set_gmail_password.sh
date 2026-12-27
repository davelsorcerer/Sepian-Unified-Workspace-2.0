#!/usr/bin/env bash
# One-time setup for the link email. Run it in a terminal:
#
#     ./set_gmail_password.sh
#
# Paste a 16-character Gmail App Password (Google Account -> Security ->
# App passwords; 2-Step Verification must be on). Set SEPIAN_GMAIL_ADDRESS to
# skip the address prompt. The launcher then emails the new web link on every
# start without asking anything.
set -u
cd "$(dirname "$0")" || exit 1

ADDRESS="${SEPIAN_GMAIL_ADDRESS:-}"
if [ -z "$ADDRESS" ]; then
  printf 'Gmail address: '
  IFS= read -r ADDRESS || { printf '\n'; exit 1; }
  [ -n "$ADDRESS" ] || { echo "No Gmail address given." >&2; exit 1; }
fi
FILE="$HOME/sepian_server_mount/gmail_app_password"
mkdir -p "$(dirname "$FILE")" || exit 1

printf 'Gmail App Password for %s (16 characters, spaces are ignored): ' "$ADDRESS"
IFS= read -rs pass || { printf '\n'; exit 1; }
printf '\n'
pass="$(printf '%s' "$pass" | tr -d '[:space:]')"
if [ "${#pass}" -ne 16 ]; then
  echo "That was ${#pass} characters after removing spaces; Gmail App Passwords are 16." >&2
  exit 1
fi
( umask 077; printf '%s\n' "$pass" > "$FILE" ) || exit 1
unset pass
chmod 600 "$FILE" 2>/dev/null || true
echo "Saved to $FILE. The launcher will email the new link on every start."
