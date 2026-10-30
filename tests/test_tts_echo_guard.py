"""Regression test for the configured post-TTS echo suppression window."""
import sys
import threading
import time
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from sepianai import VoiceManager


class TtsEchoGuardTest(unittest.TestCase):
    def test_echo_buffer_starts_after_playback_ends(self):
        voice = object.__new__(VoiceManager)
        voice._lock = threading.Lock()
        voice._tts_active = threading.Event()
        voice._frames_lock = threading.Lock()
        voice._current_frames = [b"stale audio"]
        voice._echo_buffer_seconds = 2.5
        voice._playback_start_time = time.time() - 10
        voice._active_idle_start = None

        voice.on_tts_event("end", duration=1)

        self.assertGreaterEqual(
            voice._post_tts_until - time.time(),
            voice._echo_buffer_seconds - 0.1,
        )
        self.assertEqual(voice._current_frames, [])


if __name__ == "__main__":
    unittest.main()
