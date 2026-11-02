#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_wake_word.py -- "can you make the wake word work more accurately?"

Measured before this work, on the corpus in section 1: precision 0.69
("madam", "adamant" and "a dam" all woke him) while "adum" -- Whisper's
usual rendering of "adam" -- was REJECTED. Three separate defects, and
none of them were in the matcher alone:

  * matching was a substring/per-word-ratio test with no word
    boundaries, so any word CONTAINING "adam" counted;
  * the wake loop discarded every 1s window, so a name spoken across a
    window seam arrived as two sub-word halves and could never match;
  * the loop gated at a hardcoded RMS of 100 while ambient in this room
    measures ~758 -- i.e. it transcribed every noise window, and
    Whisper-tiny on noise hallucinates, and a hallucination can contain
    the wake word.

What must hold:

  1. 29-line corpus: recall 1.00 AND precision 1.00.
  2. _wake_window carries the previous window's tail, so the seam case
     is transcribed whole at least once.
  3. _wake_has_speech: noise windows are skipped, speech is accepted,
     the floor only moves on noise (speech must never push the gate up),
     and a VAD whose model is NOT loaded is ignored rather than trusted
     -- is_speech() answers False to everything in that state, so
     trusting it would mean the wake word is never heard at all.
  4. _chunk_has_speech ends a command on a real pause: the old RMS
     fallback lived in an `except` that could never fire (the disabled
     VAD raises nothing, it just returns False), so every command
     recorded the full phrase_time_limit_cmd (20s) before transcription.
  5. Whisper is called with condition_on_previous_text=False (short-clip
     hallucination loop) and beam_size=5 (greedy dropped "Adam" itself
     on clean audio: "Adam, what time is it" -> "And what time is it?").

No microphone, no Whisper: matcher/gate logic runs on synthetic frames
and the decoding settings are asserted on source.
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    if not ok and detail:
        print(f"   detail: {detail}")


SR = 16000
CHUNK = 1024          # samples per frame, as the recorder uses
FRAME_BYTES = CHUNK * 2


def frame(level):
    """One recorder-sized frame of a constant amplitude (s16le)."""
    return struct.pack("<%dh" % CHUNK, *([level] * CHUNK))


def make_vm(**cfg):
    """A VoiceManager with construction (mic/whisper) skipped."""
    from sepian_tts import VoiceManager
    v = object.__new__(VoiceManager)
    v.config = {"wake_word": "adam", "wake_sensitivity": 0.5,
                "wake_overlap_s": 0.5, "wake_rms_threshold": 300,
                "wake_gate_factor": 1.6, **cfg}
    v._sample_rate = SR
    v._channels = 1
    v._chunk = CHUNK
    v._energy_threshold = 300
    v.vad = None
    return v


# --------------------------------------------------------------------- #
# 1. matcher: precision AND recall on the corpus
# --------------------------------------------------------------------- #
CORPUS = [
    # -- should wake ----------------------------------------------------
    ("adam", True), ("Hey Adam", True), ("Adam, what time is it", True),
    ("atom", True), ("atam", True), ("addam", True), ("admin", True),
    ("adum", True), ("I am Adam", True), ("okay Adam let's go", True),
    ("adams", True), ("Atom,", True), ("the atom is stable", True),
    # -- must NOT wake --------------------------------------------------
    ("a dam", False), ("madam", False), ("the madam replied", False),
    ("Madam's tea", False), ("adamant", False), ("Adamson", False),
    ("damn", False), ("handmade", False), ("gradient descent", False),
    ("cadmium", False), ("what's the matter", False),
    ("thank you for watching", False), ("good morning everyone", False),
    ("look at them later", False), ("", False), ("   ", False),
]

v = make_vm()
tp = fn = fp = tn = 0
wrong = []
for text, want in CORPUS:
    got = v._contains_wake(text)
    if want and got:
        tp += 1
    elif want and not got:
        fn += 1
        wrong.append(f"missed {text!r}")
    elif not want and got:
        fp += 1
        wrong.append(f"false wake {text!r}")
    else:
        tn += 1

check("corpus: every expectation met",
      not wrong, "; ".join(wrong))
check("corpus: recall 1.00 (wake word is never lost)",
      tp + fn > 0 and tp / (tp + fn) == 1.0,
      f"tp={tp} fn={fn}")
check("corpus: precision 1.00 (nothing else wakes him)",
      tp + fp > 0 and tp / (tp + fp) == 1.0, f"tp={tp} fp={fp}")
check("corpus: size guard (29 lines)",
      len(CORPUS) == 29, f"n={len(CORPUS)}")

# barge-in uses the same rules but only over the leading words
check("barge: leading 'Adam' wakes", v._barge_is_wake("Adam, what time is it"))
check("barge: 'madam' does NOT stop him",
      not v._barge_is_wake("madam is here"))
check("barge: wake word past the lead is ignored (stricter)",
      not v._barge_is_wake("what time is it Adam"))

# a different configured wake word must not inherit "adam"'s rules
v2 = make_vm(wake_word="hey adam")
check("multi-word wake word: n-gram matches",
      v2._contains_wake("Hey adam, are you there"))
