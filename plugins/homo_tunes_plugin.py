#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_tunes_plugin.py - approval-gated internet music in HoMo Tunes.

Adam looks a song up on the internet, shows the result in the approval dialog,
and only opens HoMo Tunes after the user approves. YouTube tracks are played
by the web app from its own cache; iTunes results fall back to their preview.
"""

from __future__ import annotations

from typing import Any, Dict, List

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import fallback
    SepianPlugin = object

from homo_tunes import TunesError, search_tracks


class HomoTunesPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Find a song online and open HoMo Tunes at it after approval."""

    def __init__(self) -> None:
        super().__init__()
        self.name = "HomoTunesPlugin"
        self._app = None
        self._approval_callback = None
        self.config = self.get_default_config()
        self.on_config_update()

    # ------------------------------------------------------------------
    # SepianPlugin contract
    # ------------------------------------------------------------------

    def get_description(self) -> str:
        return (
            "Looks up a song on the internet and opens HoMo Tunes at the "
            "result. YouTube gives full playback when yt-dlp is available; "
            "iTunes previews are used as a no-key fallback. Every request "
            "needs approval."
        )

    def get_commands(self) -> List[str]:
        return ["play_song"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"max_results": 5}

    def on_config_update(self) -> None:
        cfg = self.config if isinstance(self.config, dict) else {}
        try:
            self.max_results = max(1, min(10, int(cfg.get("max_results", 5) or 5)))
        except (TypeError, ValueError):
            self.max_results = 5

    def set_app(self, app) -> None:
        self._app = app

    def set_approval_callback(self, callback) -> None:
        self._approval_callback = callback

    # ------------------------------------------------------------------
    # Command
    # ------------------------------------------------------------------

    def _cmd_play_song(self, args: Dict[str, Any]) -> Dict[str, Any]:
        query = None
        for name in ("query", "q", "song", "title", "track", "artist"):
            value = args.get(name)
            if value is not None and str(value).strip():
                query = str(value).strip()
                break
        if not query:
            return {
                "ok": False,
                "error": "A song name or artist is required (use args.query).",
            }

        try:
            search = search_tracks(query, limit=self.max_results)
        except TunesError as exc:
            return {"ok": False, "error": str(exc), "query": query}
        except Exception as exc:
            return {
                "ok": False,
                "error": f"HoMo Tunes search failed: {exc}",
                "query": query,
            }

        rows = search.get("results") if isinstance(search, dict) else None
        if not rows:
            return {
                "ok": False,
                "error": f"No song matched {query!r}.",
                "query": query,
            }
        track = dict(rows[0])
        title = str(track.get("title") or "that song")
        artist = str(track.get("artist") or "")
        preview = bool(track.get("preview"))

        app = self._app
        if app is None or not callable(getattr(app, "publish", None)):
            return {
                "ok": False,
                "error": (
                    "HoMo Tunes is available in the Sepian web interface. "
                    "Open Sepian in a browser first."
                ),
                "track": track,
            }
        hub = getattr(app, "hub", None)
        clients = getattr(hub, "clients", None)
        if clients is not None and not clients:
            return {
                "ok": False,
                "error": "Open Sepian in a browser before asking for HoMo Tunes.",
                "track": track,
            }

        callback = self._approval_callback
        if not callable(callback):
            return {
                "ok": False,
                "error": "HoMo Tunes needs the approval dialog, which is not available.",
                "track": track,
            }

        display = f"{title} by {artist}" if artist else title
        rationale = "Look up and play this song in HoMo Tunes."
        if preview:
            rationale += " This result is a 30-second iTunes preview."
        try:
            decision = callback({
                "kind": "homo_tunes",
                "track": track,
                "cmd": f"Play {display} in HoMo Tunes",
                "rationale": rationale,
            })
        except Exception as exc:
            return {
                "ok": False,
                "error": f"HoMo Tunes approval failed: {exc}",
                "track": track,
            }
        if (not isinstance(decision, dict)
                or not decision.get("ok")
                or str(decision.get("decision") or "").lower()
                not in ("approve", "approved", "sticky")):
            return {
                "ok": False,
                "error": "Opening HoMo Tunes was denied.",
                "decision": (decision or {}).get("decision", "deny")
                if isinstance(decision, dict) else "deny",
                "track": track,
            }

        try:
            app.publish({"type": "open_tunes", "track": track})
        except Exception as exc:
            return {
                "ok": False,
                "error": f"Could not open HoMo Tunes: {exc}",
                "track": track,
            }

        self.notify_status(f"Opening HoMo Tunes: {display}")
        return {
            "ok": True,
            "track": track,
            "message": (
                f"Opened {'a preview of ' if preview else ''}{display} "
                "in HoMo Tunes."
            ),
        }

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        if cmd in ("play_song", "play", "open"):
            return self._cmd_play_song(args)
        return {
            "ok": False,
            "error": (
                f"Unknown HomoTunesPlugin command {command!r}. "
                "Available: play_song"
            ),
        }


if __name__ == "__main__":  # smoke test
    plugin = HomoTunesPlugin()
    print(plugin.get_description())
    print(plugin.get_commands())
