"""Checks for HoMo Tunes playlists: page wiring, styles and playlist logic."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
LOGIC = WEB / "tunes-playlists.js"


def read(name):
    return (WEB / name).read_text(encoding="utf-8")


class HoMoTunesPlaylistSourceTests(unittest.TestCase):
    def setUp(self):
        self.html = read("tunes.html")
        self.js = read("tunes.js")
        self.css = read("tunes.css")
        self.sw = read("sw.js")

    def test_page_has_playlist_controls(self):
        for marker in (
            "Playlists",
            'id="playlist-new"',
            'id="playlist-form"',
            'id="playlist-name"',
            'id="playlists"',
            'id="playlist-detail"',
            'id="playlist-detail-name"',
            'id="playlist-play-all"',
            'id="playlist-detail-close"',
            'id="playlist-tracks"',
            'id="playlist-tracks-empty"',
            'id="playlist-picker"',
            "New playlist",
            "Play all",
        ):
            self.assertIn(marker, self.html)
        self.assertLess(
            self.html.index("/static/tunes-playlists.js?v=1"),
            self.html.index("/static/tunes.js?v=4"),
        )

    def test_page_wires_create_add_remove_and_queue_playback(self):
        for marker in (
            "PlaylistLib.STORAGE_KEY",
            "localStorage.getItem",
            "localStorage.setItem",
            "function loadPlaylists",
            "function savePlaylists",
            "function renderPlaylists",
            "function renderPlaylistDetail",
            "function openPickerFor",
            "function closePicker",
            "function playPlaylist",
            "function deletePlaylist",
            'openPickerFor(track, addBtn)',
            '"Add to playlist"',
            '"New playlist…"',
            "result-add",
            "keepQueue: true",
            "state.queueIndex + 1 < state.queue.length",
            "playTrack(next, { keepQueue: true })",
            "els.playlistForm.addEventListener(\"submit\"",
            "PlaylistLib.removeTrack",
            "window.confirm",
        ):
            self.assertIn(marker, self.js)

    def test_page_accepts_adam_playlist_message(self):
        for marker in (
            "function applyPlaylistMessage",
            "homo-tunes-playlist",
            "applyPlaylistMessage(data.playlist)",
        ):
            self.assertIn(marker, self.js)
        app = read("app.js")
        for marker in (
            'case "open_tunes_playlist"',
            "function tunesPlaylistOpen",
            'type: "homo-tunes-playlist"',
            'homo_tunes_playlist: "Sepian wants to make a HoMo Tunes playlist."',
        ):
            self.assertIn(marker, app)

    def test_playlist_styles_exist(self):
        for selector in (
            ".mini-btn",
            ".playlist-card",
            ".playlist-row",
            ".playlist-open",
            ".playlist-detail",
            ".playlist-track",
            ".result-row",
            ".result-add",
            ".playlist-picker",
            ".picker-item",
        ):
            self.assertIn(selector, self.css)

    def test_service_worker_caches_the_new_assets(self):
        for asset in (
            "/static/tunes.css?v=2",
            "/static/tunes-playlists.js?v=1",
            "/static/tunes.js?v=4",
        ):
            self.assertIn(asset, self.sw)
        self.assertIn("sepian-shell-v113", self.sw)


class HoMoTunesPlaylistLogicTests(unittest.TestCase):
    def run_node(self, source):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        with tempfile.TemporaryDirectory(prefix="tunes_playlists_") as tmp:
            script = Path(tmp) / "check.js"
            script.write_text(source, encoding="utf-8")
            result = subprocess.run(
                [node, str(script)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return result.stdout

    def test_javascript_files_parse(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        for name in ("tunes-playlists.js", "tunes.js"):
            result = subprocess.run(
                [node, "--check", str(WEB / name)],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_playlist_logic(self):
        source = """
const assert = require("assert");
const P = require(%s);

let lists = [];
let res = P.createPlaylist(lists, "  Road trip  ", 1000);
assert.strictEqual(res.ok, true);
lists = res.playlists;
assert.strictEqual(lists.length, 1);
assert.strictEqual(lists[0].name, "Road trip");
assert.ok(lists[0].id.startsWith("pl_"));
assert.deepStrictEqual(lists[0].tracks, []);

assert.strictEqual(P.createPlaylist(lists, "road trip", 1100).ok, false);
assert.strictEqual(P.createPlaylist(lists, "   ", 1200).ok, false);
assert.strictEqual(lists.length, 1);

const track = {
  id: "dQw4w9WgXcQ",
  source: "youtube",
  title: " Never Gonna Give You Up ",
  artist: "Rick Astley",
  album: "Whenever You Need Somebody",
  duration: 213.9,
  thumbnail: "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg",
  webpage_url: "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
  preview: false,
  file: "/should/not/be/saved",
};
let add = P.addTrack(lists, lists[0].id, track);
assert.strictEqual(add.ok, true);
assert.strictEqual(lists[0].tracks.length, 1);
assert.strictEqual(lists[0].tracks[0].title, "Never Gonna Give You Up");
assert.strictEqual(lists[0].tracks[0].duration, 213);
assert.strictEqual("file" in lists[0].tracks[0], false);

add = P.addTrack(lists, lists[0].id, track);
assert.strictEqual(add.ok, false);
assert.strictEqual(lists[0].tracks.length, 1);

const preview = {
  id: "itunes-9",
  source: "itunes",
  title: "Preview Song",
  artist: "Artist",
  preview: true,
  preview_url: "https://audio-ssl.itunes.apple.com/preview.m4a",
};
add = P.addTrack(lists, lists[0].id, preview);
assert.strictEqual(add.ok, true);
assert.strictEqual(lists[0].tracks.length, 2);
assert.strictEqual(P.trackKey(lists[0].tracks[0]), "youtube:dQw4w9WgXcQ");
assert.strictEqual(P.trackKey(lists[0].tracks[1]), "itunes:itunes-9");

const loaded = P.sanitizePlaylists(JSON.parse(JSON.stringify(lists)));
assert.strictEqual(loaded.length, 1);
assert.strictEqual(loaded[0].tracks.length, 2);
assert.strictEqual(loaded[0].tracks[1].preview_url,
  "https://audio-ssl.itunes.apple.com/preview.m4a");

const messy = P.sanitizePlaylists([
  null,
  { name: "" },
  { id: "x", name: "Good", tracks: [null, { id: "" }, track, track] },
]);
assert.strictEqual(messy.length, 1);
assert.strictEqual(messy[0].tracks.length, 1);
assert.strictEqual(P.sanitizePlaylists("bad").length, 0);

let rem = P.removeTrack(lists, lists[0].id, "youtube:dQw4w9WgXcQ");
assert.strictEqual(rem.ok, true);
assert.strictEqual(lists[0].tracks.length, 1);
assert.strictEqual(P.removeTrack(lists, lists[0].id, "youtube:nope").ok, false);

lists = P.deletePlaylist(lists, lists[0].id);
assert.strictEqual(lists.length, 0);
assert.strictEqual(P.addTrack(lists, "missing", track).ok, false);
assert.strictEqual(P.cleanName("x".repeat(100)).length, 60);
console.log("All HoMo Tunes playlist logic checks passed.");
""" % json.dumps(str(LOGIC))
        output = self.run_node(source)
        self.assertIn("All HoMo Tunes playlist logic checks passed.", output)


if __name__ == "__main__":
    unittest.main()
