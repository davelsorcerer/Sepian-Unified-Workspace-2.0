#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""music_plugin.py - free internet radio for Adam.

Two no-key sources:
  * SomaFM's curated channels (https://somafm.com/channels.json)
  * Radio Browser's community station directory (https://api.radio-browser.info)

Playback is a separate ``ffplay`` process group so Stop always kills the
stream, not just the pipe. Music ducks out of the way while Adam speaks and
resumes when the TTS ``end`` event arrives.
"""

from __future__ import annotations

import atexit
import copy
import html
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from sepian_plugin import SepianPlugin


SOMAFM_URL = "https://somafm.com/channels.json"
RADIO_BROWSER_SERVERS = (
    "https://de1.api.radio-browser.info",
    "https://at1.api.radio-browser.info",
    "https://nl1.api.radio-browser.info",
)

# Enough channels to keep the plugin useful when SomaFM's JSON endpoint is
# briefly unavailable. These are only a fallback; the live catalog replaces
# them as soon as it can be loaded.
FALLBACK_CHANNELS = (
    {
        "id": "groovesalad",
        "title": "Groove Salad",
        "genre": "ambient|chill",
        "description": "A nicely chilled plate of ambient/downtempo beats and grooves.",
        "playlists": [
            {"url": "https://api.somafm.com/groovesalad.pls",
             "format": "mp3", "quality": "highest"},
        ],
        "lastPlaying": "",
    },
    {
        "id": "dronezone",
        "title": "Drone Zone",
        "genre": "ambient",
        "description": "Served best chilled, safe with most medications.",
        "playlists": [
            {"url": "https://api.somafm.com/dronezone.pls",
             "format": "mp3", "quality": "highest"},
        ],
        "lastPlaying": "",
    },
    {
        "id": "defcon",
        "title": "DEF CON Radio",
        "genre": "electronic|specials",
        "description": "Music for hacking. The DEF CON year-round channel.",
        "playlists": [
            {"url": "https://api.somafm.com/defcon.pls",
             "format": "mp3", "quality": "highest"},
        ],
        "lastPlaying": "",
    },
    {
        "id": "secretagent",
        "title": "Secret Agent",
        "genre": "lounge",
        "description": "The soundtrack for your stylish, mysterious, dangerous life.",
        "playlists": [
            {"url": "https://api.somafm.com/secretagent.pls",
             "format": "mp3", "quality": "highest"},
        ],
        "lastPlaying": "",
    },
    {
        "id": "indiepop",
        "title": "Indie Pop Rocks!",
        "genre": "indie|pop",
        "description": "Indie pop, twee, and shimmery guitars.",
        "playlists": [
            {"url": "https://api.somafm.com/indiepop.pls",
             "format": "mp3", "quality": "highest"},
        ],
        "lastPlaying": "",
    },
)


class MusicPlugin(SepianPlugin):
    """SomaFM + Radio Browser music/radio playback for Adam."""

    def __init__(self):
        super().__init__()
        self.name = "MusicPlugin"
        self._lock = threading.RLock()
        self._channels: List[Dict[str, Any]] = []
        self._channels_at = 0.0
        self._channels_error = ""
        self._player: Optional[subprocess.Popen] = None
        self._expected_stops = set()
        self._current: Optional[Dict[str, Any]] = None
        self._pending: Optional[Dict[str, Any]] = None
        self._resume: Optional[Dict[str, Any]] = None
        self._timer: Optional[threading.Timer] = None
        self._tts = None
        self._tts_thread: Optional[threading.Thread] = None
        self._tts_active = False
        self._last_error = ""
        self._atexit_registered = False
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin surface
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return ("Free internet radio: SomaFM's curated channels plus "
                "Radio Browser station search. Plays through ffplay and "
                "pauses while Adam is speaking.")

    def get_commands(self) -> List[str]:
        return ["play", "stop", "list", "search", "now", "status"]

    def get_default_config(self) -> Dict[str, Any]:
        return {
            "somafm_url": SOMAFM_URL,
            "radio_browser_servers": list(RADIO_BROWSER_SERVERS),
            "search_limit": 8,
            "volume": 80,
            "ffplay": "ffplay",
            "default_channel": "groovesalad",
            "start_delay_s": 1.0,
            "user_agent": "AdamMusicPlugin/1.0 (local assistant)",
        }

    def on_config_update(self):
        cfg = self.config or {}
        self.somafm_url = str(cfg.get("somafm_url") or SOMAFM_URL)
        servers = cfg.get("radio_browser_servers")
        if not isinstance(servers, list):
            servers = list(RADIO_BROWSER_SERVERS)
        self.radio_browser_servers = [
            str(s).rstrip("/") for s in servers
            if isinstance(s, str) and s.startswith(("http://", "https://"))
        ] or list(RADIO_BROWSER_SERVERS)
        self.search_limit = max(1, min(20, int(cfg.get("search_limit", 8) or 8)))
        self.volume = max(0, min(100, int(cfg.get("volume", 80) or 80)))
        self.ffplay = str(cfg.get("ffplay") or "ffplay")
        self.default_channel = str(cfg.get("default_channel") or "groovesalad")
        self.start_delay_s = max(0.0, min(5.0,
                                         float(cfg.get("start_delay_s", 1.0) or 0)))
        self.user_agent = str(cfg.get("user_agent")
                              or "AdamMusicPlugin/1.0 (local assistant)")

    def set_app(self, app):
        """Watch for the TTS manager, which is created after plugins bind."""
        self._app = app
        if not self._atexit_registered:
            atexit.register(self.stop)
            self._atexit_registered = True
        if self._tts_thread is None:
            self._tts_thread = threading.Thread(
                target=self._bind_tts_when_ready, args=(app,), daemon=True)
            self._tts_thread.start()

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args or {}
        if cmd in ("play", "play_radio", "radio"):
            return self._cmd_play(args)
        if cmd in ("stop", "stop_music", "off"):
            return self.stop(args)
        if cmd in ("list", "channels", "stations"):
            return self._cmd_list(args)
        if cmd in ("search", "find"):
            return self._cmd_search(args)
        if cmd in ("now", "now_playing", "playing"):
            return self._cmd_now(args)
        if cmd == "status":
            return self._cmd_status(args)
        return {"ok": False, "error": f"Unknown command: {command}"}

    def handle_voice_command(self, text: str) -> Optional[str]:
        t = self._norm(text)
        if not t:
            return None

        if (re.search(r"\b(?:stop|turn off|silence|kill)\b", t)
                and re.search(r"\b(?:music|radio|station|song)\b", t)):
            self.stop()
            return "Music stopped."

        if (re.search(r"\bwhat(?:s| is) playing\b", t)
                or "now playing" in t or "what song is this" in t):
            return self._spoken_now()

        if (re.search(r"\b(?:list|show)\b.*\b(?:radio|music)\b.*"
                      r"\b(?:stations|channels)\b", t)
                or t in ("list radio stations", "list music channels")):
            channels = self._channels or self._fallback_channels()
            names = [c.get("title") or c.get("id") for c in channels[:12]]
            return ("SomaFM channels: " + ", ".join(names)) if names else \
                "No radio channels are available."

        query: Optional[str] = None
        # "play music", "turn on the radio", "put on some music"
        if re.match(r"^(?:play|put on|start|turn on)\s+(?:some\s+)?"
                    r"(?:music|the music|radio|the radio)$", t):
            query = ""
        else:
            # "play radio jazz", "play the station called KEXP"
            m = re.match(
                r"^(?:play|put on|start|turn on)\s+(?:the\s+)?"
                r"(?:radio|music|station)\s+"
                r"(?:called\s+|named\s+)?(.+)$", t)
            if m:
                query = m.group(1).strip()
            else:
                # "play jazz radio", "put on KEXP station"
                m = re.match(
                    r"^(?:play|put on)\s+(.+?)\s+(?:radio|station)$", t)
                if m:
                    query = m.group(1).strip()
                else:
                    # "play Groove Salad" -- only if it is a known SomaFM
                    # channel, so "play chess" is not hijacked.
                    m = re.match(r"^(?:play|put on)\s+(.+)$", t)
                    if m:
                        q = m.group(1).strip()
                        if self._find_local(q) is not None:
                            query = q

        if query is None:
            return None

        threading.Thread(target=self._voice_play, args=(query,),
                         daemon=True).start()
        return "Tuning the radio."

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def _cmd_play(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = str(args.get("query") or args.get("q")
                    or args.get("station") or args.get("name") or "").strip()
        channel = str(args.get("channel") or "").strip()
        source = str(args.get("source") or "").strip().lower()

        station: Optional[Dict[str, Any]] = None
        if channel:
            ch = self._find_somafm(channel, refresh=True)
            if ch:
                station = self._somafm_station(ch)
            elif not query:
                query = channel

        if station is None and source != "radio":
            ch = (self._find_somafm(query, refresh=True) if query
                  else self._find_somafm(self.default_channel, refresh=True))
            if ch:
                station = self._somafm_station(ch)

        if station is None and source != "somafm":
            radio_query = query or self.default_channel
            try:
                results = self._radio_search(radio_query)
            except Exception as e:
                self._last_error = f"Radio Browser search failed: {e}"
                results = []
            if results:
                candidate = dict(results[0])
                try:
                    candidate["stream_url"] = self._resolve_stream_url(
                        candidate.get("stream_url", ""))
                except Exception as e:
                    self._last_error = f"Could not resolve stream: {e}"
                if candidate.get("stream_url"):
                    station = candidate

        if station is None:
            err = self._last_error or (
                f"No SomaFM channel or Radio Browser station matched "
                f"{query or channel or self.default_channel!r}.")
            return {"ok": False, "error": err,
                    "hint": "Try 'play jazz radio' or 'list'."}

        self.stop(quiet=True)
        with self._lock:
            self._pending = station
            self._resume = None
        self._schedule_start()
        return {
            "ok": True,
            "station": station,
            "spoken": f"Playing {station.get('name', 'the radio')}.",
        }

    def stop(self, args: Optional[Dict[str, Any]] = None,
             quiet: bool = False) -> Dict[str, Any]:
        with self._lock:
            had = (self._player is not None or self._current is not None
                   or self._pending is not None)
            self._pending = None
            self._resume = None
            self._cancel_timer_locked()
        self._terminate_player(wait=True)
        with self._lock:
            self._current = None
        if not quiet:
            print(f"[Music] stopped ({'was playing' if had else 'idle'})",
                  flush=True)
        return {"ok": True, "stopped": had}

    def _cmd_list(self, args: Dict[str, Any]) -> Dict[str, Any]:
        limit = max(1, min(100, int(args.get("limit", 50) or 50)))
        channels = self._load_channels()
        out = []
        for ch in channels[:limit]:
            out.append({
                "id": ch.get("id"),
                "name": ch.get("title") or ch.get("id"),
                "genre": ch.get("genre", ""),
                "description": ch.get("description", ""),
                "now_playing": ch.get("lastPlaying", ""),
            })
        return {"ok": True, "source": "somafm", "channels": out,
                "count": len(out)}

    def _cmd_search(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = str(args.get("query") or args.get("q") or "").strip()
        if not query:
            return {"ok": False, "error": "search needs a query"}
        try:
            stations = self._radio_search(query)
        except Exception as e:
            return {"ok": False, "error": f"Radio Browser search failed: {e}"}
        return {"ok": True, "source": "radio-browser", "query": query,
                "stations": stations, "count": len(stations)}

    def _cmd_now(self, args: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            current = dict(self._current) if self._current else None
            pending = dict(self._pending) if self._pending else None
            playing = self._player_alive()
        if current and playing:
            return {"ok": True, "playing": True, "station": current,
                    "pending": pending}
        if pending:
            return {"ok": True, "playing": False, "station": current,
                    "pending": pending}
        return {"ok": True, "playing": False, "station": current,
                "pending": None}

    def _cmd_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        now = self._cmd_now({})
        with self._lock:
            return {
                "ok": True,
                "tts_bound": self._tts is not None,
                "tts_active": self._tts_active,
                "ffplay": shutil.which(self.ffplay) or self.ffplay,
                "volume": self.volume,
                "channels_cached": len(self._channels),
                "channels_error": self._channels_error,
                "last_error": self._last_error,
                "playing": now.get("playing"),
                "station": now.get("station"),
                "pending": now.get("pending"),
            }

    # ------------------------------------------------------------------
    # Voice helpers
    # ------------------------------------------------------------------

    def _voice_play(self, query: str):
        res = self._cmd_play({"query": query} if query else {})
        if not res.get("ok"):
            msg = res.get("error") or "could not find that station"
            self._last_error = msg
            print(f"[Music] voice play failed: {msg}", flush=True)
            self.notify_status(f"Music: {msg}")

    def _spoken_now(self) -> str:
        res = self._cmd_now({})
        if res.get("playing"):
            st = res.get("station") or {}
            line = f"Playing {st.get('name', 'the radio')}."
            if st.get("now_playing"):
                line += f" {st['now_playing']}."
            return line
        if res.get("pending"):
            return f"Getting {res['pending'].get('name', 'the radio')} ready."
        return "Nothing is playing."

    # ------------------------------------------------------------------
    # TTS pause/resume
    # ------------------------------------------------------------------

    def _bind_tts_when_ready(self, app):
        deadline = time.time() + 60.0
        while time.time() < deadline:
            tts = getattr(app, "tts", None)
            if tts is not None and hasattr(tts, "add_speaking_listener"):
                with self._lock:
                    if self._tts is not None:
                        return
                    self._tts = tts
                try:
                    tts.add_speaking_listener(self._on_tts_event)
                except Exception as e:
                    with self._lock:
                        self._tts = None
                    print(f"[Music] TTS hook failed: {e}", flush=True)
                    return
                print("[Music] TTS pause/resume hook ready", flush=True)
                return
            time.sleep(0.5)

    def _on_tts_event(self, event, duration=0.0, playback_start_time=None):
        if event == "start":
            resume = None
            with self._lock:
                self._tts_active = True
                self._cancel_timer_locked()
                if self._current and self._player_alive():
                    self._resume = dict(self._current)
                    resume = self._resume
            if resume:
                self._terminate_player(wait=False)
                print("[Music] paused for TTS", flush=True)
        elif event == "end":
            with self._lock:
                self._tts_active = False
                if self._resume is not None:
                    self._pending = self._resume
                    self._resume = None
                pending = self._pending is not None
            if pending:
                self._schedule_start(0.15)

    def _schedule_start(self, delay: Optional[float] = None):
        if delay is None:
            delay = self.start_delay_s
        with self._lock:
            self._cancel_timer_locked()
            timer = threading.Timer(max(0.0, float(delay)),
                                    self._start_pending)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _start_pending(self):
        with self._lock:
            station = self._pending
            if station is None:
                return
            if self._tts_active:
                self._schedule_start(0.5)
                return
            tts = self._tts
            if tts is not None:
                busy = getattr(tts, "busy", None)
                try:
                    if busy is not None and busy.is_set():
                        self._schedule_start(0.5)
                        return
                except Exception:
                    pass
            self._pending = None
            res = self._start_stream(station)
            if not res.get("ok"):
                err = res.get("error") or "ffplay failed to start"
                self._last_error = err
                self._current = None
        if not res.get("ok"):
            print(f"[Music] playback failed: {self._last_error}", flush=True)

    def _cancel_timer_locked(self):
        timer = self._timer
        self._timer = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Playback
    # ------------------------------------------------------------------

    def _start_stream(self, station: Dict[str, Any]) -> Dict[str, Any]:
        url = str(station.get("stream_url") or "").strip()
        if not url:
            return {"ok": False, "error": "station has no stream URL"}
        exe = shutil.which(self.ffplay)
        if not exe:
            return {"ok": False, "error": f"{self.ffplay!r} not found"}
        cmd = [exe, "-nodisp", "-autoexit", "-loglevel", "error",
               "-volume", str(self.volume), url]
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
        except Exception as e:
            return {"ok": False, "error": f"ffplay failed: {e}"}
        with self._lock:
            self._player = proc
            self._current = dict(station)
        threading.Thread(target=self._watch_player, args=(proc,),
                         daemon=True).start()
        print(f"[Music] playing {station.get('name', 'radio')} "
              f"({url})", flush=True)
        return {"ok": True, "pid": proc.pid}

    def _watch_player(self, proc):
        try:
            rc = proc.wait()
        except Exception:
            rc = -1
        with self._lock:
            expected = proc.pid in self._expected_stops
            self._expected_stops.discard(proc.pid)
            if self._player is proc:
                self._player = None
                self._current = None
        if rc not in (0, -15) and not expected:
            print(f"[Music] ffplay exited with status {rc}", flush=True)

    def _terminate_player(self, wait: bool = False):
        with self._lock:
            proc = self._player
            self._player = None
            if proc is not None and proc.poll() is None:
                self._expected_stops.add(proc.pid)
        if proc is None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        if wait:
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
            except Exception:
                pass

    def _player_alive(self) -> bool:
        proc = self._player
        return proc is not None and proc.poll() is None

    # ------------------------------------------------------------------
    # SomaFM
    # ------------------------------------------------------------------

    def _load_channels(self, force: bool = False) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            if (not force and self._channels
                    and now - self._channels_at < 6 * 3600):
                return self._channels
        try:
            data = self._get_json(self.somafm_url, limit=2_000_000)
            raw = data.get("channels") if isinstance(data, dict) else None
            if not isinstance(raw, list):
                raise ValueError("channels.json has no channel list")
            channels = []
            for item in raw:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                playlists = [
                    p for p in (item.get("playlists") or [])
                    if isinstance(p, dict) and p.get("url")
                ]
                if not playlists:
                    continue
                channels.append({
                    "id": str(item.get("id")),
                    "title": str(item.get("title") or item.get("id")),
                    "genre": str(item.get("genre") or ""),
                    "description": str(item.get("description") or ""),
                    "playlists": playlists,
                    "lastPlaying": str(item.get("lastPlaying") or ""),
                })
            if not channels:
                raise ValueError("channels.json contained no playable channels")
            with self._lock:
                self._channels = channels
                self._channels_at = now
                self._channels_error = ""
            return channels
        except Exception as e:
            with self._lock:
                self._channels_error = str(e)
                if not self._channels:
                    self._channels = self._fallback_channels()
                    self._channels_at = now
            print(f"[Music] SomaFM channel list unavailable: {e}", flush=True)
            return self._channels

    @staticmethod
    def _fallback_channels() -> List[Dict[str, Any]]:
        return copy.deepcopy(list(FALLBACK_CHANNELS))

    def _find_somafm(self, query: str,
                     refresh: bool = False) -> Optional[Dict[str, Any]]:
        if not query:
            return None
        return self._find_in(self._load_channels(force=refresh), query)

    def _find_local(self, query: str) -> Optional[Dict[str, Any]]:
        channels = self._channels or self._fallback_channels()
        return self._find_in(channels, query)

    def _find_in(self, channels: List[Dict[str, Any]],
                 query: str) -> Optional[Dict[str, Any]]:
        q = self._norm(query)
        if not q:
            return None
        q_slug = self._slug(query)
        for ch in channels:
            if q == self._norm(ch.get("id")) or q == self._norm(ch.get("title")):
                return ch
            if q_slug and q_slug in (self._slug(ch.get("id")),
                                     self._slug(ch.get("title"))):
                return ch
        for ch in channels:
            haystack = self._norm(" ".join(str(ch.get(k, "")) for k in
                                           ("id", "title", "genre",
                                            "description")))
            if q in haystack:
                return ch
        tokens = q.split()
        for ch in channels:
            haystack = self._norm(" ".join(str(ch.get(k, "")) for k in
                                           ("title", "genre", "description")))
            if tokens and all(tok in haystack for tok in tokens):
                return ch
        return None

    def _somafm_station(self, channel: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        playlist = self._choose_playlist(channel)
        if not playlist:
            self._last_error = f"{channel.get('title')} has no playlist"
            return None
        url = self._resolve_stream_url(str(playlist.get("url") or ""))
        if not url:
            self._last_error = f"{channel.get('title')} has no stream"
            return None
        return {
            "id": channel.get("id"),
            "name": channel.get("title") or channel.get("id"),
            "source": "somafm",
            "genre": channel.get("genre", ""),
            "description": channel.get("description", ""),
            "now_playing": channel.get("lastPlaying", ""),
            "stream_url": url,
            "page_url": f"https://somafm.com/{channel.get('id', '')}/",
            "format": playlist.get("format", ""),
        }

    @staticmethod
    def _choose_playlist(channel: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        playlists = [p for p in (channel.get("playlists") or [])
                     if isinstance(p, dict) and p.get("url")]
        if not playlists:
            return None
        for wanted in (
            lambda p: p.get("quality") == "highest" and p.get("format") == "mp3",
            lambda p: p.get("quality") == "highest",
            lambda p: p.get("format") == "mp3",
            lambda p: True,
        ):
            for p in playlists:
                if wanted(p):
                    return p
        return playlists[0]

    # ------------------------------------------------------------------
    # Radio Browser
    # ------------------------------------------------------------------

    def _radio_search(self, query: str) -> List[Dict[str, Any]]:
        q = str(query or "").strip()
        if not q:
            return []
        last_error = ""
        for server in self.radio_browser_servers:
            for field in ("name", "tag"):
                params = {
                    field: q,
                    "limit": self.search_limit,
                    "hidebroken": "true",
                    "order": "votes",
                    "reverse": "true",
                }
                url = f"{server}/json/stations/search?{urlencode(params)}"
                try:
                    data = self._get_json(url, limit=2_000_000)
                except Exception as e:
                    last_error = str(e)
                    break  # try the next server
                if not isinstance(data, list):
                    continue
                stations = []
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    if str(item.get("lastcheckok", "1")).lower() not in (
                            "1", "true"):
                        continue
                    station_url = (item.get("url_resolved")
                                   or item.get("url") or "").strip()
                    if not station_url.startswith(("http://", "https://")):
                        continue
                    name = html.unescape(str(item.get("name") or "")).strip()
                    if not name:
                        continue
                    stations.append({
                        "id": item.get("stationuuid") or name,
                        "name": name,
                        "source": "radio-browser",
                        "genre": html.unescape(str(item.get("tags") or "")),
                        "country": html.unescape(str(item.get("country") or "")),
                        "codec": item.get("codec") or "",
                        "bitrate": item.get("bitrate") or 0,
                        "page_url": item.get("homepage") or "",
                        "stream_url": station_url,
                    })
                    if len(stations) >= self.search_limit:
                        break
                if stations:
                    return stations
        if last_error:
            raise RuntimeError(last_error)
        return []

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _get_json(self, url: str, limit: int = 2_000_000,
                  timeout: float = 10.0) -> Any:
        return json.loads(self._get_text(url, limit=limit, timeout=timeout))

    def _get_text(self, url: str, limit: int = 2_000_000,
                  timeout: float = 10.0) -> str:
        req = Request(url, headers={
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/plain, */*",
        })
        try:
            with urlopen(req, timeout=timeout) as response:
                data = response.read(limit + 1)
        except (HTTPError, URLError) as e:
            raise RuntimeError(f"HTTP error for {url}: {e}") from e
        if len(data) > limit:
            raise RuntimeError(f"response from {url} is too large")
        return data.decode("utf-8", "replace")

    def _resolve_stream_url(self, url: str) -> str:
        """Turn a PLS/M3U playlist URL into its first direct stream URL."""
        raw = str(url or "").strip()
        if not raw:
            return ""
        path = raw.lower().split("?", 1)[0]
        if not path.endswith((".pls", ".m3u")):
            return raw
        try:
            text = self._get_text(raw, limit=64_000, timeout=8.0)
        except Exception as e:
            print(f"[Music] could not resolve playlist {raw}: {e}", flush=True)
            return raw
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("file") and "=" in line:
                line = line.split("=", 1)[1].strip()
            if line.startswith(("http://", "https://")):
                return line
        return raw

    # ------------------------------------------------------------------
    # Text helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _norm(value: Any) -> str:
        text = str(value or "").lower().replace("'", "")
        text = re.sub(r"&", " and ", text)
        text = re.sub(r"[^a-z0-9]+", " ", text)
        return " ".join(text.split())

    @staticmethod
    def _slug(value: Any) -> str:
        return "".join(ch for ch in str(value or "").lower()
                       if ch.isalnum())
