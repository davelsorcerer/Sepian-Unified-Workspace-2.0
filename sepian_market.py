#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HoMo Market: the app list for the HoMo Phone Market screen.

The list holds only Sepian's own Android apps: HoMo Phone, HoMo Rainbow,
Little Tom's Big Tape, and the HoMo Tunes, HoMo Vision and HoMo Write
screens that come inside HoMo Phone.  No other apps are listed.

Nothing here installs an app.  The phone downloads the APK from
sepian6.com and Android asks the owner to install it.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

VERSION = "4.12"
PAGE_DEFAULT = 40
PAGE_MAX = 100

_LOCK = threading.RLock()

PROJECT_ROOT = Path(__file__).resolve().parent
WEB_DIR = PROJECT_ROOT / "web"


def public_url() -> str:
    """The public site that serves the APK files."""
    return os.environ.get("SEPIAN_MARKET_PUBLIC",
                          "https://sepian6.com").rstrip("/")


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _own_apps() -> list:
    """The Sepian apps, in the order the Market screen shows them."""
    base = public_url()
    apps = [
        {
            "id": "com.sepian.owner",
            "name": "HoMo Phone",
            "summary": "The home screen for Sepian: Adam, the dock, HoMo "
                       "Browser, HoMo Market, HoMo Tunes, HoMo Vision, "
                       "HoMo Write and directions.",
            "version": VERSION,
            "apk": base + "/sepian-owner.apk",
            "file": PROJECT_ROOT / "android" / "Owner" / "dist"
                    / "SepianOwner.apk",
            "icon": base + "/static/icons/icon-192.png",
            "icon2": "",
            "category": "HoMo Phone",
        },
        {
            "id": "com.sepian.wizlights",
            "name": "HoMo Rainbow",
            "summary": "Control the WiZ bulbs on your Wi-Fi, pick a colour, "
                       "and run light effects.",
            "version": "1.8",
            "apk": base + "/static/homo-rainbow.apk",
            "file": WEB_DIR / "homo-rainbow.apk",
            "icon": "",
            "icon2": "",
            "category": "Sepian",
        },
        {
            "id": "com.sepian.tapemeasure",
            "name": "Little Tom's Big Tape",
            "summary": "Turn your phone into a ruler. Measure small things "
                       "on the screen, or big things from a photo, with or "
                       "without a bank card.",
            "version": "1.1",
            "apk": base + "/static/tape-measure.apk",
            "file": WEB_DIR / "tape-measure.apk",
            "icon": "",
            "icon2": "",
            "category": "Sepian",
        },
        {
            "id": "com.sepian.owner",
            "activity": "com.sepian.owner.TunesActivity",
            "name": "HoMo Tunes",
            "summary": "Search for a song and play music. Comes inside "
                       "HoMo Phone.",
            "version": VERSION,
            "apk": base + "/sepian-owner.apk",
            "file": PROJECT_ROOT / "android" / "Owner" / "dist"
                    / "SepianOwner.apk",
            "icon": base + "/static/tunes-mark.png",
            "icon2": "",
            "category": "HoMo Phone",
        },
        {
            "id": "com.sepian.owner",
            "activity": "com.sepian.owner.VisionActivity",
            "name": "HoMo Vision",
            "summary": "Play your audio, video and images. Comes inside "
                       "HoMo Phone.",
            "version": VERSION,
            "apk": base + "/sepian-owner.apk",
            "file": PROJECT_ROOT / "android" / "Owner" / "dist"
                    / "SepianOwner.apk",
            "icon": base + "/static/vision-mark.png",
            "icon2": "",
            "category": "HoMo Phone",
        },
        {
            "id": "com.sepian.owner",
            "activity": "com.sepian.owner.WriteActivity",
            "name": "HoMo Write",
            "summary": "Write and save documents. Comes inside HoMo Phone.",
            "version": VERSION,
            "apk": base + "/sepian-owner.apk",
            "file": PROJECT_ROOT / "android" / "Owner" / "dist"
                    / "SepianOwner.apk",
            "icon": "",
            "icon2": "",
            "category": "HoMo Phone",
        },
    ]
    for app in apps:
        app["size"] = _size(app.pop("file"))
        app.setdefault("activity", "")
    return apps


def apps() -> list:
    """The whole app list. It is small, so it is built on each call."""
    return _own_apps()


def search(query: str = "", offset: int = 0, limit: int = PAGE_DEFAULT) -> dict:
    """Find a Sepian app by name, summary or package name."""
    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = PAGE_DEFAULT
    limit = min(PAGE_MAX, max(1, limit))
    words = [w for w in str(query or "").lower().split() if w]
    catalog = apps()
    if words:
        hits = [a for a in catalog
                if all(w in (a["name"] + " " + a["summary"] + " "
                             + a["id"]).lower() for w in words)]
        first = str(query or "").strip().lower()

        def rank(a):
            name = a["name"].lower()
            if name.startswith(first):
                level = 0
            elif first in name:
                level = 1
            else:
                level = 2
            return (level, name, a["id"])

        hits.sort(key=rank)
    else:
        hits = catalog
    return {
        "ok": True,
        "total": len(hits),
        "offset": offset,
        "apps": hits[offset:offset + limit],
    }


def warm() -> None:
    """No download is needed for the Sepian app list; kept for the server."""
    return None
