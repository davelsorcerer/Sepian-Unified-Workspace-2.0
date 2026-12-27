"""Checks for HoMo Coder's page and text-file write endpoint."""

import os
import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

import sepian_web


class FakeApp:
    """The Coder routes do not touch assistant state."""


class HoMoCoderPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_root = sepian_web.FILE_ROOT
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.file = self.root / "hello.py"
        self.file.write_text("print('hello')\n", encoding="utf-8")
        self.file.chmod(0o640)
        (self.root / "notes.txt").write_text("notes\n", encoding="utf-8")
        (self.root / "archive.zip").write_bytes(b"PK\x03\x04binary")
        (self.root / "pixel.png").write_bytes(
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        (self.root / "data.bin").write_bytes(
            b"\x00\x01Hello\x00binary")
        (self.root / "folder").mkdir()

        sepian_web.FILE_ROOT = self.root
        server = sepian_web.build_app(
            FakeApp(), sepian_web.EventHub(), "coder-test-token", False)
        self.client = TestClient(TestServer(server))
        await self.client.start_server()
        self.headers = {"X-Sepian-Token": "coder-test-token"}

    async def asyncTearDown(self):
        await self.client.close()
        sepian_web.FILE_ROOT = self.old_root
        self.temp.cleanup()

    async def test_page_requires_the_sepian_token(self):
        response = await self.client.get("/coder")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_page_and_assets_load_with_a_token(self):
        response = await self.client.get("/coder?t=coder-test-token")
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("<title>HoMo Coder</title>", text)
        self.assertIn("/static/coder.js?v=3", text)
        self.assertIn("/static/coder.css?v=2", text)
        self.assertIn("sepian_token", response.cookies)

        for path in ("/static/coder.js?v=3", "/static/coder.css?v=2",
                     "/static/coder-mark.svg"):
            asset = await self.client.get(path)
            self.assertEqual(asset.status, 200, path)
            await asset.release()

    async def test_file_preview_is_editable_text(self):
        response = await self.client.get(
            "/api/files/preview",
            params={"path": str(self.file)},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(data["kind"], "text")
        self.assertEqual(data["text"], "print('hello')\n")
        self.assertFalse(data["truncated"])

    async def test_image_preview_is_read_only_and_has_a_raw_url(self):
        response = await self.client.get(
            "/api/files/preview",
            params={"path": str(self.root / "pixel.png")},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(data["kind"], "image")
        self.assertIn("/api/files/raw?", data["url"])
        self.assertNotIn("preview_truncated", data)
        self.assertNotIn("text", data)

    async def test_binary_preview_is_a_bounded_hex_dump(self):
        response = await self.client.get(
            "/api/files/preview",
            params={"path": str(self.root / "data.bin")},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertIn(data["kind"], {"file", "binary"})
        self.assertIn("00000000", data["hex"])
        self.assertIn("Hello", data["hex"])
        self.assertFalse(data["preview_truncated"])
        self.assertNotIn("text", data)

    async def test_write_saves_the_file_and_preserves_its_mode(self):
        response = await self.client.post(
            "/api/files/write",
            json={"path": str(self.file), "text": "print('changed')\n"},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(self.file.read_text(encoding="utf-8"),
                         "print('changed')\n")
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o640)

    async def test_write_rejects_paths_outside_the_home_root(self):
        outside = self.root.parent / "outside.txt"
        outside.write_text("outside\n", encoding="utf-8")
        try:
            response = await self.client.post(
                "/api/files/write",
                json={"path": str(outside), "text": "changed\n"},
                headers=self.headers)
            self.assertEqual(response.status, 400)
            self.assertIn("home folder", (await response.json())["error"])
            self.assertEqual(outside.read_text(encoding="utf-8"), "outside\n")
        finally:
            outside.unlink(missing_ok=True)

    async def test_write_rejects_binary_files(self):
        archive = self.root / "archive.zip"
        response = await self.client.post(
            "/api/files/write",
            json={"path": str(archive), "text": "not a zip\n"},
            headers=self.headers)
        self.assertEqual(response.status, 400)
        self.assertIn("text", (await response.json())["error"])
        self.assertEqual(archive.read_bytes(), b"PK\x03\x04binary")

    async def test_write_requires_a_real_text_payload(self):
        response = await self.client.post(
            "/api/files/write",
            json={"path": str(self.file), "text": 12},
            headers=self.headers)
        self.assertEqual(response.status, 400)
        self.assertIn("text", (await response.json())["error"])

    async def test_write_requires_a_file_not_a_folder(self):
        response = await self.client.post(
            "/api/files/write",
            json={"path": str(self.root / "folder"), "text": "nope"},
            headers=self.headers)
        self.assertEqual(response.status, 400)
        self.assertIn("not a file", (await response.json())["error"])

    async def test_write_does_not_require_a_new_file(self):
        response = await self.client.post(
            "/api/files/write",
            json={"path": str(self.root / "missing.py"), "text": "x"},
            headers=self.headers)
        self.assertEqual(response.status, 400)
        self.assertFalse((self.root / "missing.py").exists())


if __name__ == "__main__":
    unittest.main()
