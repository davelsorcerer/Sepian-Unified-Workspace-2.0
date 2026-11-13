#!/usr/bin/env bash
# Speak Adam's HoMo OS welcome after the graphical login session is ready.
# The clip is pre-generated with Adam's configured edge-tts voice so login
# never depends on the network or on Sepian being started yet.
set -u

ROOT="$(cd "$(dirname "$0")" && pwd)"
MP3="$ROOT/web/audio/welcome-homo-os.mp3"
WAV="$ROOT/web/audio/welcome-homo-os.wav"
LOG="$ROOT/logs/welcome_voice.log"
mkdir -p "$ROOT/logs"

log() {
  printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"
}

# XDG autostart runs when the session starts, but PipeWire/PulseAudio can
# still be bringing up the default sink. Wait briefly instead of losing the
# first login announcement to a race.
for _ in $(seq 1 40); do
  if ! command -v pactl >/dev/null 2>&1; then
    break
  fi
  if timeout 1 pactl info >/dev/null 2>&1; then
    break
  fi
  sleep 0.5
done

# Give GNOME a moment to finish laying out the session before speaking.
sleep 2

play_once() {
  if [ -s "$WAV" ] && command -v paplay >/dev/null 2>&1; then
    timeout 15 paplay "$WAV" >> "$LOG" 2>&1 && return 0
  fi
  if [ -s "$MP3" ] && command -v ffplay >/dev/null 2>&1; then
    timeout 20 ffplay -nodisp -autoexit -loglevel quiet "$MP3" \
      >> "$LOG" 2>&1 && return 0
  fi
  if [ -s "$WAV" ] && command -v pw-play >/dev/null 2>&1; then
    timeout 15 pw-play "$WAV" >> "$LOG" 2>&1 && return 0
  fi
  return 1
}

for attempt in 1 2 3; do
  if play_once; then
    log "played Adam's HoMo OS welcome"
    exit 0
  fi
  log "welcome playback attempt $attempt failed; retrying"
  sleep 2
done

log "could not play Adam's HoMo OS welcome"
# A missing audio device must not leave a stuck login autostart process.
exit 0
