import json
import tempfile
import unittest
from pathlib import Path

from sepian_speaker import SpeakerIdentifier


class SpeakerIdentifierTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = self.root / "voice_profiles.json"
        self.vectors = {
            "david-1.wav": [1.0, 0.0, 0.0],
            "david-2.wav": [0.9, 0.1, 0.0],
            "david-new.wav": [0.95, 0.05, 0.0],
            "other.wav": [0.0, 1.0, 0.0],
            "close.wav": [0.85, 0.15, 0.0],
            "tentative.wav": [0.6, 0.8, 0.0],
            "low-david.wav": [0.4, 0.2, 0.894427],
            "low-ambiguous.wav": [0.4, 0.38, 0.834],
        }
        for name in self.vectors:
            (self.root / name).write_bytes(b"placeholder")

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, threshold=0.7, margin=0.06, confirm=0.72):
        return SpeakerIdentifier(
            {
                "voice_profile_path": str(self.store),
                "voice_id_threshold": threshold,
                "voice_id_margin": margin,
                "voice_id_confirm_threshold": confirm,
                "voice_id_low_threshold": 0.35,
                "voice_id_low_margin": 0.12,
                "voice_id_low_second_max": 0.35,
            },
            embedder=lambda path: self.vectors[Path(path).name],
        )

    def test_defaults_match_live_mic_calibration(self):
        sid = SpeakerIdentifier(
            {"voice_profile_path": str(self.store)},
            embedder=lambda path: self.vectors[Path(path).name],
        )
        self.assertEqual(sid.threshold, 0.50)
        self.assertEqual(sid.margin, 0.10)
        self.assertEqual(sid.confirm_threshold, 0.72)
        self.assertEqual(sid.low_threshold, 0.35)
        self.assertEqual(sid.low_margin, 0.12)
        self.assertEqual(sid.low_second_max, 0.35)

    def test_enroll_and_identify_known_voice(self):
        sid = self.make()
        sid.enroll("David", [self.root / "david-1.wav",
                             self.root / "david-2.wav"])
        result = sid.identify(self.root / "david-new.wav")
        self.assertTrue(result["available"])
        self.assertEqual(result["name"], "David")
        self.assertEqual(result["confidence"], "high")
        self.assertGreater(result["score"], 0.9)

    def test_moderate_match_is_tentative(self):
        sid = self.make(threshold=0.5, margin=0.1)
        sid.enroll("David", [self.root / "david-1.wav"])
        result = sid.identify(self.root / "tentative.wav")
        self.assertEqual(result["name"], "David")
        self.assertEqual(result["confidence"], "tentative")
        self.assertGreaterEqual(result["score"], 0.5)
        self.assertLess(result["score"], 0.72)

    def test_low_confidence_match_requires_a_clear_runner_up(self):
        sid = self.make(threshold=0.5, margin=0.1)
        sid.enroll("David", [self.root / "david-1.wav"])
        sid.enroll("Alex", [self.root / "other.wav"])
        result = sid.identify(self.root / "low-david.wav")
        self.assertEqual(result["name"], "David")
        self.assertEqual(result["confidence"], "tentative")
        self.assertTrue(result["low_confidence"])
        self.assertAlmostEqual(result["score"], 0.4, places=3)
        self.assertAlmostEqual(result["second_score"], 0.2, places=3)

    def test_low_confidence_match_rejects_close_runner_up(self):
        sid = self.make(threshold=0.5, margin=0.1)
        sid.enroll("David", [self.root / "david-1.wav"])
        sid.enroll("Alex", [self.root / "other.wav"])
        result = sid.identify(self.root / "low-ambiguous.wav")
        self.assertIsNone(result["name"])
        self.assertFalse(result["low_confidence"])
        self.assertEqual(result["reason"], "below_threshold")

    def test_unknown_voice_is_rejected(self):
        sid = self.make()
        sid.enroll("David", [self.root / "david-1.wav"])
        result = sid.identify(self.root / "other.wav")
        self.assertTrue(result["available"])
        self.assertIsNone(result["name"])
        self.assertEqual(result["confidence"], "none")
        self.assertLess(result["score"], 0.7)

    def test_second_best_margin_is_enforced(self):
        sid = self.make(threshold=0.7, margin=0.2)
        sid.enroll("David", [self.root / "david-1.wav"])
        sid.enroll("Other", [self.root / "close.wav"])
        result = sid.identify(self.root / "david-2.wav")
        self.assertTrue(result["available"])
        self.assertIsNone(result["name"])
        self.assertLess(result["margin"], 0.2)
        self.assertEqual(result["reason"], "ambiguous")

    def test_unmatched_voice_reports_best_and_second(self):
        sid = self.make()
        sid.enroll("David", [self.root / "david-1.wav"])
        sid.enroll("Other", [self.root / "other.wav"])
        result = sid.identify(self.root / "david-new.wav")
        self.assertEqual(result["best_name"], "David")
        self.assertEqual(result["second_name"], "Other")
        self.assertGreater(result["score"], result["second_score"])

    def test_no_profiles_is_explicit(self):
        sid = self.make()
        result = sid.identify(self.root / "david-1.wav")
        self.assertFalse(result["available"])
        self.assertIsNone(result["name"])
        self.assertEqual(result["reason"], "no_profiles")

    def test_profiles_are_persisted_and_reloadable(self):
        sid = self.make()
        sid.enroll("David", [self.root / "david-1.wav"])
        self.assertTrue(self.store.exists())
        payload = json.loads(self.store.read_text())
        self.assertEqual(payload["model"], "pyannote/wespeaker-voxceleb-resnet34-LM")
        self.assertIn("David", payload["profiles"])
        self.assertAlmostEqual(
            sum(v * v for v in payload["profiles"]["David"]["embedding"]),
            1.0, places=4,
        )
        reloaded = self.make()
        self.assertEqual(reloaded.identify(self.root / "david-2.wav")["name"],
                         "David")

    def test_incremental_enrollment_keeps_old_samples(self):
        sid = self.make()
        sid.enroll("David", [self.root / "david-1.wav"])
        sid.enroll("David", [self.root / "david-2.wav"], replace=False)
        self.assertEqual(sid.list_profiles()["David"]["samples"], 2)

    def test_name_is_required(self):
        sid = self.make()
        with self.assertRaises(ValueError):
            sid.enroll("   ", [self.root / "david-1.wav"])

    def test_remove(self):
        sid = self.make()
        sid.enroll("David", [self.root / "david-1.wav"])
        self.assertTrue(sid.remove("David"))
        self.assertEqual(sid.list_profiles(), {})
        self.assertFalse(sid.remove("David"))


if __name__ == "__main__":
    unittest.main()
