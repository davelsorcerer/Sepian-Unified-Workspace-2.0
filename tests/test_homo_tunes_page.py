"""Checks for HoMo Tunes' page, search/play API and cached-track streaming."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp.test_utils import TestClient, TestServer

import sepian_web


class FakeApp:
    """The Tunes routes do not touch assistant state."""


TRACK = {
    "id": "abc123XYZ_-",
    "source": "youtube",
    "title": "Test Song",
    "artist": "Test Artist",
    "album": "Test Album",
    "duration": 42,
    "thumbnail": "",
    "preview": False,
}


class HoMoTunesPageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cache = Path(self.temp.name).resolve()
        self.old_cache = sepian_web.homo_tunes.CACHE_DIR
        sepian_web.homo_tunes.CACHE_DIR = self.cache
        self.track_file = self.cache / f"{TRACK['id']}.mp3"
        self.track_file.write_bytes(b"ID3" + bytes(range(64)))
        (self.cache / "notes.txt").write_text("not audio\n", encoding="utf-8")

        server = sepian_web.build_app(
            FakeApp(), sepian_web.EventHub(), "tunes-test-token", False)
        self.client = TestClient(TestServer(server))
        await self.client.start_server()
        self.headers = {"X-Sepian-Token": "tunes-test-token"}

    async def asyncTearDown(self):
        await self.client.close()
        sepian_web.homo_tunes.CACHE_DIR = self.old_cache
        self.temp.cleanup()

    async def test_page_requires_the_sepian_token(self):
        response = await self.client.get("/tunes")
        self.assertEqual(response.status, 401)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertTrue(data.get("needs_password"))

    async def test_page_and_assets_load_with_a_token(self):
        response = await self.client.get("/tunes?t=tunes-test-token")
        self.assertEqual(response.status, 200)
        text = await response.text()
        self.assertIn("<title>HoMo Tunes</title>", text)
        self.assertIn("/static/tunes.js?v=4", text)
        self.assertIn("/static/tunes-playlists.js?v=1", text)
        self.assertIn("/static/tunes.css?v=2", text)
        self.assertIn("sepian_token", response.cookies)

        for path in ("/static/tunes.js?v=4", "/static/tunes-playlists.js?v=1",
                     "/static/tunes.css?v=2",
                     "/static/tunes-mark.svg", "/static/tunes-mark.png"):
            asset = await self.client.get(path)
            self.assertEqual(asset.status, 200, path)
            await asset.release()

    @patch("sepian_web.homo_tunes.search_tracks")
    async def test_search_api_returns_tracks(self, search):
        search.return_value = {
            "ok": True, "query": "test", "source": "youtube",
            "results": [TRACK], "count": 1,
        }
        response = await self.client.get(
            "/api/tunes/search", params={"q": "test", "limit": "5"},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["results"][0]["id"], TRACK["id"])
        search.assert_called_once_with("test", 5)

    async def test_search_api_requires_auth(self):
        response = await self.client.get("/api/tunes/search", params={"q": "x"})
        self.assertEqual(response.status, 401)

    @patch("sepian_web.homo_tunes.resolve_playback")
    async def test_play_api_prepares_a_local_stream(self, resolve):
        resolve.return_value = {
            "ok": True, "source": "youtube", "external": False,
            "preview": False, "id": TRACK["id"], "file": str(self.track_file),
            "title": TRACK["title"], "artist": TRACK["artist"],
        }
        response = await self.client.post(
            "/api/tunes/play", json={"track": TRACK}, headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["stream_url"],
                         f"/api/tunes/stream?id={TRACK['id']}")
        self.assertNotIn("file", data)
        resolve.assert_called_once_with(TRACK)

    @patch("sepian_web.homo_tunes.resolve_playback")
    async def test_play_api_keeps_an_itunes_preview_external(self, resolve):
        preview = dict(TRACK, source="itunes", id="itunes-9", preview=True)
        url = "https://audio-ssl.itunes.apple.com/preview.m4a"
        resolve.return_value = {
            "ok": True, "source": "itunes", "external": True,
            "preview": True, "stream_url": url,
            "title": "Preview", "artist": "Artist",
        }
        response = await self.client.post(
            "/api/tunes/play", json={"track": preview}, headers=self.headers)
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["stream_url"], url)

    async def test_play_api_rejects_bad_origin(self):
        response = await self.client.post(
            "/api/tunes/play", json={"track": TRACK},
            headers={**self.headers, "Origin": "https://evil.example"})
        self.assertEqual(response.status, 403)

    async def test_stream_returns_the_whole_track_with_ranges(self):
        response = await self.client.get(
            "/api/tunes/stream", params={"id": TRACK["id"]},
            headers=self.headers)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Accept-Ranges"], "bytes")
        self.assertEqual(response.headers["Content-Type"], "audio/mpeg")
        self.assertEqual(await response.read(), self.track_file.read_bytes())

    async def test_stream_honours_a_byte_range(self):
        response = await self.client.get(
            "/api/tunes/stream", params={"id": TRACK["id"]},
            headers={**self.headers, "Range": "bytes=3-7"})
        self.assertEqual(response.status, 206)
        self.assertEqual(response.headers["Content-Range"], "bytes 3-7/67")
        self.assertEqual(await response.read(), bytes(range(5)))

    async def test_stream_rejects_traversal_and_missing_tracks(self):
        for value in ("../notes", "notes", "../../etc/passwd", ""):
            response = await self.client.get(
                "/api/tunes/stream", params={"id": value},
                headers=self.headers)
            self.assertEqual(response.status, 404, value)

    @patch("sepian_web.homo_tunes.resolve_playback")
    async def test_play_api_reports_a_safe_error(self, resolve):
        from homo_tunes import TunesError
        resolve.side_effect = TunesError("That track is unavailable.")
        response = await self.client.post(
            "/api/tunes/play", json={"track": TRACK}, headers=self.headers)
        self.assertEqual(response.status, 400)
        data = await response.json()
        self.assertFalse(data["ok"])
        self.assertIn("unavailable", data["error"].lower())


if __name__ == "__main__":
    unittest.main()
