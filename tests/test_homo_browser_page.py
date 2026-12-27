"""Checks for the HoMo Browser page and its Sepian launch surface."""

import unittest

from aiohttp.test_utils import TestClient, TestServer

import sepian_web


class FakeApp:
    """The /homo route does not touch assistant state."""


class HomoBrowserPageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        server = sepian_web.build_app(
            FakeApp(), sepian_web.EventHub(), "homo-test-token", False)
        self.client = TestClient(TestServer(server))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_page_requires_the_sepian_token(self):
        response = await self.client.get("/homo")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_page_accepts_the_query_token_and_sets_the_cookie(self):
        response = await self.client.get("/homo?t=homo-test-token")
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("<title>HoMo Browser</title>", text)
        self.assertIn("/static/homo.js?v=7", text)
        self.assertIn("/static/homo.css?v=2", text)
        self.assertIn('data-menu="downloads"', text)
        self.assertIn('id="menu-download-count"', text)
        self.assertIn("sepian_token", response.cookies)
        self.assertEqual(response.headers["Cache-Control"], "no-cache")

        # The cookie is enough for the next navigation.
        again = await self.client.get("/homo")
        self.assertEqual(again.status, 200)

    async def test_page_rejects_a_bad_query_token(self):
        response = await self.client.get("/homo?t=wrong")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_homo_assets_are_served(self):
        for path in ("/static/homo.js?v=7", "/static/homo.css?v=2",
                     "/static/homo-mark.png"):
            response = await self.client.get(path)
            self.assertEqual(response.status, 200, path)
            await response.release()


if __name__ == "__main__":
    unittest.main()
