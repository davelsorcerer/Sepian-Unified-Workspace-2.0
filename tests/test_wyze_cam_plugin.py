"""Tests for the Wyze camera plugin.

wyze-sdk is replaced with a fake client so the plugin's own logic — state,
sign-in requirements, token cache, power/restart and voice phrases — runs
without a Wyze account or the network.
"""

import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from prompts import build_system_prompt

fake_package = types.ModuleType("wyze_sdk")
fake_package.__path__ = []
fake_errors = types.ModuleType("wyze_sdk.errors")


class WyzeClientConfigurationError(Exception):
    pass


fake_errors.WyzeClientConfigurationError = WyzeClientConfigurationError


class FakeProduct:
    def __init__(self, model="WYZE_CAKP2JFUS"):
        self.model = model
        self.logo_url = "https://example.invalid/wyze-cam.png"


class FakeAlarmType:
    description = "Motion"

    def describe(self):
        return "Motion"


class FakeTag:
    description = "Person"


class FakeCamera:
    def __init__(self, name, mac, *, online=True, on=True, model="WYZE_CAKP2JFUS"):
        self.nickname = name
        self.mac = mac
        self.is_online = online
        self.is_on = on
        self.firmware_version = "4.36.11.8391"
        self.product = FakeProduct(model)


class FakeApiClient:
    def __init__(self, owner):
        self.owner = owner

    def get_device_property_list(self, *, mac, model, **kwargs):
        props = self.owner.props.get(mac, {})
        return types.SimpleNamespace(data={
            "code": "1",
            "data": {"property_list": [
                {"pid": pid, "value": value}
                for pid, value in sorted(props.items())
            ]},
        })

    def set_device_property(self, *, mac, model, pid, value, **kwargs):
        self.owner.props.setdefault(mac, {})[pid] = str(value)
        self.owner.actions.append(("set", pid, str(value), mac))
        return types.SimpleNamespace(
            data={"code": "1", "msg": "SUCCESS"})


class FakeCamerasClient:
    def __init__(self, owner):
        self.owner = owner

    def _api_client(self):
        return self.owner.api

    def list(self):
        return list(self.owner.camera_list)

    def _list_devices(self):
        return list(self.owner.raw_devices)

    def turn_on(self, *, device_mac, device_model, **kwargs):
        self.owner.actions.append(("on", device_mac, device_model))
        for camera in self.owner.camera_list:
            if camera.mac == device_mac:
                camera.is_on = True
        return {"code": 200}

    def turn_off(self, *, device_mac, device_model, **kwargs):
        self.owner.actions.append(("off", device_mac, device_model))
        for camera in self.owner.camera_list:
            if camera.mac == device_mac:
                camera.is_on = False
        return {"code": 200}

    def restart(self, *, device_mac, device_model, **kwargs):
        self.owner.actions.append(("restart", device_mac, device_model))
        return {"code": 200}


class FakeEvent:
    def __init__(self, mac, minutes_ago=5, alarm=FakeAlarmType(), tags=(FakeTag(),)):
        self.mac = mac
        self.time = datetime.now() - timedelta(minutes=minutes_ago)
        self.alarm_type = alarm
        self.tags = list(tags)


class FakeEventsClient:
    def __init__(self, owner):
        self.owner = owner

    def list(self, **kwargs):
        return list(self.owner.event_list)


class FakeClient:
    last = None

    def __init__(self, token=None, refresh_token=None, email=None, password=None,
                 key_id=None, api_key=None, totp_key=None, base_url=None,
                 timeout=30):
        self._token = token
        self._refresh_token = refresh_token
        self._email = email
        self._password = password
        self._key_id = key_id
        self._api_key = api_key
        self._totp_key = totp_key
        self.camera_list = [
            FakeCamera("Porch", "AA11BB22CC33", on=True),
            FakeCamera("Garage", "DD44EE55FF66", online=False, on=False,
                       model="WVOD1"),
        ]
        self.event_list = [FakeEvent("AA11BB22CC33")]
        self.raw_devices = []
        self.actions = []
        self.api = FakeApiClient(self)
        self.props = {
            "AA11BB22CC33": {"P1047": "1", "P1048": "1", "P1056": "2"},
            "DD44EE55FF66": {"P1047": "0", "P1048": "1", "P1056": "2"},
        }
        FakeClient.last = self
        if token is None and email is not None:
            self.login()

    def login(self, email=None, password=None, key_id=None, api_key=None,
              totp_key=None):
        self._email = email or self._email
        self._password = password or self._password
        self._key_id = key_id or self._key_id
        self._api_key = api_key or self._api_key
        self._totp_key = totp_key or self._totp_key
        if not self._key_id or not self._api_key:
            raise WyzeClientConfigurationError("must provide an api key")
        if not self._email or not self._password:
            raise WyzeClientConfigurationError("must provide email and password")
        self._token = "lvtx.access"
        self._refresh_token = "lvtx.refresh"
        return {"access_token": self._token}

    def refresh_token(self):
        if not self._refresh_token:
            raise WyzeClientConfigurationError("client is not logged in")
        self._token = "lvtx.refreshed"
        self._refresh_token = "lvtx.refresh2"
        return {"data": {"access_token": self._token}}

    def logout(self):
        self._token = None
        return {"code": 200}

    @property
    def cameras(self):
        return FakeCamerasClient(self)

    @property
    def events(self):
        return FakeEventsClient(self)


