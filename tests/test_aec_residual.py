"""Why the node barges in on itself: measure NLMS residual echo.

Feeds a synthetic 'far' signal (the TTS) through the plugin's real NLMS
engine as 'near' (what the mic hears), then compares the residual RMS
against the 0.015 threshold the barge-in VAD actually uses.

If the residual stays above 0.015 during TTS-only audio, the VAD fires on
the node's own voice — which is exactly the reported symptom.
"""
import sys
import os
import time
import math
import struct

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from plugins.aec_vad_plugin import NlmsAec, AecVadPlugin

SR = 48000
FRAME = 960           # 20ms, matches voice._chunk
THRESHOLD = 0.015     # the value hard-coded in the barge-in VAD check

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


def speech(n, sr=SR, f0=150.0, amp=0.35):
    t = np.arange(n) / sr
    v = (np.sin(2 * math.pi * f0 * t)
         + 0.5 * np.sin(2 * math.pi * f0 * 2.1 * t)
         + 0.25 * np.sin(2 * math.pi * f0 * 3.3 * t))
    return (v * amp).astype(np.float32)


# ---- what the plugin is configured with -----------------------------------
cfg = {}
filter_len = int(cfg.get("nlms_filter_len", 2048))
mu = float(cfg.get("nlms_mu", 0.1))
print("engine: NLMS  filter_len=%d  mu=%.3f" % (filter_len, mu))

# ---- simulate: TTS plays, mic hears it with a realistic acoustic echo ---
eng = NlmsAec(frame_len=FRAME, filter_len=filter_len, mu=mu)

# Total run: enough to pass the 500ms convergence guard plus margin.
N_FRAMES = 250
far = np.zeros(N_FRAMES * FRAME, dtype=np.float32)
for i in range(N_FRAMES):
    far[i * FRAME:(i + 1) * FRAME] = speech(FRAME)

# Acoustic echo: the mic hears the TTS delayed by ~120ms and attenuated,
# plus a little room reverb. Echo path gain ~0.35 is typical for desk
# speakers + mic at conversational distance.
DELAY = int(0.120 * SR)
REVERB_TAPS = 3
room = np.zeros_like(far)
room[DELAY:] = 0.35 * far[:len(far) - DELAY]
for k, g in enumerate((0.12, 0.05, 0.02), start=1):
    d = DELAY + int(0.045 * k * SR)
    if d < len(far):
        room[d:] += g * far[:len(far) - d]
near = room

print(f"\necho path: {DELAY} samples ({DELAY/SR*1000:.0f}ms) + reverb, "
      f"peak gain 0.35")

raw_rms = []
res_rms = []
for i in range(N_FRAMES):
    mic_frame = near[i * FRAME:(i + 1) * FRAME]
    # Reference the mic sees at the same instant, i.e. already-delayed
    # playback (that is what peek_delayed supplies).
    start = i * FRAME + DELAY
    ref_frame = far[start:start + FRAME]
    if len(ref_frame) < FRAME:
        ref_frame = np.pad(ref_frame, (0, FRAME - len(ref_frame)))
    out = eng.process(mic_frame.copy(), ref_frame.copy())
    raw_rms.append(float(np.sqrt(np.mean(mic_frame ** 2))))
    res_rms.append(float(np.sqrt(np.mean(out ** 2))))

raw_rms = np.array(raw_rms)
res_rms = np.array(res_rms)

# The barge-in VAD only runs after the convergence window.
converge_frames = int(0.5 / (FRAME / SR))   # 500ms
post = slice(converge_frames + 5, None)
raw_post = float(np.mean(raw_rms[post]))
res_post = float(np.mean(res_rms[post]))
res_max_post = float(np.max(res_rms[post]))

print(f"\nRMS during TTS-only audio (no user speech at all):")
print(f"  raw mic (echo in)      : {raw_post:.5f}")
print(f"  after NLMS             : {res_post:.5f}")
print(f"  after NLMS (max frame) : {res_max_post:.5f}")
print(f"  barge-in VAD threshold : {THRESHOLD}")
print(f"  reduction              : "
      f"{20*math.log10(max(raw_post,1e-9)/max(res_post,1e-9)):.1f} dB")

# ---- the actual question: does it self-trigger? -------------------------
check("residual echo drops below the barge-in VAD threshold",
      res_post < THRESHOLD,
      f"residual {res_post:.5f} vs threshold {THRESHOLD} "
      f"({'OK' if res_post < THRESHOLD else 'SELF-BARGE-IN'})")
check("no single frame exceeds the threshold after convergence",
      res_max_post < THRESHOLD,
      f"max frame {res_max_post:.5f} vs {THRESHOLD}")
check("AEC provides meaningful suppression (>10dB)",
      20 * math.log10(max(raw_post, 1e-9) / max(res_post, 1e-9)) > 10,
      f"{20*math.log10(max(raw_post,1e-9)/max(res_post,1e-9)):.1f} dB")

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
