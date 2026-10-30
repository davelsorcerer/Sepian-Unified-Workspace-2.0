"""Test wake-word-only barge-in and push-to-talk.

The bug being guarded against: VAD-based barge-in made the node stop its
own speech, because the microphone hears the TTS at full volume (AEC
suppression measured ~0.2 dB). Barge-in must now require the recognised
wake word, or a push-to-talk key press.
"""
import sys
import os
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

import numpy as np

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


# ---------------------------------------------------------------- harness
class Tts:
    def __init__(self):
        self.stopped = 0
        self.stop_flag = threading.Event()

    def stop(self):
        self.stopped += 1
        self.stop_flag.set()


class Voice:
    """Minimal stand-in for VoiceManager, as the plugin touches it."""
    def __init__(self, rate=16000, chunk=1024):
        self._sample_rate = rate
        self._chunk = chunk
        self._channels = 1
        self._tts_active = threading.Event()
        self._post_tts_until = 0.0
        self._frames_lock = threading.Lock()
        self._current_frames = []
        self._echo_suppression = True
        self._echo_buffer_seconds = 2.5
        self._reader_stop = threading.Event()
        self._tts_start_time = None
        self._arecord_proc = None
        self._barge_in_enabled = True
        self.tts = Tts()
        self.config = {"wake_word": "adam"}
        self.transcript = ""
        self.transcribe_calls = 0
        self.wake_events = []
        self._call = self._dispatch

    def _dispatch(self, name, *a):
        self.wake_events.append((name, a))

    def _transcribe_frames(self, frames):
        self.transcribe_calls += 1
        return self.transcript

    def _fuzzy_match(self, a, b):
        from difflib import SequenceMatcher
        if not a or not b:
            return False
        if abs(len(a) - len(b)) > 2:
            return False
        return SequenceMatcher(None, a, b).ratio() >= 0.775

    WAKE_VARIANTS = {}

    def _contains_wake(self, text):
        """The app's real matcher, so barge-in can be compared to it."""
        if not text:
            return False
        wake = self.config.get("wake_word", "adam").lower().strip()
        low = text.lower()
        if wake in low:
            return True
        import re
        for w in re.findall(r"[a-z']+", low):
            if w == wake or self._fuzzy_match(w, wake):
                return True
        return False


def make_plugin():
    from plugins.aec_vad_plugin import AecVadPlugin
    p = AecVadPlugin()
    p.config = {"aec_barge_diagnostics": False}
    p._voice_manager = None
    p.on_config_update()
    return p


# ---------------------------------------------------------------- 1
print("--- wake-word matching ---")
p = make_plugin()
v = Voice()
p._voice_manager = v

check("exact wake word matches", p._wake_in("adam, what time is it", v))
check("wake word inside a sentence matches",
      p._wake_in("hey adam are you there", v))
check("mis-heard wake word matches (fuzzy)",
      p._wake_in("addam stop talking", v))
check("ordinary speech does NOT match", not p._wake_in("what time is it", v))
check("TTS-echo-like speech does NOT match",
      not p._wake_in("the answer to your question is four", v))
check("empty text does not match", not p._wake_in("", v))

# Barge-in is deliberately stricter than the normal wake matcher: it must
# not be so loose that Whisper transcribing our own TTS echo can stop us.
# But every genuine short interruption must still work.
genuine = ["adam", "adam wait", "adam stop", "hey adam", "hey adam stop",
           "hey adam are you there", "sorry adam stop", "addam stop",
           "ok adam", "wait adam stop", "adam please stop talking"]
for phrase in genuine:
    check(f"genuine interruption accepted: {phrase!r}",
          p._wake_in(phrase, v))

# Speech with NO wake word must never stop playback.
for phrase in ["what time is it", "sure one moment please",
               "the answer to your question is four", "",
               "yeah go on", "that is great"]:
    check(f"must NOT stop: {phrase!r}", not p._wake_in(phrase, v))

# CURRENT ARCHITECTURE: the wake word may appear anywhere in the
# transcript (lead=0, cap=14 words). During TTS the transcript is a long
# rolling mix of echo and user speech, so a real "adam stop" often lands
# past the old word-6 limit. What prevents self-interruption is NOT word
# position — it is the echo guard in _wake_barge_worker: our own reply
# must not contain the wake word (covered in test_barge_echo_guard).
# So these old positional rejections now match at the matcher level.
for phrase in ["Elias did Adam or Darlox he made",
               "ones that land the best Adam Star",
               "I think Adam would agree"]:
    check(f"matcher accepts wake word anywhere: {phrase!r}",
          p._wake_in(phrase, v),
          "echo guard (not position) rejects our own echo")

