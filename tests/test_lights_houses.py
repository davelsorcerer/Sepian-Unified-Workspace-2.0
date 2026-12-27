#!/usr/bin/env python3
"""Tests for lights houses, account house limits and house helper flow.

No real WiZ bulb or sockets are used. House records, accounts and helper
traffic live in temporary files under the test's own folder.
"""

import asyncio
import copy
import os
import stat
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

import sepian_lights
import sepian_web_accounts
import wiz_helper


class TempStoreCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self._orig_accounts = (
            sepian_web_accounts.ACCOUNTS_DIR,
            sepian_web_accounts.INDEX_FILE,
        )
        self._orig_houses = (
            sepian_lights.CONFIG_DIR,
            sepian_lights.HOUSES_FILE,
        )
        self._orig_wait = sepian_lights.POLL_WAIT_SECONDS
        sepian_web_accounts.ACCOUNTS_DIR = self.tmp / "accounts"
        sepian_web_accounts.INDEX_FILE = (
            sepian_web_accounts.ACCOUNTS_DIR / "accounts.json")
        sepian_lights.CONFIG_DIR = self.tmp / "mount"
        sepian_lights.HOUSES_FILE = (
            sepian_lights.CONFIG_DIR / "lights_houses.json")
        sepian_web_accounts._sessions.clear()

    def tearDown(self):
        (sepian_web_accounts.ACCOUNTS_DIR,
         sepian_web_accounts.INDEX_FILE) = self._orig_accounts
        (sepian_lights.CONFIG_DIR,
         sepian_lights.HOUSES_FILE) = self._orig_houses
        sepian_lights.POLL_WAIT_SECONDS = self._orig_wait
        sepian_web_accounts._sessions.clear()


class AccountHouseTest(TempStoreCase):
    def test_house_is_saved_and_returned_with_session(self):
        acc = sepian_web_accounts.register("Alice", "password123")
        self.assertEqual(acc["key"], "alice")
        self.assertEqual(sepian_web_accounts.get_account("alice")["house"], "")
        token = sepian_web_accounts.session_open("Alice", "alice")
        self.assertEqual(
            sepian_web_accounts.session_account(token)["house"], "")
        updated = sepian_web_accounts.set_account_house("alice", "cabin")
        self.assertEqual(updated["house"], "cabin")
        self.assertEqual(
            sepian_web_accounts.session_account(token)["house"], "cabin")
        self.assertEqual(sepian_web_accounts.session_account(token)["name"],
                         "Alice")

    def test_account_house_validation_and_clear(self):
        sepian_web_accounts.register("Bob", "password123")
        sepian_web_accounts.register("Cara", "password123")
        sepian_web_accounts.set_account_house("bob", "cabin")
        sepian_web_accounts.set_account_house("cara", "cabin")
        with self.assertRaises(sepian_web_accounts.AccountError):
            sepian_web_accounts.set_account_house("bob", "Bad House!")
        with self.assertRaises(sepian_web_accounts.AccountError):
            sepian_web_accounts.set_account_house("nobody", "home")
        self.assertEqual(sepian_web_accounts.clear_house("cabin"), 2)
        self.assertEqual(
            sepian_web_accounts.get_account("bob")["house"], "")
        self.assertEqual(
            sepian_web_accounts.get_account("cara")["house"], "")
        # An empty house is allowed and means "no lights".
        sepian_web_accounts.set_account_house("bob", "")
        self.assertEqual(
            sepian_web_accounts.get_account("bob")["house"], "")

    def test_account_list_hides_password_data(self):
        sepian_web_accounts.register("Zed", "password123")
        sepian_web_accounts.register("Amy", "password123")
        accounts = sepian_web_accounts.list_accounts()
        self.assertEqual([a["name"] for a in accounts], ["Amy", "Zed"])
        for item in accounts:
            self.assertNotIn("hash", item)
            self.assertNotIn("salt", item)
            self.assertIn("house", item)


class HouseStoreTest(TempStoreCase):
    def test_home_house_always_exists(self):
        home = sepian_lights.get_house("home")
        self.assertIsNotNone(home)
        self.assertFalse(home["remote"])
        self.assertEqual(home["name"], "Home")
        self.assertEqual(sepian_lights.list_houses()[0]["id"], "home")
        with self.assertRaises(sepian_lights.LightsError):
            sepian_lights.delete_house("home")
        with self.assertRaises(sepian_lights.LightsError):
            sepian_lights.rotate_token("home")
        with self.assertRaises(sepian_lights.LightsError):
            sepian_lights.set_devices("home", [])

    def test_create_rotate_token_delete(self):
        cabin = sepian_lights.create_house("Cabin")
        self.assertEqual(cabin["id"], "cabin")
        self.assertTrue(cabin["remote"])
        self.assertTrue(cabin["token"])
        self.assertEqual(stat.S_IMODE(
            os.stat(sepian_lights.HOUSES_FILE).st_mode), 0o600)
        self.assertTrue(sepian_lights.check_token("cabin", cabin["token"]))
        self.assertFalse(sepian_lights.check_token("cabin", "wrong"))
        self.assertFalse(sepian_lights.check_token("home", ""))
        old = cabin["token"]
        rotated = sepian_lights.rotate_token("cabin")
        self.assertNotEqual(rotated["token"], old)
        self.assertFalse(sepian_lights.check_token("cabin", old))
        self.assertTrue(sepian_lights.check_token("cabin", rotated["token"]))
        deleted = sepian_lights.delete_house("cabin")
        self.assertEqual(deleted["id"], "cabin")
        self.assertIsNone(sepian_lights.get_house("cabin"))
        with self.assertRaises(sepian_lights.LightsError):
            sepian_lights.delete_house("cabin")

    def test_house_ids_never_collide_with_home(self):
        other = sepian_lights.create_house("Home")
        self.assertEqual(other["id"], "home-2")
        again = sepian_lights.create_house("Home")
        self.assertEqual(again["id"], "home-3")
        with self.assertRaises(sepian_lights.LightsError):
            sepian_lights.create_house("   ")

    def test_devices_are_sanitised(self):
        sepian_lights.create_house("Cabin")
        saved = sepian_lights.set_devices("cabin", [
            {"name": "Lamp", "ip": "192.168.1.50", "mac": "AA:BB:CC:DD:041A"},
            {"ip": "192.168.1.51", "module": "ESP22_SHRGBC_01",
             "mac": "6c2990547cca"},
            {"name": "Bad WAN", "ip": "8.8.8.8"},
            {"name": "Bad v6", "ip": "fe80::1"},
            {"name": "Loop", "ip": "127.0.0.1"},
            {"name": "Dup", "ip": "192.168.1.50"},
            "not a dict",
        ])
        ips = sorted(d["ip"] for d in saved)
        self.assertEqual(ips, ["127.0.0.1", "192.168.1.50", "192.168.1.51"])
        by_ip = {d["ip"]: d for d in saved}
        self.assertEqual(by_ip["192.168.1.50"]["name"], "Lamp")
        self.assertEqual(by_ip["192.168.1.51"]["name"], "WiZ light 7cca")
        self.assertEqual(by_ip["192.168.1.51"]["type"], "light")
        self.assertNotIn("8.8.8.8", by_ip)
        stored = sepian_lights.get_house("cabin")["devices"]
        self.assertEqual(len(stored), 3)
        # An empty discovery list is a real change.
        self.assertEqual(sepian_lights.set_devices("cabin", []), [])
        self.assertEqual(sepian_lights.get_house("cabin")["devices"], [])


