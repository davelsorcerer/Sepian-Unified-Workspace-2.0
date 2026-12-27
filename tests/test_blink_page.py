"""Checks for the Blink Cameras page, its routes and its token handling."""

import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

import sepian_web

TOKEN = "blink-test-token"

STATE = {
    "ok": True,
    "connected": True,
    "needs_code": False,
    "cameras": [{
        "name": "Front Door",
        "type": "camera",
        "armed": True,
        "online": True,
        "motion": False,
        "battery": "Good",
        "temperature_c": 19.5,
        "wifi": 3,
        "sync_module": "Home",
        "last_motion": 1700000000,
        "image": "front-door.jpg",
    }],
    "setup": {"has_username": True, "has_password": True, "has_token": True,
              "blinkpy": True, "blinkpy_error": ""},
    "error": "",
    "updated_at": 1700000000,
}


class StubBlinkPlugin:
    """The route layer only needs the plugin's web_* surface."""

    def __init__(self):
        self.image_path = Path(__file__).resolve().parent.parent / "web" / "icons" / "icon-192.png"
        self.calls = []
        self.live_url_value = ""

    def web_state(self):
        return dict(STATE)

    def web_refresh(self):
        self.calls.append(("refresh",))
        return dict(STATE)

    def web_connect(self, email="", password="", code=""):
        self.calls.append(("connect", email, code))
        state = dict(STATE)
        state["needs_code"] = not code
        return state

    def web_disconnect(self):
        self.calls.append(("disconnect",))
        return {"ok": True, "connected": False}

    def web_arm(self, armed, camera=""):
        self.calls.append(("arm", bool(armed), camera))
        state = dict(STATE)
        state["armed_targets"] = [camera or "Home"]
        return state

    def web_snapshot(self, camera=""):
        self.calls.append(("snapshot", camera))
        return {"ok": True, "camera": camera, "path": "/tmp/front-door.jpg"}

    def web_clip(self, camera=""):
        self.calls.append(("clip", camera))
        return {"ok": True, "camera": camera, "path": "/tmp/front-door.mp4"}

    def web_image(self, camera="", force=False):
        self.calls.append(("image", camera, force))
        return self.image_path if camera else None

    def web_live_start(self, camera=""):
        self.calls.append(("live_start", camera))
        self.live_url_value = "tcp://127.0.0.1:9999"
        return {"ok": True, "active": True, "camera": camera}

    def web_live_stop(self):
        self.calls.append(("live_stop",))
        self.live_url_value = ""
        return {"ok": True, "active": False, "camera": ""}

    def live_url(self):
        return self.live_url_value


class FakeManager:
    def __init__(self, plugin):
        self.plugin = plugin

    def get_plugin(self, name):
        return self.plugin if name == "BlinkCamPlugin" else None


class FakeApp:
    """plugin=False means the Blink plugin is not loaded at all."""

    def __init__(self, plugin=None):
        self.plugin_manager = FakeManager(
            None if plugin is False else (plugin or StubBlinkPlugin()))


class BlinkPageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.plugin = StubBlinkPlugin()
        server = sepian_web.build_app(
            FakeApp(self.plugin), sepian_web.EventHub(), TOKEN, False)
        self.client = TestClient(TestServer(server))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def login(self):
        response = await self.client.get(f"/blink?t={TOKEN}")
        self.assertEqual(response.status, 200)
        await response.release()

    async def test_page_requires_the_sepian_token(self):
        response = await self.client.get("/blink")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_page_is_served_with_its_assets(self):
        response = await self.client.get(f"/blink?t={TOKEN}")
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("<title>Blink Cameras</title>", text)
        self.assertIn("/static/blink.js?v=5", text)
        self.assertIn("/static/blink.css?v=2", text)
        self.assertIn('id="connect-form"', text)
        self.assertIn('id="cameras"', text)
        self.assertIn("launchbar.js", text)
        self.assertIn("sepian_token", response.cookies)
        self.assertEqual(response.headers["Cache-Control"], "no-cache")

    async def test_assets_are_served(self):
        for path in ("/static/blink.js?v=5", "/static/blink.css?v=2",
                     "/static/blink-mark.svg"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 200, path)
            await response.release()

    async def test_state_needs_the_cookie(self):
        response = await self.client.get("/api/blink/state")
        self.assertEqual(response.status, 401)

        await self.login()
        response = await self.client.get("/api/blink/state")
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["connected"])
        self.assertEqual(data["cameras"][0]["name"], "Front Door")

    async def test_live_routes_start_and_stop_the_session(self):
        await self.login()
        response = await self.client.get("/api/blink/live")
        self.assertEqual(response.status, 409)
        await response.release()

        response = await self.client.post("/api/blink/live/start",
                                          json={"camera": "Front Door"})
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["active"], data)

        response = await self.client.post("/api/blink/live/stop", json={})
        data = await response.json()
        self.assertFalse(data["active"], data)
        self.assertIn(("live_start", "Front Door"), self.plugin.calls)
        self.assertIn(("live_stop",), self.plugin.calls)

    async def test_actions_reach_the_plugin(self):
        await self.login()
        response = await self.client.post("/api/blink/arm",
                                          json={"armed": True, "camera": "Front Door"})
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["armed_targets"], ["Front Door"])

        response = await self.client.post("/api/blink/snapshot",
                                          json={"camera": "Front Door"})
        self.assertTrue((await response.json())["ok"])

        response = await self.client.post("/api/blink/clip", json={})
        self.assertTrue((await response.json())["ok"])

        response = await self.client.post("/api/blink/refresh", json={})
        self.assertEqual(response.status, 200)

        response = await self.client.post("/api/blink/connect",
                                          json={"email": "a@b.c", "password": "x"})
        self.assertTrue((await response.json())["needs_code"])

        actions = [call[0] for call in self.plugin.calls]
        for expected in ("arm", "snapshot", "clip", "refresh", "connect"):
            self.assertIn(expected, actions)

    async def test_image_route_serves_the_picture(self):
        await self.login()
        response = await self.client.get("/api/blink/image?camera=Front%20Door")
        self.assertEqual(response.status, 200)
        self.assertTrue((await response.read()))
        self.assertEqual(response.headers["Cache-Control"], "no-cache")

        missing = await self.client.get("/api/blink/image")
        self.assertEqual(missing.status, 404)

    async def test_missing_plugin_is_reported(self):
        server = sepian_web.build_app(
            FakeApp(False), sepian_web.EventHub(), TOKEN, True)
        client = TestClient(TestServer(server))
        await client.start_server()
        try:
            response = await client.get("/api/blink/state")
            self.assertEqual(response.status, 503)
            data = await response.json()
            self.assertIn("not loaded", data["error"])
        finally:
            await client.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
