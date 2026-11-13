"""Tests for Adam's HoMo Browser opening tool.

The plugin is tested with a fake launch method so no browser window or
desktop session is required.
"""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
os.chdir(BASE)

from plugins.homo_browser_plugin import BrowserTargetError, HomoBrowserPlugin
from prompts import build_system_prompt


class FakeHomo(HomoBrowserPlugin):
    def __init__(self):
        super().__init__()
        self.launched = []

    def _launch_target(self, target):
        self.launched.append(target)
        return {"ok": True, "method": "fake"}


class FailingHomo(FakeHomo):
    def _launch_target(self, target):
        self.launched.append(target)
        return {"ok": False, "error": "launcher unavailable"}


class HomoBrowserPluginTests(unittest.TestCase):
    def test_contract_and_prompt(self):
        plugin = HomoBrowserPlugin()
        self.assertEqual(plugin.name, "HomoBrowserPlugin")
        self.assertEqual(plugin.get_commands(), ["open_url"])
        self.assertIn("HoMo Browser", plugin.get_description())

        prompt = build_system_prompt({}, [plugin])
        self.assertIn("HOMO BROWSER:", prompt)
        self.assertIn("HomoBrowserPlugin.open_url", prompt)
        self.assertIn("open_url returns ok=true", prompt)

    def test_target_normalization(self):
        self.assertEqual(
            HomoBrowserPlugin.normalize_target("example.com"),
            ("https://example.com/", "site"))
        self.assertEqual(
            HomoBrowserPlugin.normalize_target("https://example.com/path?q=1"),
            ("https://example.com/path?q=1", "site"))
        self.assertEqual(
            HomoBrowserPlugin.normalize_target("//example.com/x"),
            ("https://example.com/x", "site"))
        self.assertEqual(
            HomoBrowserPlugin.normalize_target("example.com:8080/path"),
            ("https://example.com:8080/path", "site"))
        self.assertEqual(
            HomoBrowserPlugin.normalize_target("quiet forest"),
            ("https://lite.duckduckgo.com/lite/?q=quiet+forest", "search"))

    def test_unsupported_targets_are_rejected(self):
        for value in ("javascript:alert(1)", "file:///etc/passwd",
                      "data:text/html,hi", "ftp://example.com",
                      "https://user:pass@example.com", ""):
            with self.assertRaises(BrowserTargetError, msg=value):
                HomoBrowserPlugin.normalize_target(value)

    def test_open_url_launches_the_normalized_address(self):
        plugin = FakeHomo()
        result = plugin.execute("open_url", {"url": "example.com"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["url"], "https://example.com/")
        self.assertEqual(plugin.launched, ["https://example.com/"])

    def test_search_phrase_opens_a_search(self):
        plugin = FakeHomo()
        result = plugin.execute("open_url", {"url": "quiet forest"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["kind"], "search")
        self.assertTrue(result["url"].startswith(
            "https://lite.duckduckgo.com/lite/?q="))
        self.assertEqual(plugin.launched, [result["url"]])

    def test_missing_or_rejected_targets_do_not_launch(self):
        plugin = FakeHomo()
        missing = plugin.execute("open_url", {})
        self.assertFalse(missing["ok"])
        rejected = plugin.execute("open_url", {"url": "file:///etc/passwd"})
        self.assertFalse(rejected["ok"])
        self.assertEqual(plugin.launched, [])

    def test_launcher_failure_is_reported(self):
        plugin = FailingHomo()
        result = plugin.execute("open_url", {"url": "https://example.com"})
        self.assertFalse(result["ok"])
        self.assertIn("launcher unavailable", result["error"])

    def test_launcher_receives_the_target_as_an_argv_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "target.txt"
            script = Path(tmp) / "launcher.sh"
            script.write_text(
                "#!/bin/sh\n"
                f"printf '%s' \"$1\" > {record}\n",
                encoding="utf-8",
            )
            script.chmod(script.stat().st_mode | stat.S_IXUSR)
            plugin = HomoBrowserPlugin()
            plugin.launcher_path = script
            result = plugin.execute(
                "open_url", {"url": "https://example.com/a?b=1&c=2"})
            self.assertTrue(result["ok"])
            self.assertEqual(record.read_text(encoding="utf-8"),
                             "https://example.com/a?b=1&c=2")


if __name__ == "__main__":
    unittest.main()
