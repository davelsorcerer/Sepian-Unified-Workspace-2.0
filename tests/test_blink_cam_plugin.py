"""Tests for the Blink camera plugin.

blinkpy is replaced with a fake so the plugin's own logic — state shaping,
arm/disarm, snapshots, the two-factor hand-off and the token cache — is
exercised without a Blink account or the network.
"""

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

# ---- fake blinkpy --------------------------------------------------------

fake_package = types.ModuleType("blinkpy")
fake_package.__path__ = []  # make it look like a package
fake_auth = types.ModuleType("blinkpy.auth")
fake_main = types.ModuleType("blinkpy.blinkpy")


class BlinkTwoFARequiredError(Exception):
    pass


class LoginError(Exception):
    pass


class FakeAuth:
    def __init__(self, login_data=None, no_prompt=False, session=None):
        self.login_attributes = dict(login_data or {})
        self.no_prompt = no_prompt
        self.session = session


class FakeCamera:
    def __init__(self, name, *, battery="Good", temperature_c=21.5,
                 armed=False, online=True):
        self.name = name
        self.thumbnail = "https://example.invalid/thumb.jpg"
        self.clip = None
        self.online = online
        self.attributes = {
            "name": name,
            "type": "camera",
            "battery": battery,
            "battery_voltage": 165,
            "temperature_c": temperature_c,
            "motion_enabled": armed,
            "motion_detected": False,
            "wifi_strength": 3,
            "sync_module": "Home",
            "last_record": 1700000000,
            "recent_clips": [],
        }
        self.arm_calls = []

    async def async_arm(self, value):
        self.arm_calls.append(bool(value))
        self.attributes["motion_enabled"] = bool(value)
        return {"code": 200}

    async def snap_picture(self):
        self.attributes["thumbnail"] = "https://example.invalid/new.jpg"
        return {"code": 200}

    async def image_to_file(self, path):
        Path(path).write_bytes(b"\xff\xd8\xff\xe0 fake jpeg")

    async def record(self):
        self.clip = "https://example.invalid/clip.mp4"
        return {"code": 200}

    async def video_to_file(self, path):
        Path(path).write_bytes(b"\x00\x00\x00\x18ftypmp42")


class FakeSyncModule:
    def __init__(self, name="Home", armed=False):
        self.name = name
        self.arm = armed
        self.online = True
        self.arm_calls = []

    async def async_arm(self, value):
        self.arm_calls.append(bool(value))
        self.arm = bool(value)
        return {"code": 200}


class FakeBlink:
    """Just enough of blinkpy.blinkpy.Blink for the plugin."""

    require_2fa = False
    last_instance = None

    def __init__(self, refresh_rate=30, motion_interval=1, no_owls=False,
                 session=None):
        self.session = session
        self.auth = FakeAuth()
        self.available = False
        self.cameras = {}
        self.sync = {}
        self.refresh_calls = []
        FakeBlink.last_instance = self

    async def start(self):
        if FakeBlink.require_2fa:
            raise BlinkTwoFARequiredError()
        return self._ready()

    def _ready(self):
        self.available = True
        camera = FakeCamera("Front Door")
        self.cameras = {"Front Door": camera, "Back Garden": FakeCamera("Back Garden")}
        self.sync = {"Home": FakeSyncModule()}
        return True

    async def send_2fa_code(self, code):
        if str(code) != "246810":
            return False
        return self._ready()

    async def refresh(self, force=False, force_cache=False):
        self.refresh_calls.append((force, force_cache))
        return True


fake_auth.Auth = FakeAuth
fake_auth.BlinkTwoFARequiredError = BlinkTwoFARequiredError
fake_auth.LoginError = LoginError
fake_main.Blink = FakeBlink
sys.modules["blinkpy"] = fake_package
sys.modules["blinkpy.auth"] = fake_auth
sys.modules["blinkpy.blinkpy"] = fake_main

from plugins.blink_cam_plugin import BlinkCamPlugin, slugify_name  # noqa: E402


# ---- helpers -------------------------------------------------------------


class PluginCase(unittest.TestCase):
    def setUp(self):
        FakeBlink.require_2fa = False
        FakeBlink.last_instance = None
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.plugin = BlinkCamPlugin()
        self.plugin.set_config({
            "username": "davel@example.com",
            "password": "hunter2",
            "token_file": str(self.root / "token.json"),
            "snapshot_dir": str(self.root / "shots"),
            "timeout": 15,
            "thumbnail_seconds": 60,
        })
        self.plugin._connect_attempt = 0

    def tearDown(self):
        try:
            self.plugin.web_disconnect()
        except Exception:
            pass
        self.tmp.cleanup()

    def state(self):
        return self.plugin.web_state()


