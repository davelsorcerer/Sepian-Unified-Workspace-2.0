#!/usr/bin/env bash
# homo4sepian_outputs.sh - arrange the screens the way GNOME has them.
#
# GNOME reads ~/.config/monitors.xml; labwc does not. Left alone, the TV comes
# up landscape and the desktop spans 3286x1080 instead of 2446x1920. The
# layout here is the one in monitors.xml:
#
#   HDMI-A-1 (the TV)   rotated left, 1080x1920, at 0,0, primary
#   LVDS-1 (laptop)     1366x768, at 1080,0
#
# wlr-randr talks to the compositor over wlr-output-management, so this only
# works while labwc is running. start_homo_wayland.sh calls it before the view
# opens a window.
#
# A single call is not enough. On some logins labwc's first DRM commit is
# still pending when this runs, and the rotation is rejected with
# "Device or resource busy" (the TV then stays landscape). Each change is
# retried, and success is judged by reading the output state back rather
# than by wlr-randr's exit status.
set -u

cd "$(dirname "$0")" || exit 0
LOG="$PWD/logs/homo4sepian.log"
mkdir -p "$PWD/logs"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

if ! command -v wlr-randr >/dev/null 2>&1; then
  log "wlr-randr is not installed; leaving the screens as labwc found them"
  exit 0
fi

# First value of an output property: "Transform: 90" -> 90.
field_of() {
  wlr-randr --output "$1" 2>/dev/null \
    | sed -n "s/^[[:space:]]*$2:[[:space:]]*//p" | head -n 1
}

# The DRM outputs can take a moment to appear at login.
outputs=""
for _ in $(seq 1 80); do
  outputs="$(wlr-randr 2>/dev/null | awk '/^[^[:space:]]/ {print $1}')"
  [ -n "$outputs" ] && break
  sleep 0.25
done

if [ -z "$outputs" ]; then
  log "no outputs reported by wlr-randr; leaving the screens alone"
  exit 0
fi

tv="$(printf '%s\n' "$outputs" | grep -m1 -E '^HDMI')"
panel="$(printf '%s\n' "$outputs" | grep -m1 -E '^(LVDS|eDP)')"

# Give labwc's initial modeset a moment to finish before rotating it.
sleep 1

if [ -n "$tv" ]; then
  rotated=0
  for attempt in $(seq 1 12); do
    wlr-randr --output "$tv" --on --transform 90 --pos 0,0 >>"$LOG" 2>&1
    if [ "$(field_of "$tv" Transform)" = "90" ]; then
      log "TV $tv rotated left (portrait) at 0,0 (attempt $attempt)"
      rotated=1
      break
    fi
    sleep 0.5
  done
  [ "$rotated" = 1 ] || log "could not rotate $tv after 12 attempts; it stays landscape"
else
  log "no HDMI output found; leaving the TV as labwc found it"
fi

# Place the laptop beside whatever the TV actually is: 1080 wide when the
# rotation took effect, 1920 wide when it did not (placing it at 1080 over a
# landscape TV would overlap half the screen).
if [ -n "$panel" ]; then
  if [ -n "$tv" ] && [ "$(field_of "$tv" Transform)" != "90" ]; then
    position="1920,0"
  elif [ -n "$tv" ]; then
    position="1080,0"
  else
    position="0,0"
  fi

  placed=0
  for attempt in $(seq 1 12); do
    wlr-randr --output "$panel" --on --pos "$position" >>"$LOG" 2>&1
    if [ "$(field_of "$panel" Position)" = "$position" ]; then
      log "laptop panel $panel placed at $position (attempt $attempt)"
      placed=1
      break
    fi
    sleep 0.5
  done
  [ "$placed" = 1 ] || log "could not position $panel after 12 attempts"
else
  log "no laptop panel output found"
fi

exit 0
