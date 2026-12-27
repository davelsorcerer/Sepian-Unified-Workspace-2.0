"""Checks for HoMo Vision's page, media previews and range streaming."""

import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

import sepian_web


class FakeApp:
    """The Vision routes do not touch assistant state."""


class HoMoVisionPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_root = sepian_web.FILE_ROOT
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.video = self.root / "clip.mp4"
        self.video.write_bytes(b"0123456789abcdef")
        self.audio = self.root / "song.mp3"
        self.audio.write_bytes(b"ID3" + b"\x00" * 32)
        self.image = self.root / "pixel.png"
        self.image.write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        self.text = self.root / "notes.txt"
        self.text.write_text("not media\n", encoding="utf-8")
        (self.root / "folder").mkdir()

        sepian_web.FILE_ROOT = self.root
        server = sepian_web.build_app(
            FakeApp(), sepian_web.EventHub(), "vision-test-token", False)
        self.client = TestClient(TestServer(server))
        await self.client.start_server()
        self.headers = {"X-Sepian-Token": "vision-test-token"}

    async def asyncTearDown(self):
        await self.client.close()
        sepian_web.FILE_ROOT = self.old_root
        self.temp.cleanup()

    async def test_page_requires_the_sepian_token(self):
        response = await self.client.get("/vision")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_page_and_assets_load_with_a_token(self):
        response = await self.client.get("/vision?t=vision-test-token")
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("<title>HoMo Vision</title>", text)
        self.assertIn("/static/vision.js?v=1", text)
        self.assertIn("/static/vision.css?v=1", text)
        self.assertIn("sepian_token", response.cookies)

        for path in ("/static/vision.js?v=1", "/static/vision.css?v=1",
                     "/static/vision-mark.svg"):
            asset = await self.client.get(path)
            self.assertEqual(asset.status, 200, path)
            await asset.release()

    async def test_media_preview_has_a_stream_url(self):
        response = await self.client.get(
            "/api/files/preview",
            params={"path": str(self.video)},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(data["kind"], "video")
        self.assertIn("/api/files/stream?", data["stream_url"])
        self.assertNotIn("text", data)

    async def test_stream_returns_the_whole_file_and_advertises_ranges(self):
        response = await self.client.get(
            "/api/files/stream",
            params={"path": str(self.video)},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Accept-Ranges"], "bytes")
        self.assertTrue(response.headers["Content-Type"].startswith("video/"))
        self.assertEqual(await response.read(), b"0123456789abcdef")

    async def test_stream_honours_a_byte_range(self):
        response = await self.client.get(
            "/api/files/stream",
            params={"path": str(self.video)},
            headers={**self.headers, "Range": "bytes=2-5"})
        self.assertEqual(response.status, 206)
        self.assertEqual(response.headers["Content-Range"], "bytes 2-5/16")
        self.assertEqual(response.headers["Content-Length"], "4")
        self.assertEqual(await response.read(), b"2345")

    async def test_stream_supports_suffix_ranges(self):
        response = await self.client.get(
            "/api/files/stream",
            params={"path": str(self.video)},
            headers={**self.headers, "Range": "bytes=-4"})
        self.assertEqual(response.status, 206)
        self.assertEqual(response.headers["Content-Range"], "bytes 12-15/16")
        self.assertEqual(await response.read(), b"cdef")

    async def test_stream_rejects_an_unsatisfiable_range(self):
        response = await self.client.get(
            "/api/files/stream",
            params={"path": str(self.video)},
            headers={**self.headers, "Range": "bytes=99-100"})
        self.assertEqual(response.status, 416)
        self.assertEqual(response.headers["Content-Range"], "bytes */16")

    async def test_stream_rejects_text_and_paths_outside_home(self):
        text = await self.client.get(
            "/api/files/stream",
            params={"path": str(self.text)},
            headers=self.headers)
        self.assertEqual(text.status, 400)
        self.assertIn("audio, video or images",
                      (await text.json())["error"])

        outside = self.root.parent / "outside-media.mp4"
        outside.write_bytes(b"outside")
        try:
            response = await self.client.get(
                "/api/files/stream",
                params={"path": str(outside)},
                headers=self.headers)
            self.assertEqual(response.status, 400)
            self.assertIn("home folder", (await response.json())["error"])
        finally:
            outside.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
