"""Checks for HoMo File Roller's page and home-only file API."""

import tempfile
import unittest
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

import sepian_web


class FakeApp:
    """The File Roller routes do not touch assistant state."""


class FileRollerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_root = sepian_web.FILE_ROOT
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        (self.root / "Documents").mkdir()
        (self.root / "hello.txt").write_text("hello file roller\n", encoding="utf-8")
        (self.root / "note.md").write_text("# A note\n", encoding="utf-8")
        (self.root / ".hidden.txt").write_text("hidden\n", encoding="utf-8")
        (self.root / "archive.zip").write_bytes(b"PK\x03\x04test")

        sepian_web.FILE_ROOT = self.root
        server = sepian_web.build_app(
            FakeApp(), sepian_web.EventHub(), "file-test-token", False)
        self.client = TestClient(TestServer(server))
        await self.client.start_server()
        self.headers = {"X-Sepian-Token": "file-test-token"}

    async def asyncTearDown(self):
        await self.client.close()
        sepian_web.FILE_ROOT = self.old_root
        self.temp.cleanup()

    async def test_page_requires_the_sepian_token(self):
        response = await self.client.get("/files")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_page_and_assets_load_with_a_token(self):
        response = await self.client.get("/files?t=file-test-token")
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("<title>HoMo File Roller</title>", text)
        self.assertIn("/static/files.js?v=2", text)
        self.assertIn("sepian_token", response.cookies)

        for path in ("/static/files.js?v=2", "/static/files.css?v=1",
                     "/static/file-roller-mark.svg"):
            asset = await self.client.get(path)
            self.assertEqual(asset.status, 200, path)
            await asset.release()

    async def test_listing_hides_dotfiles_by_default(self):
        response = await self.client.get(
            "/api/files", params={"path": str(self.root)}, headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["ok"])
        names = {entry["name"] for entry in data["entries"]}
        self.assertIn("hello.txt", names)
        self.assertIn("Documents", names)
        self.assertNotIn(".hidden.txt", names)
        folder = next(entry for entry in data["entries"]
                      if entry["name"] == "Documents")
        self.assertTrue(folder["is_dir"])

    async def test_hidden_toggle_includes_dotfiles(self):
        response = await self.client.get(
            "/api/files",
            params={"path": str(self.root), "hidden": "1"},
            headers=self.headers)
        data = await response.json()
        names = {entry["name"] for entry in data["entries"]}
        self.assertIn(".hidden.txt", names)

    async def test_path_outside_home_is_rejected(self):
        response = await self.client.get(
            "/api/files",
            params={"path": str(self.root / ".." / "etc" / "passwd")},
            headers=self.headers)
        self.assertEqual(response.status, 400)
        self.assertIn("home folder", (await response.json())["error"])

    async def test_preview_and_download(self):
        preview = await self.client.get(
            "/api/files/preview",
            params={"path": str(self.root / "hello.txt")},
            headers=self.headers)
        self.assertEqual(preview.status, 200)
        data = await preview.json()
        self.assertEqual(data["kind"], "text")
        self.assertIn("hello file roller", data["text"])

        download = await self.client.get(
            "/api/files/raw",
            params={"path": str(self.root / "hello.txt"), "download": "1"},
            headers=self.headers)
        self.assertEqual(download.status, 200)
        self.assertIn("attachment", download.headers["Content-Disposition"])
        self.assertEqual((await download.read()).decode(), "hello file roller\n")

    async def test_search_is_scoped_to_the_selected_folder(self):
        response = await self.client.get(
            "/api/files/search",
            params={"path": str(self.root), "q": "hello"},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["ok"])
        self.assertEqual([entry["name"] for entry in data["results"]],
                         ["hello.txt"])


if __name__ == "__main__":
    unittest.main()
