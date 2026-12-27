#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""The owner's phone location and directions for the HoMo Phone app.

The HoMo Phone Android app (android/Owner) reads the GPS position on the
phone and sends it to ``/api/location`` while the owner site is open.  Adam
reads the newest position with the NavigationPlugin and asks the phone to
open turn-by-turn directions by writing a request that the app collects
from ``/api/navigation``.

The data lives in two small JSON files in the private server folder
(``~/sepian_server_mount``), next to the launcher settings.  Every value
is cleaned here before it is saved, so a bad value from a model or a page
cannot break the phone.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path

MODES = ("drive", "walk", "bike", "transit")
_MODE_ALIASES = {
    "drive": "drive", "driving": "drive", "d": "drive", "car": "drive",
    "walk": "walk", "walking": "walk", "w": "walk", "foot": "walk",
    "bike": "bike", "biking": "bike", "bicycle": "bike",
    "bicycling": "bike", "cycle": "bike", "cycling": "bike", "b": "bike",
    "transit": "transit", "bus": "transit", "train": "transit",
    "r": "transit",
}
MAX_TO_CHARS = 300

_LOCK = threading.RLock()


def home() -> Path:
    """Where the private location files live (tests can redirect this)."""
    override = os.environ.get("SEPIAN_NAVIGATION_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(os.path.expanduser("~/sepian_server_mount"))


def location_path() -> Path:
    return home() / "phone_location.json"


def navigation_path() -> Path:
    return home() / "phone_navigation.json"


def _read(path: Path, fallback):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback
    return data if isinstance(data, dict) else fallback


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _number(value, low=None, high=None):
    """A finite number in range, or None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if low is not None and number < low:
        return None
    if high is not None and number > high:
        return None
    return number


def normalize_mode(value) -> str:
    raw = str(value or "").strip().lower()
    return _MODE_ALIASES.get(raw, "drive")


def save_location(raw) -> dict:
    """Keep the newest GPS fix from the phone and return the clean copy."""
    raw = raw if isinstance(raw, dict) else {}
    lat = _number(raw.get("lat"), -90.0, 90.0)
    lon = _number(raw.get("lon"), -180.0, 180.0)
    if lat is None or lon is None:
        raise ValueError("lat and lon are needed (degrees)")
    clean = {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "at": round(time.time(), 3),
    }
    for key, low, high in (("accuracy", 0.0, 1000000.0),
                           ("heading", 0.0, 360.0),
                           ("speed", 0.0, 1000.0),
                           ("altitude", -1000.0, 100000.0)):
        value = _number(raw.get(key), low, high)
        if value is not None:
            clean[key] = round(value, 2)
    provider = str(raw.get("provider") or "").strip().lower()[:24]
    if provider:
        clean["provider"] = provider
    with _LOCK:
        _write(location_path(), clean)
    return clean


def latest_location(now=None) -> dict | None:
    """The newest GPS fix, with its age in seconds, or None."""
    with _LOCK:
        stored = _read(location_path(), None)
    if not stored:
        return None
    lat = _number(stored.get("lat"), -90.0, 90.0)
    lon = _number(stored.get("lon"), -180.0, 180.0)
    if lat is None or lon is None:
        return None
    at = _number(stored.get("at")) or 0.0
    age = max(0.0, (time.time() if now is None else now) - at)
    out = dict(stored)
    out["lat"] = lat
    out["lon"] = lon
    out["age_s"] = round(age, 1)
    return out


def request_navigation(to="", lat=None, lon=None, mode="drive",
                       route=None) -> dict:
    """Ask the phone to guide the owner to a place or a point.

    ``route`` is a Mapbox route from :mod:`sepian_routing`.  With a route
    the phone shows Adam's own navigation screen and Adam speaks each
    turn; without one the phone opens its maps app instead.
    """
    label = " ".join(str(to or "").split())[:MAX_TO_CHARS]
    lat_num = _number(lat, -90.0, 90.0)
    lon_num = _number(lon, -180.0, 180.0)
    if not label and (lat_num is None or lon_num is None):
        raise ValueError("say where to go (to) or give lat and lon")
    request = {
        "id": secrets.token_hex(6),
        "to": label,
        "mode": normalize_mode(mode),
        "at": round(time.time(), 3),
    }
    if lat_num is not None and lon_num is not None:
        request["lat"] = round(lat_num, 6)
        request["lon"] = round(lon_num, 6)
    route = clean_route(route)
    if route:
        request["route"] = route
        request["to"] = route.get("destination", {}).get("name") or label
        request["mode"] = route.get("mode") or request["mode"]
    with _LOCK:
        stored = _read(navigation_path(), {})
        stored["pending"] = request
        # A new request replaces the old route at once, so the phone's
        # navigation screen cannot keep an old route from the last trip.
        stored["active"] = None
        _write(navigation_path(), stored)
    return dict(request)


def clean_route(route):
    """A route the phone can trust, or None when it is not one."""
    if not isinstance(route, dict) or not route.get("steps"):
        return None
    geometry = route.get("geometry")
    if not isinstance(geometry, list) or len(geometry) < 2:
        return None
    return route


def set_active_route(route) -> dict:
    """Swap the route the navigation screen is using, without a new request.

    A new way after leaving the road must not look like a new directions
    request: the launcher would open the screen again from the start.
    """
    route = clean_route(route)
    if not route:
        return {}
    dest = route.get("destination") or {}
    with _LOCK:
        stored = _read(navigation_path(), {})
        base = stored.get("active") if isinstance(stored.get("active"), dict) else {}
        if not base.get("id"):
            base = {"id": secrets.token_hex(6)}
        item = dict(base)
        item["to"] = str(dest.get("name") or base.get("to") or "")[:MAX_TO_CHARS]
        item["mode"] = route.get("mode") or base.get("mode") or "drive"
        item["at"] = round(time.time(), 3)
        item["route"] = route
        stored["active"] = item
        _write(navigation_path(), stored)
    return dict(item)


def active_navigation(max_age_s=6 * 3600, now=None) -> dict:
    """The route the phone should be guiding, or {} when there is none.

    The phone acknowledges a request as soon as Adam's screen opens, and
    the screen asks for the route a moment later.  So an acknowledged
    request with a route stays active until the next request or stop.
    """
    with _LOCK:
        stored = _read(navigation_path(), {})
    for source in (stored.get("pending"), stored.get("active")):
        if not isinstance(source, dict) or not source.get("id"):
            continue
        route = clean_route(source.get("route"))
        if not route:
            continue
        at = _number(source.get("at")) or 0.0
        age = max(0.0, (time.time() if now is None else now) - at)
        if age > max_age_s:
            continue
        out = dict(source)
        out["age_s"] = round(age, 1)
        out["acknowledged"] = source is stored.get("active")
        return out
    return {}


def pending_navigation() -> dict | None:
    with _LOCK:
        stored = _read(navigation_path(), {})
    pending = stored.get("pending")
    if not isinstance(pending, dict) or not pending.get("id"):
        return None
    return dict(pending)


def acknowledge_navigation(request_id, ok=True) -> dict:
    """The phone reports that it opened (or could not open) the request."""
    rid = str(request_id or "").strip()
    with _LOCK:
        stored = _read(navigation_path(), {})
        pending = stored.get("pending")
        had_route = False
        to = ""
        mode = ""
        steps = 0
        req_at = 0.0
        if isinstance(pending, dict) and rid and pending.get("id") == rid:
            route = clean_route(pending.get("route"))
            had_route = bool(route)
            to = str(pending.get("to") or "")[:120]
            mode = str(pending.get("mode") or "")
            steps = len((route or {}).get("steps") or [])
            req_at = _number(pending.get("at")) or 0.0
            stored["pending"] = None
            if route:
                # Keep the route for Adam's navigation screen, which asks
                # for it a moment after the acknowledgement.
                stored["active"] = pending
        opened_at = _number(stored.get("guide_opened_at")) or 0.0
        stored["last"] = {"id": rid, "ok": bool(ok),
                          "at": round(time.time(), 3),
                          "had_route": had_route, "to": to, "mode": mode,
                          "steps": steps,
                          "guide_opened": bool(opened_at and opened_at >= req_at
                                               and req_at > 0)}
        _write(navigation_path(), stored)
    print("[NAV] phone acked " + str(rid) + " ok=" + str(bool(ok))
          + " had_route=" + str(had_route) + " steps=" + str(steps)
          + " guide_opened=" + str(stored["last"]["guide_opened"]),
          flush=True)
    return {"ok": True}


def note_guide_opened(user_agent="") -> None:
    """The phone asked for Adam's navigation page (a new app, version 4.8+)."""
    with _LOCK:
        stored = _read(navigation_path(), {})
        stored["guide_opened_at"] = round(time.time(), 3)
        stored["guide_agent"] = str(user_agent or "")[:160]
        _write(navigation_path(), stored)
    print("[NAV] navigation page opened by " + str(user_agent or "")[:90],
          flush=True)


def note_guide_route_fetch() -> None:
    """The navigation page asked for the active route."""
    with _LOCK:
        stored = _read(navigation_path(), {})
        stored["guide_route_at"] = round(time.time(), 3)
        _write(navigation_path(), stored)


def cancel_navigation() -> dict:
    with _LOCK:
        stored = _read(navigation_path(), {})
        stored["pending"] = None
        stored["active"] = None
        _write(navigation_path(), stored)
    return {"ok": True}


def state() -> dict:
    return {
        "ok": True,
        "location": latest_location(),
        "navigation": pending_navigation(),
        "modes": list(MODES),
    }
