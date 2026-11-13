#!/usr/bin/env python3
"""
AEC + VAD Plugin for Sepian - Full Duplex Communication

This plugin provides Acoustic Echo Cancellation (AEC) and Voice Activity Detection (VAD)
to enable true full-duplex operation where you can speak while the system is speaking.

Architecture:
- TTS playback via sounddevice (gives us reference PCM directly)
- Microphone capture via sounddevice 
- AEC processes mic audio using reference signal in a separate thread
- Cleaned audio fed to existing VAD/Whisper pipeline

Requires: pip install sounddevice numpy webrtcvad
Optional: pip install webrtc-audio-processing (needs libwebrtc-audio-processing-dev + swig)
"""

import numpy as np
import threading
import queue
import time
import traceback
from typing import Optional, Callable, Any
from sepian_plugin import SepianPlugin

# audioop is deprecated but still present on this Python 3.13 build. It is
# used only to resample microphone chunks into the AEC's 16 kHz timeline.
try:
    import audioop
    AUDIOOP_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on the Python build
    audioop = None
    AUDIOOP_AVAILABLE = False

# The Python WebRTC binding currently depends on the removed Python 3.12
# ``imp`` module and includes a native extension. Keep it opt-in so an
# incompatible build cannot crash Sepian during plugin loading.
try:
    from webrtc_audio_processing import Aec as WebRtcAec
    WEBRTC_AEC_AVAILABLE = True
except ImportError:
    WEBRTC_AEC_AVAILABLE = False
    WebRtcAec = None

try:
    import webrtcvad
    WEBRTC_VAD_AVAILABLE = True
except ImportError as e:
    WEBRTC_VAD_AVAILABLE = False
    print(f"[AecVadPlugin] webrtcvad import failed: {e}")

# Fallback: Simple NLMS adaptive filter for AEC (Normalized LMS - more stable)
class NlmsAec:
    """Normalized LMS adaptive filter for echo cancellation.
    More stable than standard LMS due to normalization."""
    
    def __init__(self, frame_len: int = 320, filter_len: int = 2048, mu: float = 0.1, eps: float = 1e-6):
        self.frame_len = frame_len
        self.filter_len = filter_len
        self.mu = mu  # step size (0 < mu < 2 for stability)
        self.eps = eps  # regularization
        self.w = np.zeros(filter_len, dtype=np.float32)  # filter weights
        self.ref_buffer = np.zeros(filter_len, dtype=np.float32)
        self.ref_idx = 0
        
    def process(self, near_frame: np.ndarray, far_frame: np.ndarray) -> np.ndarray:
        """Process one frame.
        near_frame: microphone signal (with echo) - float32 [-1, 1]
        far_frame: reference signal (playback) - float32 [-1, 1]
        Returns: echo-cancelled signal
        """
        # Update reference buffer (circular)
        for s in far_frame:
            self.ref_buffer[self.ref_idx] = s
            self.ref_idx = (self.ref_idx + 1) % self.filter_len
        
        # Build reference vector for this frame (most recent filter_len samples)
        ref_vec = np.zeros(self.filter_len, dtype=np.float32)
        for i in range(self.filter_len):
            ref_vec[i] = self.ref_buffer[(self.ref_idx - 1 - i) % self.filter_len]
        
        # NLMS adaptation
        out = np.zeros_like(near_frame)
        for i in range(len(near_frame)):
            # Filter output (echo estimate)
            y = np.dot(self.w, ref_vec)
            # Error = desired - estimate (this is our clean signal)
            e = near_frame[i] - y
            out[i] = e
            
            # Normalized step size
            power = np.dot(ref_vec, ref_vec) + self.eps
            norm_mu = self.mu / power
            
            # Update weights
            self.w += norm_mu * e * ref_vec
            
            # Clip weights to prevent divergence
            np.clip(self.w, -10.0, 10.0, out=self.w)
            
            # Shift the reference vector, feeding in the FAR-end sample.
            # This used to shift in near_frame[i] (the microphone signal),
            # which contaminated the filter input with the very echo being
            # removed: the estimate could then never match the echo, and the
            # filter drifted into amplifying mic noise. The filter input must
            # be the reference only.
            ref_vec[1:] = ref_vec[:-1]
            ref_vec[0] = far_frame[i]
        
        return out


