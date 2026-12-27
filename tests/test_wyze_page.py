"""Checks for the Wyze Cameras page and its routes."""

import unittest

from aiohttp.test_utils import TestClient, TestServer

import sepian_web

TOKEN = "wyze-test-token"

STATE = {
    "ok": True,
    "connected": True,
    "cameras": [{
        "name": "Porch",
        "mac": "AA11BB22CC33",
        "model": "WYZE_CAKP2JFUS",
        "logo": "",
        "online": True,
        "on": True,
        "firmware": "4.36.11.8391",
        "last_event": {"at": 1700000000, "kind": "Motion", "tags": ["Person"]},
    }],
    "setup": {"has_username": True, "has_password": True, "has_api_key": True,
              "has_token": True, "sdk": True, "sdk_error": ""},
    "error": "",
    "updated_at": 1700000000,
}


class StubWyzePlugin:
    def __init__(self):
        self.calls = []

    def web_state(self):
        return dict(STATE)

    def web_refresh(self):
        self.calls.append(("refresh",))
        return dict(STATE)

    def web_connect(self, email="", password="", key_id="", api_key="", totp_key=""):
        self.calls.append(("connect", email, key_id))
        state = dict(STATE)
        state["ok"] = bool(key_id and api_key)
        state["connected"] = state["ok"]
        if not state["ok"]:
            state["error"] = "Wyze needs an API key and key ID."
        return state

    def web_disconnect(self):
        self.calls.append(("disconnect",))
        return {"ok": True, "connected": False}

    def web_power(self, on, camera=""):
        self.calls.append(("power", bool(on), camera))
        state = dict(STATE)
        state["ok"] = True
        state["camera"] = camera
        return state

    def web_restart(self, camera=""):
        self.calls.append(("restart", camera))
        state = dict(STATE)
        state["ok"] = True
        state["camera"] = camera
        return state

    def live_source(self, camera=""):
        self.calls.append(("live", camera))
        return {"ok": False, "source": "",
                "error": "The Wyze bridge is not running."}


class FakeManager:
    def __init__(self, plugin):
        self.plugin = plugin

    def get_plugin(self, name):
        return self.plugin if name == "WyzeCamPlugin" else None


class FakeApp:
    """plugin=False means the Wyze plugin is not loaded at all."""

    def __init__(self, plugin=None):
        self.plugin_manager = FakeManager(
            None if plugin is False else (plugin or StubWyzePlugin()))


class WyzePageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.plugin = StubWyzePlugin()
        server = sepian_web.build_app(
            FakeApp(self.plugin), sepian_web.EventHub(), TOKEN, False)
        self.client = TestClient(TestServer(server))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def login(self):
        response = await self.client.get(f"/wyze?t={TOKEN}")
        self.assertEqual(response.status, 200)
        await response.release()

    async def test_live_without_the_bridge_explains_itself(self):
        await self.login()
        response = await self.client.get("/api/wyze/live?camera=Porch")
        self.assertEqual(response.status, 409)
        data = await response.json()
        self.assertIn("bridge", data["error"].lower())
        self.assertIn(("live", "Porch"), self.plugin.calls)

    async def test_page_requires_the_sepian_token(self):
        response = await self.client.get("/wyze")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_page_is_served_with_its_assets(self):
        response = await self.client.get(f"/wyze?t={TOKEN}")
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("<title>Wyze Cameras</title>", text)
        self.assertIn("/static/wyze.js?v=5", text)
        self.assertIn("/static/wyze.css?v=3", text)
        self.assertIn('id="wyze-api-key"', text)
        self.assertIn("launchbar.js", text)
        self.assertEqual(response.headers["Cache-Control"], "no-cache")

    async def test_assets_are_served(self):
        for path in ("/static/wyze.js?v=5", "/static/wyze.css?v=3",
                     "/static/wyze-mark.svg"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 200, path)
            await response.release()

    async def test_state_needs_the_cookie(self):
        response = await self.client.get("/api/wyze/state")
        self.assertEqual(response.status, 401)

        await self.login()
        response = await self.client.get("/api/wyze/state")
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["connected"])
        self.assertEqual(data["cameras"][0]["name"], "Porch")

    async def test_actions_reach_the_plugin(self):
        await self.login()
        response = await self.client.post("/api/wyze/power",
                                          json={"on": False, "camera": "Porch"})
        self.assertEqual(response.status, 200)
        self.assertTrue((await response.json())["ok"])

        response = await self.client.post("/api/wyze/restart",
                                          json={"camera": "Porch"})
        self.assertTrue((await response.json())["ok"])

        response = await self.client.post("/api/wyze/refresh", json={})
        self.assertEqual(response.status, 200)

        response = await self.client.post("/api/wyze/connect",
                                          json={"email": "a@b.c", "password": "x",
                                                "key_id": "k", "api_key": "a"})
        self.assertTrue((await response.json())["connected"])

        actions = [call[0] for call in self.plugin.calls]
        for expected in ("power", "restart", "refresh", "connect"):
            self.assertIn(expected, actions)

    async def test_missing_plugin_is_reported(self):
        server = sepian_web.build_app(
            FakeApp(False), sepian_web.EventHub(), TOKEN, True)
        client = TestClient(TestServer(server))
        await client.start_server()
        try:
            response = await client.get("/api/wyze/state")
            self.assertEqual(response.status, 503)
            self.assertIn("not loaded", (await response.json())["error"])
        finally:
            await client.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