fake_package.Client = FakeClient
sys.modules["wyze_sdk"] = fake_package
sys.modules["wyze_sdk.errors"] = fake_errors

from plugins.wyze_cam_plugin import WyzeCamPlugin, expand_env  # noqa: E402


class PluginCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.plugin = WyzeCamPlugin()
        self.plugin.set_config({
            "username": "davel@example.com",
            "password": "hunter2",
            "key_id": "key-id-1",
            "api_key": "api-key-1",
            "totp_key": "",
            "token_file": str(self.root / "wyze_token.json"),
            "timeout": 10,
            "event_days": 1,
        })
        self.plugin._connect_attempt = 0

    def tearDown(self):
        self.tmp.cleanup()


class StateTests(PluginCase):
    def test_state_lists_cameras_and_events(self):
        state = self.plugin.web_state()
        self.assertTrue(state["connected"], state)
        self.assertEqual([c["name"] for c in state["cameras"]], ["Porch", "Garage"])
        porch = state["cameras"][0]
        self.assertTrue(porch["on"])
        self.assertTrue(porch["online"])
        self.assertEqual(porch["model"], "WYZE_CAKP2JFUS")
        self.assertIsNotNone(porch["last_event"])
        self.assertEqual(porch["last_event"]["kind"], "Motion")
        self.assertIn("Person", porch["last_event"]["tags"])
        garage = state["cameras"][1]
        self.assertFalse(garage["online"])
        self.assertIsNone(garage["last_event"])

    def test_raw_power_switch_wins_over_the_parsed_property(self):
        """HL_CAM4-style cameras never fill is_on; device_params.power_switch does."""
        self.plugin.web_state()
        client = self.plugin._client
        for camera in client.camera_list:
            camera.is_on = False
        client.raw_devices = [
            {"mac": "AA11BB22CC33", "device_params": {"power_switch": 1}},
            {"mac": "DD44EE55FF66", "device_params": {"power_switch": 0}},
        ]
        state = self.plugin.web_state()
        self.assertTrue(state["cameras"][0]["on"], state)
        self.assertFalse(state["cameras"][1]["on"], state)

    def test_power_action_reports_a_wyze_error_code(self):
        self.plugin.web_state()

        def refuse(*args, **kwargs):
            return {"code": "2001", "msg": "device is offline"}

        original = FakeCamerasClient.turn_on
        FakeCamerasClient.turn_on = refuse
        try:
            state = self.plugin.web_power(True, "Porch")
        finally:
            FakeCamerasClient.turn_on = original
        self.assertFalse(state["ok"])
        self.assertIn("device is offline", state["error"])

    def test_api_key_is_required(self):
        self.plugin.set_config({
            "username": "davel@example.com",
            "password": "hunter2",
            "key_id": "",
            "api_key": "",
            "token_file": str(self.root / "wyze_token.json"),
        })
        state = self.plugin.web_connect("davel@example.com", "hunter2")
        self.assertFalse(state["ok"])
        self.assertIn("API key", state["error"])

    def test_password_is_not_cached_but_tokens_are(self):
        self.plugin.web_state()
        data = json.loads((self.root / "wyze_token.json").read_text())
        self.assertNotIn("password", data)
        self.assertEqual(data["key_id"], "key-id-1")
        self.assertEqual(data["token"], "lvtx.access")
        self.assertEqual(data["refresh_token"], "lvtx.refresh")
        self.assertEqual((self.root / "wyze_token.json").stat().st_mode & 0o777, 0o600)

    def test_env_placeholders_expand(self):
        self.assertEqual(expand_env({"a": "${NOPE_NOT_SET}", "b": 2}),
                         {"a": "", "b": 2})


