"""Speech: viseme mapping, the TTSManager (edge/espeak playback)
and the VoiceManager (wake word, STT, barge-in).
"""

import asyncio
import math
import numpy as np
import os
import queue
import re
import struct
import subprocess
import tempfile
import threading
import time

from difflib import SequenceMatcher
from sepian_audio import _audio_tools, get_audio_duration
from sepian_env import (    EDGE_TTS_AVAILABLE, NeuralVAD, WHISPER_AVAILABLE, edge_tts, whisper,
)

LETTER_TO_VISEME = {
    'a': 'AEI', 'e': 'E', 'i': 'E', 'y': 'E',
    'o': 'O', 'u': 'U',
    'f': 'F', 'v': 'F',
    'k': 'K', 'g': 'K', 'c': 'K',
    'l': 'L', 'n': 'L', 'd': 'L', 't': 'L',
    'm': 'M', 'b': 'M', 'p': 'M',
    's': 'S', 'z': 'S', 'x': 'S',
    'h': 'SH', 'w': 'U', 'r': 'R',
    'q': 'K', 'j': 'SH',
    ' ': None, '.': None, ',': None, '!': None, '?': None,
}

def _pactl_available():
    """Is `pactl` on PATH?

    Kept separate because _ensure_mic_gain runs on every start, including
    on machines with no PulseAudio at all, where the gain simply does not
    apply and a missing binary must not be reported as an error.
    """
    return any(os.path.isfile(os.path.join(d, "pactl"))
               for d in (os.environ.get("PATH") or "").split(os.pathsep) if d)


def parse_source_volume(pactl_output):
    """Percent gain of a Pulse source from `pactl get-source-volume`.

    Live input (this box, before the fix):

        Volume: front-left: 13205 /  20% / -41.74 dB, front-right: 13205 /  20% / -41.74 dB

    Returns the first channel's integer percent, or None when the shape
    is not recognized — a caller deciding whether to raise the gain must
    never act on a guess.
    """
    m = re.search(r"front-left:\s*\d+\s*/\s*(\d+)\s*%", str(pactl_output or ""))
    return int(m.group(1)) if m else None


def text_to_viseme_sequence(text, target_duration_ms=None):
    text = text.lower()
    raw_sequence = []
    for ch in text:
        if ch in LETTER_TO_VISEME:
            viseme = LETTER_TO_VISEME[ch]
            dur = 80 if ch in 'aeiouy' else 60
            raw_sequence.append((viseme, dur))
        else:
            raw_sequence.append((None, 40))
    if not raw_sequence:
        return []
    if target_duration_ms is None or target_duration_ms <= 0:
        return raw_sequence
    total_raw = sum(d for _, d in raw_sequence)
    if total_raw <= 0:
        return raw_sequence
    scale = target_duration_ms / total_raw
    scaled = []
    for viseme, dur in raw_sequence:
        scaled.append((viseme, max(20, int(dur * scale))))
    return scaled

