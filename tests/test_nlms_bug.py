"""Check the NLMS reference vector uses the far end, not the microphone.

Real runtime parameters, taken from the app + plugin:
  voice sample_rate   16000   (sepianai.py: config sample_rate)
  voice chunk         1024    (config audio_chunk_size)
  AEC frame_len        320    (20ms at 16kHz, hard-coded in the plugin)
  NLMS filter_len     2048
  NLMS mu              0.1
  acoustic delay      100ms -> 1600 samples

The reference vector is the filter's INPUT. It must carry the far-end
(playback) signal: feeding the near-end (mic) signal in instead made the
filter estimate drift and the residual stayed high enough for the old
VAD barge-in to hear the node talking to itself. The shipped NlmsAec was
fixed to shift in the far-end sample, and this test guards that.
"""
import math
import sys

import numpy as np

import os
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from plugins.aec_vad_plugin import NlmsAec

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


def run(n_frames=400):
    far, echo = build_signal(n_frames)
    eng = NlmsAec(frame_len=320, filter_len=FILTER_LEN, mu=MU)
    raw, res = [], []
    for i in range(n_frames):
        mic = echo[i * CHUNK:(i + 1) * CHUNK].copy()
        # peek_delayed(): the reference as the mic hears it, i.e. the
        # playback from DELAY samples ago.
        start = max(0, i * CHUNK + DELAY)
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

plugin_src = open(os.path.join(BASE, "plugins", "aec_vad_plugin.py"),
                  encoding="utf-8").read()
check("the filter shifts the far-end reference in, not the microphone",
      "ref_vec[0] = far_frame[i]" in plugin_src
      and "ref_vec[0] = near_frame[i]" not in plugin_src)

raw, mean, max_frame = run()
print("TTS-only audio, no user speech (residual after AEC):")
print(f"  raw mic (echo in)        : {raw:.5f}")
print(f"  after NLMS               : mean {mean:.5f}  max {max_frame:.5f}")
print(f"  suppression              : "
      f"{20*math.log10(max(raw,1e-9)/max(mean,1e-9)):.1f} dB")

print()
check("residual stays below the barge-in VAD threshold",
      mean < THRESHOLD,
      f"residual {mean:.5f} < {THRESHOLD}")
check("AEC provides meaningful suppression (>10dB)",
      20 * math.log10(max(raw, 1e-9) / max(mean, 1e-9)) > 10,
      f"{20*math.log10(max(raw,1e-9)/max(mean,1e-9)):.1f} dB")

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