# The word cap still rejects run-on/noise transcripts.
runon = " ".join(["filler"] * 18) + " adam"
check("run-on transcript beyond word cap is rejected",
      not p._wake_in(runon, v))
check("but the normal wake matcher still sees it",
      v._contains_wake(runon),
      "barge stricter than wake via the word cap")

# ---------------------------------------------------------------- 2
print("\n--- the worker only stops TTS on a wake word ---")
for transcript, should_stop in [
    ("", False),
    ("the answer is four", False),
    ("sure, one moment please", False),
    ("adam wait", True),
    ("hey adam stop", True),
]:
    v2 = Voice()
    v2.transcript = transcript
    v2._tts_active.set()
    p2 = make_plugin()
    p2._voice_manager = v2
    p2._barge_check_busy = False
    loud = (np.ones(16000, dtype=np.int16) * 8000).tobytes()
    p2._wake_barge_worker([loud], v2)
    stopped = v2.tts.stopped
    check(f"{transcript!r:34s} -> {'stop' if stopped else 'quiet'}",
          (stopped > 0) == should_stop,
          f"stopped={stopped}")

# ---------------------------------------------------------------- 3
print("\n--- silence never stops TTS ---")
v3 = Voice()
v3.transcript = "adam stop"          # would match, but audio is silent
v3._tts_active.set()
p3 = make_plugin()
p3._voice_manager = v3
p3._barge_check_busy = False
p3.barge_min_rms = 0.01
silence = (np.zeros(16000, dtype=np.int16)).tobytes()
p3._wake_barge_worker([silence], v3)
check("silent audio is not transcribed into a stop",
      v3.tts.stopped == 0, f"stopped={v3.tts.stopped}")
check("silent audio is not even sent to STT", v3.transcribe_calls == 0,
      f"calls={v3.transcribe_calls}")

# ---------------------------------------------------------------- 4
print("\n--- very short audio is skipped ---")
v4 = Voice()
v4.transcript = "adam"
v4._tts_active.set()
p4 = make_plugin()
p4._voice_manager = v4
p4._barge_check_busy = False
tiny = (np.ones(100, dtype=np.int16) * 8000).tobytes()   # 6ms
p4._wake_barge_worker([tiny], v4)
check("a click cannot trigger barge-in", v4.tts.stopped == 0,
      f"stopped={v4.tts.stopped}")

# ---------------------------------------------------------------- 5
print("\n--- TTS stopped by the worker wakes the voice loop ---")
v5 = Voice()
v5.transcript = "adam"
v5._tts_active.set()
p5 = make_plugin()
p5._voice_manager = v5
p5._barge_check_busy = False
loud5 = (np.ones(16000, dtype=np.int16) * 9000).tobytes()
p5._wake_barge_worker([loud5], v5)
check("TTS is stopped", v5.tts.stopped == 1)
check("wake event is dispatched to the app",
      any(n == "on_wake_word" for n, _ in v5.wake_events),
      str(v5.wake_events))
check("post-TTS echo buffer is set",
      v5._post_tts_until > time.time(),
      f"until={v5._post_tts_until - time.time():.1f}s")
check("worker clears its busy flag", p5._barge_check_busy is False)

# ---------------------------------------------------------------- 6
print("\n--- nothing fires when TTS is not playing ---")
v6 = Voice()
v6.transcript = "adam"
v6._tts_active.clear()          # TTS already finished
p6 = make_plugin()
p6._voice_manager = v6
p6._barge_check_busy = False
p6._wake_barge_worker([loud5], v6)
check("no stop when TTS already ended", v6.tts.stopped == 0)

# ---------------------------------------------------------------- 7
print("\n--- VAD-based barge-in is gone ---")
import inspect
src = inspect.getsource(sys.modules["plugins.aec_vad_plugin"])
check("no code stops TTS on voice activity alone",
      "barge_speech_frames >= need" not in src,
      "VAD trigger removed")
check("wake worker is present", "_wake_barge_worker" in src)

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