class ActionHouseTest(TempStoreCase):
    def test_account_house_wins_over_owner_flag(self):
        acc = sepian_web_accounts.register("Alice", "password123")
        account = sepian_web_accounts.get_account(acc["key"])
        house, error = sepian_lights.action_house(account, True)
        self.assertEqual(house, "")
        self.assertIn("No house", error)
        sepian_lights.create_house("Cabin")
        sepian_web_accounts.set_account_house("alice", "cabin")
        account = sepian_web_accounts.get_account("alice")
        self.assertEqual(sepian_lights.action_house(account, True),
                         ("cabin", ""))
        sepian_lights.delete_house("cabin")
        house, error = sepian_lights.action_house(account, True)
        self.assertEqual(house, "")
        self.assertIn("no longer set up", error)

    def test_owner_without_account_uses_home(self):
        self.assertEqual(sepian_lights.action_house(None, True),
                         ("home", ""))
        house, error = sepian_lights.action_house(None, False)
        self.assertEqual(house, "")
        self.assertIn("Sign in", error)

    def test_light_action_list_and_beat_detection(self):
        for name in ("rainbow_lights_on", "fire_lights_beat_on",
                     "beat_lights_toggle", "lights_all_off"):
            self.assertIn(name, sepian_lights.LIGHT_ACTIONS)
        self.assertTrue(sepian_lights.is_beat_action("rainbow_lights_beat_on"))
        self.assertTrue(sepian_lights.is_beat_action("beat_lights_mode"))
        self.assertFalse(sepian_lights.is_beat_action("rainbow_lights_on"))
        self.assertFalse(sepian_lights.is_beat_action("lights_all_off"))
        self.assertNotIn("desktop_mode_on", sepian_lights.LIGHT_ACTIONS)


class FakeEffect:
    """Minimal colour-effect plugin that records starts, stops and packets."""

    def __init__(self):
        self.name = type(self).__name__
        self.config = {"devices": ["all"], "interval_s": 1.0}
        self._running = False
        self._wiz = None
        self._app = "shared-app"
        self.status_callback = None
        self.starts = 0
        self.stops = 0
        self.targets = []

    def on_config_update(self):
        pass

    def execute(self, command, args):
        if command == "status":
            return {"ok": True, "running": self._running}
        if command == "start":
            if self._wiz is None:
                return {"ok": False, "error": "no wiz"}
            targets, error = self._wiz._resolve_targets({"device": "all"})
            if error:
                return {"ok": False, "error": error}
            self.targets = targets
            self._running = True
            self.starts += 1
            self._wiz.send_packets([
                (targets[0]["ip"],
                 b'{"method":"setPilot","params":{"state":true}}'),
            ])
            return {"ok": True, "status": {"running": True}}
        if command == "stop":
            self._running = False
            self.stops += 1
            return {"ok": True, "running": False}
        return {"ok": False, "error": "unknown command"}


class FakeManager:
    def __init__(self):
        self.plugins = {}
        for name in ("WizRainbowPlugin", "WizFirePlugin", "WizFadePlugin"):
            plugin = type("Fake" + name, (FakeEffect,), {})()
            plugin.name = name
            self.plugins[name] = plugin

    def get_plugin(self, name):
        return self.plugins.get(name)


