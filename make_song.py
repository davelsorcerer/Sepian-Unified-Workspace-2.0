#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_song.py - build Adam's "Ta-Doot" scat song as a WAV.

The lyric is the ta-doot line the user gave:

    ta doot doot doo doo | ta doot doot doot
    ta doot doot doo doo | ta doot doot doot
    ta doot doot doo doo | ta doot doot doo doo
    ta doot doot doot

A is the five-syllable line, B is the four-syllable line. The tune is a
small C-major scat: a low "ta", rising "doot"s and a falling "doo". A
formant voice sings the vowels; a bass, chord pad and shaker keep time.

Output: web/audio/ta_doot.wav (about 12 seconds, mono 44.1 kHz).
The web page plays it when the `singing` combo starts.

Usage:

    venv/bin/python make_song.py
"""

from __future__ import annotations

import math
import os
import wave

import numpy as np

SR = 44100
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "web", "audio", "ta_doot.wav")

# syllable -> (duration, MIDI note, vowel, onset consonant)
PHRASES = {
    "A": [("ta", 0.36, 55, "ah", "t"), ("doot", 0.24, 60, "oo", "d"),
          ("doot", 0.24, 64, "oo", "d"), ("doo", 0.27, 67, "oo", "d"),
          ("doo", 0.27, 64, "oo", "d")],
    "B": [("ta", 0.36, 55, "ah", "t"), ("doot", 0.24, 60, "oo", "d"),
          ("doot", 0.24, 64, "oo", "d"), ("doot", 0.24, 60, "oo", "d")],
}
PATTERN = "ABABAAB"          # the seven lines in the user's message
NOTE_GAP = 0.03
LINE_GAP = 0.16
LEAD = 0.25
TAIL = 0.70

FORMANTS = {
    "ah": ((800.0, 90.0, 1.00), (1150.0, 110.0, 0.55),
           (2800.0, 160.0, 0.22)),
    "oo": ((320.0, 70.0, 1.00), (850.0, 90.0, 0.50),
           (2400.0, 150.0, 0.20)),
}

RNG = np.random.default_rng(11)


def resonator(x, freq, bandwidth):
    """A two-pole formant resonator, one sample at a time."""
    r = math.exp(-math.pi * bandwidth / SR)
    a1 = 2.0 * r * math.cos(2.0 * math.pi * freq / SR)
    a2 = -r * r
    y = np.zeros_like(x)
    for n in range(2, len(x)):
        y[n] = (1.0 - r) * x[n] + a1 * y[n - 1] + a2 * y[n - 2]
    return y


def voice_note(duration, midi, vowel, onset):
    """One scat syllable: a buzzy glottal source through three formants."""
    n = int((duration + 0.06) * SR)
    t = np.arange(n) / SR
    freq = 440.0 * 2.0 ** ((midi - 69) / 12.0)
    vibrato = 1.0 + 0.012 * np.sin(2.0 * math.pi * 5.5 * t)
    phase = np.cumsum(2.0 * math.pi * freq * vibrato / SR)
    src = 2.0 * ((phase / (2.0 * math.pi)) % 1.0) - 1.0
    src += 0.04 * RNG.standard_normal(n)
    out = np.zeros(n)
    for ff, bw, gain in FORMANTS[vowel]:
        out += gain * resonator(src, ff, bw)
    env = np.minimum(1.0, t / 0.02) * np.clip(
        (duration + 0.06 - t) / 0.07, 0.0, 1.0)
    out *= env
    # The consonant: a short noise at the lips, hard for t, soft for d.
    click = int(0.013 * SR)
    amp = 0.24 if onset == "t" else 0.10
    burst = amp * RNG.standard_normal(click) * np.linspace(1.0, 0.0, click)
    out[:click] += burst
    # A short break closes each "doot".
    return out


def chord(start, length, notes, gain, attack=0.08):
    """A soft pad: three slightly detuned sines, fading in and out."""
    n = int(length * SR)
    t = np.arange(n) / SR
    out = np.zeros(n)
    for i, midi in enumerate(notes):
        f = 440.0 * 2.0 ** ((midi - 69) / 12.0)
        out += np.sin(2.0 * math.pi * f * t + i * 0.6) / len(notes)
    env = np.minimum(1.0, t / attack) * np.minimum(
        1.0, np.clip((length - t) / 0.18, 0.0, 1.0))
    return gain * out * env


def bass(start, length, midi, gain):
    n = int(length * SR)
    t = np.arange(n) / SR
    f = 440.0 * 2.0 ** ((midi - 69) / 12.0)
    env = np.minimum(1.0, t / 0.012) * np.exp(-3.4 * t)
    return gain * (np.sin(2.0 * math.pi * f * t)
                   + 0.25 * np.sin(4.0 * math.pi * f * t)) * env


def shaker(start):
    n = int(0.045 * SR)
    noise = RNG.standard_normal(n)
    noise = np.diff(noise, prepend=0.0)          # a cheap high-pass
    return 0.028 * noise * np.linspace(1.0, 0.0, n) ** 2


def main():
    events = []
    starts = []
    t = LEAD
    for line in PATTERN:
        starts.append(t)
        for syllable, dur, midi, vowel, onset in PHRASES[line]:
            events.append((t, dur, midi, vowel, onset, syllable))
            t += dur + NOTE_GAP
        t += LINE_GAP
    total = t + TAIL
    mix = np.zeros(int(total * SR) + 1)

    for i, (start, dur, midi, vowel, onset, syllable) in enumerate(events):
        note = voice_note(dur, midi, vowel, onset)
        at = int(start * SR)
        end = min(len(mix), at + len(note))
        mix[at:end] += note[:end - at] * 0.92

    # Backing: a root bass and a chord per line, a shaker on the beat.
    for i, start in enumerate(starts):
        midi = 36 if PATTERN[i] == "A" else 43        # C2 / G2
        root = 48 if PATTERN[i] == "A" else 43        # C3 / G2
        chord_notes = (60, 64, 67) if PATTERN[i] == "A" else (55, 59, 62)
        b = bass(start, 0.55, midi, 0.28)
        at = int(start * SR)
        mix[at:at + len(b)] += b[:len(mix) - at]
        p = chord(start, 1.15, chord_notes, 0.055)
        mix[at:at + len(p)] += p[:len(mix) - at]
        beat = 0.0
        while start + beat < total - 0.2:
            s = int((start + beat) * SR)
            sh = shaker(start + beat)
            mix[s:s + len(sh)] += sh[:len(mix) - s]
            beat += 0.34

    # A last open C chord under the final "doot".
    p = chord(starts[-1] + 0.1, 1.3, (48, 55, 60, 64, 67), 0.07)
    at = int((starts[-1] + 0.1) * SR)
    mix[at:at + len(p)] += p[:len(mix) - at]

    # Soft clip, normalise and write.
    mix = np.tanh(mix * 1.15) * 0.86
    peak = float(np.max(np.abs(mix))) or 1.0
    mix = mix / peak * 0.88
    data = (mix * 32767.0).astype(np.int16)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with wave.open(OUT, "wb") as fh:
        fh.setnchannels(1)
        fh.setsampwidth(2)
        fh.setframerate(SR)
        fh.writeframes(data.tobytes())
    print(f"{OUT}  {len(data) / SR:.2f}s  {os.path.getsize(OUT)} bytes")


if __name__ == "__main__":
    main()
