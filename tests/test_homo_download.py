"""Checks for HoMo Browser's authenticated public-file download endpoint."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import sepian_web
import sepian_web_browser


class FakeApp:
    """The download route does not touch assistant state."""


async def _allow_public(raw):
    """The test upstream is local; production uses the real SSRF check."""
    return raw


class HomoDownloadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        upstream = web.Application()

        async def asset(request):
            return web.Response(
                body=b"download payload\n",
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Disposition": 'attachment; filename="sample.bin"',
                },
            )

        async def redirect(request):
            raise web.HTTPFound("/asset")

        upstream.router.add_get("/asset", asset)
        upstream.router.add_get("/redirect", redirect)
        self.upstream = TestClient(TestServer(upstream))
        await self.upstream.start_server()

        self.public_patch = patch.object(
            sepian_web_browser, "ensure_public", new=_allow_public)
        self.public_patch.start()
        self.old_file_root = sepian_web.FILE_ROOT
        self.file_temp = tempfile.TemporaryDirectory()
        self.file_root = Path(self.file_temp.name).resolve()
        sepian_web.FILE_ROOT = self.file_root

        server = sepian_web.build_app(
            FakeApp(), sepian_web.EventHub(), "download-test-token", False)
        self.client = TestClient(TestServer(server))
        await self.client.start_server()
        self.headers = {
            "X-Sepian-Token": "download-test-token",
            "X-Sepian-Browse": "1",
        }

    async def asyncTearDown(self):
        await self.client.close()
        await self.upstream.close()
        self.public_patch.stop()
        sepian_web.FILE_ROOT = self.old_file_root
        self.file_temp.cleanup()

    async def test_download_requires_the_sepian_token(self):
        response = await self.client.get(
            "/api/webbrowse/download",
            params={"url": str(self.upstream.make_url("/asset"))},
            headers={"X-Sepian-Browse": "1"},
        )
        self.assertEqual(response.status, 401)

    async def test_download_requires_the_browser_header(self):
        response = await self.client.get(
            "/api/webbrowse/download",
            params={"url": str(self.upstream.make_url("/asset"))},
            headers={"X-Sepian-Token": "download-test-token"},
        )
        self.assertEqual(response.status, 403)

    async def test_streams_the_file_and_uses_a_safe_filename(self):
        response = await self.client.get(
            "/api/webbrowse/download",
            params={"url": str(self.upstream.make_url("/asset"))},
            headers=self.headers,
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), b"download payload\n")
        disposition = response.headers["Content-Disposition"]
        self.assertIn("attachment", disposition)
        self.assertIn("sample.bin", disposition)
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertNotIn("X-HoMo-Saved-Path", response.headers)

    async def test_save_writes_the_file_into_file_roller(self):
        response = await self.client.get(
            "/api/webbrowse/download",
            params={"url": str(self.upstream.make_url("/asset")),
                    "save": "1"},
            headers=self.headers,
        )
        self.assertEqual(response.status, 200)
        body = await response.read()
        self.assertEqual(body, b"download payload\n")

        folder = (self.file_root / "Downloads" / "HoMo Browser").resolve()
        saved = Path(unquote(response.headers["X-HoMo-Saved-Path"]))
        self.assertEqual(saved.parent, folder)
        self.assertEqual(saved.name, "sample.bin")
        self.assertEqual(saved.read_bytes(), body)
        self.assertEqual(
            Path(unquote(response.headers["X-HoMo-Saved-Folder"])), folder)
        self.assertEqual(
            unquote(response.headers["X-HoMo-Saved-Name"]), "sample.bin")

        again = await self.client.get(
            "/api/webbrowse/download",
            params={"url": str(self.upstream.make_url("/asset")),
                    "save": "1"},
            headers=self.headers,
        )
        await again.read()
        second = Path(unquote(again.headers["X-HoMo-Saved-Path"]))
        self.assertNotEqual(second, saved)
        self.assertEqual(second.name, "sample (2).bin")

    async def test_follows_redirects_after_checking_the_next_target(self):
        response = await self.client.get(
            "/api/webbrowse/download",
            params={"url": str(self.upstream.make_url("/redirect"))},
            headers=self.headers,
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(await response.read(), b"download payload\n")

    async def test_non_page_browse_errors_use_a_proxy_safe_status(self):
        async def non_page(session, raw):
            raise sepian_web_browser.BrowseError(
                "That address is not a web page; open it in a tab.")

        with patch.object(sepian_web, "fetch_page", new=non_page):
            response = await self.client.get(
                "/api/webbrowse",
                params={"url": "https://example.com/file.bin"},
                headers=self.headers,
            )
        self.assertEqual(response.status, 415)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertIn("not a web page", data["error"])


if __name__ == "__main__":
    unittest.main()
