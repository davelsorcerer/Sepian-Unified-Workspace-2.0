"""Why the node barges in on itself: isolate the NLMS reference-vector bug.

Real runtime parameters, taken from the app + plugin:
  voice sample_rate   16000   (sepianai.py: config sample_rate)
  voice chunk         1024    (config audio_chunk_size)
  AEC frame_len        320    (20ms at 16kHz, hard-coded in the plugin)
  NLMS filter_len     2048
  NLMS mu              0.1
  acoustic delay      100ms -> 1600 samples

The suspect is plugins/aec_vad_plugin.py:94:

    ref_vec[1:] = ref_vec[:-1]
    ref_vec[0]  = near_frame[i]     <-- near-end (mic) fed into the filter input

The reference vector is the filter's INPUT. Shifting the microphone
signal in there contaminates the input with the very echo being removed,
so the estimate y = w.ref_vec can never match the echo and the residual
stays high enough for the barge-in VAD (threshold 0.015) to hear the node
talking to itself.

This measures the current implementation against a corrected one.
"""
import math
import sys

import numpy as np

import os
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

SR = 16000
CHUNK = 1024
FILTER_LEN = 2048
MU = 0.1
DELAY_MS = 100.0
DELAY = int(DELAY_MS * SR / 1000)
THRESHOLD = 0.015

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class NlmsCurrent:
    """Exactly the shipped implementation (ref_vec[0] = near)."""

    def __init__(self, filter_len=FILTER_LEN, mu=MU, eps=1e-6):
        self.filter_len, self.mu, self.eps = filter_len, mu, eps
        self.w = np.zeros(filter_len, dtype=np.float32)
        self.ref_buffer = np.zeros(filter_len, dtype=np.float32)
        self.ref_idx = 0

    def process(self, near_frame, far_frame):
        for s in far_frame:
            self.ref_buffer[self.ref_idx] = s
            self.ref_idx = (self.ref_idx + 1) % self.filter_len
        ref_vec = np.zeros(self.filter_len, dtype=np.float32)
        for i in range(self.filter_len):
            ref_vec[i] = self.ref_buffer[(self.ref_idx - 1 - i) % self.filter_len]
        out = np.zeros_like(near_frame)
        for i in range(len(near_frame)):
            y = np.dot(self.w, ref_vec)
            e = near_frame[i] - y
            out[i] = e
            power = np.dot(ref_vec, ref_vec) + self.eps
            self.w += (self.mu / power) * e * ref_vec
            np.clip(self.w, -10.0, 10.0, out=self.w)
            ref_vec[1:] = ref_vec[:-1]
            ref_vec[0] = near_frame[i]          # <-- the suspect line
        return out


class NlmsFixed(NlmsCurrent):
    """Corrected: shift the FAR-end reference in, not the mic."""

    def process(self, near_frame, far_frame):
        for s in far_frame:
            self.ref_buffer[self.ref_idx] = s
            self.ref_idx = (self.ref_idx + 1) % self.filter_len
        ref_vec = np.zeros(self.filter_len, dtype=np.float32)
        for i in range(self.filter_len):
            ref_vec[i] = self.ref_buffer[(self.ref_idx - 1 - i) % self.filter_len]
        out = np.zeros_like(near_frame)
        for i in range(len(near_frame)):
            y = np.dot(self.w, ref_vec)
            e = near_frame[i] - y
            out[i] = e
            power = np.dot(ref_vec, ref_vec) + self.eps
            self.w += (self.mu / power) * e * ref_vec
            np.clip(self.w, -10.0, 10.0, out=self.w)
            ref_vec[1:] = ref_vec[:-1]
            ref_vec[0] = far_frame[i]           # far-end, as NLMS requires
        return out


def speech(n, f0=150.0, amp=0.35):
    t = np.arange(n) / SR
    v = (np.sin(2 * math.pi * f0 * t)
         + 0.5 * np.sin(2 * math.pi * f0 * 2.1 * t)
         + 0.25 * np.sin(2 * math.pi * f0 * 3.3 * t))
    return (v * amp).astype(np.float32)


def build_signal(n_frames):
    """TTS-only audio: no user speech at all. The mic hears the echo."""
    far = np.zeros(n_frames * CHUNK + CHUNK, dtype=np.float32)
    for i in range(n_frames):
        far[i * CHUNK:(i + 1) * CHUNK] = speech(CHUNK)
    # Acoustic echo: delayed + attenuated + a little room reverb.
    echo = np.zeros_like(far)
    echo[DELAY:] = 0.35 * far[:len(far) - DELAY]
    for k, g in enumerate((0.12, 0.05, 0.02), start=1):
        d = DELAY + int(0.030 * k * SR)
        if d < len(far):
            echo[d:] += g * far[:len(far) - d]
    return far, echo


def run(engine_cls, n_frames=400):
    far, echo = build_signal(n_frames)
    eng = engine_cls()
    raw, res = [], []
    for i in range(n_frames):
        mic = echo[i * CHUNK:(i + 1) * CHUNK].copy()
        # peek_delayed(): the reference as the mic hears it, i.e. the
        # playback from DELAY samples ago.
        start = max(0, i * CHUNK - 0)
        ref = far[start:start + CHUNK]
        if len(ref) < CHUNK:
            ref = np.pad(ref, (0, CHUNK - len(ref)))
        out = eng.process(mic, ref.copy())
        raw.append(float(np.sqrt(np.mean(mic ** 2))))
        res.append(float(np.sqrt(np.mean(out ** 2))))
    raw, res = np.array(raw), np.array(res)
    skip = int(0.5 / (CHUNK / SR)) + 5     # past the convergence window
    return float(np.mean(raw[skip:])), float(np.mean(res[skip:])), \
        float(np.max(res[skip:]))


print(f"params: sr={SR} chunk={CHUNK} filter_len={FILTER_LEN} mu={MU} "
      f"delay={DELAY_MS:.0f}ms ({DELAY} samples)")
print(f"barge-in VAD threshold: {THRESHOLD}\n")

raw_c, mean_c, max_c = run(NlmsCurrent)
raw_f, mean_f, max_f = run(NlmsFixed)

print("TTS-only audio, no user speech (residual after AEC):")
print(f"  raw mic (echo in)        : {raw_c:.5f}")
print(f"  CURRENT (ref_vec=near)   : mean {mean_c:.5f}  max {max_c:.5f}  "
      f"-> {'SELF-BARGE-IN' if mean_c > THRESHOLD else 'below threshold'}")
print(f"  FIXED   (ref_vec=far)    : mean {mean_f:.5f}  max {max_f:.5f}  "
      f"-> {'SELF-BARGE-IN' if mean_f > THRESHOLD else 'below threshold'}")
print(f"\n  suppression current: "
      f"{20*math.log10(max(raw_c,1e-9)/max(mean_c,1e-9)):.1f} dB")
print(f"  suppression fixed  : "
      f"{20*math.log10(max(raw_f,1e-9)/max(mean_f,1e-9)):.1f} dB")

print()
check("the current implementation leaves residual ABOVE the VAD threshold",
      mean_c > THRESHOLD,
      f"residual {mean_c:.5f} > {THRESHOLD} -> the node hears itself")
check("the corrected implementation brings residual below the threshold",
      mean_f < THRESHOLD,
      f"residual {mean_f:.5f} < {THRESHOLD}")
check("corrected suppression beats current by a clear margin",
      mean_f < mean_c * 0.5,
      f"{mean_c:.5f} -> {mean_f:.5f}")

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