class ServiceTest(TempStoreCase):
    def setUp(self):
        super().setUp()
        self.manager = FakeManager()
        self.fake_app = types.SimpleNamespace(plugin_manager=self.manager)
        self.service = sepian_lights.LightsService(self.fake_app)
        self.addCleanup(self.service.close)
        sepian_lights.create_house("Cabin")
        sepian_lights.create_house("Lake")
        sepian_lights.set_devices("cabin", [
            {"name": "Cabin lamp", "ip": "192.168.2.10",
             "module": "ESP22_SHRGBC_01"},
        ])
        sepian_lights.set_devices("lake", [
            {"name": "Lake lamp", "ip": "192.168.3.10",
             "module": "ESP22_SHRGBC_01"},
        ])

    def mark_online(self, house_id):
        st = self.service._state(house_id)
        st["last_seen"] = time.time()

    def test_offline_helper_refuses_start(self):
        result = self.service.perform_remote_action(
            "cabin", "rainbow_lights_on", {})
        self.assertFalse(result["ok"])
        self.assertIn("not connected", result["message"])
        self.assertEqual(self.service._remote_plugins, {})

    def test_beat_actions_refused_for_remote_house(self):
        self.mark_online("cabin")
        for name in ("rainbow_lights_beat_on", "fire_lights_beat_on",
                     "fade_lights_beat_on", "beat_lights_toggle",
                     "beat_lights_on", "beat_lights_mode"):
            result = self.service.perform_remote_action("cabin", name, {})
            self.assertFalse(result["ok"], name)
            self.assertIn("Home house only", result["message"], name)
        self.assertEqual(self.service._remote_plugins, {})
        self.assertEqual(self.service._take("cabin"), [])

    def test_remote_effect_only_touches_its_house(self):
        self.mark_online("cabin")
        result = self.service.perform_remote_action(
            "cabin", "rainbow_lights_on", {})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["message"], "Rainbow lights on")
        cabin_key = ("cabin", "WizRainbowPlugin")
        self.assertIn(cabin_key, self.service._remote_plugins)
        self.assertNotIn(("lake", "WizRainbowPlugin"),
                         self.service._remote_plugins)
        clone = self.service._remote_plugins[cabin_key]
        self.assertIsNot(clone, self.manager.get_plugin("WizRainbowPlugin"))
        self.assertEqual(clone._app, None)
        self.assertEqual(self.manager.get_plugin("WizRainbowPlugin").starts, 0)
        self.assertEqual([t["ip"] for t in clone.targets], ["192.168.2.10"])
        cmds = self.service._take("cabin")
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0]["type"], "send")
        packets = cmds[0]["packets"]
        self.assertEqual(packets[0]["ip"], "192.168.2.10")
        self.assertIn("setPilot", packets[0]["data"])
        self.assertEqual(self.service._take("lake"), [])

        # A second effect on the same house replaces the first one there,
        # without touching another house.
        self.mark_online("lake")
        lake_result = self.service.perform_remote_action(
            "lake", "rainbow_lights_on", {})
        self.assertTrue(lake_result["ok"], lake_result)
        lake_clone = self.service._remote_plugins[("lake", "WizRainbowPlugin")]
        fire_result = self.service.perform_remote_action(
            "cabin", "fire_lights_on", {})
        self.assertTrue(fire_result["ok"], fire_result)
        self.assertEqual(clone.stops, 1)
        self.assertNotIn(cabin_key, self.service._remote_plugins)
        self.assertIn(("cabin", "WizFirePlugin"),
                      self.service._remote_plugins)
        self.assertIn(("lake", "WizRainbowPlugin"),
                      self.service._remote_plugins)
        self.assertEqual(lake_clone.stops, 0)
        self.assertTrue(lake_clone._running)

        # Stop everything on Cabin only stops Cabin.
        off = self.service.perform_remote_action("cabin", "lights_all_off", {})
        self.assertTrue(off["ok"])
        self.assertEqual(off["stopped"], ["Fire lights"])
        self.assertEqual(
            [k for k in self.service._remote_plugins if k[0] == "cabin"], [])
        self.assertIn(("lake", "WizRainbowPlugin"),
                      self.service._remote_plugins)
        self.assertEqual(lake_clone.stops, 0)

    def test_house_without_lights_is_refused(self):
        sepian_lights.create_house("Empty")
        self.mark_online("empty")
        result = self.service.perform_remote_action(
            "empty", "rainbow_lights_on", {})
        self.assertFalse(result["ok"])
        self.assertIn("No WiZ lights", result["message"])

    def test_off_and_delete_house_stop_its_effect(self):
        self.mark_online("cabin")
        self.service.perform_remote_action("cabin", "rainbow_lights_on", {})
        clone = self.service._remote_plugins[("cabin", "WizRainbowPlugin")]
        off = self.service.perform_remote_action(
            "cabin", "rainbow_lights_off", {})
        self.assertTrue(off["ok"])
        self.assertEqual(clone.stops, 1)
        self.assertEqual(self.service._remote_plugins, {})

        self.service.perform_remote_action("cabin", "fade_lights_on", {})
        clone = self.service._remote_plugins[("cabin", "WizFadePlugin")]
        deleted = self.service.delete_house("cabin")
        self.assertEqual(deleted["id"], "cabin")
        self.assertIsNone(sepian_lights.get_house("cabin"))
        self.assertEqual(clone.stops, 1)
        self.assertEqual(self.service._remote_plugins, {})
        gone = self.service.perform_remote_action(
            "cabin", "rainbow_lights_on", {})
        self.assertFalse(gone["ok"])
        self.assertIn("Unknown house", gone["error"])

    def test_home_action_cannot_be_routed_through_remote_path(self):
        result = self.service.perform_remote_action("home", "rainbow_lights_on", {})
        self.assertFalse(result["ok"])
        self.assertIn("Unknown house", result["error"])


