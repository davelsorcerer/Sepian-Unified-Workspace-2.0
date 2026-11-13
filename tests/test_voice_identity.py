"""Voice-identity handoff tests.

The voiceprint is only a hint. These tests pin the three cases that made
Alex get answered as David: no result at all, a tentative David match that
Alex explicitly corrects, and Alex claiming David's name.
"""

import threading
import unittest

from sepian_app_voice import AppVoice
from sepian_tts import VoiceManager


class _Voice:
    def __init__(self):
        self._tts_active = threading.Event()
        self.last_speaker = None

    def known_speaker_names(self):
        return ["David", "Alex"]


class _Boundary:
    def __init__(self):
        self.cleared = 0
        self.unknown = 0
        self.user = None
        self.source = None
        self.confidence = None

    def clear_speaker(self):
        self.cleared += 1
        self.user = None

    def for_unknown_speaker(self):
        self.unknown += 1
        self.user = None

    def for_user(self, name, confidence=None, source="turn"):
        self.user = name
        self.source = source
        self.confidence = confidence


def _app():
    app = object.__new__(AppVoice)
    app.voice = _Voice()
    app.boundary = _Boundary()
    app.cfg = {"voice_id_enabled": True, "boundary_user": "David"}
    app._turn_active = False
    # Stop after speaker attribution; these tests do not need the LLM path.
    app._boundary_gate = lambda _text: True
    return app


class VoiceIdentityHandoffTest(unittest.TestCase):
    def test_no_voice_result_is_not_the_configured_user(self):
        app = _app()
        app._on_command("hello", {})
        self.assertEqual(app.boundary.unknown, 1)
        self.assertIsNone(app.boundary.user)

    def test_alex_can_correct_a_tentative_david_match(self):
        app = _app()
        speaker = {
            "available": True,
            "name": "David",
            "confidence": "tentative",
            "score": 0.63,
        }
        app._on_command("I'm Alex.", speaker)
        self.assertEqual(app.boundary.user, "Alex")
        self.assertEqual(app.boundary.source, "self_id")
        self.assertEqual(app.boundary.confidence, "stated")

    def test_claiming_david_does_not_override_an_alex_match(self):
        app = _app()
        speaker = {
            "available": True,
            "name": "Alex",
            "confidence": "tentative",
            "score": 0.64,
        }
        app._on_command("I'm David.", speaker)
        self.assertEqual(app.boundary.user, "Alex")
        self.assertEqual(app.boundary.source, "turn")
        self.assertEqual(app.boundary.confidence, "tentative")


class VoiceDispatchTest(unittest.TestCase):
    def test_dispatch_passes_the_speaker_snapshot(self):
        voice = object.__new__(VoiceManager)
        voice.last_speaker = {"name": "Alex", "confidence": "tentative"}
        received = []
        voice.callbacks = {
            "on_command": lambda text, speaker=None, direct=True: received.append(
                (text, speaker, direct))
        }
        voice._dispatch_command("hello")
        self.assertEqual(received, [
            ("hello", {"name": "Alex", "confidence": "tentative"}, True)
        ])

    def test_dispatch_uses_empty_dict_when_no_result(self):
        voice = object.__new__(VoiceManager)
        voice.last_speaker = None
        received = []
        voice.callbacks = {
            "on_command": lambda text, speaker=None, direct=True: received.append(
                (text, speaker, direct))
        }
        voice._dispatch_command("hello")
        self.assertEqual(received, [("hello", {}, True)])


if __name__ == "__main__":
    unittest.main()