class TTSManager:
    def __init__(self, voice="en-GB-RyanNeural", backend="auto", debug=True, echo_suppression=True, audio_latency_offset=0.0):
        self.voice = voice
        self.backend_pref = backend
        self.debug = debug
        self.echo_suppression = echo_suppression
        self.audio_latency_offset = float(audio_latency_offset)
        self.queue = queue.Queue(maxsize=10)
        self.busy = threading.Event()
        self.stop_flag = threading.Event()
        self.worker = None
        self.on_start = None
        self.on_end = None
        self._tools = _audio_tools
        self._active_backend = self._select_backend()
        print(f"[TTS] Backend: {self._active_backend}, audio_latency_offset: {self.audio_latency_offset:.3f}s", flush=True)
        self.current_text = ""
        self.current_text_lock = threading.Lock()
        self._speaking_listeners = []
        self._last_duration = 0.0

    def add_speaking_listener(self, listener):
        self._speaking_listeners.append(listener)

    def _fire_speaking(self, event, duration=0.0, playback_start_time=None):
        for cb in self._speaking_listeners:
            try: cb(event, duration, playback_start_time)
            except Exception as e:
                print(f"[TTS] listener error: {e}")

    def _select_backend(self):
        pref = self.backend_pref
        if pref == "paplay" and "paplay" in self._tools: return "paplay"
        if pref == "aplay" and "aplay" in self._tools: return "aplay"
        if pref == "ffplay" and "ffplay" in self._tools: return "ffplay"
        if pref == "mpg123" and "mpg123" in self._tools: return "mpg123"
        if pref == "pico2wave" and "pico2wave" in self._tools: return "pico2wave"
        for tool in ["paplay", "mpg123", "ffplay", "aplay", "play", "cvlc"]:
            if tool in self._tools: return tool
        return "fallback"

    def speak(self, text, on_start=None, on_end=None, blocking=False):
        if not text: return
        clean = re.sub(r"<tool_call>.*?</tool_call>", "", text, flags=re.DOTALL).strip()
        if not clean: return
        self.on_start = on_start
        self.on_end = on_end

        if blocking:
            self.busy.set()
            with self.current_text_lock: self.current_text = clean
            if on_start:
                try: on_start()
                except: pass
            try: self._speak_sync(clean)
            except Exception as e: print(f"[TTS] blocking error: {e}")
            with self.current_text_lock: self.current_text = ""
            self.busy.clear()
            if on_end:
                try: on_end()
                except: pass
            return

        try:
            self.queue.put_nowait(clean)
            # Diagnostic: distinguishes "queued but the worker never
            # drained it" from "never queued at all" when Adam goes
            # silent. qsize matters: a worker stuck in playback shows a
            # growing depth here, one reply at a time.
            print(f"[TTS] queued len={len(clean)} depth="
                  f"{self.queue.qsize()}/10", flush=True)
        except queue.Full:
            # This used to be a bare `pass`: a reply vanished with no
            # trace anywhere, which reads exactly as 'he didn't respond'.
            print(f"[TTS] QUEUE FULL (10) — DROPPED reply, "
                  f"len={len(clean)}", flush=True)
        self._ensure_worker()

    def stop(self):
        self.stop_flag.set()
        try:
            while True: self.queue.get_nowait()
        except queue.Empty: pass
        with self.current_text_lock: self.current_text = ""
        time.sleep(0.05)
        self.stop_flag.clear()
        self.busy.clear()
        self._fire_speaking("end", 0.0)

    def shutdown(self):
        self.stop()

    def _ensure_worker(self):
        if self.worker and self.worker.is_alive(): return
        self.stop_flag.clear()
        self.worker = threading.Thread(target=self._worker, daemon=True)
        self.worker.start()

    def _worker(self):
        while not self.stop_flag.is_set():
            try:
                text = self.queue.get(timeout=0.3)
            except queue.Empty: continue
            self.busy.set()
            with self.current_text_lock: self.current_text = text
            if self.on_start:
                try: self.on_start()
                except: pass
            try:
                self._speak_sync(text)
            except Exception as e:
                print(f"[TTS] worker speak error: {e}")
            with self.current_text_lock: self.current_text = ""
            self.busy.clear()
            if self.on_end:
                try: self.on_end()
                except Exception as e: print(f"[TTS] on_end error: {e}")
    def _generate_audio(self, text):
        backend = self._active_backend
        if backend == "pico2wave":
            wav_file = self._generate_wav_pico(text)
            if wav_file:
                dur = get_audio_duration(wav_file) or 0.0
                return wav_file, dur
            return None, 0.0
        mp3_file = self._generate_mp3(text)
        if not mp3_file:
            return None, 0.0
        dur = get_audio_duration(mp3_file) or 0.0
        if backend == "aplay":
            wav_file = self._mp3_to_wav(mp3_file)
            if wav_file:
                try: os.unlink(mp3_file)
                except: pass
                dur = get_audio_duration(wav_file) or dur
                return wav_file, dur
            return None, 0.0
        return mp3_file, dur

    def _get_play_cmd(self, audio_file):
        backend = self._active_backend
        if backend == "paplay": return ["paplay", audio_file]
        elif backend == "mpg123": return ["mpg123", "-q", audio_file]
        elif backend == "ffplay": return ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", audio_file]
        elif backend == "aplay": return ["aplay", "-q", audio_file]
        elif backend == "play": return ["play", "-q", audio_file]
        elif backend == "cvlc": return ["cvlc", "--intf", "dummy", "--play-and-exit", audio_file]
        elif backend == "pico2wave": return ["aplay", "-q", audio_file]
        return ["paplay", audio_file]

    def _speak_sync(self, text):
        import time
        t0 = time.time()
        audio_file, duration = self._generate_audio(text)
        if not audio_file:
            # Silent return: the reply is dropped with nothing in any
            # log. With edge-tts dead (WSS 403) a generation failure is
            # a real possibility, and 'he didn't say anything' is the
            # only symptom it leaves behind.
            print(f"[TTS] NO AUDIO GENERATED (backend="
                  f"{self._active_backend}) for len={len(text)} — "
                  f"not speaking", flush=True)
            return
        print(f"[TTS] Audio generated in {time.time()-t0:.2f}s. File: {audio_file}", flush=True)
        
        playback_start = time.time() + self.audio_latency_offset
        print(f"[TTS] Firing 'start' event at {playback_start:.2f} (with offset {self.audio_latency_offset:.3f})", flush=True)
        self._fire_speaking("start", duration, playback_start)
        
        cmd = self._get_play_cmd(audio_file)
        print(f"[TTS] Launching playback subprocess: {cmd} at {time.time():.2f}", flush=True)
        self._play_subprocess(cmd)
        
        print(f"[TTS] Playback subprocess returned at {time.time():.2f}", flush=True)
        self._fire_speaking("end", duration)
        try: os.unlink(audio_file)
        except: pass

    def stop(self):
        self.stop_flag.set()

    def _play_subprocess(self, cmd):
        try:
            self.stop_flag.clear()
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            while proc.poll() is None:
                if self.stop_flag.is_set():
                    proc.terminate()
                    print("[TTS] Playback terminated by stop_flag", flush=True)
                    break
                time.sleep(0.05)
                if self.stop_flag.is_set():
                    try: proc.terminate()
                    except: pass
                    try: proc.wait(timeout=0.5)
                    except: pass
                    break
                time.sleep(0.05)
        except Exception as e:
            print(f"[TTS] play error: {e}")

    def _generate_mp3(self, text):
        if EDGE_TTS_AVAILABLE:
            try:
                async def _generate():
                    communicate = edge_tts.Communicate(text[:3000], self.voice)
                    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
                        return tf.name, communicate
                loop = asyncio.new_event_loop()
                try:
                    asyncio.set_event_loop(loop)
                    mp3_file, communicate = loop.run_until_complete(_generate())
                    loop.run_until_complete(communicate.save(mp3_file))
                    return mp3_file
                finally:
                    try: loop.close()
                    except: pass
            except Exception as e:
                print(f"[TTS] edge-tts error: {e}")
        # Fallback: local espeak-ng (Microsoft edge-tts is disabled on this machine)
        return self._generate_wav_espeak(text)

    def _generate_wav_espeak(self, text):
        import shutil
        if not shutil.which("espeak-ng"): return None
        txt_file = None
        try:
            wav_file = tempfile.mktemp(suffix=".wav")
            # espeak-ng reads a UTF-8 text file with -f and has no
            # practical input-size limit that way. The old code passed the
            # text as a command-line *argument*, which forced a
            # text[:1000] cap: on this machine edge-tts is blocked
            # (WSS handshake 403), so espeak is the real backend, and any
            # reply longer than a few sentences was cut off mid-thought.
            with tempfile.NamedTemporaryFile(
                    mode="w", suffix=".txt", delete=False,
                    encoding="utf-8") as tf:
                tf.write(text)
                txt_file = tf.name
            # Synthesis costs roughly 0.3 ms/char (~1s for a 3300-char
            # reply), so scale the timeout with length instead of the old
            # flat 10s that could kill a long reply mid-generation.
            result = subprocess.run(
                ["espeak-ng", "-v", "en-gb", "-f", txt_file, "-w", wav_file],
                capture_output=True, timeout=max(30, len(text) // 100))
            if result.returncode == 0 and os.path.exists(wav_file): return wav_file
        except Exception: return None
        finally:
            if txt_file:
                try: os.unlink(txt_file)
                except: pass
        return None

    def _generate_wav_pico(self, text):
        if "pico2wave" in self._tools:
            try:
                wav_file = tempfile.mktemp(suffix=".wav")
                result = subprocess.run(["pico2wave", "-w", wav_file, "-l", "en-GB", text[:1000]],
                                        capture_output=True, timeout=10)
                if result.returncode == 0 and os.path.exists(wav_file): return wav_file
            except Exception: pass
        # Fallback: local espeak-ng
        return self._generate_wav_espeak(text)

    def _mp3_to_wav(self, mp3_file):
        if "ffmpeg" not in _audio_tools: return None
        try:
            wav_file = tempfile.mktemp(suffix=".wav")
            result = subprocess.run(["ffmpeg", "-y", "-i", mp3_file, "-ar", "16000", "-ac", "1", wav_file],
                                    capture_output=True, timeout=30)
            if result.returncode == 0 and os.path.exists(wav_file): return wav_file
        except Exception: return None

class VoiceManager:
    WAKE_VARIANTS = {
        "adam": ["atom", "atam", "addam", "adams", "aiden", "admin", "atm"],
        "jarvis": ["travis", "service", "jarvus", "jarves"],
        "computer": ["compter", "computor", "compute"],
    }

    WAKE_LOOP = "WAKE_LOOP"
    COMMAND_RECORD = "COMMAND_RECORD"
    ACTIVE_LISTEN = "ACTIVE_LISTEN"
    MUTED = "MUTED"

    def __init__(self, config, callbacks):
        self.config = config
        self.callbacks = callbacks
        self.running = False
        self.mode = self.WAKE_LOOP
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self.whisper_model = None
        self.initialized = False
        self._sample_rate = int(config.get("sample_rate", 16000))
        self._channels = int(config.get("channels", 1))
        self._chunk = int(config.get("audio_chunk_size", 1024))
        self._mic_device = config.get("mic_device", "pulse")
        self._arecord_proc = None
        self._current_frames = []
        self._frames_lock = threading.Lock()
        self._reader_thread = None
        self._reader_stop = threading.Event()
        self._tts_active = threading.Event()
        self._post_tts_until = 0.0
        self._playback_start_time = 0.0
        self._playback_start_time = 0.0
        self._echo_buffer_seconds = float(config.get("echo_buffer_seconds", 2.5))
        self._echo_suppression = bool(config.get("echo_suppression", True))
        self._barge_in_enabled = bool(config.get("barge_in_enabled", False))
        # Voice-side mirror of the app-level Barge Mode toggle. The app
        # pushes this on toggle; not persisted from here.
        self.barge_mode = bool(config.get("barge_mode", True))
        self._wake_check_interval = float(config.get("wake_check_interval", 1.0))
        self._phrase_time_limit_cmd = int(config.get("phrase_time_limit_cmd", 20))
        self._pause_threshold = float(config.get("pause_threshold", 2.0))
        self._energy_threshold = int(config.get("energy_threshold", 300))
        self._active_idle_start = None
        self._active_idle_timeout = 300.0

    # Class-level default so the flag is readable even on an instance that
    # never ran __init__ (tests build VoiceManager with __new__).
    _in_call = False

    def set_in_call(self, active):
        """Mark a live video call, so ACTIVE_LISTEN is not timed out.

        During a call the caller IS the conversation. The normal 300s
        idle timeout would drop Adam back to WAKE_LOOP partway through,
        and from then on he would demand the wake word before every
        reply — which reads exactly as 'he stopped responding'. Entering
        a call also switches to ACTIVE_LISTEN so the caller never has to
        say the wake word at all.
        """
        active = bool(active)
        self._in_call = active
        if active:
            self.set_mode(self.ACTIVE_LISTEN)
            self._active_idle_start = time.time()
        elif self.get_mode() == self.ACTIVE_LISTEN:
            self.set_mode(self.WAKE_LOOP)
            self._active_idle_start = None
        print(f"[Voice] call mode {'ON' if active else 'OFF'} -> "
              f"{self.get_mode()}", flush=True)

    def set_mode(self, mode):
        with self._lock: self.mode = mode

    def get_mode(self):
        with self._lock: return self.mode

    def _call(self, name, *args):
        cb = self.callbacks.get(name)
        if cb:
            try: cb(*args)
            except: pass

    def on_tts_event(self, event, duration=0.0, playback_start_time=None):
        if event == "start":
            self._tts_active.set()
            with self._frames_lock: self._current_frames = []
            self.set_mode(self.MUTED)
            self._playback_start_time = playback_start_time if playback_start_time is not None else time.time()
        elif event == "end":
            self._tts_active.clear()
            if self._playback_start_time is not None:
                expected_end = self._playback_start_time + duration
            else:
                expected_end = time.time()
            # Keep the configured echo buffer after playback actually ends;
            # the playback estimate alone can expire before acoustic echo does.
            safety_margin = max(0.75, self._echo_buffer_seconds)
            self._post_tts_until = max(
                expected_end + safety_margin,
                time.time() + safety_margin,
            )
            with self._frames_lock: self._current_frames = []
            self.set_mode(self.ACTIVE_LISTEN)
            self._active_idle_start = time.time()
    def initialize_hardware(self):
        # Two independent subsystems: microphone capture (arecord) and
        # offline speech recognition (Whisper). They used to be coupled,
        # which meant a Whisper load failure (e.g. PyTorch/CUDA mismatch,
        # missing model weights, or no GPU) took the entire voice path
        # down. Decoupled: the mic initializes if arecord works; Whisper
        # is best-effort and its failure is surfaced as a status message,
        # not a fatal init error.
        if "arecord" not in _audio_tools:
            return False, "arecord not found (install alsa-utils)"

        # --- 1. Test the microphone hardware ---
        try:
            test_proc = subprocess.Popen(
                ["arecord", "-D", self._mic_device, "-f", "S16_LE", "-r", str(self._sample_rate),
                 "-c", str(self._channels), "-d", "1", "-q", "/tmp/sepiantest.wav"],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
            test_proc.wait(timeout=3)
            if test_proc.returncode != 0:
                err = test_proc.stderr.read().decode("utf-8", errors="replace").strip()
                return False, f"Microphone test failed (device={self._mic_device}): {err}"
        except Exception as e:
            return False, f"Microphone test failed: {e}"

        # --- 1b. Capture gain: a deaf mic passes the test above --------
        # The hardware test only checks arecord's EXIT CODE, so a source
        # turned almost all the way down still reports "Microphone ready".
        # Nothing in this app ever sets the gain, so it drifts with the
        # desktop mixer — and when it drifts DOWN the failure is silent:
        # the wake loop gates on RMS and simply never fires, so Adam stops
        # answering without a single error anywhere. Measured live: the
        # C920 had fallen to 20% (-41.7 dB) and a 3s capture came back at
        # peak=4, pure digital silence, while the mic test returned ok.
        self._ensure_mic_gain()

        # --- 2. Best-effort Whisper load (do NOT abort mic init on failure) ---
        whisper_msg = "loaded"
        if (
            os.environ.get("SEPIAN_DISABLE_WHISPER") != "1"
            and WHISPER_AVAILABLE
            and whisper is not None
        ):
            model_name = self.config.get("whisper_model", "tiny")
            self._call("on_status", f"Loading whisper '{model_name}'...")
            try:
                whisper_device = self.config.get("whisper_device", "cpu")
                self.whisper_model = whisper.load_model(model_name, device=whisper_device)
                whisper_msg = f"loaded '{model_name}' on {whisper_device}"
            except Exception as e:
                # Log loudly so the user knows why wake-word / STT is disabled.
                print(f"[Voice] Whisper load failed; mic will work but wake-word "
                      f"detection is disabled: {e}", flush=True)
                self.whisper_model = None
                whisper_msg = f"disabled ({type(e).__name__}: {str(e)[:80]})"
        else:
            whisper_msg = "not installed (optional)"
            self.whisper_model = None

        self.vad = NeuralVAD(sample_rate=self._sample_rate, threshold=0.3)
        self.initialized = True
        msg = f"Microphone ready (device={self._mic_device}; whisper {whisper_msg}; VAD active)"
        return True, msg

    def _ensure_mic_gain(self):
        """Raise the Pulse default source's gain if it has drifted low.

        Runtime-only by design: it is applied to the live audio server on
        every start and never written to config, so the desktop mixer
        stays authoritative and nothing persists across a reboot.

        A gain of 0 in config disables this entirely (for a user who wants
        to drive the level from their own mixer).
        """
        want = float(self.config.get("mic_gain", 75) or 0)
        if want <= 0:
            return None
        if not _pactl_available():
            return None
        try:
            src = subprocess.run(
                ["pactl", "get-default-source"],
                capture_output=True, text=True, timeout=4).stdout.strip()
        except Exception:
            return None
        if not src or src.startswith("@"):
            # "@DEFAULT_SOURCE@" is what pactl ECHOES back when it has no
            # server to resolve against — not a real source name.
            return None
        try:
            out = subprocess.run(
                ["pactl", "get-source-volume", src],
                capture_output=True, text=True, timeout=4).stdout
        except Exception:
            return None
        cur = parse_source_volume(out)
        if cur is None or cur >= want:
            return None          # already adequate, or unreadable: leave alone
        try:
            subprocess.run(["pactl", "set-source-volume", src, f"{want:.0f}%"],
                           capture_output=True, timeout=4)
            subprocess.run(["pactl", "set-source-mute", src, "0"],
                           capture_output=True, timeout=4)
        except Exception:
            return None
        print(f"[Voice] mic gain was {cur}% on {src}; raised to {want:.0f}% "
              f"(at {cur}% Adam is effectively deaf: the wake loop's RMS "
              f"gate never fires)", flush=True)
        return (f"mic gain was {cur}% on {src}, raised to {want:.0f}%")

    def start(self):
        if self.running: return
        if not self.initialized:
            ok, msg = self.initialize_hardware()
            if not ok:
                self._call("on_error", msg)
                return
        self.running = True
        self._stop_event.clear()
        self._reader_stop.clear()
        self._start_recorder()
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self.running = False
        self._stop_event.set()
        self._reader_stop.set()
        self._stop_recorder()

    def _start_recorder(self):
        try:
            cmd = ["arecord", "-D", self._mic_device, "-f", "S16_LE", "-r", str(self._sample_rate), "-c", str(self._channels), "-q"]
            self._arecord_proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            self._reader_thread = threading.Thread(target=self._read_audio, daemon=True)
            self._reader_thread.start()
        except Exception as e:
            print(f"[Voice] arecord start error: {e}")

    def _stop_recorder(self):
        if self._arecord_proc:
            try:
                self._arecord_proc.terminate()
                self._arecord_proc = None
            except: pass

    def _read_audio(self):
        chunk_bytes = self._chunk * self._channels * 2
        try:
            while not self._reader_stop.is_set() and self._arecord_proc and self._arecord_proc.poll() is None:
                data = self._arecord_proc.stdout.read(chunk_bytes)
                if not data: break
                
                # Barge-in detection: Even if muted (AI speaking), check for user speech
                if self._echo_suppression and self._is_muted():
                    if self._barge_in_enabled and self._tts_active.is_set():
                        try:
                            samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                            # Check a few windows for speech
                            window_size = 320
                            for i in range(0, len(samples) - window_size, window_size):
                                if self.vad.is_speech(samples[i:i+window_size]):
                                    print("[Voice] Barge-in detected! Stopping TTS...", flush=True)
                                    self.tts.stop()
                                    with self._frames_lock: self._current_frames = []
                                    self._post_tts_until = time.time() + self._echo_buffer_seconds
                                    break
                        except Exception as e:
                            pass
                    continue

                with self._frames_lock:
                    self._current_frames.append(data)
                    max_frames = int(self._sample_rate / self._chunk * 30)
                    if len(self._current_frames) > max_frames:
                        self._current_frames = self._current_frames[-max_frames:]
        except Exception as e:
            print(f"[Voice] read error: {e}")

    def _is_muted(self):
        return self._tts_active.is_set() or time.time() < self._post_tts_until

    def _drain_frames(self):
        with self._frames_lock:
            frames = self._current_frames
            self._current_frames = []
        return list(frames)

    def _fuzzy_match(self, a, b):
        if not a or not b: return False
        if abs(len(a) - len(b)) > 2: return False
        threshold = 0.65 + (0.25 * self.config.get("wake_sensitivity", 0.5))
        return SequenceMatcher(None, a, b).ratio() >= threshold

    def _contains_wake(self, text):
        if not text: return False
        wake = self.config.get("wake_word", "adam").lower().strip()
        text_lower = text.lower()
        if wake in text_lower: return True
        words = re.findall(r"[a-z']+", text_lower)
        variants = self.WAKE_VARIANTS.get(wake, [])
        for w in words:
            if w == wake or w in variants or self._fuzzy_match(w, wake): return True
        return False

    def _barge_is_wake(self, text):
        """Strict wake-word test for barge-in.

        Deliberately stricter than _contains_wake. The microphone hears the
        node's own tts (AEC gives almost no suppression here), so a loose
        match lets Whisper's transcription of the assistant trigger a stop,
        or worse, be treated as a fresh user command. A real interruption
        is short and leads with the name — "Adam, stop", "hey Adam".
        """
        if not text:
            return False
        words = re.findall(r"[a-z']+", text.lower())
        if not words:
            return False
        max_words = int(self.config.get("barge_max_words", 6))
        if max_words and len(words) > max_words:
            return False
        lead = int(self.config.get("barge_wake_lead_words", 2))
        wake = self.config.get("wake_word", "adam").lower().strip()
        variants = self.WAKE_VARIANTS.get(wake, [])
        for w in (words[:lead] if lead else words):
            if w == wake or w in variants or self._fuzzy_match(w, wake):
                return True
        return False

    def _frames_to_wav(self, frames):
        if not frames: return None
        wav_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
                wav_path = tf.name
            import wave
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(self._channels)
                wf.setsampwidth(2)
                wf.setframerate(self._sample_rate)
                wf.writeframes(b"".join(frames))
        except Exception: return None
        return wav_path

    def _transcribe_frames(self, frames):
        if not self.whisper_model or not frames:
            return None
        # Reject empty or too-short audio. A frame list of zero-length
        # chunks is truthy, so the check above passes and Whisper then
        # fails on a 0-sample waveform with a confusing reshape error.
        if sum(len(f) for f in frames) < self._sample_rate * 2 * 0.2:
            return None
        wav_path = self._frames_to_wav(frames)
        if not wav_path:
            print("[STT] Failed to create wav path")
            return None
        try:
            result = self.whisper_model.transcribe(wav_path, fp16=False, language="en")
            import stt_utils
            text = stt_utils.clean_stt_text(result.get("text", "").strip())
            return text
        except Exception as e:
            print("[STT] Transcribe error: " + str(e))
            return None
        finally:
            try:
                os.unlink(wav_path)
            except:
                pass
    def _calc_rms(self, data_bytes):
        if not data_bytes: return 0
        count = len(data_bytes) // 2
        if count == 0: return 0
        try:
            samples = struct.unpack(f"<{count}h", data_bytes)
            sum_squares = sum(s * s for s in samples)
            return int(math.sqrt(sum_squares / count))
        except Exception: return 0

    def _record_one_command(self):
        chunks_per_second = self._sample_rate / self._chunk
        rms_threshold = max(300, self._energy_threshold // 2)
        silence_chunks_needed = int(self._pause_threshold * chunks_per_second)
        
        # Robust VAD: require minimum speech before allowing silence to end phrase
        min_speech_chunks = int(0.5 * chunks_per_second)  # 0.5s minimum speech
        speech_confirm_chunks = int(0.3 * chunks_per_second)  # 0.3s to confirm speech started
        
        speech_chunks = 0
        speech_confirmed = False

        self._call("on_status", "Listening...")
        self._drain_frames()

        # Wait for first audio
        speech_started = False
        for _ in range(int(5 * chunks_per_second)):
            if self._stop_event.is_set(): return None
            with self._frames_lock:
                if self._current_frames:
                    speech_started = True
                    break
            time.sleep(0.02)
        if not speech_started:
            return None

        frames_buffer = list(self._drain_frames())
        silent_chunks = 0
        start_time = time.time()

        while not self._stop_event.is_set():

            with self._frames_lock:
                chunk_data = self._current_frames.pop(0) if self._current_frames else None

            if chunk_data is None:
                time.sleep(0.02)
                if time.time() - start_time > self._phrase_time_limit_cmd: break
                continue

            frames_buffer.append(chunk_data)
            # Convert bytes to float32 for Neural VAD - process entire chunk in windows
            try:
                samples = np.frombuffer(chunk_data, dtype=np.int16).astype(np.float32) / 32768.0
                # Process in 512-sample windows (Silero VAD window size)
                window_size = 512
                num_windows = len(samples) // window_size
                any_speech = False
                for i in range(num_windows):
                    window = samples[i*window_size:(i+1)*window_size]
                    if self.vad.is_speech(window):
                        any_speech = True
                        break
                is_speech = any_speech
            except Exception:
                is_speech = self._calc_rms(chunk_data) > rms_threshold

            if is_speech:
                silent_chunks = 0
                speech_chunks += 1
                if not speech_confirmed and speech_chunks >= speech_confirm_chunks:
                    speech_confirmed = True
            else:
                # Only count silence AFTER speech confirmed
                if speech_confirmed:
                    silent_chunks += 1
                    if silent_chunks >= silence_chunks_needed and speech_chunks >= min_speech_chunks:
                        break
            if time.time() - start_time > self._phrase_time_limit_cmd: break

        return self._transcribe_frames(frames_buffer)

    def _run(self):
        sample_rate = self._sample_rate
        print("[VOICE] _run thread started", flush=True)
        chunk = self._chunk
        chunks_per_second = sample_rate / chunk

        rms_threshold = max(300, self._energy_threshold // 2)

        wake = self.config.get("wake_word", "adam")
        self._call("on_status", f"Say '{wake}' to wake me up...")

        while not self._stop_event.is_set():
            print(f"[VOICE] loop mode={self.get_mode()} tts_active={self._tts_active.is_set()} post_tts_until={time.time() < self._post_tts_until} in_call={self._in_call}", flush=True)
            mode = self.get_mode()
            try:
                if (self._barge_in_enabled
                        and (self._tts_active.is_set() or time.time() < self._post_tts_until)):
                    # Wake-word barge-in is owned entirely by
                    # AecVadPlugin, which buffers the raw mic during TTS and
                    # compares any transcript against the text we are
                    # speaking so our own echo can never trigger a stop.
                    #
                    # This loop must not do a second, independent wake check.
                    # It used to, and the two paths disagreed: it saw
                    # echo-contaminated audio, matched loosely, and
                    # dispatched a command — which made the node answer
                    # itself and double every reply.
                    #
                    # So: discard the TTS-era audio and wait. Once playback
                    # stops, the normal ACTIVE_LISTEN / COMMAND_RECORD path
                    # below picks up what the user actually says.
                    self._drain_frames()
                    time.sleep(0.1)
                    continue

                if mode == self.WAKE_LOOP:
                    target_chunks = max(1, int(self._wake_check_interval * chunks_per_second))
                    self._wait_for_frames(target_chunks, timeout=self._wake_check_interval + 1)
                    frames = self._drain_frames()
                    if not frames: continue

                    rms_values = [self._calc_rms(f) for f in frames]
                    if max(rms_values) < 100: continue

                    text = self._transcribe_frames(frames)
                    if text and self._contains_wake(text):
                        self._call("on_wake_word", text)
                        self.set_mode(self.COMMAND_RECORD)

                elif mode == self.COMMAND_RECORD:
                    cmd_text = self._record_one_command()
                    if cmd_text:
                        self._call("on_command", cmd_text.strip())
                    self.set_mode(self.WAKE_LOOP)
                    self._call("on_status", f"Say '{wake}'...")

                elif mode == self.ACTIVE_LISTEN:
                    if self._active_idle_start is None:
                        self._active_idle_start = time.time()

                    cmd_text = self._record_one_command()

                    if self._stop_event.is_set():
                        break

                    if cmd_text:
                        self._call("on_command", cmd_text.strip())
                        self._active_idle_start = time.time()
                    else:
                        # While a video call is live the caller is the
                        # conversation: dropping to WAKE_LOOP mid-call
                        # would demand the wake word before every single
                        # reply, so the idle timeout is held off until the
                        # call ends (see set_in_call).
                        if (not self._in_call) and self._active_idle_start and \
                           (time.time() - self._active_idle_start) > self._active_idle_timeout:
                            print("[Voice] ACTIVE_LISTEN idle timeout -> WAKE_LOOP", flush=True)
                            self.set_mode(self.WAKE_LOOP)
                            self._active_idle_start = None
                            self._call("on_status", f"Say '{wake}'...")

                elif mode == self.MUTED:
                    time.sleep(0.1)
                    if not self._tts_active.is_set() and time.time() >= self._post_tts_until:
                        self.set_mode(self.WAKE_LOOP)

            except Exception as e:
                print(f"[Voice] loop error: {e}")
                time.sleep(1)

    def _wait_for_frames(self, n, timeout=5):
        start = time.time()
        while time.time() - start < timeout:
            with self._frames_lock:
                if len(self._current_frames) >= n: return True
            if self._stop_event.is_set(): return False
            time.sleep(0.05)
        return False
