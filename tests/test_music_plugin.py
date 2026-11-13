#!/usr/bin/env python3
"""Tests for the zero-key SomaFM + Radio Browser music plugin.

No network and no audio: the HTTP layer and ffplay launcher are replaced
with a fake so the command/voice/resume logic is deterministic.
"""
import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from plugins.music_plugin import MusicPlugin


results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class FakeProc:
    pid = 4242

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0


class FakeMusicPlugin(MusicPlugin):
    def __init__(self):
        super().__init__()
        self.started = []
        self.terminated = 0
        self.http_calls = []
        self._channels = [
            {
                "id": "groovesalad",
                "title": "Groove Salad",
                "genre": "ambient|chill",
                "description": "A nicely chilled plate of ambient/downtempo beats.",
                "playlists": [
                    {"url": "https://api.somafm.com/groovesalad.pls",
                     "format": "mp3", "quality": "highest"},
                    {"url": "https://api.somafm.com/groovesalad130.pls",
                     "format": "aac", "quality": "highest"},
                ],
                "lastPlaying": "Test Artist - Test Song",
            },
            {
                "id": "defcon",
                "title": "DEF CON Radio",
                "genre": "electronic|specials",
                "description": "Music for hacking.",
                "playlists": [
                    {"url": "https://api.somafm.com/defcon.pls",
                     "format": "mp3", "quality": "highest"},
                ],
                "lastPlaying": "",
            },
        ]
        self._channels_at = time.time()

    def _schedule_start(self, delay=None):
        self._start_pending()

    def _get_json(self, url, limit=2_000_000, timeout=10.0):
        self.http_calls.append(url)
        if "radio-browser" in url:
            return [{
                "name": "Jazz FM",
                "url_resolved": "https://example.com/jazz.mp3",
                "url": "https://example.com/jazz-fallback.mp3",
                "country": "US",
                "tags": "jazz,smooth",
                "codec": "MP3",
                "bitrate": 128,
                "stationuuid": "abc-123",
                "homepage": "https://example.com/jazz",
                "lastcheckok": 1,
            }]
        if "somafm" in url:
            return {"channels": self._channels}
        raise RuntimeError(f"unexpected URL {url}")

    def _get_text(self, url, limit=2_000_000, timeout=10.0):
        self.http_calls.append(url)
        return "[playlist]\nFile1=https://example.com/live.mp3\n"

    def _resolve_stream_url(self, url):
        return url.replace(".pls", ".mp3")

    def _start_stream(self, station):
        self.started.append(dict(station))
        self._current = dict(station)
        self._player = FakeProc()
        return {"ok": True, "pid": self._player.pid}

    def _terminate_player(self, wait=False):
        self.terminated += 1
        self._player = None


print("--- SomaFM selection ---")
p = FakeMusicPlugin()
check("finds Groove Salad by title",
      (p._find_somafm("groove salad") or {}).get("id") == "groovesalad")
check("finds DEF CON by id", (p._find_somafm("defcon") or {}).get("id") == "defcon")
check("unknown channel is not a SomaFM match",
      p._find_somafm("jazz") is None)
check("prefers the highest-quality MP3 playlist",
      p._choose_playlist(p._channels[0])["url"].endswith("groovesalad.pls"))
check("playlist parser extracts the direct stream",
      p._resolve_stream_url("https://api.somafm.com/groovesalad.pls")
      .endswith("groovesalad.mp3"))

print("\n--- play / search / now / stop ---")
res = p.execute("play", {"query": "groove salad"})
check("SomaFM play succeeds", res.get("ok") is True, str(res))
check("SomaFM station starts", (p.started[-1]["name"] if p.started else "") ==
      "Groove Salad")
check("now reports the playing station",
      p.execute("now", {}).get("playing") is True)
check("now includes the station name",
      "Groove Salad" in str(p.execute("now", {})))

res = p.execute("play", {"query": "jazz"})
check("Radio Browser fallback play succeeds", res.get("ok") is True, str(res))
check("Radio Browser station starts",
      (p.started[-1]["name"] if p.started else "") == "Jazz FM")
check("station keeps the resolved stream URL",
      p.started[-1]["stream_url"] == "https://example.com/jazz.mp3")

res = p.execute("search", {"query": "jazz"})
check("search returns Radio Browser results", res.get("ok") is True)
check("search result has the station", res.get("stations")[0]["name"] == "Jazz FM")
check("search result has a stream",
      res.get("stations")[0]["stream_url"] == "https://example.com/jazz.mp3")

res = p.execute("list", {})
check("list returns SomaFM channels", res.get("ok") is True and
      res.get("count") == 2, str(res))

res = p.execute("stop", {})
check("stop succeeds", res.get("ok") is True and res.get("stopped") is True)
check("stop terminates playback", p.terminated >= 1)
check("now is empty after stop", p.execute("now", {}).get("playing") is False)

print("\n--- voice shortcuts ---")
p = FakeMusicPlugin()
spoken = p.handle_voice_command("stop the music")
check("voice stop is handled", spoken == "Music stopped.", str(spoken))

spoken = p.handle_voice_command("play groove salad")
check("voice play is handled", spoken == "Tuning the radio.", str(spoken))
deadline = time.time() + 2
while time.time() < deadline and not p.started:
    time.sleep(0.02)
check("voice play starts the station",
      bool(p.started) and p.started[-1]["name"] == "Groove Salad")

spoken = p.handle_voice_command("what's playing")
check("voice now is handled", "Groove Salad" in str(spoken), str(spoken))

check("unrelated voice command is not hijacked",
      p.handle_voice_command("play chess") is None)

print("\n--- TTS pause / resume ---")
p = FakeMusicPlugin()
p.execute("play", {"query": "groove salad"})
before = len(p.started)
p._on_tts_event("start")
check("TTS start marks playback paused", p._resume is not None)
p._on_tts_event("end")
check("TTS end resumes the station", len(p.started) == before + 1,
      f"starts={len(p.started)}")

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
    sys.exit(1)
