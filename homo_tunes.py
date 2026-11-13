# -*- coding: utf-8 -*-
"""HoMo Tunes search and playback helpers.

YouTube search/extraction uses yt-dlp when it is installed. If that fails
or is unavailable, the iTunes Search API supplies a legal 30-second preview
so the player still works without an API key. The web server owns the HTTP
surface; this module only talks to the outside world and manages its cache.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, List
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen


CACHE_DIR = Path(
    os.environ.get("HOMO_TUNES_CACHE")
    or (Path.home() / ".cache" / "homo-tunes")
).expanduser().resolve()
MAX_SEARCH_RESULTS = 20
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,20}$")
_download_lock = threading.Lock()


class TunesError(RuntimeError):
    """A search, extraction, or cache operation failed safely."""


def _clean_query(query: Any, limit: int = 8) -> tuple[str, int]:
    value = " ".join(str(query or "").split())
    if not value:
        raise TunesError("A song name or artist is required.")
    if len(value) > 200:
        raise TunesError("That song search is too long.")
    try:
        count = int(limit)
    except (TypeError, ValueError):
        count = 8
    return value, max(1, min(MAX_SEARCH_RESULTS, count))


def search_tracks(query: Any, limit: int = 8) -> Dict[str, Any]:
    """Search YouTube first, then iTunes previews, and return normalized rows."""
    value, count = _clean_query(query, limit)
    errors: List[str] = []
    try:
        rows = _search_youtube(value, count)
        if rows:
            return {"ok": True, "query": value, "source": "youtube",
                    "results": rows, "count": len(rows)}
    except Exception as exc:
        errors.append(f"YouTube: {exc}")

    try:
        rows = _search_itunes(value, count)
        if rows:
            return {"ok": True, "query": value, "source": "itunes",
                    "results": rows, "count": len(rows), "preview": True}
    except Exception as exc:
        errors.append(f"iTunes: {exc}")

    detail = "; ".join(errors) or "no results"
    raise TunesError(f"Could not look up that song ({detail}).")


def _search_youtube(query: str, limit: int) -> List[Dict[str, Any]]:
    try:
        import yt_dlp
    except Exception as exc:
        raise TunesError("yt-dlp is not installed") from exc

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "extract_flat": True,
        "noplaylist": True,
        "socket_timeout": 15,
        "cachedir": str(CACHE_DIR / ".yt-dlp"),
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
    entries = info.get("entries") if isinstance(info, dict) else None
    rows: List[Dict[str, Any]] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        video_id = str(entry.get("id") or "").strip()
        if not VIDEO_ID_RE.fullmatch(video_id):
            continue
        title = str(entry.get("title") or "Untitled").strip()
        artist = str(entry.get("uploader") or entry.get("channel") or "").strip()
        duration = _seconds(entry.get("duration"))
        rows.append({
            "id": video_id,
            "source": "youtube",
            "title": title,
            "artist": artist or "YouTube",
            "album": "",
            "duration": duration,
            "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
            "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
            "preview": False,
        })
    return rows


def _search_itunes(query: str, limit: int) -> List[Dict[str, Any]]:
    params = urlencode({
        "term": query,
        "media": "music",
        "entity": "song",
        "limit": max(1, min(50, limit)),
    })
    url = "https://itunes.apple.com/search?" + params
    req = Request(url, headers={
        "User-Agent": "HomoTunes/1.0 (local assistant)",
        "Accept": "application/json",
    })
    try:
        with urlopen(req, timeout=15) as response:
            data = json.loads(response.read(2_000_000 + 1))
    except (HTTPError, URLError, TimeoutError) as exc:
        raise TunesError(f"iTunes HTTP error: {exc}") from exc
    except Exception as exc:
        raise TunesError(f"iTunes response was not JSON: {exc}") from exc

    raw = data.get("results") if isinstance(data, dict) else None
    rows: List[Dict[str, Any]] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        preview = str(item.get("previewUrl") or "").strip()
        track_id = item.get("trackId")
        if not preview or track_id is None:
            continue
        if not _itunes_preview_allowed(preview):
            continue
        artwork = str(item.get("artworkUrl100") or "").strip()
        if artwork:
            artwork = artwork.replace("100x100", "300x300")
        rows.append({
            "id": f"itunes-{track_id}",
            "source": "itunes",
            "title": str(item.get("trackName") or "Untitled").strip(),
            "artist": str(item.get("artistName") or "Unknown artist").strip(),
            "album": str(item.get("collectionName") or "").strip(),
            "duration": _seconds(int(item.get("trackTimeMillis") or 0) / 1000),
            "thumbnail": artwork,
            "webpage_url": str(item.get("trackViewUrl") or "").strip(),
            "preview_url": preview,
            "preview": True,
        })
    return rows


def resolve_playback(track: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve a search result into something the browser can play.

    YouTube results are downloaded to the private cache and served locally,
    which avoids expiring googlevideo URLs and lets the browser seek. iTunes
    results return their validated preview URL directly.
    """
    if not isinstance(track, dict):
        raise TunesError("A track is required.")
    source = str(track.get("source") or "youtube").strip().lower()
    if source == "itunes":
        preview = str(track.get("preview_url") or "").strip()
        if not _itunes_preview_allowed(preview):
            raise TunesError("That iTunes preview address is not allowed.")
        return {
            "ok": True,
            "source": "itunes",
            "external": True,
            "preview": True,
            "stream_url": preview,
            "title": str(track.get("title") or "iTunes preview"),
            "artist": str(track.get("artist") or ""),
        }

    video_id = str(track.get("id") or "").strip()
    if not VIDEO_ID_RE.fullmatch(video_id):
        raise TunesError("That YouTube track id is not valid.")
    meta = download_youtube_audio(video_id)
    return {
        "ok": True,
        "source": "youtube",
        "external": False,
        "preview": False,
        **meta,
    }


