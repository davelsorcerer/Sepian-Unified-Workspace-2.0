"""Tests for Adam's approval-gated HoMo Coder file opener."""

import os
import tempfile
import unittest
from pathlib import Path

from plugins.homo_coder_plugin import CoderPathError, HomoCoderPlugin
from prompts import build_system_prompt


class FakeApp:
    def __init__(self, clients=None):
        self.hub = type("Hub", (), {
            "clients": set(clients) if clients is not None else {object()},
        })()
        self.events = []

    def publish(self, event):
        self.events.append(event)


class HomoCoderPluginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.file = self.root / "note.py"
        self.file.write_text("print('hi')\n", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def make_plugin(self):
        plugin = HomoCoderPlugin()
        plugin.set_config({"file_root": str(self.root)})
        plugin.set_app(FakeApp())
        plugin.set_approval_callback(
            lambda payload: {"ok": True, "decision": "approve"})
        return plugin

    def test_contract_and_prompt(self):
        plugin = self.make_plugin()
        self.assertEqual(plugin.name, "HomoCoderPlugin")
        self.assertEqual(plugin.get_commands(), ["open_file"])
        self.assertIn("HoMo Coder", plugin.get_description())
        prompt = build_system_prompt({}, [plugin])
        self.assertIn("HOMO CODER:", prompt)
        self.assertIn("HomoCoderPlugin.open_file", prompt)
        self.assertIn("approval", prompt.lower())

    def test_resolve_file_accepts_absolute_and_relative_paths(self):
        plugin = self.make_plugin()
        resolved = plugin.resolve_file(str(self.file))
        self.assertEqual(resolved, self.file.resolve())
        self.assertEqual(plugin.resolve_file("note.py"), self.file.resolve())

    def test_resolve_file_rejects_paths_outside_root(self):
        plugin = self.make_plugin()
        outside = self.root.parent / "not-in-root.txt"
        with self.assertRaises(CoderPathError):
            plugin.resolve_file(str(outside))
        with self.assertRaises(CoderPathError):
            plugin.resolve_file("../not-in-root.txt")

    def test_resolve_file_rejects_missing_and_directory_paths(self):
        plugin = self.make_plugin()
        with self.assertRaises(CoderPathError):
            plugin.resolve_file("missing.py")
        with self.assertRaises(CoderPathError):
            plugin.resolve_file(str(self.root))

    def test_open_file_asks_for_approval_and_publishes_event(self):
        plugin = self.make_plugin()
        seen = []
        plugin.set_approval_callback(
            lambda payload: (seen.append(payload)
                             or {"ok": True, "decision": "approve"}))
        result = plugin.execute("open_file", {"path": "note.py"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["path"], str(self.file.resolve()))
        self.assertEqual(seen[0]["kind"], "homo_coder")
        self.assertEqual(seen[0]["path"], str(self.file.resolve()))
        self.assertEqual(plugin._app.events,
                         [{"type": "open_coder", "path": str(self.file.resolve())}])

    def test_denied_open_does_not_publish(self):
        plugin = self.make_plugin()
        plugin.set_approval_callback(
            lambda payload: {"ok": False, "decision": "deny"})
        result = plugin.execute("open_file", {"path": "note.py"})
        self.assertFalse(result["ok"])
        self.assertIn("denied", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_open_requires_an_approval_callback(self):
        plugin = self.make_plugin()
        plugin.set_approval_callback(None)
        result = plugin.execute("open_file", {"path": "note.py"})
        self.assertFalse(result["ok"])
        self.assertIn("approval", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_open_requires_a_connected_browser(self):
        plugin = self.make_plugin()
        plugin.set_app(FakeApp(clients=[]))
        result = plugin.execute("open_file", {"path": "note.py"})
        self.assertFalse(result["ok"])
        self.assertIn("browser", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_open_without_path_is_rejected(self):
        plugin = self.make_plugin()
        result = plugin.execute("open_file", {})
        self.assertFalse(result["ok"])
        self.assertEqual(plugin._app.events, [])


if __name__ == "__main__":
    unittest.main()
