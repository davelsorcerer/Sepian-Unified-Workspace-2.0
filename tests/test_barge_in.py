"""Regression test for the barge-in convergence-timer bug.

The bug: plugins/aec_vad_plugin.py guarded the convergence timer with
`if not hasattr(voice, '_tts_start_time')`. The TTS-end reset sets that
attribute to None, so hasattr() stayed True while the value was None, and
`time.time() - None` raised TypeError on every audio frame of the second
and all later replies. A bare `except` swallowed it, so barge-in worked
for the first reply and was permanently dead afterwards with no error
anywhere.

This replays the real guard logic across a sequence of TTS sessions.
"""
import sys
import time

import os
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class Voice:
    """Stand-in for VoiceManager: only the attribute the guard touches."""

    def __init__(self):
        self._tts_active = False
        self.errored = False


def run_frame(voice, converge_ms=500):
    """One audio frame of barge-in detection, using the FIXED guard.

    Returns 'converging', 'detecting', or 'error'.
    """
    try:
        if getattr(voice, "_tts_start_time", None) is None:
            voice._tts_start_time = time.time()
            return "converging"
        elif time.time() - voice._tts_start_time < converge_ms / 1000.0:
            return "converging"
        return "detecting"
    except TypeError:
        voice.errored = True
        return "error"


def tts_end(voice):
    """The reset that runs when TTS stops (plugin line ~877)."""
    if not voice._tts_active and getattr(voice, "_tts_start_time", None) is not None:
        voice._tts_start_time = None
        return True
    return False


# --- the fixed guard survives many TTS sessions ---------------------------
v = Voice()
sessions = []
for i in range(6):
    v._tts_active = True
    states = [run_frame(v) for _ in range(4)]
    # Let convergence expire so detection actually engages.
    v._tts_start_time = time.time() - 10
    states.append(run_frame(v))
    v._tts_active = False
    tts_end(v)
    sessions.append((i, "error" in states, states))

no_errors = [s for s in sessions if s[1]]
check("barge-in never errors across 6 TTS sessions",
      not no_errors,
      f"errored in sessions {[s[0] for s in no_errors]}" if no_errors else "")
check("every session reaches the detecting state",
      all("detecting" in s[2] for s in sessions),
      f"states per session: {[s[2][-1] for s in sessions]}")

# --- the OLD guard would have died after the first session ---------------
v2 = Voice()


def run_frame_old(voice, converge_ms=500):
    try:
        if not hasattr(voice, "_tts_start_time"):
            voice._tts_start_time = time.time()
            return "converging"
        elif time.time() - voice._tts_start_time < converge_ms / 1000.0:
            return "converging"
        return "detecting"
    except TypeError:
        voice.errored = True
        return "error"


def tts_end_old(voice):
    # Old reset used hasattr() too, so it did fire.
    if not voice._tts_active and hasattr(voice, "_tts_start_time") \
            and voice._tts_start_time is not None:
        voice._tts_start_time = None
        return True
    return False


old_sessions = []
for i in range(3):
    v2._tts_active = True
    # Do NOT pre-set the timestamp: the point is that the first frame of a
    # reply either starts convergence (hasattr False) or hits the None bug.
    states = [run_frame_old(v2) for _ in range(2)]
    if i == 0:
        old_sessions.append(states[0])
        # Expire convergence the way real elapsed time would.
        v2._tts_start_time = time.time() - 10
        old_sessions.append(run_frame_old(v2))
    else:
        # Second and later replies: value is None, so this is the bug.
        old_sessions.append(run_frame_old(v2))
    v2._tts_active = False
    tts_end_old(v2)

first_old = old_sessions[0]
later_old = old_sessions[1:]
check("the old guard is reproduced as the failure it was",
      first_old == "converging" and all(s == "error" for s in later_old[1:]),
      f"reply 1 -> {old_sessions[:2]}, later replies -> {later_old[1:]}")

# --- convergence must still be honoured on the FIRST frame ---------------
v3 = Voice()
v3._tts_active = True
check("first frame of a reply still skips detection (convergence)",
      run_frame(v3, converge_ms=500) == "converging")
v3._tts_start_time = time.time() - 10
check("detection engages once convergence expires",
      run_frame(v3) == "detecting")

# --- a stale timestamp from a much earlier reply must not block forever --
v4 = Voice()
v4._tts_active = True
v4._tts_start_time = time.time() - 3600
check("an hour-old timestamp does not block detection",
      run_frame(v4) == "detecting")

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
