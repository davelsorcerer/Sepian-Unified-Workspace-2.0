#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Settings for the HoMo Phone home launcher.

The HoMo Phone Android app (android/Owner) reads these settings from
``/api/launcher`` every few seconds, so Adam and the owner can change the
same launcher: its rotation, what is on screen and its colors.

The settings live in one small JSON file in the private server folder
(``~/sepian_server_mount/launcher.json``), next to Adam's telephone line
settings.  Every value is cleaned here before it is saved, so a bad value
from a model or a page cannot break the launcher.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

ORIENTATIONS = ("auto", "portrait", "landscape")
THEMES = ("midnight", "ocean", "aurora", "ember", "mono")
DOCK_ITEMS = ("home", "owner", "apps", "browser", "market", "tunes", "vision", "write", "phone", "messages", "messenger", "gmail", "settings")
WALLPAPER_MOTIONS = ("still", "calm", "active")
WALLPAPER_MOODS = ("calm", "happy", "sleep")
COLOR_KEYS = ("bg", "dock_color", "accent", "text")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_LOCK = threading.RLock()


def home() -> Path:
    """Where the private launcher file lives (tests can redirect this)."""
    override = os.environ.get("SEPIAN_LAUNCHER_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(os.path.expanduser("~/sepian_server_mount"))


def config_path() -> Path:
    return home() / "launcher.json"


def defaults() -> dict:
    return {
        "orientation": "auto",
        "fullscreen": True,
        "keep_awake": True,
        "clock": True,
        "theme": "midnight",
        "bg": "",
        "dock_color": "",
        "accent": "",
        "text": "",
        "bg_adam": True,
        "adam_lock": True,
        "adam_wake": True,
        "wp_clock": True,
        "wp_motion": "calm",
        "wp_mood": "calm",
        "browser_dock": True,
        "market_dock": True,
        "homo_apps_dock": True,
        "dock_items": list(DOCK_ITEMS),
    }


def _bool(value, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    raw = str(value or "").strip().lower()
    if raw in ("1", "true", "on", "yes"):
        return True
    if raw in ("0", "false", "off", "no"):
        return False
    return fallback


def _color(value, fallback: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if HEX_RE.match(raw):
        return raw.lower()
    # Allow "49a8ff" without the hash.
    if HEX_RE.match("#" + raw):
        return ("#" + raw).lower()
    return fallback


def _dock(value, fallback: list) -> list:
    if isinstance(value, str):
        value = [part.strip() for part in value.split(",")]
    if not isinstance(value, (list, tuple)):
        return list(fallback)
    items = []
    for entry in value:
        item = str(entry or "").strip().lower()
        if item in DOCK_ITEMS and item not in items:
            items.append(item)
    if not items:
        # An empty dock would hide the only way back to the controls.
        return list(fallback) or list(DOCK_ITEMS)
    return items


def sanitize(raw, base=None) -> dict:
    """Merge raw values onto base (or the defaults) and clean them."""
    clean = defaults()
    if isinstance(base, dict):
        clean.update(sanitize(base))
    raw = raw if isinstance(raw, dict) else {}
    if "orientation" in raw:
        value = str(raw.get("orientation") or "").strip().lower()
        if value in ORIENTATIONS:
            clean["orientation"] = value
    if "theme" in raw:
        value = str(raw.get("theme") or "").strip().lower()
        if value in THEMES:
            clean["theme"] = value
    for key in ("fullscreen", "keep_awake", "clock", "bg_adam", "adam_lock", "adam_wake", "wp_clock", "browser_dock", "market_dock", "homo_apps_dock"):
        if key in raw:
            clean[key] = _bool(raw.get(key), bool(clean[key]))
    if "wp_motion" in raw:
        value = str(raw.get("wp_motion") or "").strip().lower()
        if value in WALLPAPER_MOTIONS:
            clean["wp_motion"] = value
    if "wp_mood" in raw:
        value = str(raw.get("wp_mood") or "").strip().lower()
        if value in WALLPAPER_MOODS:
            clean["wp_mood"] = value
    for key in COLOR_KEYS:
        if key in raw:
            clean[key] = _color(raw.get(key), str(clean.get(key) or ""))
    if "dock_items" in raw:
        clean["dock_items"] = _dock(raw.get("dock_items"), clean["dock_items"])
    elif "dock" in raw:
        clean["dock_items"] = _dock(raw.get("dock"), clean["dock_items"])
    return clean


def load_config() -> dict:
    path = config_path()
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    if isinstance(stored, dict) and stored and "browser_dock" not in stored:
        # Settings saved before the Browser button existed: put it on the
        # dock once. After that the owner can move it like any other button.
        dock = stored.get("dock_items", stored.get("dock"))
        if dock is not None:
            items = _dock(dock, list(DOCK_ITEMS))
            if "browser" not in items:
                items = [name for name in DOCK_ITEMS if name in items or name == "browser"]
                stored["dock_items"] = items
                stored.pop("dock", None)
            stored["browser_dock"] = True
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(stored, indent=2), encoding="utf-8")
                os.replace(tmp, path)
            except OSError:
                pass
    if isinstance(stored, dict) and stored and "market_dock" not in stored:
        # Settings saved before HoMo Market existed: put its button on the
        # dock once. After that the owner can move it like any other button.
        dock = stored.get("dock_items", stored.get("dock"))
        if dock is not None:
            items = _dock(dock, list(DOCK_ITEMS))
            if "market" not in items:
                items = [name for name in DOCK_ITEMS
                         if name in items or name == "market"]
                stored["dock_items"] = items
                stored.pop("dock", None)
            stored["market_dock"] = True
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(stored, indent=2), encoding="utf-8")
                os.replace(tmp, path)
            except OSError:
                pass
    if isinstance(stored, dict) and stored and "homo_apps_dock" not in stored:
        # Settings saved before HoMo Tunes, Vision and Write existed: put
        # their buttons on the dock once. After that the owner can move them
        # like any other button.
        dock = stored.get("dock_items", stored.get("dock"))
        if dock is not None:
            items = _dock(dock, list(DOCK_ITEMS))
            for add in ("tunes", "vision", "write"):
                if add not in items:
                    items.append(add)
            items = [name for name in DOCK_ITEMS if name in items]
            stored["dock_items"] = items
            stored.pop("dock", None)
            stored["homo_apps_dock"] = True
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(path.name + f".tmp{os.getpid()}")
                tmp.write_text(json.dumps(stored, indent=2), encoding="utf-8")
                os.replace(tmp, path)
            except OSError:
                pass
    return sanitize(stored, None)


def save_config(updates: dict) -> dict:
    """Change the keys in updates; every other key keeps its value."""
    with _LOCK:
        current = load_config()
        merged = sanitize(updates if isinstance(updates, dict) else {},
                          current)
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(merged, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        return merged


def reset_config() -> dict:
    with _LOCK:
        return save_config(defaults())


def state() -> dict:
    return {
        "ok": True,
        "config": load_config(),
        "orientations": list(ORIENTATIONS),
        "themes": list(THEMES),
        "dock_items": list(DOCK_ITEMS),
        "wallpaper_motions": list(WALLPAPER_MOTIONS),
        "wallpaper_moods": list(WALLPAPER_MOODS),
    }