class HelperFlowTest(TempStoreCase):
    def setUp(self):
        super().setUp()
        self.service = sepian_lights.LightsService(types.SimpleNamespace())
        self.addCleanup(self.service.close)
        self.cabin = sepian_lights.create_house("Cabin")
        self.token = self.cabin["token"]
        sepian_lights.POLL_WAIT_SECONDS = 0.2

    def test_bad_helper_credentials_are_refused(self):
        async def run():
            with self.assertRaises(sepian_lights.LightsError):
                await self.service.helper_poll("home", "x")
            with self.assertRaises(sepian_lights.LightsError):
                await self.service.helper_poll("cabin", "wrong")
            with self.assertRaises(sepian_lights.LightsError):
                await self.service.helper_poll("missing", self.token)
            with self.assertRaises(sepian_lights.LightsError):
                self.service.helper_reply("cabin", "wrong", {"id": "1"})
        asyncio.run(run())

    def test_poll_gets_commands_and_reports_devices(self):
        async def run():
            devices = [{"name": "Cabin lamp", "ip": "192.168.5.50",
                        "module": "ESP22_SHRGBC_01"}]
            poll = asyncio.create_task(
                self.service.helper_poll("cabin", self.token, devices))
            await asyncio.sleep(0.02)
            self.assertTrue(self.service.helper_online("cabin"))
            saved = sepian_lights.get_house("cabin")["devices"]
            self.assertEqual(saved[0]["ip"], "192.168.5.50")
            self.assertEqual(saved[0]["type"], "light")
            self.service._enqueue("cabin", {"type": "ping", "id": "p1"})
            cmds = await asyncio.wait_for(poll, 1.0)
            self.assertEqual(cmds, [{"type": "ping", "id": "p1"}])
            empty = await asyncio.wait_for(
                self.service.helper_poll("cabin", self.token), 1.0)
            self.assertEqual(empty, [])
        asyncio.run(run())

    def test_rpc_reply_and_discover(self):
        async def run():
            rpc = asyncio.create_task(
                self.service._rpc("cabin", {"type": "discover"}, 1.0))
            cmds = await asyncio.wait_for(
                self.service.helper_poll("cabin", self.token), 1.0)
            self.assertEqual(len(cmds), 1)
            self.assertEqual(cmds[0]["type"], "discover")
            devices = [{"name": "New lamp", "ip": "192.168.5.51",
                        "module": "ESP22_SHRGBC_01"}]
            reply = self.service.helper_reply("cabin", self.token, {
                "id": cmds[0]["id"], "ok": True, "devices": devices,
            })
            self.assertTrue(reply["ok"])
            result = await asyncio.wait_for(rpc, 1.0)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["devices"][0]["ip"], "192.168.5.51")

            disc = asyncio.create_task(self.service.discover("cabin"))
            cmds = await asyncio.wait_for(
                self.service.helper_poll("cabin", self.token), 1.0)
            self.assertEqual(cmds[0]["type"], "discover")
            self.service.helper_reply("cabin", self.token, {
                "id": cmds[0]["id"], "ok": True,
                "devices": [{"name": "Second", "ip": "192.168.5.52"}],
            })
            out = await asyncio.wait_for(disc, 1.0)
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["devices"][0]["name"], "Second")

            sepian_lights.create_house("Lake")
            offline = await self.service.discover("lake")
            self.assertFalse(offline["ok"])
            self.assertIn("not connected", offline["error"])
            home = await self.service.discover("home")
            self.assertFalse(home["ok"])
        asyncio.run(run())