class TokenTests(PluginCase):
    def test_cached_refresh_token_avoids_the_password(self):
        self.plugin.web_state()
        # A restart: no password in config, only the cached token file.
        plugin = WyzeCamPlugin()
        plugin.set_config({
            "username": "", "password": "",
            "key_id": "", "api_key": "",
            "token_file": str(self.root / "wyze_token.json"),
        })
        plugin._connect_attempt = 0
        state = plugin.web_state()
        self.assertTrue(state["connected"], state)
        self.assertEqual(len(state["cameras"]), 2)


class ActionTests(PluginCase):
    def test_turn_off_and_on(self):
        state = self.plugin.web_power(False, "Porch")
        self.assertTrue(state["ok"], state)
        self.assertIn(("off", "AA11BB22CC33", "WYZE_CAKP2JFUS"), FakeClient.last.actions)
        self.assertFalse(FakeClient.last.camera_list[0].is_on)

        state = self.plugin.web_power(True, "porch")
        self.assertTrue(state["ok"])
        self.assertTrue(FakeClient.last.camera_list[0].is_on)

    def test_restart(self):
        state = self.plugin.web_restart("Garage")
        self.assertTrue(state["ok"], state)
        self.assertIn(("restart", "DD44EE55FF66", "WVOD1"), FakeClient.last.actions)

    def test_unknown_camera(self):
        state = self.plugin.web_power(True, "Shed")
        self.assertFalse(state["ok"])
        self.assertIn("Shed", state["error"])


class SettingsTests(PluginCase):
    def test_motion_and_sound_toggles(self):
        state = self.plugin.web_motion(False, "Porch")
        self.assertTrue(state["ok"], state)
        porch = next(c for c in state["cameras"] if c["name"] == "Porch")
        self.assertFalse(porch["settings"]["motion"])
        self.assertIn(("set", "P1047", "0", "AA11BB22CC33"),
                      FakeClient.last.actions)

        state = self.plugin.web_sound(False, "Porch")
        self.assertTrue(state["ok"], state)
        porch = next(c for c in state["cameras"] if c["name"] == "Porch")
        self.assertFalse(porch["settings"]["sound"])
        self.assertIn(("set", "P1048", "0", "AA11BB22CC33"),
                      FakeClient.last.actions)

    def test_volume_is_clamped_and_saved(self):
        state = self.plugin.web_volume(150)
        self.assertEqual(state["speak_volume"], 150)
        prefs = json.loads((self.root / "wyze_prefs.json").read_text())
        self.assertEqual(prefs["speak_volume"], 150)
        self.assertEqual(self.plugin.web_volume(999)["speak_volume"], 200)
        self.assertEqual(self.plugin.web_volume(-5)["speak_volume"], 0)

    def test_spotlight_is_status_only(self):
        state = self.plugin.web_state()
        porch = next(c for c in state["cameras"] if c["name"] == "Porch")
        self.assertEqual(porch["settings"]["spotlight"], "off")
        self.assertFalse(porch["settings"]["spotlight_controllable"])
        result = self.plugin.execute("spotlight", {"on": True})
        self.assertFalse(result["ok"])
        self.assertIn("Wyze app", result["error"])

    def test_settings_command(self):
        result = self.plugin.execute("settings", {})
        self.assertIn("motion detection on", result["spoken"])
        self.assertIn("speech volume", result["spoken"])

    def test_speak_passes_volume_to_helper(self):
        self.plugin.web_volume(150)
        completed = types.SimpleNamespace(
            returncode=0,
            stdout='{"ok": true, "packets": 3, "seconds": 1.2}',
            stderr="",
        )
        with mock.patch("plugins.wyze_cam_plugin.subprocess.run",
                        return_value=completed) as run:
            result = self.plugin.execute(
                "speak", {"text": "hello", "camera": "Porch"})
        self.assertTrue(result["ok"], result)
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--volume") + 1], "150")