class LockFreeRingBuffer:
    """Lock-free ring buffer for passing audio between threads.
    Uses single-writer pattern (no reader index - always reads latest)."""
    
    def __init__(self, capacity: int, dtype=np.float32):
        self.capacity = capacity
        self.buffer = np.zeros(capacity, dtype=dtype)
        self.write_idx = 0
        self.total_written = 0  # Total samples written (for available calculation)
        self._dtype = dtype
        # Acoustic delay compensation (samples)
        # Typical values: 50-200ms = 800-3200 samples at 16kHz
        self.delay_samples = 1600  # 100ms default
    
    def set_delay(self, delay_ms: float, sample_rate: int = 16000):
        """Set acoustic delay in milliseconds."""
        self.delay_samples = int(delay_ms * sample_rate / 1000)
        self.delay_samples = min(self.delay_samples, self.capacity // 2)
        print(f"[AEC] Acoustic delay set to {delay_ms}ms ({self.delay_samples} samples)")
    
    def write(self, data: np.ndarray) -> int:
        """Write data, return number of samples written."""
        try:
            n = len(data)
            if n >= self.capacity:
                data = data[-self.capacity:]
                n = self.capacity
            
            remaining = self.capacity - self.write_idx
            if n <= remaining:
                self.buffer[self.write_idx:self.write_idx + n] = data
                self.write_idx = (self.write_idx + n) % self.capacity
            else:
                self.buffer[self.write_idx:] = data[:remaining]
                self.buffer[:n - remaining] = data[remaining:]
                self.write_idx = (self.write_idx + n) % self.capacity
            
            self.total_written += n
            return n
        except Exception:
            return 0
    
    def peek_latest(self, n: int) -> np.ndarray:
        """Get the most recent n samples."""
        try:
            available = self.available()
            n = min(n, available)
            if n == 0:
                return np.zeros(0, dtype=self._dtype)
            
            start = (self.write_idx - n) % self.capacity
            if start < self.write_idx:
                return self.buffer[start:self.write_idx].copy()
            else:
                part1 = self.buffer[start:].copy()
                part2 = self.buffer[:self.write_idx].copy()
                return np.concatenate([part1, part2])
        except Exception:
            return np.zeros(0, dtype=self._dtype)
    
    def peek_delayed(self, n: int) -> np.ndarray:
        """Get n samples from `delay_samples` ago (for acoustic echo cancellation).
        This compensates for the time it takes sound travels from speaker to microphone."""
        try:
            available = self.available()
            # We need data from delay_samples ago
            if available < self.delay_samples + n:
                # Not enough history yet, return zeros (no reference available)
                return np.zeros(n, dtype=self._dtype)
            
            # Read position is delay_samples behind write position
            read_pos = (self.write_idx - self.delay_samples - n) % self.capacity
            
            # Check if read wraps around buffer end
            end_pos = read_pos + n
            if end_pos <= self.capacity:
                # Contiguous read
                return self.buffer[read_pos:end_pos].copy()
            else:
                # Wrapped read
                part1 = self.buffer[read_pos:].copy()
                part2 = self.buffer[:end_pos - self.capacity].copy()
                return np.concatenate([part1, part2])
        except Exception:
            return np.zeros(n, dtype=self._dtype)
    
    def available(self) -> int:
        """Return number of samples available (up to capacity)."""
        return min(self.total_written, self.capacity)


class AecVadPlugin(SepianPlugin):
    _network_audio_queue = queue.Queue()
    @classmethod
    def push_network_audio(cls, data: np.ndarray):
        """Allows external relays to push audio frames into the AEC pipeline."""
        cls._network_audio_queue.put(data)
    """Sepian plugin for AEC + VAD full-duplex support."""
    
    def __init__(self):
        super().__init__()
        self.name = "AecVadPlugin"
        self.enabled = True
        
        # Audio config. The AEC/VAD rate is deliberately fixed at 16 kHz:
        # that is what WebRTC VAD accepts and what the TTS reference is
        # generated at. The microphone may run at 44.1/48 kHz; capture is
        # resampled into this rate instead of rejecting the device.
        self.sample_rate = 16000
        self.input_sample_rate = 16000
        self._mic_resample_state = None
        self._vad_resample_state = None
        self.frame_ms = 20
        self.frame_len = int(self.sample_rate * self.frame_ms / 1000)  # 320 samples
        self.channels = 1
        
        # AEC engine
        self.aec_engine = None
        self.aec_type = "nlms"  # "webrtc" or "nlms"
        
        # Audio streams
        self.capture_stream = None
        
        # Thread-safe queues
        # (Removed _mic_queue as we now process in-line)
        
        # Lock-free ring buffer for reference
        self._ref_ring = LockFreeRingBuffer(int(self.sample_rate * 1.0))
        # Apply initial acoustic delay from config (default 100ms)
        self._ref_ring.set_delay(100, self.sample_rate)
        
        # VAD
        self.vad = None
        self._vad_mode = 2
        
        # Integration state
        self._tts_manager = None
        self._voice_manager = None
        self._app = None
        self._shutting_down = False
        self._init_thread = None
        self._sounddevice_device = None  # Will auto-detect
        self._output_sample_rate = None
        self._reference_playback_available = False
        self._tts_playback_active = False
        # Opt-in barge-in diagnostics (config: aec_barge_diagnostics).
        # Off by default: this runs per audio frame. Read from self.config
        # at use time, not here, because the real config arrives later via
        # set_config() — this __init__ still sees the base class's {}.
        self._barge_diag_last = 0.0
        # --- wake-word barge-in -------------------------------------------
        # VAD-based barge-in was removed: the mic hears the node's own TTS
        # at full volume here, so it made the node interrupt itself. Only
        # the recognised wake word (or push-to-talk) stops playback now.
        self._barge_check_busy = False
        self.barge_wake_check = True
        self.barge_window_s = 2.5
        self.barge_min_rms = 0.02
        self._wake_word = "adam"
        # Guards against Whisper hallucinating the wake word while
        # transcribing our own TTS echo: a genuine interruption is short
        # and leads with the wake word.
        # The echo check against _tts_spoken_text is the real guard against
        # self-interruption, so the wake word no longer has to lead the
        # transcript — with echo in the audio the user's name can land
        # anywhere. The length/level limits still reject noise and
        # hallucinations.
        self.barge_max_words = 14
        self.barge_wake_lead_words = 0
        # Text of the reply currently being spoken, lowercased. Used to
        # reject transcripts that are just our own echo.
        self._tts_spoken_text = ""
        # Count of frames where the AEC output was discarded for failing the
        # "must not amplify" invariant. Surfaced on status/diagnostics.
        self._aec_bailed = 0
        self._ref_feeding = False
        self._integration_done = False
        
    def get_description(self) -> str:
        return "Acoustic Echo Cancellation + VAD for full-duplex voice communication"
    
    def get_commands(self) -> list:
        return [
            "aec_enable", "aec_disable", "aec_status",
            "aec_set_mode", "aec_set_delay", "aec_set_converge", "aec_calibrate", "aec_test_device"
        ]
    
    def get_default_config(self) -> dict:
        return {
            "enabled": True,
            "aec_type": "nlms",
            "sample_rate": 16000,
            "frame_ms": 20,
            "vad_mode": 2,
            "nlms_filter_len": 8192,  # ~500ms at 16kHz (covers typical echo path)
            "nlms_mu": 0.15,  # Slightly higher for faster convergence
            "aec_delay_ms": 100,  # Acoustic delay compensation (50-200ms typical)
            "aec_converge_ms": 500,  # Brief startup guard before enabling barge-in
        }
    
    def on_config_update(self):
        cfg = self.config
        
        self._vad_mode = cfg.get("vad_mode", 2)
        if self.vad:
            try:
                self.vad.set_mode(self._vad_mode)
            except Exception:
                pass
        
        # Apply acoustic delay compensation
        delay_ms = cfg.get("aec_delay_ms", 100)
        if hasattr(self, '_ref_ring') and self._ref_ring:
            self._ref_ring.set_delay(delay_ms, self.sample_rate)

        # Wake-word barge-in settings.
        # Defaults here MUST match __init__ / the live-tuned values.
        # The old defaults (0.01/6/2) silently reset every tuned value
        # each time config loaded — the runtime diag kept printing
        # min_rms=0.01 even though the code said 0.02.
        self.barge_wake_check = bool(cfg.get("barge_wake_check", True))
        self.barge_window_s = float(cfg.get("barge_window_s", 2.5))
        self.barge_min_rms = float(cfg.get("barge_min_rms", 0.02))
        self.barge_max_words = int(cfg.get("barge_max_words", 14))
        self.barge_wake_lead_words = int(cfg.get("barge_wake_lead_words", 0))
        wake = cfg.get("barge_wake_word")
        if wake:
            self._wake_word = str(wake).lower().strip() or "adam"
    
    def execute(self, command: str, args: dict) -> dict:
        try:
            if command == "aec_enable":
                self.enabled = True
                self.config["enabled"] = True
                return {"ok": True, "result": "AEC+VAD enabled"}
            elif command == "aec_disable":
                self.enabled = False
                self.config["enabled"] = False
                return {"ok": True, "result": "AEC+VAD disabled"}
            elif command == "aec_status":
                return {
                    "ok": True,
                    "result": {
                        "enabled": self.enabled,
                        "aec_type": self.aec_type,
                        "webrtc_available": WEBRTC_AEC_AVAILABLE,
                        "sample_rate": self.sample_rate,
                        "input_sample_rate": self.input_sample_rate,
                        "resampling": self.input_sample_rate != self.sample_rate,
                        "frame_ms": self.frame_ms,
                        "vad_mode": self._vad_mode,
                        "aec_delay_ms": self.config.get("aec_delay_ms", 100),
                        "integration_done": self._integration_done,
                    }
                }
            elif command == "aec_set_mode":
                mode = args.get("mode", "auto")
                if mode in ("auto", "webrtc", "nlms"):
                    self.config["aec_type"] = mode
                    if self._integration_done:
                        self._init_aec()
                    return {"ok": True, "result": f"AEC mode set to {mode}"}
                return {"ok": False, "error": "mode must be auto, webrtc, or nlms"}
            elif command == "aec_set_delay":
                delay_ms = args.get("delay_ms", 100)
                if isinstance(delay_ms, (int, float)) and 0 <= delay_ms <= 500:
                    self.config["aec_delay_ms"] = delay_ms
                    if hasattr(self, '_ref_ring') and self._ref_ring:
                        self._ref_ring.set_delay(delay_ms, self.sample_rate)
                    return {"ok": True, "result": f"AEC delay set to {delay_ms}ms"}
                return {"ok": False, "error": "delay_ms must be a number between 0 and 500"}
            elif command == "aec_set_converge":
                converge_ms = args.get("converge_ms", 3000)
                if isinstance(converge_ms, (int, float)) and 0 <= converge_ms <= 10000:
                    self.config["aec_converge_ms"] = converge_ms
                    return {"ok": True, "result": f"AEC convergence time set to {converge_ms}ms"}
                return {"ok": False, "error": "converge_ms must be a number between 0 and 10000"}
            elif command == "aec_calibrate":
                return {"ok": True, "result": "Calibration not yet implemented"}
            elif command == "aec_test_device":
                return self._test_sounddevice()
        except Exception as e:
            return {"ok": False, "error": f"Command error: {e}"}
        return {"ok": False, "error": f"Unknown command: {command}"}
    
    def _test_sounddevice(self) -> dict:
        """Probe the rates the live path actually uses.

        AEC/VAD run at 16 kHz, but that is an internal rate: capture comes
        from arecord at VoiceManager's rate and playback goes through
        paplay, which lets PulseAudio match the sink. Testing every device
        at 16 kHz made 48 kHz-only hardware look like the cause of an AEC
        failure, so probe input at the capture rate and output at the
        device's own default rate.
        """
        try:
            import sounddevice as sd
            devices = sd.query_devices()
            voice_rate = int(getattr(self._voice_manager, "_sample_rate",
                                     self.input_sample_rate)
                             or self.input_sample_rate)
            result = {
                "aec_rate": self.sample_rate,
                "voice_rate": voice_rate,
                "resampling": voice_rate != self.sample_rate,
                "playback": "paplay (PulseAudio resamples to the sink)",
                "devices": [],
            }
            for i, d in enumerate(devices):
                in_ok = out_ok = None
                if d.get("max_input_channels", 0) >= 1:
                    try:
                        sd.check_input_settings(device=i, samplerate=voice_rate,
                                                channels=1)
                        in_ok = True
                    except Exception as e:
                        in_ok = str(e)
                out_rate = int(d.get("default_samplerate", 48000) or 48000)
                if d.get("max_output_channels", 0) >= 1:
                    try:
                        sd.check_output_settings(device=i, samplerate=out_rate,
                                                 channels=1)
                        out_ok = True
                    except Exception as e:
                        out_ok = str(e)
                result["devices"].append({
                    "index": i, "name": d["name"],
                    "input_rate": voice_rate, "in_ok": in_ok,
                    "output_rate": out_rate, "out_ok": out_ok,
                })
            return {"ok": True, "result": result}
        except Exception as e:
            return {"ok": False, "error": f"Test failed: {e}"}
    
    def set_app(self, app):
        """Called by SepianApp after plugin registration."""
        self._app = app
        self._shutting_down = False
        if not self.enabled:
            print("[AecVadPlugin] Plugin disabled, skipping integration")
            return
        # Start watcher thread - but with error handling
        self._init_thread = threading.Thread(target=self._safe_wait_for_tts_voice, daemon=True)
        self._init_thread.start()
    
    def _safe_wait_for_tts_voice(self):
        """Wait for TTS and Voice managers with full error handling."""
        try:
            while not self._shutting_down:
                if not self.enabled:
                    time.sleep(0.5)
                    continue
                try:
                    tts = getattr(self._app, 'tts', None)
                    voice = getattr(self._app, 'voice', None)
                    if tts is not None and voice is not None:
                        self._tts_manager = tts
                        self._voice_manager = voice
                        self._safe_integrate_with_sepian()
                        break
                except Exception as e:
                    print(f"[AecVadPlugin] Wait error: {e}")
                time.sleep(0.5)
        except Exception as e:
            print(f"[AecVadPlugin] Wait thread crashed: {e}")
            traceback.print_exc()
    
    def _init_aec(self):
        """Initialize the AEC engine based on config."""
        try:
            cfg = self.config
            aec_type = cfg.get("aec_type", "nlms")

            if aec_type == "auto":
                aec_type = "webrtc" if WEBRTC_AEC_AVAILABLE else "nlms"

            if aec_type == "webrtc" and not WEBRTC_AEC_AVAILABLE:
                print("[AecVadPlugin] WebRTC AEC unavailable; using NLMS")
                aec_type = "nlms"
            
            self.aec_type = aec_type
            
            if aec_type == "webrtc" and WEBRTC_AEC_AVAILABLE:
                try:
                    self.aec_engine = WebRtcAec(
                        sample_rate=self.sample_rate,
                        frame_length=self.frame_len
                    )
                    print(f"[AecVadPlugin] Using WebRTC AEC")
                except Exception as e:
                    print(f"[AecVadPlugin] WebRTC AEC init failed: {e}, falling back to NLMS")
                    self.aec_type = "nlms"
            
            if self.aec_type == "nlms":
                filter_len = cfg.get("nlms_filter_len", 2048)
                mu = cfg.get("nlms_mu", 0.1)
                self.aec_engine = NlmsAec(
                    frame_len=self.frame_len,
                    filter_len=filter_len,
                    mu=mu
                )
                print(f"[AecVadPlugin] Using NLMS AEC (filter_len={filter_len}, mu={mu})")
        except Exception as e:
            print(f"[AecVadPlugin] AEC init failed: {e}")
            traceback.print_exc()
    
    def _init_vad(self):
        """Initialize WebRTC VAD."""
        try:
            import webrtcvad
            self.vad = webrtcvad.Vad()
            self.vad.set_mode(self._vad_mode)
            print(f"[AecVadPlugin] WebRTC VAD initialized (mode={self._vad_mode})")
        except ImportError:
            print("[AecVadPlugin] webrtcvad not available, VAD disabled")
            self.vad = None
        except Exception as e:
            print(f"[AecVadPlugin] VAD init failed: {e}")
            self.vad = None
    
    def _adopt_input_rate(self, voice):
        """Adopt VoiceManager's real capture rate.

        AEC/VAD remain at 16 kHz so WebRTC VAD and the TTS reference keep
        their existing frame math. A 44.1/48 kHz microphone is resampled
        down in _resample_to_aec(); previously the plugin assumed the mic
        was 16 kHz too, so a 48 kHz device produced chunks that were
        labelled 16 kHz and AEC/VAD ran on the wrong timeline.
        """
        try:
            rate = int(getattr(voice, "_sample_rate", 0) or 0)
        except (TypeError, ValueError):
            return
        if rate <= 0 or rate == self.input_sample_rate:
            return
        self.input_sample_rate = rate
        self._mic_resample_state = None
        self._vad_resample_state = None
        if rate != self.sample_rate:
            print(f"[AecVadPlugin] Microphone {rate}Hz -> AEC {self.sample_rate}Hz (resampling)")
        else:
            print(f"[AecVadPlugin] Microphone {rate}Hz (no resampling)")

    def _resample_to_aec(self, data: bytes, in_rate: int) -> bytes:
        """Convert one S16_LE mono capture chunk to the AEC's rate."""
        if in_rate == self.sample_rate:
            return data
        if not AUDIOOP_AVAILABLE:
            if not getattr(self, "_resample_warned", False):
                self._resample_warned = True
                print("[AecVadPlugin] audioop unavailable; disabling AEC for non-16k input")
            return b""
        try:
            out, self._mic_resample_state = audioop.ratecv(
                data, 2, 1, in_rate, self.sample_rate, self._mic_resample_state)
            return out
        except Exception as e:
            print(f"[AecVadPlugin] Resample {in_rate}->{self.sample_rate} failed: {e}")
            return b""

    def _safe_integrate_with_sepian(self):
        """Hook into Sepian's TTS and Voice systems with full error handling."""
        try:
            if not self._tts_manager or not self._voice_manager:
                print("[AecVadPlugin] TTS or Voice manager not available")
                return
            
            # Verify they have the expected methods
            if not hasattr(self._tts_manager, '_speak_sync') or not hasattr(self._tts_manager, '_generate_audio'):
                print("[AecVadPlugin] TTS manager missing required methods")
                return
            if not hasattr(self._voice_manager, '_start_recorder') or not hasattr(self._voice_manager, '_read_audio'):
                print("[AecVadPlugin] Voice manager missing required methods")
                return
            
            # The microphone may be running at 48 kHz while AEC/VAD stay at
            # 16 kHz. Adopt the real capture rate before initializing AEC.
            self._adopt_input_rate(self._voice_manager)

            # Initialize AEC and VAD
            self._init_aec()
            self._init_vad()
            
            # Use the TTS backend's normal playback route and mirror its PCM
            # into the AEC reference ring, avoiding PortAudio device routing.
            self._wrap_tts_playback()
            self._reference_playback_available = True
            
            # Wrap VoiceManager's audio reading to apply AEC (STABLE PATH)
            if getattr(self._voice_manager, "_barge_in_enabled", False):
                self._wrap_voice_capture()
            else:
                print("[AecVadPlugin] Barge-in disabled; leaving raw STT capture path")
            
            self._integration_done = True
            print("[AecVadPlugin] Integrated with Sepian TTS and Voice systems (Stable Mode)")
        except Exception as e:
            print(f"[AecVadPlugin] Integration failed: {e}")
            traceback.print_exc()
    
    def _detect_sounddevice_device(self):
        """Find an output rate supported by the playback device.
        We only need OUTPUT for the callback-based playback. Input comes from arecord via VoiceManager."""
        try:
            import sounddevice as sd
            # Try the default OUTPUT device first
            try:
                default_dev = sd.default.device
                # default_dev is an _InputOutputPair with [input_device, output_device]
                output_dev = default_dev[1]
                if output_dev is not None:
                    output_rate = int(sd.query_devices(output_dev)["default_samplerate"])
                    sd.check_output_settings(device=output_dev, samplerate=output_rate, channels=1)
                    self._sounddevice_device = output_dev
                    self._output_sample_rate = output_rate
                    print(f"[AecVadPlugin] Using default output sounddevice {output_dev} at {output_rate}Hz")
                    return
            except Exception as e:
                print(f"[AecVadPlugin] Default output device not compatible: {e}, searching all devices...")
            
            # Search for any device with output capability
            devices = sd.query_devices()
            for i, d in enumerate(devices):
                if d['max_output_channels'] >= 1:
                    try:
                        output_rate = int(d["default_samplerate"])
                        sd.check_output_settings(device=i, samplerate=output_rate, channels=1)
                        self._sounddevice_device = i
                        self._output_sample_rate = output_rate
                        print(f"[AecVadPlugin] Found compatible output device {i}: {d['name']} at {output_rate}Hz")
                        return
                    except Exception:
                        continue
            print("[AecVadPlugin] No usable sounddevice output found")
        except Exception as e:
            print(f"[AecVadPlugin] Device detection failed: {e}")
    def _wrap_tts_playback(self):
        """Wrap TTS playback to capture reference signal in real-time."""
        try:
            tts = self._tts_manager
            original_speak_sync = tts._speak_sync
            
            def wrapped_speak_sync(text):
                print("[AEC] wrapped_speak_sync called with text: {}".format(text[:50]), flush=True)
                try:
                    # Generate audio file first (same as original)
                    audio_file, duration = tts._generate_audio(text)
                    if not audio_file:
                        return
                    
                    # Convert to WAV PCM for reference (handle MP3)
                    wav_file = audio_file
                    if audio_file.endswith('.mp3'):
                        import subprocess
                        wav_file = audio_file.replace('.mp3', '_ref.wav')
                        result = subprocess.run([
                            "ffmpeg", "-y", "-i", audio_file,
                            "-ar", str(self.sample_rate), "-ac", "1",
                            "-f", "wav", wav_file
                        ], capture_output=True, timeout=30)
                        if result.returncode != 0:
                            print(f"[AEC] ffmpeg conversion failed: {result.stderr.decode()}")
                            original_speak_sync(text)
                            return
                    
                    # Load audio as PCM for reference
                    import wave
                    with wave.open(wav_file, 'rb') as wf:
                        n_channels = wf.getnchannels()
                        sample_width = wf.getsampwidth()
                        framerate = wf.getframerate()
                        n_frames = wf.getnframes()
                        pcm_data = wf.readframes(n_frames)
                    
                    # Convert to float32 mono at 16kHz
                    if sample_width == 2:
                        samples = np.frombuffer(pcm_data, dtype=np.int16).astype(np.float32) / 32768.0
                    else:
                        samples = np.frombuffer(pcm_data, dtype=np.float32)
                    
                    if n_channels > 1:
                        samples = samples.reshape(-1, n_channels).mean(axis=1)
                    
                    # Resample if needed
                    if framerate != self.sample_rate:
                        ratio = self.sample_rate / framerate
                        new_len = int(len(samples) * ratio)
                        samples = np.interp(
                            np.linspace(0, len(samples) - 1, new_len),
                            np.arange(len(samples)),
                            samples
                        ).astype(np.float32)
                    
                    # Keep PulseAudio/paplay as the actual output path. Direct
                    # PortAudio output can select a silent HDMI endpoint even
                    # when paplay is routed correctly.
                    self._tts_reference_samples = samples
                    self._tts_reference_pos = 0
                    self._tts_playback_active = True
                    # Remember what we are saying. If the wake word shows up
                    # in a transcript but NOT in this text, the user said it
                    # — that is the only reliable way to tell a real
                    # interruption from the echo of our own voice.
                    self._tts_spoken_text = str(text or "").lower()
                    playback_start_time = time.time() + tts.audio_latency_offset
                    tts._fire_speaking("start", duration, playback_start_time)

                    def feed_reference():
                        # Feed the reference by anchoring to the wall clock
                        # instead of accumulating per-chunk sleep steps.
                        #
                        # The old loop did `next_tick += chunk/rate` then slept
                        # to each deadline. Every sleep overshoots slightly, and
                        # because the deadline is cumulative, that error never
                        # washes out: across a 10s reply the reference ends up
                        # hundreds of milliseconds away from what the speaker is
                        # actually playing. The filter then cannot correlate its
                        # input with the echo, so it cancels nothing and the
                        # node hears its own TTS through the barge-in VAD.
                        #
                        # Deriving the position from elapsed time re-anchors on
                        # every pass, so drift cannot accumulate. The only
                        # residual is a constant paplay startup offset, which is
                        # a fixed delay and is what aec_delay_ms is for.
                        self._ref_feeding = True
                        written = 0
                        # Let playback actually start before we begin counting.
                        time.sleep(0.05)
                        t0 = time.monotonic()
                        while (self._tts_playback_active
                               and not tts.stop_flag.is_set()
                               and written < len(samples)):
                            target = int((time.monotonic() - t0) * self.sample_rate)
                            if target >= len(samples):
                                # Reached the end of the audio; wait for
                                # playback to finish rather than writing past it.
                                break
                            if target > written:
                                self._ref_ring.write(samples[written:target])
                                written = target
                            time.sleep(0.005)
                        self._ref_feeding = False

                    reference_thread = threading.Thread(target=feed_reference, daemon=True)
                    reference_thread.start()
                    try:
                        tts._play_subprocess(tts._get_play_cmd(audio_file))
                    finally:
                        stopped_early = tts.stop_flag.is_set()
                        self._tts_playback_active = False
                        reference_thread.join(timeout=0.2)
                        tts.stop_flag.clear()
                        tts._fire_speaking("end", 0.0 if stopped_early else duration)
                        self._tts_reference_samples = None
                        self._tts_reference_pos = 0
                        try:
                            import os
                            os.unlink(audio_file)
                            if wav_file != audio_file:
                                os.unlink(wav_file)
                        except Exception:
                            pass
                    return

                    # Store reference samples for callback-based playback
                    self._tts_reference_samples = samples
                    self._tts_reference_pos = 0
                    output_rate = self._output_sample_rate or self.sample_rate
                    playback_samples = samples
                    if output_rate != self.sample_rate:
                        ratio = output_rate / self.sample_rate
                        playback_len = max(1, int(len(samples) * ratio))
                        playback_samples = np.interp(
                            np.linspace(0, len(samples) - 1, playback_len),
                            np.arange(len(samples)),
                            samples
                        ).astype(np.float32)
                    playback_pos = 0
                    self._tts_playback_active = True
                    
                    # Fire start event
                    playback_start_time = time.time() + tts.audio_latency_offset
                    tts._fire_speaking("start", duration, playback_start_time)
                    
                    # Play via sounddevice OutputStream with callback for real-time reference
                    import sounddevice as sd
                    try:
                        sd.stop()
                    except Exception:
                        pass
                    
                    frame_size = max(1, int(output_rate * self.frame_ms / 1000))
                    
                    def playback_callback(outdata, frames, time_info, status):
                        """Callback called by sounddevice to fill output buffer.
                        We also push the same frames to the reference ring buffer."""
                        if status:
                            print(f"[AEC] Playback status: {status}")
                        
                        if not self._tts_playback_active or tts.stop_flag.is_set():
                            outdata.fill(0)
                            raise sd.CallbackStop()
                        
                        # Calculate how many frames we can provide
                        nonlocal playback_pos
                        remaining = len(playback_samples) - playback_pos
                        if remaining <= 0:
                            outdata.fill(0)
                            self._tts_playback_active = False
                            raise sd.CallbackStop()
                        
                        n = min(frames, remaining)
                        chunk = playback_samples[playback_pos:playback_pos + n]
                        ref_start = int(playback_pos * self.sample_rate / output_rate)
                        playback_pos += n
                        ref_end = int(playback_pos * self.sample_rate / output_rate)
                        ref_chunk = samples[ref_start:ref_end]
                        
                        # Pad if needed
                        if n < frames:
                            outdata[:n, 0] = chunk
                            outdata[n:, 0] = 0
                            self._tts_playback_active = False
                        else:
                            outdata[:, 0] = chunk
                        
                        # Push to reference ring buffer IN REAL-TIME (this is the key fix!)
                        # This ensures the ring buffer contains what's currently playing
                        if len(ref_chunk):
                            self._ref_ring.write(ref_chunk)
                    
                    # Create and start output stream
                    stream = sd.OutputStream(
                        samplerate=output_rate,
                        channels=1,
                        dtype='float32',
                        blocksize=frame_size,
                        callback=playback_callback,
                        device=self._sounddevice_device
                    )
                    stream.start()
                    
                    # Wait for playback to complete or stop_flag
                    while stream.active and self._tts_playback_active:
                        if tts.stop_flag.is_set():
                            self._tts_playback_active = False
                            break
                        time.sleep(0.01)
                    
                    stream.stop()
                    stream.close()
                    
                    # Clear stop_flag so that subsequent utterances are not affected
                    tts.stop_flag.clear()
                    
                    # Fire end event
                    stopped_early = playback_pos < len(playback_samples)
                    if stopped_early:
                        tts._fire_speaking("end", 0.0)
                    else:
                        tts._fire_speaking("end", duration)
                    
                    # Cleanup
                    self._tts_reference_samples = None
                    self._tts_reference_pos = 0
                    self._tts_playback_active = False
                    
                    try:
                        import os
                        os.unlink(audio_file)
                        if wav_file != audio_file:
                            os.unlink(wav_file)
                    except Exception:
                        pass
                except Exception as e:
                    print(f"[AEC] TTS wrapper error: {e}")
                    traceback.print_exc()
                    # Do not retry a device/rate combination that failed;
                    # subsequent TTS must not expose raw speaker audio to STT.
                    self._reference_playback_available = False
                    self._sounddevice_device = None
                    self._output_sample_rate = None
                    # Cleanup on error
                    self._tts_reference_samples = None
                    self._tts_reference_pos = 0
                    self._tts_playback_active = False
                    try:
                        original_speak_sync(text)
                    except Exception:
                        pass
            
            tts._speak_sync = wrapped_speak_sync
            print("[AecVadPlugin] Wrapped TTS playback for real-time reference capture")
        except Exception as e:
            print(f"[AecVadPlugin] TTS wrap failed: {e}")
            traceback.print_exc()
    

    def _barge_armed(self, voice):
        """Both live barge switches must be on.

        Settings exposes Barge Mode and Barge-in separately. Either one
        being off must make every barge path inert, including a worker that
        was queued before the user saved the change.
        """
        return (bool(getattr(self, "barge_wake_check", False))
                and bool(getattr(voice, "barge_mode", True))
                and bool(getattr(voice, "_barge_in_enabled", True)))

    def _wake_barge_worker(self, chunks, voice):
        """Stop TTS only when the wake word is actually recognised.

        Runs off the capture thread because STT takes seconds. Voice
        activity alone is not evidence of the user: the microphone hears
        the node's own reply at full volume (AEC gives ~0.2 dB of
        suppression in this setup), so a VAD trigger made the node
        interrupt itself. The wake word is a specific token a TTS
        sentence is very unlikely to contain.
        """
        try:
            # Re-check both live switches at the start of the worker. The
            # wrapper may have been installed while barge-in was enabled;
            # turning either switch off must silence checks already queued.
            if not self._barge_armed(voice):
                return
            diag = self.config.get("aec_barge_diagnostics")
            if not chunks:
                if diag:
                    print("[AEC BARGEDIAG] no chunks", flush=True)
                return
            audio = np.concatenate([np.frombuffer(c, dtype=np.int16)
                                    for c in chunks])
            n = len(audio)
            rms = float(np.sqrt(np.mean(
                (audio.astype(np.float32) / 32768.0) ** 2)))
            if diag:
                print(f"[AEC BARGEDIAG] samples={n} "
                      f"min={int(self.sample_rate * 0.3)} rms={rms:.4f} "
                      f"min_rms={self.barge_min_rms}", flush=True)
            if n < self.sample_rate * 0.3:
                return
            if rms < self.barge_min_rms:
                return
            fn = getattr(voice, "_transcribe_frames", None)
            if not callable(fn):
                return
            text = fn([audio.tobytes()])
            if diag:
                print(f"[AEC BARGEDIAG] text={text!r}", flush=True)
            if not text:
                return
            wake = self._wake_word_for(voice)
            if not self._wake_in(text, voice):
                return
            # The transcript contains the wake word. If the reply we are
            # speaking also contains it, this is our own echo coming back
            # through the microphone — ignore it. If it does not, the user
            # said our name, which is a real interruption.
            spoken = getattr(self, "_tts_spoken_text", "") or ""
            if wake and wake in spoken:
                if diag:
                    print(f"[AEC BARGEDIAG] ignored (echo of own tts): "
                          f"{text.strip()[:50]!r}", flush=True)
                return
            if not voice._tts_active.is_set():
                return
            # Re-check the live toggle after STT. Turning Barge off while a
            # transcription is in flight must not let that check stop the
            # reply a few seconds later.
            if not self._barge_armed(voice):
                return
            print(f"[Voice] Wake word '{wake}' heard during TTS — "
                  f"stopping playback. ({text.strip()[:60]})", flush=True)
            voice.tts.stop()
            with voice._frames_lock:
                voice._current_frames = []
            voice._post_tts_until = (time.time()
                                     + voice._echo_buffer_seconds)
            cb = getattr(voice, "_call", None)
            if callable(cb):
                try:
                    cb("on_wake_word", text.strip())
                except Exception:
                    pass
        except Exception as e:
            print(f"[AEC] wake-word barge check failed: {e}", flush=True)
        finally:
            self._barge_check_busy = False

    def _wake_word_for(self, voice):
        """Resolve the wake word late: config may arrive after binding."""
        if self._wake_word and self._wake_word != "adam":
            return self._wake_word
        app_cfg = getattr(voice, "config", None) or {}
        return str(app_cfg.get("wake_word", "adam")).lower().strip() or "adam"

    def _wake_in(self, text, voice=None):
        """True if this looks like the user addressing the node.

        Whisper, run on our own TTS leaking through the microphone, will
        sometimes hallucinate the wake word mid-sentence ("Elias did Adam
        or Darlox he made"). A real interruption puts the wake word first,
        because that is how people address an assistant. So require it
        near the start, in a short utterance, which is what distinguishes
        a genuine "Adam, stop" from a hallucination.
        """
        if not text:
            return False
        wake = (self._wake_word_for(voice) if voice is not None
                else (self._wake_word or "adam"))
        import re as _re
        words = _re.findall(r"[a-z']+", text.lower())
        if not words:
            return False

        max_words = int(self.barge_max_words)
        if max_words and len(words) > max_words:
            return False

        lead = int(self.barge_wake_lead_words)
        head = words[:lead] if lead else words
        fuzzy = (getattr(voice, "_fuzzy_match", None) if voice is not None
                 else None)
        for w in head:
            if w == wake:
                return True
            if callable(fuzzy) and fuzzy(w, wake):
                return True
        return False

    def _wrap_voice_capture(self):
        """Wrap VoiceManager's audio reading to apply AEC (STABLE PATH)."""
        try:
            voice = self._voice_manager
            original_read_audio = voice._read_audio
            
            def wrapped_read_audio():
                """Replacement for VoiceManager._read_audio that applies AEC in-line."""
                print("[AEC] wrapped_read_audio called", flush=True)
                # Match the original logic for reading from arecord
                chunk_bytes = voice._chunk * voice._channels * 2
                native_rate = int(getattr(voice, "_sample_rate",
                                          self.input_sample_rate)
                                  or self.input_sample_rate)
                barge_speech_frames = 0
                # Rolling window of TTS-era audio for wake-word barge-in.
                wake_chunks = []
                wake_bytes = 0
                try:
                    while not voice._reader_stop.is_set() and voice._arecord_proc and voice._arecord_proc.poll() is None:
                        data = voice._arecord_proc.stdout.read(chunk_bytes)
                        if not data: break
                        if voice._echo_suppression:
                            if voice._tts_active.is_set():
                                # During TTS: capture for barge-in (apply AEC first)
                                pass
                            elif time.time() < voice._post_tts_until:
                                # Post-TTS echo buffer: suppress
                                continue
                        
                        # --- AEC Processing ---
                        # Keep normal user speech untouched when TTS is not
                        # active or no synchronized reference is available.
                        processed_data = data
                        aec_ok = False   # diagnostics must not read
                                         # mic_frame/out_float unless the
                                         # inline processing completed
                        if (self.enabled and self.aec_engine
                                and voice._tts_active.is_set()
                                and self._reference_playback_available
                                and self._tts_playback_active):
                            try:
                                # The mic may be 48 kHz. AEC/VAD are 16 kHz,
                                # so resample this chunk before it enters the
                                # filter instead of treating 48 kHz samples
                                # as if they were already 16 kHz.
                                mic_data = self._resample_to_aec(data, native_rate)
                                if not mic_data:
                                    raise RuntimeError("capture resampler unavailable")
                                mic_frame = np.frombuffer(mic_data, dtype=np.int16).astype(np.float32) / 32768.0
                                
                                # Get reference audio from the ring buffer with acoustic delay compensation
                                # The microphone picks up the echo ~50-200ms after it's played
                                ref_frame = self._ref_ring.peek_delayed(len(mic_frame))
                                if len(ref_frame) < len(mic_frame):
                                    ref_frame = np.pad(ref_frame, (0, len(mic_frame) - len(ref_frame)), mode='constant')
                                
                                if self.aec_type == "webrtc":
                                    near_int16 = (mic_frame * 32767).astype(np.int16)
                                    ref_int16 = (ref_frame * 32767).astype(np.int16)
                                    out_int16 = self.aec_engine.process_capture(near_int16, ref_int16)
                                    out_float = out_int16.astype(np.float32) / 32767.0
                                else:
                                    out_float = self.aec_engine.process(mic_frame, ref_frame)
                                
                                # Clip and convert back to bytes for VoiceManager
                                out_float = np.clip(out_float, -1.0, 1.0)

                                # Safety invariant: an echo canceller may
                                # only ever REMOVE energy. If the filter made
                                # the signal louder, it has diverged — or the
                                # reference is unrelated to the real echo
                                # path and there was nothing to cancel.
                                # Passing the raw frame through is always
                                # safer than handing amplified noise to the
                                # barge-in VAD, which is what made the node
                                # interrupt its own speech.
                                in_rms = float(np.sqrt(
                                    np.mean(mic_frame ** 2)))
                                out_rms = float(np.sqrt(
                                    np.mean(out_float ** 2)))
                                if (not np.all(np.isfinite(out_float))
                                        or out_rms > in_rms * 1.05):
                                    out_float = mic_frame
                                    self._aec_bailed += 1

                                out_int16 = (out_float * 32767).astype(np.int16)

                                processed_data = out_int16.tobytes()
                                aec_ok = True
                            except Exception as e:
                                # Fail gracefully: if AEC fails, use original raw data
                                print(f"[AEC] In-line processing error: {e}")
                                processed_data = data
                        
                        # --- VAD-based Barge-in Detection (during TTS) ---
                        # Use cleaned audio for more reliable detection
                        if (voice._tts_active.is_set() and voice._echo_suppression
                                and self._reference_playback_available
                                and self._tts_playback_active):
                            try:
                                # Check if AEC has had time to converge (disable barge-in during convergence)
                                converge_ms = min(
                                    float(self.config.get("aec_converge_ms", 500)),
                                    1000.0,
                                )
                                # Test the VALUE, not hasattr(). The reset at the
                                # end of TTS sets this to None, so hasattr() stays
                                # True while the attribute holds None — and the
                                # arithmetic below then raises TypeError, which the
                                # surrounding except swallows. That killed barge-in
                                # permanently after the first reply.
                                if getattr(voice, '_tts_start_time', None) is None:
                                    voice._tts_start_time = time.time()
                                    print(f"[AEC DEBUG] TTS started, convergence period: {converge_ms}ms")
                                elif time.time() - voice._tts_start_time < converge_ms / 1000.0:
                                    # Still in convergence period, skip barge-in detection
                                    remaining = converge_ms / 1000.0 - (time.time() - voice._tts_start_time)
                                    if int(remaining * 10) % 50 == 0:  # Log every 5 seconds
                                        print(f"[AEC DEBUG] Convergence: {remaining:.1f}s remaining, skipping barge-in")
                                else:
                                    # Use the processed (AEC-cleaned) audio for VAD.
                                    # When AEC was skipped, the raw chunk is
                                    # still at the microphone rate; resample it
                                    # for VAD rather than labelling 48 kHz
                                    # samples as 16 kHz.
                                    vad_bytes = processed_data
                                    if not aec_ok and native_rate != self.sample_rate:
                                        if AUDIOOP_AVAILABLE:
                                            try:
                                                vad_bytes, self._vad_resample_state = audioop.ratecv(
                                                    processed_data, 2, 1, native_rate,
                                                    self.sample_rate,
                                                    self._vad_resample_state)
                                            except Exception as e:
                                                print(f"[AEC] VAD resample failed: {e}")
                                                vad_bytes = b""
                                        else:
                                            vad_bytes = b""
                                    vad_samples = (np.frombuffer(vad_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                                                   if vad_bytes else np.zeros(0, dtype=np.float32))
                                    window_size = self.frame_len

                                    # How much can we trust what the mic is
                                    # telling us? If the TTS reference is
                                    # essentially silent while playback is
                                    # active, there is nothing for the AEC to
                                    # cancel, so the mic signal is dominated
                                    # by our own uncancellable echo. Believing
                                    # the VAD in that state is what made the
                                    # node stop its own speech, so demand much
                                    # louder and much longer speech.
                                    #
                                    # Peek the reference ring directly: the
                                    # AEC block above may have been skipped
                                    # (engine disabled or absent), so its
                                    # local ref_frame may not exist — and a
                                    # NameError here would be swallowed by
                                    # the outer except, killing barge-in
                                    # entirely. Degrade to "unusable" so the
                                    # stricter thresholds apply instead.
                                    try:
                                        ref_frame = self._ref_ring.peek_delayed(
                                            len(vad_samples))
                                        ref_rms = (float(np.sqrt(np.mean(
                                            ref_frame ** 2)))
                                            if len(ref_frame) else 0.0)
                                    except Exception:
                                        ref_rms = 0.0
                                    ref_unusable = ref_rms < 0.01
                                    base_thr = float(self.config.get(
                                        "barge_rms_threshold", 0.015))
                                    base_need = int(self.config.get(
                                        "barge_min_frames", 3))
                                    if ref_unusable:
                                        rms_thr = base_thr * 3.5
                                        need = max(base_need * 3, 10)
                                    else:
                                        rms_thr = base_thr
                                        need = base_need

                                    frame_detected = False
                                    for i in range(0, len(vad_samples) - window_size + 1, window_size):
                                        candidate = vad_samples[i:i+window_size]
                                        if (self.vad
                                                and np.sqrt(np.mean(candidate * candidate)) > rms_thr
                                                and self.vad.is_speech(
                                                    (candidate * 32767).astype(np.int16).tobytes(),
                                                    self.sample_rate
                                                )):
                                            frame_detected = True
                                            break
                                    if frame_detected:
                                        barge_speech_frames += 1
                                    else:
                                        barge_speech_frames = 0

                                    if (self.config.get("aec_barge_diagnostics")
                                            and aec_ok):
                                        rf = (float(np.sqrt(np.mean(
                                            ref_frame ** 2)))
                                            if len(ref_frame) else 0.0)
                                        raw_rms = float(np.sqrt(
                                            np.mean(mic_frame ** 2)))
                                        proc_rms = float(np.sqrt(
                                            np.mean(out_float ** 2)))
                                        now = time.time()
                                        if now - self._barge_diag_last > 0.25:
                                            self._barge_diag_last = now
                                            print(f"[AEC DIAG] raw={raw_rms:.4f} "
                                                  f"ref={rf:.4f} "
                                                  f"proc={proc_rms:.4f} "
                                                  f"need={need} "
                                                  f"det={int(frame_detected)} "
                                                  f"streak={barge_speech_frames} "
                                                  f"bailed={self._aec_bailed}",
                                                  flush=True)

                                    # Barge-in no longer fires on voice
                                    # activity. Plain VAD cannot tell the user
                                    # from the node's own TTS, because AEC
                                    # provides almost no suppression here
                                    # (~0.2 dB measured), so the mic hears the
                                    # reply at full volume and the node kept
                                    # interrupting itself.
                                    #
                                    # The audio is instead accumulated for the
                                    # wake-word detector below. That runs STT
                                    # and only stops playback when the wake word
                                    # is actually recognised, which a TTS
                                    # sentence essentially never contains.
                                    # Push-to-talk (handled in sepianai.py) is
                                    # the other path and needs no audio at all.
                                    # Buffer the RAW mic frame, not the
                                    # AEC-processed one. The filtered signal
                                    # here measures ~0.0003 RMS (effectively
                                    # silent) and Whisper only invents text
                                    # from it ("That's ecstatic."). The raw
                                    # mic carries the user at a usable level,
                                    # even with the echo on top.
                                    wake_chunks.append(data)
                                    wake_bytes += len(data)
                                    # Keep a rolling window: drop whole frames
                                    # from the front until it fits.
                                    max_bytes = int(native_rate * 2
                                                    * self.barge_window_s)
                                    while wake_bytes > max_bytes and wake_chunks:
                                        wake_bytes -= len(wake_chunks.pop(0))

                                    # Run the wake-word check on a background
                                    # thread: STT takes seconds, and blocking
                                    # here would stall the audio capture loop
                                    # and effectively mute the microphone.
                                    if (not self._barge_check_busy
                                            and self._barge_armed(voice)):
                                        self._barge_check_busy = True
                                        snap = list(wake_chunks)
                                        threading.Thread(
                                            target=self._wake_barge_worker,
                                            args=(snap, voice),
                                            daemon=True).start()
                            except Exception as e:
                                # Barge-in runs on every audio frame, so a
                                # swallowed exception here looks exactly like
                                # "barge-in is just quiet". Log it instead of
                                # hiding it, and rate-limit so a persistent
                                # fault cannot flood the log.
                                barge_speech_frames = 0
                                if not getattr(self, '_barge_err_logged', False):
                                    self._barge_err_logged = True
                                    print(f"[AEC] Barge-in detection error "
                                          f"(suppressed until it clears): {e}",
                                          flush=True)
                                    import traceback
                                    traceback.print_exc()
                        elif not voice._tts_active.is_set() and getattr(voice, '_tts_start_time', None) is not None:
                            # Reset TTS start time when TTS ends (only once)
                            print("[AEC DEBUG] TTS ended, resetting convergence timer")
                            voice._tts_start_time = None
                            barge_speech_frames = 0
                            # TTS has finished, so let the next barge-in
                            # failure be reported rather than staying muted.
                            self._barge_err_logged = False
                        
                        # Never feed TTS-era audio into the normal STT buffer.
                        # Barge-in is handled directly above; retaining these
                        # frames causes Whisper to transcribe the assistant.
                        if voice._tts_active.is_set() and voice._echo_suppression:
                            continue

                        with voice._frames_lock:
                            voice._current_frames.append(processed_data)
                            max_frames = int(voice._sample_rate / voice._chunk * 30)
                            if len(voice._current_frames) > max_frames:
                                voice._current_frames = voice._current_frames[-max_frames:]
                except Exception as e:
                    print(f"[Voice] read error (wrapped): {e}")
            
            voice._read_audio = wrapped_read_audio
            print("[AecVadPlugin] Wrapped VoiceManager._read_audio for stable AEC processing")
        except Exception as e:
            print(f"[AecVadPlugin] Voice wrap failed: {e}")
            traceback.print_exc()
    
            print("[AEC] Processing thread stopped")
    

