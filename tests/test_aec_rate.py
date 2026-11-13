"""AEC/VAD sample-rate handling.

The AEC used to assume the microphone was already 16 kHz. A 48 kHz mic
therefore produced chunks that were labelled 16 kHz, so the filter and VAD
ran on the wrong timeline. These checks pin the fix: AEC/VAD stay at
16 kHz internally, while capture is resampled from the real device rate.
"""
import os
import sys

import numpy as np

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from plugins.aec_vad_plugin import AecVadPlugin, NlmsAec, AUDIOOP_AVAILABLE

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class Voice48:
    _sample_rate = 48000


class Voice16:
    _sample_rate = 16000


p = AecVadPlugin()
check("AEC processing rate stays at 16 kHz",
      p.sample_rate == 16000, f"sample_rate={p.sample_rate}")
check("default input rate is 16 kHz",
      p.input_sample_rate == 16000, f"input={p.input_sample_rate}")

p._adopt_input_rate(Voice48())
check("48 kHz microphone rate is adopted",
      p.input_sample_rate == 48000, f"input={p.input_sample_rate}")
check("adopting 48 kHz does not change the AEC rate",
      p.sample_rate == 16000, f"sample_rate={p.sample_rate}")

status = p.execute("aec_status", {})
check("status reports the live input rate",
      status.get("ok") and status["result"].get("input_sample_rate") == 48000,
      str(status))
check("status reports resampling",
      status.get("ok") and status["result"].get("resampling") is True,
      str(status))

if AUDIOOP_AVAILABLE:
    # 20 ms at 48 kHz = 960 mono S16 samples.
    chunk = (np.sin(np.linspace(0, 2 * np.pi * 440, 960)) * 8000).astype(np.int16).tobytes()
    out1 = p._resample_to_aec(chunk, 48000)
    out2 = p._resample_to_aec(chunk, 48000)
    n1, n2 = len(out1) // 2, len(out2) // 2
    check("48 kHz capture is converted to ~320 samples per 20 ms",
          300 <= n1 <= 340, f"first chunk -> {n1} samples")
    check("resampler carries state across chunks",
          600 <= n1 + n2 <= 680,
          f"two chunks -> {n1 + n2} samples (expected ~640)")
    check("resampled output is S16_LE mono",
          len(out1) % 2 == 0, f"bytes={len(out1)}")

    # The resampled chunk must be usable by the 16 kHz NLMS engine.
    mic16 = np.frombuffer(out1, dtype=np.int16).astype(np.float32) / 32768.0
    engine = NlmsAec(frame_len=320, filter_len=1024, mu=0.1)
    cleaned = engine.process(mic16, np.zeros(len(mic16), dtype=np.float32))
    check("48 kHz capture runs through the 16 kHz NLMS engine",
          len(cleaned) == len(mic16) and np.all(np.isfinite(cleaned)),
          f"in={len(mic16)} out={len(cleaned)}")
else:
    check("audioop available for resampling", False,
          "audioop missing on this Python build")

p2 = AecVadPlugin()
native = b"\x00\x01" * 320
check("16 kHz capture passes through without resampling",
      p2._resample_to_aec(native, 16000) == native)

p2._adopt_input_rate(Voice48())
p2._adopt_input_rate(Voice16())
check("changing input rate resets resampler state",
      p2._mic_resample_state is None and p2.input_sample_rate == 16000,
      f"input={p2.input_sample_rate}")


class FakeSoundDevice:
    """A 48 kHz-only output device; input probing must be skipped."""
    @staticmethod
    def query_devices():
        return [{"name": "HDMI TV", "max_input_channels": 0,
                 "max_output_channels": 2, "default_samplerate": 48000}]

    @staticmethod
    def check_output_settings(device, samplerate, channels):
        assert samplerate == 48000, samplerate

    @staticmethod
    def check_input_settings(**kwargs):
        raise AssertionError("probed an output-only device for input")


sys.modules["sounddevice"] = FakeSoundDevice
p3 = AecVadPlugin()
p3._adopt_input_rate(Voice48())
probe = p3.execute("aec_test_device", {})
probe_dev = (probe.get("result", {}).get("devices") or [{}])[0]
check("device probe uses the 48 kHz output rate, not 16 kHz",
      probe.get("ok") and probe_dev.get("output_rate") == 48000
      and probe_dev.get("out_ok") is True,
      str(probe))
check("device probe no longer reports in_16k/out_16k fields",
      "in_16k" not in probe_dev and "out_16k" not in probe_dev,
      str(probe_dev))
del sys.modules["sounddevice"]

if results:
    print(f"\nFAILED: {len(results)} check(s)")
    sys.exit(1)
print("\nALL PASS")