check("multi-word wake word: phrase inside a longer sentence matches",
      v2._contains_wake("okay, hey adam, let's go"))
check("multi-word wake word: the wake word ALONE is not enough",
      not v2._contains_wake("adam is here"))
check("multi-word wake word: the other half alone is not enough",
      not v2._contains_wake("hey hey"))

# --------------------------------------------------------------------- #
# 2. seam carry: a name crossing a window boundary
# --------------------------------------------------------------------- #
v = make_vm()
half_a = [frame(8000)] * 8        # the first half of "Adam"
window_b = [frame(6000)] * 16      # the next 1s window
carry = v._tail_frames(half_a)
merged, new_tail = v._wake_window(window_b, carry)

# carry is frame-granular: 0.5s = 16000 bytes rounds up to whole
# 2048-byte frames (8 of them = 16384 bytes), never down.
check("_tail_frames: keeps >= wake_overlap_s of the previous window",
      sum(len(f) for f in carry) >= int(0.5 * SR) * 2 and
      len(carry) == 8, f"carry={len(carry)} frames "
      f"({sum(len(f) for f in carry)} bytes)")
check("_tail_frames: returns the LAST frames, in order",
      carry == half_a[-8:] and carry[-1] == half_a[-1],
      f"carry={len(carry)} frames")
check("_wake_window: merged = carried tail + this window",
      merged[:len(carry)] == carry and merged[len(carry):] == window_b,
      f"merged={len(merged)} frames")
# the tail it RETURNS for the next round must come from the merged
# audio, so the carry keeps sliding forward instead of re-cutting the
# same old tail forever
check("_wake_window: returned tail is re-cut from merged audio",
      new_tail == merged[-8:], f"new_tail={len(new_tail)} frames")
check("_tail_frames: zero overlap config disables the carry",
      v._tail_frames(half_a, seconds=0) == [])
check("_tail_frames: empty input is safe",
      v._tail_frames([]) == [])
check("_wake_window: no carry (first window) is safe",
      v._wake_window(window_b, None)[0] == window_b)

# --------------------------------------------------------------------- #
# 3. the speech gate
# --------------------------------------------------------------------- #
v = make_vm()
ambient = [frame(700) for _ in range(8)]       # ~real room ambient
rms = [v._calc_rms(f) for f in ambient]
gate_accepted = v._wake_has_speech(ambient, rms)
check("gate: ambient window is NOT transcribed (peak below gate)",
      gate_accepted is False, f"rms={rms}")

floor_after = getattr(v, "_wake_noise_floor", None)
check("gate: a noise window teaches the floor",
      floor_after is not None and abs(floor_after - 700) < 1,
      f"floor={floor_after}")

# same level again: gate is now floor*1.6 = 1120, still skipped
check("gate: gate follows the floor (700*1.6=1120 > peak)",
      v._wake_has_speech([frame(700)] * 8) is False)

# speech must open the gate...
v2 = make_vm()
v2._wake_noise_floor = 500.0
loud = [frame(9000) for _ in range(8)]
check("gate: speech-level audio IS accepted",
      v2._wake_has_speech(loud, [v2._calc_rms(f) for f in loud]) is True)
check("gate: speech never drags the floor upward",
      v2._wake_noise_floor == 500.0, f"floor={v2._wake_noise_floor}")

# ...and a quiet-but-above-ambient call still passes when the floor is
# low (the "wake_gate_factor too high" failure mode)
v3 = make_vm(wake_gate_factor=1.0, wake_rms_threshold=300)
v3._wake_noise_floor = 200.0
check("gate: quiet speech above floor*factor is accepted",
      v3._wake_has_speech([frame(400)] * 8) is True)

# minimum gate: never below wake_rms_threshold even in a silent room
v4 = make_vm(wake_rms_threshold=300, wake_gate_factor=1.0)
v4._wake_noise_floor = 10.0
check("gate: floor*factor never undercuts wake_rms_threshold",
      v4._wake_has_speech([frame(250)] * 8) is False)

# the VAD trap: a VAD with no model answers False to everything.
# (_wake_noise_floor is seeded here because the FIRST window in a
# fresh process is spent calibrating the floor -- see the calibration
# test below -- so an unseeded window would be skipped for that reason
# alone and these assertions would prove nothing about the VAD.)
class VADNoModel:
    model = None
    def is_speech(self, chunk):
        raise AssertionError("is_speech() must not be consulted "
                             "when the model is not loaded")


class VADLoaded:
    model = object()

    def __init__(self, verdict):
        self.verdict = verdict
        self.calls = 0

    def is_speech(self, chunk):
        self.calls += 1
        return self.verdict


v5 = make_vm()
v5.vad = VADNoModel()
v5._wake_noise_floor = 200.0
check("gate: VAD without a model falls back to RMS (not silence)",
      v5._wake_has_speech([frame(9000)] * 8) is True)

v6 = make_vm()
v6.vad = VADNoModel()
v6._wake_noise_floor = 200.0
check("gate: VAD without a model still skips noise",
      v6._wake_has_speech([frame(50)] * 8) is False)

