"""Tests for Adam's approval-gated HoMo Tunes song lookup."""

import unittest
from unittest.mock import patch

from plugins.homo_tunes_plugin import HomoTunesPlugin
from prompts import build_system_prompt


class FakeApp:
    def __init__(self, clients=None):
        self.hub = type("Hub", (), {
            "clients": set(clients) if clients is not None else {object()},
        })()
        self.events = []

    def publish(self, event):
        self.events.append(event)


TRACK = {
    "id": "dQw4w9WgXcQ",
    "source": "youtube",
    "title": "Never Gonna Give You Up",
    "artist": "Rick Astley",
    "album": "Whenever You Need Somebody",
    "duration": 213,
    "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg",
    "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "preview": False,
}


class HomoTunesPluginTests(unittest.TestCase):
    def make_plugin(self, clients=None):
        plugin = HomoTunesPlugin()
        plugin.set_config({"max_results": 3})
        plugin.set_app(FakeApp(clients=clients))
        plugin.set_approval_callback(
            lambda payload: {"ok": True, "decision": "approve"})
        return plugin

    def test_contract_and_prompt(self):
        plugin = self.make_plugin()
        self.assertEqual(plugin.name, "HomoTunesPlugin")
        self.assertEqual(plugin.get_commands(), ["play_song", "make_playlist"])
        self.assertIn("HoMo Tunes", plugin.get_description())
        prompt = build_system_prompt({}, [plugin])
        self.assertIn("HOMO TUNES:", prompt)
        self.assertIn("HomoTunesPlugin.play_song", prompt)
        self.assertIn("HomoTunesPlugin.make_playlist", prompt)
        self.assertIn("approval", prompt.lower())

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_play_song_searches_approves_and_publishes(self, search):
        search.return_value = {
            "ok": True, "query": "Rick Astley", "source": "youtube",
            "results": [TRACK],
        }
        plugin = self.make_plugin()
        seen = []
        plugin.set_approval_callback(
            lambda payload: (seen.append(payload)
                             or {"ok": True, "decision": "approve"}))
        result = plugin.execute("play_song", {"query": "Rick Astley"})
        self.assertTrue(result["ok"])
        self.assertEqual(result["track"]["id"], TRACK["id"])
        search.assert_called_once_with("Rick Astley", limit=3)
        self.assertEqual(seen[0]["kind"], "homo_tunes")
        self.assertEqual(seen[0]["track"], TRACK)
        self.assertEqual(seen[0]["cmd"],
                         "Play Never Gonna Give You Up by Rick Astley in HoMo Tunes")
        self.assertEqual(plugin._app.events, [{
            "type": "open_tunes", "track": TRACK,
        }])

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_denied_song_does_not_open_the_player(self, search):
        search.return_value = {"ok": True, "results": [TRACK]}
        plugin = self.make_plugin()
        plugin.set_approval_callback(
            lambda payload: {"ok": False, "decision": "deny"})
        result = plugin.execute("play", {"song": "Rick Astley"})
        self.assertFalse(result["ok"])
        self.assertIn("denied", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_missing_query_is_rejected_without_searching(self):
        plugin = self.make_plugin()
        result = plugin.execute("play_song", {"query": "  "})
        self.assertFalse(result["ok"])
        self.assertEqual(plugin._app.events, [])

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_no_results_is_reported(self, search):
        search.return_value = {"ok": True, "results": []}
        plugin = self.make_plugin()
        result = plugin.execute("play_song", {"query": "nothing at all"})
        self.assertFalse(result["ok"])
        self.assertIn("no song matched", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_play_requires_a_connected_browser(self, search):
        search.return_value = {"ok": True, "results": [TRACK]}
        plugin = self.make_plugin(clients=[])
        result = plugin.execute("play_song", {"query": "Rick Astley"})
        self.assertFalse(result["ok"])
        self.assertIn("browser", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_play_requires_an_approval_callback(self, search):
        search.return_value = {"ok": True, "results": [TRACK]}
        plugin = self.make_plugin()
        plugin.set_approval_callback(None)
        result = plugin.execute("play_song", {"query": "Rick Astley"})
        self.assertFalse(result["ok"])
        self.assertIn("approval", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_itunes_preview_is_marked_in_the_approval(self, search):
        preview = dict(TRACK, source="itunes", id="itunes-1",
                       preview=True, preview_url="https://audio-ssl.itunes.apple.com/x.m4a")
        search.return_value = {"ok": True, "results": [preview]}
        plugin = self.make_plugin()
        seen = []
        plugin.set_approval_callback(
            lambda payload: (seen.append(payload)
                             or {"ok": True, "decision": "approve"}))
        result = plugin.execute("play_song", {"query": "preview"})
        self.assertTrue(result["ok"])
        self.assertIn("preview", seen[0]["rationale"].lower())
        self.assertEqual(plugin._app.events[0]["track"], preview)

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_make_playlist_searches_approves_and_publishes(self, search):
        second = dict(TRACK, id="abc456XYZ_-", title="Get Lucky",
                      artist="Daft Punk")
        search.side_effect = [
            {"ok": True, "results": [TRACK]},
            {"ok": True, "results": [second]},
        ]
        plugin = self.make_plugin()
        seen = []
        plugin.set_approval_callback(
            lambda payload: (seen.append(payload)
                             or {"ok": True, "decision": "approve"}))
        result = plugin.execute("make_playlist", {
            "name": "  Road trip  ",
            "songs": ["Rick Astley", "Daft Punk Get Lucky"],
        })
        self.assertTrue(result["ok"])
        self.assertEqual(result["name"], "Road trip")
        self.assertEqual(len(result["playlist"]["tracks"]), 2)
        self.assertEqual(result["missing"], [])
        self.assertEqual(search.call_count, 2)
        self.assertEqual(seen[0]["kind"], "homo_tunes_playlist")
        self.assertEqual(seen[0]["playlist"]["name"], "Road trip")
        self.assertEqual(len(seen[0]["playlist"]["tracks"]), 2)
        self.assertIn("2", seen[0]["cmd"])
        self.assertEqual(plugin._app.events, [{
            "type": "open_tunes_playlist",
            "playlist": {"name": "Road trip", "tracks": [TRACK, second]},
        }])

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_make_playlist_reports_songs_it_could_not_find(self, search):
        from homo_tunes import TunesError

        def lookup(query, limit=1):
            if query == "Missing Song":
                raise TunesError("no results")
            return {"ok": True, "results": [TRACK]}

        search.side_effect = lookup
        plugin = self.make_plugin()
        seen = []
        plugin.set_approval_callback(
            lambda payload: (seen.append(payload)
                             or {"ok": True, "decision": "approve"}))
        result = plugin.execute("make_playlist", {
            "name": "Mixed",
            "songs": "Rick Astley, Missing Song",
        })
        self.assertTrue(result["ok"])
        self.assertEqual(result["missing"], ["Missing Song"])
        self.assertIn("Missing Song", seen[0]["rationale"])
        self.assertIn("Missing Song", result["message"])
        self.assertEqual(len(result["playlist"]["tracks"]), 1)

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_make_playlist_denied_does_not_publish(self, search):
        search.return_value = {"ok": True, "results": [TRACK]}
        plugin = self.make_plugin()
        plugin.set_approval_callback(
            lambda payload: {"ok": False, "decision": "deny"})
        result = plugin.execute("make_playlist", {
            "name": "Denied", "songs": ["Rick Astley"],
        })
        self.assertFalse(result["ok"])
        self.assertIn("denied", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_make_playlist_needs_a_name_and_songs(self):
        plugin = self.make_plugin()
        no_name = plugin.execute("make_playlist", {"songs": ["Rick Astley"]})
        self.assertFalse(no_name["ok"])
        self.assertIn("name", no_name["error"].lower())
        no_songs = plugin.execute("make_playlist", {"name": "Empty"})
        self.assertFalse(no_songs["ok"])
        self.assertIn("song", no_songs["error"].lower())
        self.assertEqual(plugin._app.events, [])

    @patch("plugins.homo_tunes_plugin.search_tracks")
    def test_make_playlist_with_no_matches_does_not_publish(self, search):
        search.return_value = {"ok": True, "results": []}
        plugin = self.make_plugin()
        result = plugin.execute("make_playlist", {
            "name": "Nothing", "songs": ["zzzz"]})
        self.assertFalse(result["ok"])
        self.assertIn("no songs matched", result["error"].lower())
        self.assertEqual(plugin._app.events, [])

    def test_unknown_command(self):
        plugin = self.make_plugin()
        result = plugin.execute("nope", {})
        self.assertFalse(result["ok"])
        self.assertIn("play_song", result["error"])
        self.assertIn("make_playlist", result["error"])


if __name__ == "__main__":
    unittest.main()