class StateTests(PluginCase):
    def test_state_lists_cameras_and_modules(self):
        state = self.state()
        self.assertTrue(state["connected"])
        self.assertEqual(len(state["cameras"]), 2)
        names = {camera["name"] for camera in state["cameras"]}
        self.assertEqual(names, {"Front Door", "Back Garden"})
        front = next(c for c in state["cameras"] if c["name"] == "Front Door")
        self.assertEqual(front["battery"], "Good")
        self.assertEqual(front["temperature_c"], 21.5)
        self.assertFalse(front["armed"])
        self.assertEqual([m["name"] for m in state["sync_modules"]], ["Home"])

    def test_state_without_credentials_asks_for_setup(self):
        self.plugin.set_config({
            "username": "${UNSET_BLINK_EMAIL}",
            "password": "${UNSET_BLINK_PASSWORD}",
            "token_file": str(self.root / "token.json"),
            "snapshot_dir": str(self.root / "shots"),
        })
        state = self.plugin.web_state()
        self.assertFalse(state["connected"])
        self.assertFalse(state["setup"]["has_username"])
        self.assertFalse(state["setup"]["has_token"])
        self.assertEqual(state["cameras"], [])

    def test_token_is_saved_without_the_password(self):
        self.state()
        token = json.loads((self.root / "token.json").read_text())
        self.assertNotIn("password", token)
        self.assertEqual(token.get("username"), "davel@example.com")

    def test_slugify(self):
        self.assertEqual(slugify_name("Back Garden (2)"), "back-garden-2")


class ActionTests(PluginCase):
    def test_arm_and_disarm(self):
        state = self.plugin.web_arm(True)
        self.assertTrue(state["ok"])
        module = FakeBlink.last_instance.sync["Home"]
        self.assertTrue(module.arm)
        self.assertEqual(module.arm_calls, [True])

        state = self.plugin.web_arm(False)
        self.assertFalse(module.arm)
        self.assertEqual(module.arm_calls, [True, False])

    def test_single_camera_arm_matches_by_partial_name(self):
        result = self.plugin.web_arm(True, "garden")
        self.assertTrue(result["ok"])
        camera = FakeBlink.last_instance.cameras["Back Garden"]
        self.assertEqual(camera.arm_calls, [True])
        self.assertTrue(camera.attributes["motion_enabled"])

    def test_snapshot_writes_a_file(self):
        result = self.plugin.web_snapshot("Front Door")
        self.assertTrue(result["ok"], result)
        path = Path(result["path"])
        self.assertTrue(path.is_file())
        self.assertTrue(path.name.startswith("front-door"))
        self.assertTrue((self.root / "shots" / "front-door.jpg").is_file())

    def test_unknown_camera_reports_an_error(self):
        result = self.plugin.web_snapshot("Garage")
        self.assertFalse(result["ok"])
        self.assertIn("Garage", result["error"])

    def test_thumbnail_is_served_from_cache(self):
        path = self.plugin.web_image("Front Door", force=True)
        self.assertIsNotNone(path)
        self.assertTrue(path.is_file())


class TwoFactorTests(PluginCase):
    def test_code_is_asked_for_then_accepted(self):
        FakeBlink.require_2fa = True
        self.plugin.set_config({
            "username": "",
            "password": "",
            "token_file": str(self.root / "token.json"),
            "snapshot_dir": str(self.root / "shots"),
        })
        state = self.plugin.web_connect("davel@example.com", "hunter2")
        self.assertTrue(state["needs_code"])
        self.assertFalse(state["connected"])
        self.assertIn("two-factor", state["error"].lower())

        self.plugin.set_config({
            "username": "",
            "password": "",
            "token_file": str(self.root / "token.json"),
            "snapshot_dir": str(self.root / "shots"),
        })
        state = self.plugin.web_connect(code="246810")
        self.assertTrue(state["connected"], state)
        self.assertTrue(state["ok"])
        self.assertTrue((self.root / "token.json").is_file())

    def test_a_wrong_code_is_refused(self):
        FakeBlink.require_2fa = True
        self.plugin.set_config({
            "username": "", "password": "",
            "token_file": str(self.root / "token.json"),
            "snapshot_dir": str(self.root / "shots"),
        })
        self.plugin.web_connect("davel@example.com", "hunter2")
        state = self.plugin.web_connect(code="000000")
        self.assertFalse(state["ok"])
        self.assertFalse(state["connected"])


class VoiceTests(PluginCase):
    def test_disarm_phrase(self):
        self.state()  # connect first
        spoken = self.plugin.handle_voice_command("disarm the blink cameras")
        self.assertIn("disarmed", spoken.lower())

    def test_arm_phrase(self):
        self.state()
        spoken = self.plugin.handle_voice_command("arm blink")
        self.assertIn("armed", spoken.lower())

    def test_status_phrase_lists_cameras(self):
        self.state()
        spoken = self.plugin.handle_voice_command("what do the blink cameras see")
        self.assertIn("Front Door", spoken)

    def test_unrelated_speech_is_ignored(self):
        self.assertIsNone(self.plugin.handle_voice_command("turn on the lights"))

    def test_snapshot_phrase_names_the_camera(self):
        self.state()
        spoken = self.plugin.handle_voice_command("blink snapshot of the back garden")
        self.assertIn("Back Garden", spoken)


if __name__ == "__main__":
    unittest.main(verbosity=2)
