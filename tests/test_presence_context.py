"""Presence awareness tests: Adam knows when he is alone or heard.

Run with ./venv/bin/python tests/test_presence_context.py
"""

import json
import os
import sys
import tempfile
import time
import unittest

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from presence_context import (build_company_note,          # noqa: E402
                              format_elapsed, load_last_seen,
                              read_face_presence, save_last_seen)
from sepian_app_llm import AppLLM                          # noqa: E402


class _Boundary:
    def __init__(self, source="named", name="David"):
        self._state = (source, name)

    def identity_state(self):
        return self._state


class _App(AppLLM):
    def __init__(self, cfg=None, source="named", name="David"):
        self.cfg = cfg if cfg is not None else {}
        self.boundary = _Boundary(source, name)
        self._subconscious_turn = False
        self._supervisor_turn = False
        self._relay_followup = False
        self._last_person_ts = 0.0
        self._last_person_name = ""

    def _speaker_identity(self):
        return self.boundary.identity_state()


def _write_signal(path, payload, age_s=0.0):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    if age_s:
        stamp = time.time() - float(age_s)
        os.utime(path, (stamp, stamp))


class FacePresenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "signal")

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_signal_is_no_face(self):
        face = read_face_presence(self.path, now=time.time())
        self.assertFalse(face["present"])
        self.assertFalse(face["known"])

    def test_fresh_known_face(self):
        _write_signal(self.path, {
            "state": "PERSON_DETECTED", "known": True, "name": "David",
            "confidence": 0.8,
        })
        face = read_face_presence(self.path, now=time.time() + 1)
        self.assertTrue(face["present"])
        self.assertTrue(face["known"])
        self.assertEqual(face["name"], "David")

    def test_fresh_unknown_face_is_present_without_name(self):
        _write_signal(self.path, {
            "state": "PERSON_DETECTED", "known": False, "name": None,
        })
        face = read_face_presence(self.path, now=time.time() + 1)
        self.assertTrue(face["present"])
        self.assertFalse(face["known"])
        self.assertEqual(face["name"], "")

    def test_stale_signal_is_ignored(self):
        _write_signal(self.path, {
            "state": "PERSON_DETECTED", "known": True, "name": "David",
        }, age_s=30)
        face = read_face_presence(self.path, now=time.time(), max_age_s=5)
        self.assertFalse(face["present"])

    def test_bad_json_is_ignored(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not json")
        face = read_face_presence(self.path, now=time.time())
        self.assertFalse(face["present"])


class CompanyNoteTests(unittest.TestCase):
    def test_alone_is_stated_plainly(self):
        note = build_company_note(now=1000.0)
        self.assertIn("WHO IS HERE", note)
        self.assertIn("alone right now", note)
        self.assertIn("No person is there to hear you", note)
        self.assertIn("empty room", note)
        self.assertIn("do not expect an answer", note)

    def test_known_face_is_here_to_hear_him(self):
        face = {"present": True, "known": True, "name": "David"}
        note = build_company_note(face, now=1000.0)
        self.assertIn("David is with you right now", note)
        self.assertIn("A person is there to hear you", note)
        self.assertNotIn("alone", note)

    def test_unknown_face_is_someone_without_a_name(self):
        face = {"present": True, "known": False, "name": ""}
        note = build_company_note(face, now=1000.0)
        self.assertIn("Someone is with you right now", note)
        self.assertIn("does not know who they are", note)
        self.assertIn("A person is there to hear you", note)

    def test_direct_turn_means_person_here_even_without_camera(self):
        note = build_company_note(
            {"present": False}, now=1000.0, last_person_ts=999.0,
            last_person_name="David", current_turn_from_person=True)
        self.assertIn("David is with you right now", note)
        self.assertIn("direct message from them", note)
        self.assertIn("even though the camera shows no face", note)
        self.assertIn("A person is there to hear you", note)

    def test_unidentified_direct_turn_does_not_guess(self):
        note = build_company_note(
            {"present": False}, now=1000.0,
            current_turn_from_person=True)
        self.assertIn("A person is with you right now", note)
        self.assertNotIn("David", note)

    def test_recent_contact_without_face_is_tentative(self):
        note = build_company_note(
            {"present": False}, now=1000.0, last_person_ts=940.0,
            last_person_name="David", recent_window_s=180)
        self.assertIn("spoke or wrote to you 1m ago", note)
        self.assertIn("may still be there", note)
        self.assertIn("You cannot see anyone", note)
        self.assertNotIn("You are alone right now", note)

    def test_old_contact_and_no_face_counts_as_alone(self):
        note = build_company_note(
            {"present": False}, now=1000.0, last_person_ts=100.0,
            last_person_name="David", recent_window_s=180)
        self.assertIn("You are alone right now", note)

    def test_alone_note_tells_time_since_known_person_seen(self):
        note = build_company_note(
            {"present": False}, now=10000.0,
            last_seen_ts=10000.0 - 4320, last_seen_name="David")
        self.assertIn("David was last seen 1h 12m ago.", note)
        self.assertIn("only if it makes sense", note)
        self.assertIn("about 1h since they were last seen", note)

    def test_short_absence_mentions_only_if_expected_back(self):
        note = build_company_note(
            {"present": False}, now=10000.0,
            last_seen_ts=10000.0 - 600, last_seen_name="David")
        self.assertIn("David was last seen 10m ago.", note)
        self.assertIn("know they left and expect them back", note)
        self.assertNotIn("about 1h since", note)

    def test_no_last_seen_has_no_elapsed_line(self):
        note = build_company_note({"present": False}, now=1000.0)
        self.assertNotIn("was last seen", note)
        self.assertNotIn("Mention this only", note)

    def test_elapsed_format(self):
        self.assertEqual(format_elapsed(45), "45s")
        self.assertEqual(format_elapsed(600), "10m")
        self.assertEqual(format_elapsed(3600), "1h")
        self.assertEqual(format_elapsed(4320), "1h 12m")
        self.assertEqual(format_elapsed(90000), "1d 1h")

    def test_private_turn_says_reply_is_never_spoken(self):
        note = build_company_note(
            {"present": True, "known": True, "name": "David"},
            now=1000.0, private_turn=True)
        self.assertIn("private reflection", note)
        self.assertIn("never shown or spoken aloud", note)
        self.assertNotIn("your reply will be heard", note)

    def test_private_turn_speaker_note_is_not_a_person(self):
        app = _App({})
        app._subconscious_turn = True
        note = app._speaker_context_note()
        self.assertIn("CURRENT SPEAKER: none", note)
        self.assertIn("own private subconscious thought", note)
        self.assertNotIn("David", note)
        self.assertEqual(app._speaker_metadata_tag(), "")

    def test_unprompted_turn_speaker_note_is_not_a_person(self):
        app = _App({})
        app._supervisor_turn = True
        note = app._speaker_context_note()
        self.assertIn("CURRENT SPEAKER: none", note)
        self.assertIn("starting this turn on your own", note)
        self.assertNotIn("David", note)
        self.assertEqual(app._speaker_metadata_tag(), "")

    def test_direct_turn_keeps_speaker_note_and_tag(self):
        app = _App({})
        note = app._speaker_context_note()
        self.assertIn("CURRENT SPEAKER: David", note)
        self.assertIn('"name": "David"', app._speaker_metadata_tag())

    def test_unprompted_alone_turn_is_private(self):
        note = build_company_note(
            {"present": False}, now=1000.0, unprompted_turn=True)
        self.assertIn("starting this turn on your own", note)
        self.assertIn("keep it as a private thought", note)

    def test_unprompted_with_person_is_heard(self):
        note = build_company_note(
            {"present": True, "known": True, "name": "David"},
            now=1000.0, unprompted_turn=True)
        self.assertIn("a person is there and will hear what you say", note)


class AppWiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "signal")
        self.state_path = os.path.join(self.tmp.name, "presence_state.json")
        self.cfg = {"boundary_face_signal_file": self.path,
                    "presence_state_file": self.state_path}

    def tearDown(self):
        self.tmp.cleanup()

    def test_direct_turn_with_no_face_names_the_speaker(self):
        app = _App(self.cfg, "named", "David")
        app._last_person_ts = time.time()
        app._last_person_name = "David"
        note = app._company_context_note()
        self.assertIn("David is with you right now", note)
        self.assertIn("A person is there to hear you", note)
        saved = load_last_seen(self.state_path)
        self.assertEqual(saved.get("name"), "David")

    def test_last_seen_survives_after_face_leaves(self):
        _write_signal(self.path, {
            "state": "PERSON_DETECTED", "known": True, "name": "David",
        })
        app = _App(self.cfg, "named", "David")
        app._supervisor_turn = True
        app._company_context_note()
        os.remove(self.path)
        fresh = _App(self.cfg, "named", "David")
        fresh._supervisor_turn = True
        note = fresh._company_context_note()
        self.assertIn("David was last seen", note)
        self.assertIn("only if it makes sense", note)
        self.assertIn("know they left and expect them back", note)

    def test_no_face_background_turn_is_alone(self):
        app = _App(self.cfg, "named", "David")
        app._supervisor_turn = True
        note = app._company_context_note()
        self.assertIn("You are alone right now", note)
        self.assertIn("starting this turn on your own", note)

    def test_face_seen_during_background_turn_is_present(self):
        _write_signal(self.path, {
            "state": "PERSON_DETECTED", "known": True, "name": "David",
        })
        app = _App(self.cfg, "named", "David")
        app._supervisor_turn = True
        note = app._company_context_note()
        self.assertIn("David is with you right now", note)
        self.assertIn("A person is there to hear you", note)

    def test_mark_person_turn_stamps_time_and_name(self):
        app = _App(self.cfg, "turn", "Alex")
        before = time.time()
        app._mark_person_turn()
        self.assertGreaterEqual(app._last_person_ts, before)
        self.assertEqual(app._last_person_name, "Alex")

    def test_disabled_setting_removes_note(self):
        app = _App({"presence_awareness_enabled": False})
        app._last_person_ts = time.time()
        self.assertEqual(app._company_context_note(), "")

    def test_broken_face_file_does_not_break_note(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("not json")
        app = _App(self.cfg)
        app._supervisor_turn = True
        note = app._company_context_note()
        self.assertIn("You are alone right now", note)


class LastSeenStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "presence_state.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_and_load_round_trip(self):
        self.assertTrue(save_last_seen("David", 1234.5, self.path))
        self.assertEqual(load_last_seen(self.path),
                         {"name": "David", "ts": 1234.5})

    def test_missing_or_bad_state_is_ignored(self):
        self.assertEqual(load_last_seen(self.path), {})
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("not json")
        self.assertEqual(load_last_seen(self.path), {})

    def test_empty_name_is_not_saved(self):
        self.assertFalse(save_last_seen("", 1234.5, self.path))
        self.assertFalse(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