v7 = make_vm()
loaded = VADLoaded(True)
v7.vad = loaded
check("gate: a LOADED VAD is consulted and can accept",
      v7._wake_has_speech([frame(50)] * 8) is True and loaded.calls > 0)

v8 = make_vm()
v8.vad = VADLoaded(False)
check("gate: a loaded VAD saying 'not speech' skips the window",
      v8._wake_has_speech([frame(9000)] * 8) is False)

v9 = make_vm()
v9.vad = VADLoaded(True)
v9._wake_noise_floor = 200.0
v9.vad.is_speech = lambda c: (_ for _ in ()).throw(RuntimeError("boom"))
check("gate: a RAISING VAD falls back to RMS instead of going deaf",
      v9._wake_has_speech([frame(9000)] * 8) is True)

check("gate: empty window is safe",
      v._wake_has_speech([]) is False)

# Calibration: before any floor exists, gate = floor*factor would be
# ABOVE the very level it was just measured from, so the first window
# of a process is always spent learning the room. Documented here
# because it means the first second after boot is never transcribed --
# bounded to one window, and the alternative (no floor) would gate on
# the absolute minimum and transcribe boot noise.
v10 = make_vm()
check("gate: fresh process has no floor yet",
      not hasattr(v10, "_wake_noise_floor"))
check("gate: the first window calibrates instead of being trusted",
      v10._wake_has_speech([frame(9000)] * 8) is False and
      v10._wake_noise_floor == 9000.0,
      f"floor={getattr(v10, '_wake_noise_floor', None)}")

# --------------------------------------------------------------------- #
# 4. command recording must not wait out phrase_time_limit_cmd
# --------------------------------------------------------------------- #
v = make_vm()
loud_chunk, quiet_chunk = frame(9000), frame(50)
check("_chunk_has_speech: loud chunk is speech (RMS path)",
      v._chunk_has_speech(loud_chunk, 300) is True)
check("_chunk_has_speech: quiet chunk is not speech",
      v._chunk_has_speech(quiet_chunk, 300) is False)

v.vad = VADNoModel()
check("_chunk_has_speech: model-less VAD is ignored, RMS decides",
      v._chunk_has_speech(loud_chunk, 300) is True)

v.vad = VADLoaded(False)
check("_chunk_has_speech: loaded VAD verdict is authoritative",
      v._chunk_has_speech(loud_chunk, 300) is False)

v.vad = VADLoaded(True)
check("_chunk_has_speech: loaded VAD can accept a quiet chunk",
      v._chunk_has_speech(quiet_chunk, 300) is True)

v.vad = VADLoaded(True)
v.vad.is_speech = lambda c: (_ for _ in ()).throw(RuntimeError("boom"))
check("_chunk_has_speech: raising VAD falls through to RMS",
      v._chunk_has_speech(loud_chunk, 300) is True)

tts_src = open(os.path.join(ROOT, "sepian_tts.py")).read()
rec_body = tts_src.split("def _record_one_command(self):", 1)[1] \
                   .split("\n    def ", 1)[0]
check("record: _record_one_command delegates to _chunk_has_speech",
      "self._chunk_has_speech(" in rec_body)
check("record: no inline np.frombuffer VAD block left behind",
      "np.frombuffer" not in rec_body)
check("record: the pause_threshold end condition is reachable",
      "silent_chunks >= silence_chunks_needed" in rec_body)

# --------------------------------------------------------------------- #
# 5. decoding + wiring (source contracts)
# --------------------------------------------------------------------- #
trans_body = tts_src.split("def _transcribe_frames(self, frames):", 1)[1] \
                     .split("\n    def ", 1)[0]
check("stt: condition_on_previous_text=False (short-clip hallucinations)",
      "condition_on_previous_text=False" in trans_body)
check("stt: beam_size=5 (greedy mangled the wake word itself)",
      "beam_size=5" in trans_body)
check("stt: no initial_prompt kwarg (it DROPPED 'Adam' in measurement)",
      "initial_prompt=" not in trans_body)

run_body = tts_src.split("def _run(self):", 1)[1].split("\n    def ", 1)[0]
wake_body = run_body.split("if mode == self.WAKE_LOOP:", 1)[1] \
                     .split("\n                elif ", 1)[0]
check("loop: wake windows go through _wake_has_speech",
      "self._wake_has_speech(" in wake_body)
check("loop: the hardcoded RMS-100 gate is gone",
      "< 100" not in wake_body)
check("loop: windows are merged through _wake_window",
      "self._wake_window(" in wake_body)
check("loop: carry is dropped when the mode changes",
      "wake_carry = []" in run_body)

hw_body = tts_src.split("def initialize_hardware", 1)[1] \
                  .split("\n    def ", 1)[0]
check("boot: VAD message reflects whether a model is really loaded",
      "vad_msg" in hw_body and "VAD off" in hw_body)

defaults_src = open(os.path.join(ROOT, "sepian_defaults.py")).read()
for key in ("wake_overlap_s", "wake_rms_threshold", "wake_gate_factor"):
    check(f"defaults: {key} exposed", f'"{key}"' in defaults_src)

# --------------------------------------------------------------------- #
failed = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
print("ALL PASS")
