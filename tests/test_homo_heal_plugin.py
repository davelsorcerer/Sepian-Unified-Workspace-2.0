"""Tests for Adam's HoMo Heal opening tool.

The plugin is tested with a fake launch method, so no editor window or
desktop session is required.
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(BASE)

from PIL import Image

from plugins.homo_heal_plugin import HealPathError, HomoHealPlugin
from prompts import build_system_prompt


class FakeHeal(HomoHealPlugin):
    def __init__(self):
        super().__init__()
        self.launched = []

    def _launch(self, argv):
        self.launched.append(list(argv))
        return {"ok": True, "pid": 4242}


class FailingHeal(FakeHeal):
    def _launch(self, argv):
        self.launched.append(list(argv))
        return {"ok": False, "error": "launcher unavailable"}


class HomoHealPluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.base = self.root / "cat.png"
        self.overlay = self.root / "hat.png"
        Image.new("RGBA", (32, 24), (10, 20, 30, 255)).save(self.base)
        Image.new("RGBA", (16, 16), (0, 0, 0, 0)).save(self.overlay)
        self.text = self.root / "notes.txt"
        self.text.write_text("not a picture", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def plugin(self, cls=FakeHeal):
        plugin = cls()
        plugin.config = {"file_root": str(self.root), "settle_seconds": 0.2}
        plugin.on_config_update()
        return plugin

    def test_contract_and_prompt(self):
        plugin = HomoHealPlugin()
        self.assertEqual(plugin.name, "HomoHealPlugin")
        self.assertEqual(plugin.get_commands(), ["open_heal"])
        self.assertIn("HoMo Heal", plugin.get_description())

        prompt = build_system_prompt({}, [plugin])
        self.assertIn("HOMO HEAL:", prompt)
        self.assertIn("HomoHealPlugin.open_heal", prompt)
        self.assertIn("ok=true", prompt)

    def test_launcher_defaults_to_the_project_script(self):
        plugin = HomoHealPlugin()
        self.assertTrue(plugin.launcher_path.name == "launch_homo_heal.sh")
        self.assertTrue(plugin.launcher_path.is_file())

    def test_images_resolve_absolute_and_relative_to_home(self):
        plugin = self.plugin()
        self.assertEqual(plugin.resolve_image(str(self.base), "base"), self.base)
        self.assertEqual(plugin.resolve_image("cat.png", "base"), self.base)
        self.assertIsNone(plugin.resolve_image("", "base"))

    def test_non_images_and_missing_files_are_rejected(self):
        plugin = self.plugin()
        for value in (str(self.text), "missing.png", str(self.root / "gone.jpg")):
            with self.assertRaises(HealPathError, msg=value):
                plugin.resolve_image(value, "base")

    def test_paths_outside_the_file_root_are_rejected(self):
        plugin = self.plugin()
        with self.assertRaises(HealPathError):
            plugin.resolve_image("/etc/passwd", "base")
        outside = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        outside.close()
        try:
            with self.assertRaises(HealPathError):
                plugin.resolve_image(outside.name, "base")
        finally:
            os.unlink(outside.name)

    def test_control_characters_are_rejected(self):
        plugin = self.plugin()
        with self.assertRaises(HealPathError):
            plugin.resolve_image("cat\n.png", "base")

    def test_opening_without_arguments_just_opens_the_editor(self):
        plugin = self.plugin()
        result = plugin.execute("open_heal", {})
        self.assertTrue(result["ok"])
        self.assertEqual(plugin.launched, [[]])
        self.assertEqual(result["base"], "")
        self.assertEqual(result["message"], "Opened HoMo Heal.")

    def test_base_and_overlay_are_passed_in_order(self):
        plugin = self.plugin()
        result = plugin.execute("open_heal", {"base": "cat.png",
                                              "overlay": "hat.png"})
        self.assertTrue(result["ok"])
        self.assertEqual(plugin.launched, [[str(self.base), str(self.overlay)]])
        self.assertEqual(result["base"], str(self.base))
        self.assertEqual(result["overlay"], str(self.overlay))
        self.assertIn("cat.png", result["message"])
        self.assertIn("hat.png", result["message"])

    def test_only_the_overlay_provided_still_launches(self):
        plugin = self.plugin()
        result = plugin.execute("edit_image", {"overlay": "hat.png"})
        self.assertTrue(result["ok"])
        self.assertEqual(plugin.launched, [[str(self.overlay)]])

    def test_a_rejected_picture_never_launches(self):
        plugin = self.plugin()
        result = plugin.execute("open_heal", {"base": "notes.txt"})
        self.assertFalse(result["ok"])
        self.assertEqual(plugin.launched, [])

    def test_failed_launch_is_reported(self):
        plugin = self.plugin(FailingHeal)
        result = plugin.execute("open_heal", {"base": "cat.png"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "launcher unavailable")
        self.assertNotIn("message", result)

    def test_unknown_command_is_reported(self):
        plugin = self.plugin()
        result = plugin.execute("launch_mspaint", {})
        self.assertFalse(result["ok"])
        self.assertIn("open_heal", result["error"])

    def test_missing_launcher_is_reported(self):
        # The real _launch is used here on purpose: a missing launcher must be
        # refused before anything is spawned.
        plugin = self.plugin(HomoHealPlugin)
        plugin.config = {"file_root": str(self.root),
                         "launcher": str(self.root / "nope.sh")}
        plugin.on_config_update()
        result = plugin.execute("open_heal", {"base": "cat.png"})
        self.assertFalse(result["ok"])
        self.assertIn("was not found", result["error"])


if __name__ == "__main__":
    unittest.main()
