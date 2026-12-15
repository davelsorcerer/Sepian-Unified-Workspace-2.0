#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""homo_gary_plugin.py - DNA Labs · HoMo Sepian Games presents Gary the Crystal Grabber.

A Mario-style side-scrolling platformer that ships with Sepian as a
single self-contained HTML file (canvas 2D, no libraries, no build
step). The plugin does not try to run the game inside the chat - it
launches the HTML file in the desktop browser, where the keyboard and
WebAudio actually work.

Story: Eddie, a.k.a. Gary, a grumpy rock creature, needs all 18 crystals
in the cave to build enough magic to impress The Sorcerer Davel and
become his Apprentice. Will I, the Not-AI - the magicless son of
Sorceress Even Eva, Davel's ally - keeps swooping in to steal crystals
back off the count and taunt Gary about his mother.

Commands (via plugin.execute(command, args)):
    play     Launch the game in the default browser.
             args: new_window (bool, optional - hint only)
    status   Where the game file is, whether it is intact, and how many
             ledges / crystals / grumps the level currently defines.
             args: (none)
    path     Print the absolute path to the game file.
             args: (none)

Implements the SepianPlugin interface. Pure stdlib - webbrowser, os, re.
"""

from __future__ import annotations

import os
import re
import webbrowser
from typing import Any, Dict, List, Optional
from urllib.parse import quote

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import fallback
    SepianPlugin = object


PLUGIN_NAME = "HomoGaryPlugin"

GAME_FILENAME = "gary_the_crystal_grabber.html"

# Bundled next to this module so the plugin works no matter where the
# repo is checked out.
DEFAULT_GAME_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), GAME_FILENAME)

# Last-resort fallbacks, in order, if the bundled copy is missing.
FALLBACK_PATHS = (
    "/home/davel/game.html",
    os.path.join(os.path.expanduser("~"), "game.html"),
)

CONTROLS = "Left/Right or A/D move · Space/Up/W jump (hold higher) · R restart"

# Title screen flavour, reused by status and the voice hook.
TAGLINE = ("DNA Labs · HoMo Sepian Games presents Gary the Crystal Grabber — help Eddie "
           "the rock creature grab 18 crystals to impress The Sorcerer Davel.")


def _file_candidates() -> List[str]:
    out = [DEFAULT_GAME_PATH]
    out.extend(p for p in FALLBACK_PATHS if p not in out)
    return out


def _resolve_game_path() -> Optional[str]:
    """Return the first existing copy of the game, or None."""
    for path in _file_candidates():
        if os.path.isfile(path):
            return path
    return None


_LEDGE_RE = re.compile(r"\{\s*x:\s*(-?\d+(?:\.\d+)?)\s*,\s*y:", re.S)
_ENEMY_ROW_RE = re.compile(r"\[\s*\d+\s*,\s*\d+\s*\]")


def _pairs_before(text: str, marker: str) -> Optional[int]:
    """Count [a, b] pairs in the array literal that ends just before marker.

    The game builds arrays like ``[[0, 20], [23, 40]].forEach(...)``; the
    nearest ``[[`` before the marker is the start of that literal.
    """
    idx = text.find(marker)
    if idx < 0:
        return None
    start = text.rfind("[[", 0, idx)
    if start < 0:
        return None
    return len(re.findall(r"\[\s*-?[\d.]+\s*,\s*-?[\d.]+\s*\]",
                          text[start:idx]))


def _scan_level(path: str) -> Dict[str, Any]:
    """Read the shipped HTML and report the level's shape.

    Everything here is best-effort: the file is hand-written game code,
    so any parse failure just means the numbers are omitted from status
    instead of raising inside the host.
    """
    info: Dict[str, Any] = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError as exc:
        return {"scan_error": str(exc)}

    info["bytes"] = len(text.encode("utf-8", errors="replace"))
    info["lines"] = text.count("\n") + 1

    title = re.search(r"<title>(.*?)</title>", text, re.S)
    if title:
        info["title"] = title.group(1).strip()

    big = re.search(r'width="(\d+)"\s+height="(\d+)"', text)
    if big:
        info["canvas"] = f"{big.group(1)}x{big.group(2)}"

    platforms = re.search(r"const PLATFORMS = \[(.*?)\];", text, re.S)
    if platforms:
        info["ledges"] = len(_LEDGE_RE.findall(platforms.group(1)))

    islands = _pairs_before(text, ".forEach(([a, b])")
    if islands is not None:
        info["ground_islands"] = islands

    enemies = re.search(r"const ENEMY_DEFS = \[(.*?)\];", text, re.S)
    if enemies:
        info["grumps"] = len(_ENEMY_ROW_RE.findall(enemies.group(1)))

    extra = _pairs_before(text, ".forEach(([x, y]) => crystals.push")
    if extra is not None:
        info["ground_crystals"] = extra

    if "ledges" in info and "ground_crystals" in info:
        info["crystals_total"] = info["ledges"] + info["ground_crystals"]

    if "Sorceress Even Eva" in text:
        info["even_eva"] = True
    if "THIEF_TAUNTS" in text:
        info["thief_taunts"] = True
    return info


class HomoGaryPlugin(SepianPlugin if SepianPlugin is not object else object):
    """Launch Gary the Crystal Grabber from inside Sepian / HoMo."""

    def __init__(self) -> None:
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config: Dict[str, Any] = self.get_default_config()
        self.status_callback = None
        self.on_config_update()

    # ---- SepianPlugin contract ---------------------------------------- #

    def get_description(self) -> str:
        return ("DNA Labs · HoMo Sepian Games presents Gary the Crystal Grabber: a "
                "third-person 3D cave platformer about a crystal creature "
                "collecting crystals to become The Sorcerer Davel's "
                "apprentice, while Will I, the Not-AI, steals them back. "
                "Every ledge is an open old man's porch. Runs in WebGL in "
                "the browser.")

    def get_commands(self) -> List[str]:
        return ["play", "status", "path"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"game_path": ""}

    def on_config_update(self) -> None:
        cfg = self.config if isinstance(self.config, dict) else {}
        raw = cfg.get("game_path") or ""
        self._configured_path = str(raw).strip()

    def handle_voice_command(self, text: str) -> Optional[str]:
        """Catch 'play Gary' / 'open Gary the Crystal Grabber'."""
        if not text:
            return None
        t = text.lower().strip().rstrip("?!. ")
        if not t:
            return None
        triggers = (
            "play gary",
            "open gary",
            "start gary",
            "play gary the crystal grabber",
            "open gary the crystal grabber",
            "gary the crystal grabber",
            "play the crystal grabber",
        )
        if t not in triggers:
            return None
        result = self.execute("play", {})
        if result.get("ok"):
            return result.get("message")
        return result.get("error")

    # ---- Commands ------------------------------------------------------ #

    def _game_path(self) -> Optional[str]:
        if self._configured_path and os.path.isfile(self._configured_path):
            return self._configured_path
        return _resolve_game_path()

    def _cmd_path(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = self._game_path()
        if not path:
            return {
                "ok": False,
                "error": (f"Gary the Crystal Grabber is not installed. Expected "
                          f"{DEFAULT_GAME_PATH}"),
                "searched": _file_candidates(),
            }
        return {"ok": True, "path": path}

    def _cmd_status(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = self._game_path()
        if not path:
            return {
                "ok": False,
                "error": (f"Gary the Crystal Grabber is not installed. Expected "
                          f"{DEFAULT_GAME_PATH}"),
                "searched": _file_candidates(),
            }
        info = {"ok": True, "path": path, "controls": CONTROLS,
                "tagline": TAGLINE}
        info.update(_scan_level(path))
        return info

    def _cmd_play(self, args: Dict[str, Any]) -> Dict[str, Any]:
        path = self._game_path()
        if not path:
            return {
                "ok": False,
                "error": (f"Gary the Crystal Grabber is not installed. Expected "
                          f"{DEFAULT_GAME_PATH}"),
                "searched": _file_candidates(),
            }
        url = "file://" + quote(os.path.abspath(path))
        try:
            opened = webbrowser.open(url, new=2)
        except Exception as exc:  # never let the host crash
            return {"ok": False, "error": f"Could not open a browser: {exc}",
                    "path": path, "url": url}
        if not opened:
            return {
                "ok": False,
                "error": ("No browser accepted the game. Open it manually: "
                          f"{path}"),
                "path": path,
                "url": url,
            }
        self.notify_status("Opening Gary the Crystal Grabber")
        return {
            "ok": True,
            "path": path,
            "url": url,
            "controls": CONTROLS,
            "message": ("Opened Gary the Crystal Grabber in your browser. "
                        + CONTROLS),
        }

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        cmd = str(command or "").strip().lower()
        args = args if isinstance(args, dict) else {}
        try:
            if cmd in ("play", "launch", "open", "start"):
                return self._cmd_play(args)
            if cmd in ("status", "info"):
                return self._cmd_status(args)
            if cmd == "path":
                return self._cmd_path(args)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {
            "ok": False,
            "error": (f"Unknown HomoGaryPlugin command {command!r}. "
                      "Available: play, status, path"),
        }


if __name__ == "__main__":  # smoke test: python plugins/homo_gary_plugin.py
    plugin = HomoGaryPlugin()
    print(plugin.get_description())
    print("Commands:", plugin.get_commands())
    print("Status:", plugin.execute("status", {}))
    print("Path:  ", plugin.execute("path", {}))