def download_youtube_audio(video_id: str) -> Dict[str, Any]:
    """Download one YouTube audio stream to the cache as MP3, once."""
    video_id = str(video_id or "").strip()
    if not VIDEO_ID_RE.fullmatch(video_id):
        raise TunesError("That YouTube track id is not valid.")
    try:
        import yt_dlp
    except Exception as exc:
        raise TunesError("yt-dlp is not installed") from exc

    ensure_cache()
    target = CACHE_DIR / f"{video_id}.mp3"
    with _download_lock:
        if target.is_file() and target.stat().st_size > 0:
            return _track_meta(video_id, target)
        opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "format": "bestaudio/best",
            "outtmpl": str(CACHE_DIR / "%(id)s.%(ext)s"),
            "restrictfilenames": True,
            "overwrites": False,
            "socket_timeout": 20,
            "retries": 2,
            "cachedir": str(CACHE_DIR / ".yt-dlp"),
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(
                    f"https://www.youtube.com/watch?v={video_id}",
                    download=True,
                )
        except Exception as exc:
            raise TunesError(f"YouTube download failed: {exc}") from exc

        if not target.is_file() or target.stat().st_size <= 0:
            candidates = sorted(CACHE_DIR.glob(f"{video_id}.mp3"))
            if candidates and candidates[0].stat().st_size > 0:
                target = candidates[0]
            else:
                raise TunesError("YouTube did not produce an MP3 audio file.")
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return _track_meta(video_id, target, info=info)


def _track_meta(video_id: str, path: Path,
                info: Dict[str, Any] | None = None) -> Dict[str, Any]:
    info = info if isinstance(info, dict) else {}
    # A cache hit has no fresh yt-dlp info. Leave title/artist blank so the
    # browser keeps the search-result labels instead of showing placeholders.
    return {
        "id": video_id,
        "file": str(path),
        "title": str(info.get("title") or ""),
        "artist": str(info.get("uploader") or info.get("channel") or ""),
        "duration": _seconds(info.get("duration")),
        "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
        "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
    }


def cached_track_path(video_id: Any) -> Path | None:
    """Return a cached MP3 only for a sane id inside the cache directory."""
    value = str(video_id or "").strip()
    if not VIDEO_ID_RE.fullmatch(value):
        return None
    try:
        path = (CACHE_DIR / f"{value}.mp3").resolve()
        root = CACHE_DIR.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if path.parent != root or not path.is_file():
        return None
    return path


def ensure_cache() -> Path:
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        os.chmod(CACHE_DIR, 0o700)
    except OSError as exc:
        raise TunesError("The HoMo Tunes cache could not be created.") from exc
    return CACHE_DIR


def _itunes_preview_allowed(url: str) -> bool:
    try:
        parsed = urlparse(str(url or ""))
    except ValueError:
        return False
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower().rstrip(".")
    return (host == "audio-ssl.itunes.apple.com"
            or host.endswith(".itunes.apple.com")
            or host.endswith(".mzstatic.com")
            or host.endswith(".apple.com"))


def _seconds(value: Any) -> int:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, int(number))