class HouseChatTest(TempStoreCase):
    """Each house has its own saved chat; accounts with no house keep theirs."""

    def setUp(self):
        super().setUp()
        import sepian_web
        import sepian_web_app
        self.web = sepian_web
        self.web_app = sepian_web_app
        sepian_lights.create_house("Cabin")
        sepian_lights.create_house("Lake")
        for name in ("Alice", "Bob", "Cara", "Dave", "Eve"):
            sepian_web_accounts.register(name, "password123")
        self.tokens = {
            name.lower(): sepian_web_accounts.session_open(name, name.lower())
            for name in ("Alice", "Bob", "Cara", "Dave", "Eve")
        }
        sepian_web_accounts.set_account_house("alice", "lake")
        sepian_web_accounts.set_account_house("bob", "cabin")
        sepian_web_accounts.set_account_house("cara", "cabin")
        sepian_web_accounts.set_account_house("eve", "home")

    def request_for(self, name=None, remote="203.0.113.9"):
        cookies = ({self.web.ACCOUNT_COOKIE: self.tokens[name]}
                   if name else {})
        return types.SimpleNamespace(cookies=cookies, headers={},
                                     remote=remote)

    def test_chat_follows_account_house(self):
        chat = self.web._connection_chat
        self.assertEqual(chat(self.request_for("bob")), "h-cabin")
        self.assertEqual(chat(self.request_for("cara")), "h-cabin")
        self.assertEqual(chat(self.request_for("alice")), "h-lake")
        # An account with no house keeps its own saved chat.
        self.assertEqual(chat(self.request_for("dave")), "u-dave")
        # Home accounts get their own saved Home chat, not the local chat.
        self.assertEqual(chat(self.request_for("eve")), "h-home")
        self.assertNotEqual(chat(self.request_for("eve")),
                            self.web.DEFAULT_CHAT)
        # The computer itself still uses its local chat.
        self.assertEqual(chat(self.request_for(remote="127.0.0.1")),
                         "main")
        # A page's own chat id cannot pick a different house's chat.
        self.assertEqual(chat(self.request_for("bob"), "h-lake"),
                         "h-cabin")
        # Changing the account's house changes its chat on the next request.
        sepian_web_accounts.set_account_house("bob", "lake")
        self.assertEqual(chat(self.request_for("bob")), "h-lake")
        sepian_web_accounts.set_account_house("bob", "home")
        self.assertEqual(chat(self.request_for("bob")), "h-home")
        sepian_web_accounts.set_account_house("bob", "")
        self.assertEqual(chat(self.request_for("bob")), "u-bob")
        # A deleted or missing house falls back to the account chat.
        sepian_web_accounts.set_account_house("bob", "gone")
        self.assertEqual(chat(self.request_for("bob")), "u-bob")

    def test_house_chat_files_are_separate_and_private(self):
        self.assertEqual(sepian_web_accounts.house_chat_key("cabin"),
                         "h-cabin")
        self.assertEqual(sepian_web_accounts.house_chat_key("home"),
                         "h-home")
        self.assertEqual(sepian_web_accounts.house_chat_key("Bad Name"), "")
        self.assertTrue(sepian_web_accounts.is_saved_chat("h-cabin"))
        self.assertTrue(sepian_web_accounts.is_saved_chat("u-bob"))
        self.assertFalse(sepian_web_accounts.is_saved_chat("main"))
        self.assertFalse(sepian_web_accounts.is_saved_chat("h-Bad"))

        sepian_web_accounts.save_chat(
            "h-cabin", [{"role": "user", "content": "cabin only"}],
            [{"id": 1, "sender": "Bob", "text": "cabin only", "tag": "user"}])
        sepian_web_accounts.save_chat(
            "h-lake", [{"role": "user", "content": "lake only"}],
            [{"id": 1, "sender": "Alice", "text": "lake only", "tag": "user"}])
        cabin = sepian_web_accounts.load_chat("h-cabin")
        lake = sepian_web_accounts.load_chat("h-lake")
        self.assertEqual(cabin["messages"][0]["content"], "cabin only")
        self.assertEqual(lake["messages"][0]["content"], "lake only")
        path = (self.tmp / "house_chats" / "cabin" / "chat.json")
        self.assertTrue(path.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertFalse((self.tmp / "accounts" / "cabin" / "chat.json").exists())
        # A house named h-cabin is stored as u-h-cabin, apart from h-cabin.
        sepian_web_accounts.register("H Cabin", "password123")
        sepian_web_accounts.save_chat(
            "u-h-cabin", [{"role": "user", "content": "personal"}], [])
        self.assertEqual(
            sepian_web_accounts.load_chat("u-h-cabin")["messages"][0]["content"],
            "personal")
        self.assertEqual(
            sepian_web_accounts.load_chat("h-cabin")["messages"][0]["content"],
            "cabin only")
        # Removing a house conversation leaves other chats alone.
        self.assertTrue(sepian_web_accounts.delete_chat("h-cabin"))
        self.assertIsNone(sepian_web_accounts.load_chat("h-cabin"))
        self.assertIsNotNone(sepian_web_accounts.load_chat("h-lake"))
        self.assertIsNotNone(sepian_web_accounts.load_chat("u-h-cabin"))
        self.assertFalse(sepian_web_accounts.delete_chat("main"))

    def test_player_saves_and_loads_a_house_chat(self):
        calls = []

        class _Core:
            def _save_chat_history(self):
                calls.append("saved")
                self._write_chat_history_file(list(self.messages))

            def _write_chat_history_file(self, messages):
                calls.append("local-file")

        class _Bridge(self.web_app.WebBridge, _Core):
            pass

        bridge = _Bridge()
        bridge._web_init(None)
        key, state = bridge._chat_state("h-cabin")
        state["messages"] = [{"role": "user", "content": "cabin memory"}]
        state["transcript"] = [{"id": 1, "sender": "Bob",
                                "text": "cabin memory", "tag": "user"}]
        bridge._turn_chat = "h-cabin"
        bridge._save_chat_history()
        self.assertIn("saved", calls)
        self.assertNotIn("local-file", calls)
        saved = sepian_web_accounts.load_chat("h-cabin")
        self.assertEqual(saved["messages"][0]["content"], "cabin memory")
        self.assertEqual(saved["transcript"][0]["sender"], "Bob")

        # A fresh memory loads the house's saved chat, not another house's.
        bridge2 = _Bridge()
        bridge2._web_init(None)
        key2, state2 = bridge2._chat_state("h-cabin")
        self.assertEqual(key2, "h-cabin")
        self.assertEqual(state2["messages"][0]["content"], "cabin memory")
        _key, empty = bridge2._chat_state("h-lake")
        self.assertEqual(empty["messages"], [])

        sepian_web_accounts.save_chat(
            "h-lake", [{"role": "user", "content": "lake memory"}], [])
        bridge2.forget_chat("h-cabin")
        self.assertIsNone(sepian_web_accounts.load_chat("h-cabin"))
        self.assertNotIn("h-cabin", bridge2._chats)
        self.assertIsNotNone(sepian_web_accounts.load_chat("h-lake"))

    def test_home_account_chat_stays_private_from_local_chat(self):
        file_calls = []

        class _Core:
            def _save_chat_history(self):
                self._write_chat_history_file(list(self.messages))

            def _write_chat_history_file(self, messages):
                file_calls.append([str((m or {}).get("content") or "")
                                   for m in messages])

        class _Bridge(self.web_app.WebBridge, _Core):
            pass

        bridge = _Bridge()
        bridge._web_init(None)

        # The computer's own conversation lives in the local main chat.
        _key, local = bridge._chat_state(self.web.DEFAULT_CHAT)
        local["messages"] = [{"role": "user",
                              "content": "local secret note"}]
        local["transcript"] = [{"id": 1, "sender": "Dave",
                                "text": "local secret note",
                                "tag": "user"}]
        bridge._turn_chat = self.web.DEFAULT_CHAT
        bridge._save_chat_history()
        self.assertEqual(file_calls, [["local secret note"]])

        # An account assigned to Home gets its own saved Home chat.
        chat_id = self.web._connection_chat(self.request_for("eve"))
        self.assertEqual(chat_id, "h-home")
        self.assertNotEqual(chat_id, self.web.DEFAULT_CHAT)
        _hkey, home = bridge._chat_state(chat_id)
        self.assertEqual(home["messages"], [])
        self.assertEqual(home["transcript"], [])
        home["messages"] = [{"role": "user",
                             "content": "home account hello"}]
        home["transcript"] = [{"id": 1, "sender": "Eve",
                               "text": "home account hello",
                               "tag": "user"}]
        bridge._turn_chat = chat_id
        bridge._save_chat_history()

        # Saving the Home account chat leaves the local file untouched.
        self.assertEqual(file_calls, [["local secret note"]])
        home_path = self.tmp / "house_chats" / "home" / "chat.json"
        self.assertTrue(home_path.is_file())
        text = home_path.read_text(encoding="utf-8")
        self.assertIn("home account hello", text)
        self.assertNotIn("local secret note", text)
        self.assertEqual(stat.S_IMODE(os.stat(home_path).st_mode), 0o600)
        self.assertFalse(
            (self.tmp / "accounts" / "eve" / "chat.json").exists())

        # Each chat shows only its own transcript.
        _lkey, local_now = bridge._chat_state(self.web.DEFAULT_CHAT)
        _hkey2, home_now = bridge._chat_state(chat_id)
        self.assertEqual([i["text"] for i in local_now["transcript"]],
                         ["local secret note"])
        self.assertEqual([i["text"] for i in home_now["transcript"]],
                         ["home account hello"])
        self.assertEqual(local_now["messages"][0]["content"],
                         "local secret note")
        self.assertEqual(home_now["messages"][0]["content"],
                         "home account hello")

        # A new server start loads the Home account chat from its own file;
        # the local main chat does not load the Home account chat.
        fresh = _Bridge()
        fresh._web_init(None)
        _fkey, fstate = fresh._chat_state(chat_id)
        self.assertEqual(fstate["messages"][0]["content"],
                         "home account hello")
        _flkey, flocal = fresh._chat_state(self.web.DEFAULT_CHAT)
        self.assertEqual(flocal["messages"], [])


class WebEnforcementTest(unittest.IsolatedAsyncioTestCase):
    """Drive the real sepian_web routes with fake plugins and files."""

    async def asyncSetUp(self):
        import sepian_web
        self.web = sepian_web
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self._orig = (
            sepian_web_accounts.ACCOUNTS_DIR,
            sepian_web_accounts.INDEX_FILE,
            sepian_lights.CONFIG_DIR,
            sepian_lights.HOUSES_FILE,
            sepian_lights.POLL_WAIT_SECONDS,
            sepian_web._password,
            sepian_web.UNLOCK_FILE,
            sepian_web.sepian_phone.PhoneBridge,
        )
        sepian_web_accounts.ACCOUNTS_DIR = self.tmp / "accounts"
        sepian_web_accounts.INDEX_FILE = (
            sepian_web_accounts.ACCOUNTS_DIR / "accounts.json")
        sepian_lights.CONFIG_DIR = self.tmp / "mount"
        sepian_lights.HOUSES_FILE = (
            sepian_lights.CONFIG_DIR / "lights_houses.json")
        sepian_lights.POLL_WAIT_SECONDS = 0.05
        sepian_web._password = lambda: "owner-password-test"
        sepian_web.UNLOCK_FILE = self.tmp / "mount" / "web_unlocks.json"
        with sepian_web.UNLOCKS_LOCK:
            sepian_web.UNLOCKS.clear()
            sepian_web.UNLOCKS_LOADED[0] = False

        class FakePhone:
            def __init__(self, app=None):
                self.app = app

        sepian_web.sepian_phone.PhoneBridge = FakePhone
        sepian_web_accounts._sessions.clear()
        self.unlock_token = ""
        self.client = None
        self.app = types.SimpleNamespace(plugin_manager=FakeManager())
        self.server = sepian_web.build_app(
            self.app, sepian_web.EventHub(), "owner-token-test", False)

    async def asyncTearDown(self):
        if self.client is not None:
            try:
                await self.client.close()
            except Exception:
                pass
        if self.unlock_token:
            with self.web.UNLOCKS_LOCK:
                self.web.UNLOCKS.pop(self.unlock_token, None)
        with self.web.UNLOCKS_LOCK:
            self.web.UNLOCKS.clear()
            self.web.UNLOCKS_LOADED[0] = False
        (sepian_web_accounts.ACCOUNTS_DIR,
         sepian_web_accounts.INDEX_FILE,
         sepian_lights.CONFIG_DIR,
         sepian_lights.HOUSES_FILE,
         sepian_lights.POLL_WAIT_SECONDS,
         self.web._password,
         self.web.UNLOCK_FILE,
         self.web.sepian_phone.PhoneBridge) = self._orig
        sepian_web_accounts._sessions.clear()

    async def test_account_house_is_enforced_by_http_routes(self):
        self.client = TestClient(TestServer(self.server))
        await self.client.start_server()
        remote = {"CF-Connecting-IP": "203.0.113.9"}

        async def req(method, path, cookies=None, body=None, headers=None):
            h = dict(remote)
            if headers:
                h.update(headers)
            r = await self.client.request(method, path, json=body,
                                         headers=h, cookies=cookies)
            try:
                data = await r.json()
            except Exception:
                data = await r.text()
            return r.status, data

        sepian_web_accounts.register("Alice", "password123")
        sepian_web_accounts.register("Bob", "password123")
        tok_a = sepian_web_accounts.session_open("Alice", "alice")
        tok_b = sepian_web_accounts.session_open("Bob", "bob")
        cabin = sepian_lights.create_house("Cabin")
        sepian_lights.create_house("Lake")
        sepian_lights.set_devices("cabin", [
            {"name": "Cabin lamp", "ip": "192.168.2.10",
             "module": "ESP22_SHRGBC_01"}])
        sepian_lights.set_devices("lake", [
            {"name": "Lake lamp", "ip": "192.168.3.10",
             "module": "ESP22_SHRGBC_01"}])
        sepian_web_accounts.set_account_house("bob", "cabin")
        lights = self.app.lights
        # The Lake helper is online; the Cabin helper is not. If the server
        # used a client-supplied house, Bob's action would hit Lake instead.
        lights._state("lake")["last_seen"] = time.time()

        st, data = await req("GET", "/api/lights/state")
        self.assertEqual(st, 401)
        self.assertTrue(data.get("needs_account"))

        st, data = await req("GET", "/api/lights/state",
                             {"sepian_user": tok_a})
        self.assertEqual(st, 200)
        self.assertIsNone(data["house"])
        st, data = await req("POST", "/api/lights/action",
                             {"sepian_user": tok_a},
                             {"name": "rainbow_lights_on", "house": "cabin"})
        self.assertEqual(st, 403)
        self.assertIn("No house", data.get("error", ""))

        bob = {"sepian_user": tok_b}
        st, data = await req("GET", "/api/lights/state", bob)
        self.assertEqual(st, 200)
        self.assertEqual(data["house"]["id"], "cabin")
        self.assertFalse(data["house"]["online"])
        self.assertNotIn("token", data["house"])
        self.assertNotIn("lake", str(data).lower())

        st, data = await req("POST", "/api/lights/action", bob,
                             {"name": "rainbow_lights_on",
                              "house": "lake"})
        self.assertEqual(st, 200)
        self.assertEqual(data["house"]["id"], "cabin")
        self.assertFalse(data["result"]["ok"])
        self.assertIn("Cabin", data["result"]["message"])
        self.assertEqual(lights._remote_plugins, {})
        self.assertEqual(lights._take("lake"), [])
        self.assertEqual(lights._take("cabin"), [])

        st, data = await req("POST", "/api/lights/action", bob,
                             {"name": "beat_lights_on"})
        self.assertEqual(st, 200)
        self.assertFalse(data["result"]["ok"])
        self.assertIn("Home house only", data["result"]["message"])
        st, data = await req("POST", "/api/lights/action", bob,
                             {"name": "desktop_mode_on"})
        self.assertEqual(st, 400)

        # The old action route and the owner routes still need the password.
        st, data = await req("POST", "/api/action", bob,
                             {"name": "lights_all_off"})
        self.assertEqual(st, 401)
        self.assertTrue(data.get("needs_password"))
        for method, path, body in (
            ("GET", "/api/lights/houses", None),
            ("POST", "/api/accounts/house",
             {"key": "alice", "house": "cabin"}),
            ("GET", "/api/lights/helper/script", None),
        ):
            st, data = await req(method, path, bob, body)
            self.assertEqual(st, 401, path)
            self.assertTrue(data.get("needs_password"), path)

        # Helper token auth, then the Cabin helper is online with one bulb.
        st, data = await req("POST", "/api/lights/helper/poll", None,
                             {"house": "cabin", "token": "wrong"})
        self.assertEqual(st, 403)
        st, data = await req("POST", "/api/lights/helper/poll", None, {
            "house": "cabin", "token": cabin["token"],
            "devices": [{"name": "Cabin lamp", "ip": "192.168.2.10",
                         "module": "ESP22_SHRGBC_01"}],
        })
        self.assertEqual(st, 200)
        self.assertTrue(data.get("ok"))
        self.assertIsInstance(data.get("commands"), list)
        st, data = await req("GET", "/api/lights/state", bob)
        self.assertEqual(st, 200)
        self.assertTrue(data["house"]["online"])
        self.assertEqual(data["house"]["bulbs_count"], 1)

        st, data = await req("POST", "/api/lights/action", bob,
                             {"name": "rainbow_lights_on",
                              "house": "lake"})
        self.assertEqual(st, 200)
        self.assertEqual(data["house"]["id"], "cabin")
        self.assertTrue(data["result"]["ok"], data)
        self.assertIn(("cabin", "WizRainbowPlugin"),
                      lights._remote_plugins)
        self.assertNotIn(("lake", "WizRainbowPlugin"),
                         lights._remote_plugins)
        cmds = lights._take("cabin")
        self.assertTrue(cmds and cmds[0]["type"] == "send")
        self.assertEqual(cmds[0]["packets"][0]["ip"], "192.168.2.10")
        st, data = await req("POST", "/api/lights/action", bob,
                             {"name": "lights_all_off"})
        self.assertEqual(st, 200)
        self.assertEqual(data["result"]["stopped"], ["Rainbow lights"])
        self.assertEqual(lights._remote_plugins, {})

        # Owner password opens the houses page; Bob + password may manage it.
        self.unlock_token = self.web._unlock_session()
        owner = {"sepian_user": tok_b, "sepian_unlock": self.unlock_token}
        st, data = await req("GET", "/api/lights/houses", owner)
        self.assertEqual(st, 200)
        self.assertEqual([h["id"] for h in data["houses"]],
                         ["home", "cabin", "lake"])
        self.assertEqual(data["houses"][1]["token"], cabin["token"])
        self.assertEqual({a["name"] for a in data["accounts"]},
                         {"Alice", "Bob"})

        st, data = await req("POST", "/api/lights/houses", owner,
                             {"action": "create", "name": "Shed"})
        self.assertEqual(st, 200)
        shed = data["house"]
        self.assertEqual(shed["id"], "shed")
        st, data = await req("POST", "/api/lights/houses", owner,
                             {"action": "rotate", "id": "shed"})
        self.assertEqual(st, 200)
        self.assertNotEqual(data["house"]["token"], shed["token"])
        st, data = await req("POST", "/api/accounts/house", owner,
                             {"key": "alice", "house": "shed"})
        self.assertEqual(st, 200)
        self.assertEqual(data["account"]["house"], "shed")
        sepian_web_accounts.save_chat(
            "h-shed", [{"role": "user", "content": "shed chat"}], [])
        self.assertIsNotNone(sepian_web_accounts.load_chat("h-shed"))
        st, data = await req("POST", "/api/lights/houses", owner,
                             {"action": "delete", "id": "shed"})
        self.assertEqual(st, 200)
        self.assertEqual(data["cleared_accounts"], 1)
        self.assertEqual(
            sepian_web_accounts.get_account("alice")["house"], "")
        self.assertIsNone(sepian_web_accounts.load_chat("h-shed"))
        st, data = await req("POST", "/api/lights/houses", owner,
                             {"action": "delete", "id": "home"})
        self.assertEqual(st, 400)
        st, text = await req("GET", "/api/lights/helper/script", owner)
        self.assertEqual(st, 200)
        self.assertIn("def run_helper", str(text))

        # The computer running Sepian keeps the local Home house.
        r = await self.client.get(
            "/api/lights/state",
            cookies={"sepian_unlock": self.unlock_token})
        data = await r.json()
        self.assertEqual(r.status, 200)
        self.assertTrue(data["owner"])
        self.assertEqual(data["house"]["id"], "home")

    async def test_account_creates_own_house_after_signup(self):
        self.client = TestClient(TestServer(self.server))
        await self.client.start_server()
        remote = {"CF-Connecting-IP": "203.0.113.20"}

        async def req(method, path, cookies=None, body=None, headers=None):
            h = dict(remote)
            if headers:
                h.update(headers)
            r = await self.client.request(method, path, json=body,
                                         headers=h, cookies=cookies)
            try:
                data = await r.json()
            except Exception:
                data = await r.text()
            return r.status, data

        # No account: the create route refuses, and no house is made.
        st, data = await req("POST", "/api/lights/house",
                             body={"name": "Pine"})
        self.assertEqual(st, 401)
        self.assertTrue(data.get("needs_account") or
                        "Sign in" in data.get("error", ""))
        st, data = await req("GET", "/api/lights/house/setup")
        self.assertEqual(st, 401)
        self.assertEqual(sepian_lights.list_houses()[1:], [])

        # A sign-up on the server-rendered page first offers the house step.
        r = await self.client.post(
            "/account",
            data={"action": "create", "user": "Newbie",
                  "password": "password123", "next": "/"},
            headers=remote, allow_redirects=False)
        self.assertEqual(r.status, 303)
        self.assertEqual(r.headers.get("Location"), "/account?next=/")
        self.assertIn("sepian_user=", r.headers.get("Set-Cookie", ""))
        token = sepian_web_accounts.session_open("Newbie", "newbie")
        user = {"sepian_user": token}
        r = await self.client.get(
            "/account", headers=dict(remote, Accept="text/html"),
            cookies=user)
        page = await r.text()
        self.assertEqual(r.status, 200)
        self.assertIn("Create house", page)
        self.assertIn("Your account has no lights house yet", page)

        # A signed-in account with no house can create one for itself.
        st, data = await req("POST", "/api/lights/house", user,
                             {"name": "Pine"})
        self.assertEqual(st, 200, data)
        self.assertEqual(data["house"]["id"], "pine")
        self.assertEqual(data["chat"], "h-pine")
        self.assertEqual(
            sepian_web_accounts.get_account("newbie")["house"], "pine")

        st, data = await req("GET", "/api/lights/state", user)
        self.assertEqual(st, 200)
        self.assertEqual(data["house"]["id"], "pine")
        self.assertFalse(data["can_create_house"])
        self.assertNotIn("token", data["house"])

        # The account gets its own helper token and script, but not a second
        # house. Another account gets neither setup info nor a second house.
        st, data = await req("GET", "/api/lights/house/setup", user)
        self.assertEqual(st, 200)
        self.assertEqual(data["house"]["id"], "pine")
        self.assertEqual(data["house"]["token"],
                         sepian_lights.get_house("pine")["token"])
        st, text = await req("GET", "/api/lights/house/helper.py", user)
        self.assertEqual(st, 200)
        self.assertIn("def run_helper", str(text))
        st, data = await req("POST", "/api/lights/house", user,
                             {"name": "Second"})
        self.assertEqual(st, 400)
        self.assertIn("already has a house", data.get("error", ""))
        self.assertEqual(
            [h["id"] for h in sepian_lights.list_houses()],
            ["home", "pine"])

        sepian_web_accounts.register("Other", "password123")
        other_tok = sepian_web_accounts.session_open("Other", "other")
        other = {"sepian_user": other_tok}
        st, data = await req("GET", "/api/lights/state", other)
        self.assertEqual(st, 200)
        self.assertIsNone(data["house"])
        self.assertTrue(data["can_create_house"])
        st, data = await req("GET", "/api/lights/house/setup", other)
        self.assertEqual(st, 403)
        st, data = await req("GET", "/api/lights/house/helper.py", other)
        self.assertEqual(st, 403)
        st, data = await req("POST", "/api/lights/action", other,
                             {"name": "rainbow_lights_on",
                              "house": "pine"})
        self.assertEqual(st, 403)

        # Creating the house from the account page saves it and shows setup.
        sepian_web_accounts.register("FormUser", "password123")
        form_tok = sepian_web_accounts.session_open("FormUser", "formuser")
        form_user = {"sepian_user": form_tok}
        r = await self.client.post(
            "/account",
            data={"action": "create_house", "house_name": "Garden",
                  "next": "/"},
            headers=remote, cookies=form_user, allow_redirects=False)
        self.assertEqual(r.status, 303)
        self.assertEqual(r.headers.get("Location"), "/account?next=/")
        self.assertEqual(
            sepian_web_accounts.get_account("formuser")["house"], "garden")
        r = await self.client.get(
            "/account?next=%2F", headers=dict(remote, Accept="text/html"),
            cookies=form_user)
        page = await r.text()
        self.assertEqual(r.status, 200)
        self.assertIn("Garden", page)
        self.assertNotIn("Create house", page)
        self.assertIn("wiz_helper.py", page)


class HelperScriptTest(unittest.TestCase):
    def test_helper_helpers(self):
        self.assertEqual(wiz_helper.valid_lan_ip("192.168.1.50"),
                         "192.168.1.50")
        self.assertEqual(wiz_helper.valid_lan_ip("8.8.8.8"), "")
        self.assertEqual(wiz_helper.valid_lan_ip("fe80::1"), "")
        self.assertEqual(wiz_helper.device_type("ESP22_SHRGBC_01"), "light")
        self.assertEqual(wiz_helper.default_name(
            "192.168.1.50", "ESP22_SHRGBC_01", "6c299054041a"),
            "WiZ light 041a")
        self.assertEqual(wiz_helper.default_name("192.168.1.50"), "WiZ light 50")


if __name__ == "__main__":
    unittest.main(verbosity=2)
