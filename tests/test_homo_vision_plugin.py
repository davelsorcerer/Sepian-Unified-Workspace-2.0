"""Tests for Adam's approval-gated HoMo Vision media opener."""

import tempfile
import unittest
from pathlib import Path

from plugins.homo_vision_plugin import HomoVisionPlugin, VisionPathError
from prompts import build_system_prompt


class FakeApp:
    def __init__(self, clients=None):
        self.hub = type("Hub", (), {
            "clients": set(clients) if clients is not None else {object()},
        })()
        self.events = []

    def publish(self, event):
        self.events.append(event)


class HomoVisionPluginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.video = self.root / "clip.mp4"
        self.video.write_bytes(b"not a real video, just test bytes")
        self.audio = self.root / "song.mp3"
        self.audio.write_bytes(b"ID3test")
        self.image = self.root / "poster.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.text = self.root / "note.txt"
        self.text.write_text("not media\n", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def make_plugin(self):
        plugin = HomoVisionPlugin()
        plugin.set_config({"file_root": str(self.root)})
        plugin.set_app(FakeApp())
        plugin.set_approval_callback(
            lambda payload: {"ok": True, "decision": "approve"})
        return plugin

    def test_contract_and_prompt(self):
        plugin = self.make_plugin()
        self.assertEqual(plugin.name, "HomoVisionPlugin")
        self.assertEqual(plugin.get_commands(), ["open_media"])
        self.assertIn("HoMo Vision", plugin.get_description())
        prompt = build_system_prompt({}, [plugin])
        self.assertIn("HOMO VISION:", prompt)
        self.assertIn("HomoVisionPlugin.open_media", prompt)
        self.assertIn("approval", prompt.lower())

    def test_resolve_media_accepts_absolute_and_relative_paths(self):
        plugin = self.make_plugin()
        self.assertEqual(plugin.resolve_media(str(self.video)), self.video.resolve())
        self.assertEqual(plugin.resolve_media("clip.mp4"), self.video.resolve())
        self.assertEqual(plugin.resolve_media("song.mp3"), self.audio.resolve())
        self.assertEqual(plugin.resolve_media("poster.png"), self.image.resolve())

    def test_resolve_media_rejects_non_media_and_outside_root(self):
        plugin = self.make_plugin()
        with self.assertRaises(VisionPathError):
            plugin.resolve_media("note.txt")
        outside = self.root.parent / "outside.mp4"
        with self.assertRaises(VisionPathError):
            plugin.resolve_media(str(outside))
        with self.assertRaises(VisionPathError):
            plugin.resolve_media("../outside.mp4")

    def test_resolve_media_rejects_missing_and_directory_paths(self):
        plugin = self.make_plugin()
        with self.assertRaises(VisionPathError):
            plugin.resolve_media("missing.mp4")
        with self.assertRaises(VisionPathError):
            plugin.resolve_media(str(self.root))

    def test_open_media_asks_for_approval_and_publishes_event(self):
        plugin = self.make_plugin()
        seen = []
        plugin.set_approval_callback(
            lambda payload: (seen.append(payload)
                             or {"ok": True, "decision": "approve"}))
        result = plugin.execute("open_media", {"path": "clip.mp4"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["path"], str(self.video.resolve()))
        self.assertEqual(result["kind"], "video")
        self.assertEqual(seen[0]["kind"], "homo_vision")
        self.assertEqual(seen[0]["path"], str(self.video.resolve()))
        self.assertEqual(plugin._app.events, [{
            "type": "open_vision",
            "path": str(self.video.resolve()),
            "kind": "video",
        }])

    def test_play_alias_opens_audio(self):
        plugin = self.make_plugin()
        result = plugin.execute("play", {"file": "song.mp3"})
        self.assertTrue(result["ok"])
        self.assertEqual(plugin._app.events[0]["kind"], "audio")

    def test_denied_open_does_not_publish(self):
        plugin = self.make_plugin()
        plugin.set_approval_callback(
            lambda payload: {"ok": False, "decision": "deny"})
        result = plugin.execute("open_media", {"path": "clip.mp4"})
        self.assertFalse(result["ok"])
        self.assertIn("denied", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_open_requires_an_approval_callback(self):
        plugin = self.make_plugin()
        plugin.set_approval_callback(None)
        result = plugin.execute("open_media", {"path": "clip.mp4"})
        self.assertFalse(result["ok"])
        self.assertIn("approval", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_open_requires_a_connected_browser(self):
        plugin = self.make_plugin()
        plugin.set_app(FakeApp(clients=[]))
        result = plugin.execute("open_media", {"path": "clip.mp4"})
        self.assertFalse(result["ok"])
        self.assertIn("browser", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_open_without_path_is_rejected(self):
        plugin = self.make_plugin()
        result = plugin.execute("open_media", {})
        self.assertFalse(result["ok"])
        self.assertEqual(plugin._app.events, [])


if __name__ == "__main__":
    unittest.main()
