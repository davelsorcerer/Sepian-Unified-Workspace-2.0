"""Regression test for the configured post-TTS echo suppression window,
plus the wake-mode switch that happens at the same moment.

`object.__new__` deliberately skips `VoiceManager.__init__`, so the two
constructor-sourced attributes the patched `on_tts_event` touches must be
supplied by the test: `config` (read by _wake_mode) and `callbacks`
(written to by _call). Without them the test dies with AttributeError
before it can assert anything.
"""
import sys
import threading
import time
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from sepianai import VoiceManager


def bare_voice(cfg=None):
    """A VoiceManager with just enough state for on_tts_event."""
    voice = object.__new__(VoiceManager)
    voice._lock = threading.Lock()
    voice._tts_active = threading.Event()
    voice._frames_lock = threading.Lock()
    voice._current_frames = [b"stale audio"]
    voice._echo_buffer_seconds = 2.5
    voice._playback_start_time = time.time() - 10
    voice._active_idle_start = None
    voice.config = dict(cfg or {})
    voice.callbacks = {}
    voice.mode = VoiceManager.WAKE_LOOP
    return voice


class TtsEchoGuardTest(unittest.TestCase):
    def test_echo_buffer_starts_after_playback_ends(self):
        voice = bare_voice()

        voice.on_tts_event("end", duration=1)

        self.assertGreaterEqual(
            voice._post_tts_until - time.time(),
            voice._echo_buffer_seconds - 0.1,
        )
        self.assertEqual(voice._current_frames, [])

    # ---- the mode switch that shares this branch ----
    def test_command_mode_returns_to_wake_loop(self):
        """command/acknowledge: one turn only, no 5-minute tail."""
        voice = bare_voice({"wake_mode": "command"})
        voice._active_idle_start = time.time()

        voice.on_tts_event("end", duration=1)

        self.assertEqual(voice.get_mode(), VoiceManager.WAKE_LOOP)
        self.assertIsNone(voice._active_idle_start)

    def test_conversation_mode_keeps_the_300s_window(self):
        """conversation: ACTIVE_LISTEN, timer armed for the idle timeout."""
        voice = bare_voice({"wake_mode": "conversation"})

        voice.on_tts_event("end", duration=1)

        self.assertEqual(voice.get_mode(), VoiceManager.ACTIVE_LISTEN)
        self.assertIsNotNone(voice._active_idle_start)

    def test_live_call_keeps_conversation_even_in_command_mode(self):
        """A Messenger caller must never need the wake word, whatever
        wake_mode says — set_in_call holds ACTIVE_LISTEN."""
        voice = bare_voice({"wake_mode": "command"})
        voice._in_call = True

        voice.on_tts_event("end", duration=1)

        self.assertEqual(voice.get_mode(), VoiceManager.ACTIVE_LISTEN)
        self.assertIsNotNone(voice._active_idle_start)

    # ---- command capture must not cross the TTS boundary ----
    def test_capture_started_before_tts_is_aborted_when_tts_begins(self):
        """The recorded bug: a capture was already running when the reply
        began, and its buffer was sent as a command. That starts a new
        query, which stops TTS and answers words taken from the reply.
        Starting TTS must invalidate that capture."""
        voice = bare_voice()
        voice._stop_event = threading.Event()
        voice._sample_rate = 16000
        voice._chunk = 800
        voice._energy_threshold = 700
        voice._pause_threshold = 1.0
        voice._phrase_time_limit_cmd = 12
        # Playback starts right after the recorder announces itself.
        voice.callbacks["on_status"] = lambda _msg: voice._tts_active.set()
        voice._transcribe_frames = lambda _frames: self.fail(
            "TTS-era audio was sent to Whisper")
        voice._current_frames = [b"the"]

        self.assertIsNone(voice._record_one_command())
        self.assertEqual(voice._current_frames, [])

    def test_late_command_is_rejected_at_dispatch_during_tts(self):
        """A race may still deliver text after playback begins. It must
        never reach the boundary gate or start a query."""
        from sepian_app_voice import AppVoice

        app = object.__new__(AppVoice)
        app.voice = bare_voice()
        app.voice._tts_active.set()
        app._turn_active = False
        app._boundary_gate = lambda _text: self.fail(
            "TTS-era transcript reached the boundary gate")
        app.messages = []

        app._on_command("The")

        self.assertEqual(app.messages, [])


if __name__ == "__main__":
    unittest.main()