class KeyPairTests(PluginCase):
    UUID = "744d93e4-2582-429d-93f6-0c802361633d"
    TOKEN = "K" * 60

    def test_key_and_id_in_either_order(self):
        # The developer console lists the key first, the UUID-shaped ID
        # second; here they are pasted into the boxes the wrong way round.
        state = self.plugin.web_connect(
            "davel@example.com", "hunter2",
            key_id=self.TOKEN, api_key=self.UUID)
        self.assertTrue(state["connected"], state)
        self.assertEqual(FakeClient.last._key_id, self.UUID)
        self.assertEqual(FakeClient.last._api_key, self.TOKEN)

    def test_saved_key_pair_fills_blank_boxes(self):
        path = self.root / "saved_keys.json"
        path.write_text(json.dumps({"key_id": self.UUID, "api_key": self.TOKEN}))
        plugin = WyzeCamPlugin()
        plugin.set_config({"username": "", "password": "", "key_id": "",
                           "api_key": "", "token_file": str(path)})
        state = plugin.web_connect("davel@example.com", "hunter2")
        self.assertTrue(state["connected"], state)
        self.assertTrue(state["setup"]["keys_cached"])
        self.assertTrue(state["setup"]["has_api_key"])
        self.assertTrue(state["setup"]["key_id_hint"].endswith("633d"))
        self.assertEqual(FakeClient.last._key_id, self.UUID)

    def test_disconnect_keeps_the_saved_key_pair(self):
        self.plugin.web_state()
        state = self.plugin.web_disconnect()
        self.assertFalse(state["connected"])
        self.assertTrue(state["setup"]["has_api_key"])
        data = json.loads((self.root / "wyze_token.json").read_text())
        self.assertEqual(data["key_id"], "key-id-1")
        self.assertNotIn("refresh_token", data)
        self.assertNotIn("password", data)


class PromptTests(PluginCase):
    def test_prompt_advertises_speak(self):
        prompt = build_system_prompt({}, [self.plugin])
        self.assertIn("WyzeCamPlugin.speak", prompt)
        self.assertIn("camera speaker", prompt.lower())
        self.assertIn("- WyzeCamPlugin: ", prompt)
        self.assertIn("speak", prompt)
        self.assertIn("WyzeCamPlugin.motion", prompt)
        self.assertIn("WyzeCamPlugin.volume", prompt)


class VoiceTests(PluginCase):
    def test_turn_off_phrase(self):
        self.plugin.web_state()
        spoken = self.plugin.handle_voice_command("turn off the porch wyze cam")
        self.assertIn("Porch", spoken)
        self.assertIn("off", spoken.lower())

    def test_turn_on_phrase(self):
        self.plugin.web_state()
        spoken = self.plugin.handle_voice_command("turn on the garage wyze camera")
        self.assertIn("Garage", spoken)

    def test_status_phrase(self):
        self.plugin.web_state()
        spoken = self.plugin.handle_voice_command("what do the wyze cameras say")
        self.assertIn("Porch", spoken)

    def test_speak_phrase(self):
        calls = []

        def fake_execute(command, args):
            calls.append((command, args))
            return {"ok": True, "spoken": "Spoke through the Wyze Porch."}

        original = self.plugin.execute
        self.plugin.execute = fake_execute
        try:
            spoken = self.plugin.handle_voice_command(
                "say hello there through the wyze cam")
        finally:
            self.plugin.execute = original
        self.assertEqual(calls[0][0], "speak")
        self.assertEqual(calls[0][1]["text"], "hello there")
        self.assertIn("Spoke", spoken)

    def test_speak_to_phrase(self):
        calls = []

        def fake_execute(command, args):
            calls.append((command, args))
            return {"ok": True, "spoken": "Spoke through the Wyze Porch."}

        original = self.plugin.execute
        self.plugin.execute = fake_execute
        try:
            self.plugin.handle_voice_command(
                "say dinner is ready to the wyze cam")
        finally:
            self.plugin.execute = original
        self.assertEqual(calls[0][0], "speak")
        self.assertEqual(calls[0][1]["text"], "dinner is ready")

    def test_motion_phrase_does_not_power_off_the_camera(self):
        self.plugin.web_state()
        spoken = self.plugin.handle_voice_command(
            "turn off motion detection on the wyze cam")
        self.assertIn("Motion detection", spoken)
        self.assertNotIn(("off", "AA11BB22CC33", "WYZE_CAKP2JFUS"),
                         FakeClient.last.actions)
        self.assertIn(("set", "P1047", "0", "AA11BB22CC33"),
                      FakeClient.last.actions)

    def test_volume_phrase(self):
        spoken = self.plugin.handle_voice_command("set the wyze volume to 150")
        self.assertIn("150", spoken)
        self.assertEqual(self.plugin.speak_volume, 150)

    def test_speak_without_text_is_rejected(self):
        state = self.plugin.execute("speak", {})
        self.assertFalse(state["ok"])
        self.assertIn("say", state["error"].lower())

    def test_unrelated_speech_is_ignored(self):
        self.assertIsNone(self.plugin.handle_voice_command("turn on the lights"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
