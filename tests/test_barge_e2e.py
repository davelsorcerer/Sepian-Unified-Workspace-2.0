"""End-to-end barge-in test against the REAL plugin wrapper.

Feeds synthetic audio through the plugin's actual wrapped_read_audio
(standing in for arecord) across several TTS sessions, matching the
wake-word-only architecture:

 * voice activity alone must NEVER stop playback — the mic hears the
   node's own reply at full volume, so a VAD trigger self-interrupts;
 * a transcript containing the wake word stops playback, on the first
   AND every later session (the hasattr/None bug used to kill it);
 * a wake word that is an echo of the reply's own text is ignored;
 * with no STT available the node stays quiet.

Also verifies no detection error is swallowed and that TTS-era audio
is never buffered into the Whisper STT buffer.
"""
import sys
import os
import io
import math
import struct
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


def speech_frame(n_samples, sample_rate, f0=140.0, amp=0.35):
    """A voiced, speech-like tone burst (not a pure sine — add jitter)."""
    out = bytearray()
    for i in range(n_samples):
        t = i / sample_rate
        jitter = 1.0 + 0.15 * math.sin(2 * math.pi * 3.0 * t)
        v = (math.sin(2 * math.pi * f0 * jitter * t)
             + 0.5 * math.sin(2 * math.pi * f0 * 2.1 * t)
             + 0.25 * math.sin(2 * math.pi * f0 * 3.3 * t))
        out += struct.pack("<h", int(max(-1.0, min(1.0, v * amp)) * 32767))
    return bytes(out)


class PacedStdout:
    """BytesIO that yields one chunk per read, paced in real time.

    The convergence window is measured in wall-clock time, so a pipe that
    drains instantly would put every frame inside it and never exercise
    detection. Real arecord delivers 20ms frames every 20ms; match that.
    """

    def __init__(self, chunks, chunk_bytes, pace=0.02):
        self._chunks = list(chunks)
        self._chunk_bytes = chunk_bytes
        self._pace = pace

    def read(self, n):
        if not self._chunks:
            return b""
        time.sleep(self._pace)
        return self._chunks.pop(0)


class FakeProc:
    """Stands in for the arecord subprocess."""
    def __init__(self, chunks, chunk_bytes):
        self.stdout = PacedStdout(chunks, chunk_bytes)
        self._alive = True

    def poll(self):
        return None if self._alive else 0


class Tts:
    def __init__(self):
        self.stopped = 0
    def stop(self):
        self.stopped += 1


class Voice:
    def __init__(self, chunk, channels, sample_rate):
        self._chunk = chunk
        self._channels = channels
        self._sample_rate = sample_rate
        self._tts_active = threading.Event()
        self._post_tts_until = 0.0
        self._frames_lock = threading.Lock()
        self._current_frames = []
        self._echo_suppression = True
        self._echo_buffer_seconds = 2.5
        self._reader_stop = threading.Event()
        self._tts_start_time = None
        self.tts = Tts()
        self._arecord_proc = None
        self._barge_debug_count = 0
        self._read_audio = lambda: None
        # Attributes the plugin's AEC/VAD path reads.
        self.vad = None


from plugins.aec_vad_plugin import AecVadPlugin

SAMPLE_RATE = 48000
CHUNK = 960          # 20ms
CHANNELS = 1

# Build enough frames to outlast the 500ms convergence window and the
# 3-consecutive-frame sustain requirement.
N_FRAMES = 120
voice = Voice(CHUNK, CHANNELS, SAMPLE_RATE)
voice.vad = None

plugin = AecVadPlugin()
plugin.config = {"aec_converge_ms": 500, "echo_buffer_seconds": 2.5}
plugin._reference_playback_available = True
plugin._tts_playback_active = True
plugin._barge_err_logged = False
plugin._voice_manager = voice

# A permissive stand-in for webrtcvad: the real one may reject synthetic
# tone bursts, and this test is about the convergence-timer control flow,
# not VAD accuracy.
class AlwaysSpeech:
    def is_speech(self, frame, rate=None):
        return True
    def is_speech_silence(self, *a, **k):
        return False


plugin.vad = AlwaysSpeech()
voice.vad = plugin.vad

original = voice._read_audio
plugin._wrap_voice_capture()
wrapped = voice._read_audio
check("plugin wrapped _read_audio", wrapped is not original)

# ---- run real sessions through the wrapper -------------------------------
errs = []


def run_session(transcribe, spoken_text=""):
    """Feed one TTS session through the wrapper; return its stop delta.

    transcribe: callable for voice._transcribe_frames, or None for a
    voice with no STT at all. spoken_text is the reply currently being
    spoken — the echo guard compares the transcript's wake word against
    it, so an identical wake word in the reply means our own echo.
    """
    voice._tts_active.set()
    voice._tts_start_time = None      # fresh, as a new reply would be
    if transcribe is None:
        if hasattr(voice, "_transcribe_frames"):
            del voice._transcribe_frames
    else:
        voice._transcribe_frames = transcribe
    plugin._tts_spoken_text = spoken_text

    frames = [speech_frame(CHUNK * CHANNELS, SAMPLE_RATE)
              for _ in range(N_FRAMES)]
    voice._arecord_proc = FakeProc(frames, CHUNK * CHANNELS * 2)

    before = voice.tts.stopped
    t = threading.Thread(target=wrapped, daemon=True)
    t.start()
    t.join(timeout=30)

    # The wake check runs on a background thread — give it a moment to
    # land before tearing the session down.
    deadline = time.time() + 3
    while time.time() < deadline and voice.tts.stopped == before:
        time.sleep(0.05)
    delta = voice.tts.stopped - before

    # TTS ends -> the reset
    voice._tts_active.clear()
    if getattr(voice, "_tts_start_time", None) is not None:
        voice._tts_start_time = None
    errs.append(plugin._barge_err_logged)
    plugin._barge_err_logged = False
    return delta


# 1) Speech without the wake word: VAD alone must not stop playback.
no_wake = run_session(lambda frames: "the weather is nice today",
                      "here is your answer")
# 2) No STT on the voice at all: stay quiet.
no_stt = run_session(None, "here is your answer")
# 3) Wake word in the transcript, reply does NOT contain it: stop.
#    (A later session — the case the hasattr/None bug killed.)
woke = run_session(lambda frames: "adam stop please",
                   "the answer is seven")
# 4) Wake word in the transcript AND in the reply: our own echo.
echo = run_session(lambda frames: "adam stop please",
                   "hey adam, here is your answer")

sessions = [no_wake, no_stt, woke, echo]

check("voice activity alone never stops TTS (no self-barge)",
      no_wake == 0, f"stopped={no_wake}")
check("missing STT stays quiet",
      no_stt == 0, f"stopped={no_stt}")
check("wake word during TTS stops playback on a later session "
      "(the previously-dead case)", woke >= 1, f"stopped={woke}")
check("echo of the reply's own wake word is ignored",
      echo == 0, f"stopped={echo}")
check("no detection error was swallowed",
      not any(errs), f"errs={errs}")

# ---- and the audio must NOT be fed to STT during TTS -------------------
check("TTS-era audio is not buffered for Whisper",
      len(voice._current_frames) == 0,
      f"buffered {len(voice._current_frames)} frames")

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
sys.exit(1 if results else 0)
