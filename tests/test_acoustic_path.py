"""Measure the real acoustic path: play a known signal, record the mic,
cross-correlate. Answers definitively whether AEC can converge here.

If peak correlation is high, the echo is cancellable. If it is low, the
reference and mic are unrelated and no amount of filter tuning will help.
"""
import subprocess
import sys
import time
import wave
import os
import tempfile
import struct
import math

import numpy as np

SR = 16000
DUR = 4.0

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


# ---- build a speech-like test signal -------------------------------------
t = np.arange(int(SR * DUR)) / SR
sig = (np.sin(2 * math.pi * 180 * t)
       + 0.5 * np.sin(2 * math.pi * 380 * t)
       + 0.25 * np.sin(2 * math.pi * 620 * t))
# Amplitude-modulate so it resembles speech with pauses.
sig *= (0.5 + 0.5 * np.sin(2 * math.pi * 3.0 * t))
sig = (sig * 0.35 * 32767).astype(np.int16)

tmp = tempfile.mkdtemp()
wav_in = os.path.join(tmp, "probe.wav")
with wave.open(wav_in, "wb") as f:
    f.setnchannels(1)
    f.setsampwidth(2)
    f.setframerate(SR)
    f.writeframes(sig.tobytes())

print(f"probe: {DUR}s speech-like tone at 16kHz, {len(sig)} samples")

# ---- record the mic while playing it --------------------------------------
rec = subprocess.Popen(
    ["arecord", "-D", "default", "-f", "S16_LE", "-r", str(SR),
     "-c", "1", "-q", "-t", "raw", "-"],
    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

time.sleep(0.4)   # let arecord settle

play = subprocess.Popen(["paplay", wav_in],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

# Read for the duration plus a little tail, and record when playback starts.
read_len = int(SR * (DUR + 0.5))
t_start = time.time()
chunks = []
need = read_len
while need > 0:
    b = rec.stdout.read(min(65536, need * 2))
    if not b:
        break
    chunks.append(b)
    need -= len(b) // 2
raw = b"".join(chunks)

play.wait()
time.sleep(0.2)
rec.terminate()
try:
    rec.wait(timeout=3)
except Exception:
    rec.kill()

mic = np.frombuffer(raw[:len(raw) // 2 * 2], dtype=np.int16).astype(np.float32) / 32768.0
print(f"captured {len(mic)} mic samples ({len(mic)/SR:.2f}s)")

if len(mic) < SR:
    print("FATAL: no mic audio captured")
    sys.exit(1)

# ---- find the true delay and peak correlation ----------------------------
n = min(len(mic), len(sig))
a = mic[:n]
b = sig[:n]
# Remove DC.
a = a - a.mean()
b = b - b.mean()

max_lag = int(0.4 * SR)
best_lag, best_corr = 0, -2.0
corrs = []
for lag in range(-max_lag, max_lag + 1, 8):
    if lag >= 0:
        x, y = b[lag:lag + n - max_lag], a[:n - max_lag]
    else:
        x, y = b[:n - max_lag + lag], a[-lag:n - max_lag]
    m = min(len(x), len(y))
    if m < SR // 2:
        continue
    xa, ya = x[:m] - x[:m].mean(), y[:m] - y[:m].mean()
    d = np.linalg.norm(xa) * np.linalg.norm(ya)
    if d < 1e-9:
        continue
    c = float(np.dot(xa, ya) / d)
    corrs.append((lag, c))
    if c > best_corr:
        best_corr, best_lag = c, lag

print(f"\npeak correlation : {best_corr:+.3f} at lag {best_lag} "
      f"({best_lag / SR * 1000:.0f}ms)")

# Report the correlation curve shape.
print("\ncorrelation vs lag:")
for lag, c in corrs[::max(1, len(corrs) // 12)]:
    bar = "#" * int(max(0, c) * 40)
    print(f"  {lag/SR*1000:>7.0f}ms {c:+.3f} {bar}")

# ---- verdict --------------------------------------------------------------
# For an adaptive canceller to converge you need a strong, stable
# correlation between reference and echo. Below ~0.5 the filter cannot
# estimate the echo path and will amplify rather than cancel.
STRONG = 0.5
print()
check(f"peak correlation is strong enough for AEC (>= {STRONG})",
      best_corr >= STRONG,
      f"peak {best_corr:+.3f} at {best_lag/SR*1000:.0f}ms")
check("a clear correlation peak exists (not flat/noise)",
      best_corr > 0.3, f"peak {best_corr:+.3f}")

if best_corr < STRONG:
    print("\nVERDICT: the reference and the mic are too weakly related for")
    print("an adaptive echo canceller to converge. No filter tuning will")
    print("fix this; the barge-in detector must not trust mic VAD during TTS.")
else:
    print(f"\nVERDICT: the echo path is cancellable. Align the reference to "
          f"~{best_lag/SR*1000:.0f}ms and the filter should converge.")

print(f"\nfailures: {len(results)}")
sys.exit(0)
