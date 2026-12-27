#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mapbox routes for Adam's own navigation screen.

Adam guides the owner on the phone himself: the route comes from Mapbox,
the turn lines are made into Adam's own voice, and the HoMo Phone app
(android/Owner) shows the map and speaks each turn.

The Mapbox token is a public token (``pk.``).  It is read from, in order:

1. the ``MAPBOX_TOKEN`` environment variable,
2. ``~/sepian_server_mount/mapbox.json`` with ``{"token": "pk...."}``,
3. ``~/sepian_server_mount/mapbox_token`` (the token on one line).

No token means no route: every call raises :class:`NoToken`, and Adam
falls back to opening the phone's maps app.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import requests

MAP_STYLE = "mapbox://styles/mapbox/streets-v12"
TIMEOUT_S = 12

# Adam speaks far, then near, like a car navigation voice.  Mapbox makes
# these lines itself ("In 200 feet, turn left onto Main Street.").
_PROFILES = {
    "drive": "mapbox/driving-traffic",
    "walk": "mapbox/walking",
    "bike": "mapbox/cycling",
    # Mapbox has no public transit profile. A car route is the closest
    # honest answer, and the owner can still see the streets.
    "transit": "mapbox/driving",
}
MAX_SAY_CHARS = 220


class NoToken(RuntimeError):
    """There is no Mapbox token on this machine."""


class RoutingError(RuntimeError):
    """Mapbox answered, but not with a route."""


def home() -> Path:
    override = os.environ.get("SEPIAN_NAVIGATION_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(os.path.expanduser("~/sepian_server_mount"))


def token() -> str:
    """The Mapbox public token, or "" when it is not set."""
    env = (os.environ.get("MAPBOX_TOKEN") or "").strip()
    if env:
        return env
    folder = home()
    try:
        data = json.loads((folder / "mapbox.json").read_text(encoding="utf-8"))
        value = str((data or {}).get("token") or "").strip() \
            if isinstance(data, dict) else ""
        if value:
            return value
    except (OSError, ValueError):
        pass
    try:
        value = (folder / "mapbox_token").read_text(encoding="utf-8").strip()
        if value:
            return value
    except OSError:
        pass
    return ""


def have_token() -> bool:
    return bool(token())


def _get(url: str, params: dict) -> dict:
    try:
        resp = requests.get(url, params=params, timeout=TIMEOUT_S,
                            headers={"User-Agent": "SepianHoMoPhone/1.0"})
    except requests.RequestException as exc:
        raise RoutingError(f"the map service did not answer ({exc.__class__.__name__})")
    try:
        data = resp.json()
    except ValueError:
        raise RoutingError(f"the map service sent a bad answer ({resp.status_code})")
    if resp.status_code != 200:
        message = ""
        if isinstance(data, dict):
            message = str(data.get("message") or "")
        raise RoutingError(message or f"the map service said {resp.status_code}")
    return data if isinstance(data, dict) else {}


def geocode(query: str, near=None) -> dict:
    """Turn an address or place name into a point.

    ``near`` is (lat, lon) and makes Mapbox prefer places close to the
    phone.  Returns ``{"name", "lat", "lon"}``.
    """
    key = token()
    if not key:
        raise NoToken("no Mapbox token")
    text = " ".join(str(query or "").split())[:300]
    if not text:
        raise RoutingError("no address was given")
    from urllib.parse import quote
    params = {"limit": 1, "language": "en", "access_token": key}
    if near and len(near) == 2:
        params["proximity"] = f"{near[1]:.6f},{near[0]:.6f}"
    data = _get("https://api.mapbox.com/geocoding/v5/mapbox.places/"
                + quote(text, safe="") + ".json", params)
    features = data.get("features") or []
    if not features:
        raise RoutingError(f"I could not find {text} on the map")
    center = features[0].get("center") or []
    if len(center) != 2:
        raise RoutingError(f"I could not place {text} on the map")
    return {
        "name": str(features[0].get("place_name") or text)[:200],
        "lat": round(float(center[1]), 6),
        "lon": round(float(center[0]), 6),
    }


def _short(text: str) -> str:
    """The first two sentences of a spoken line, so a clip stays short."""
    line = " ".join(str(text or "").split())
    parts = line.split(". ")
    if len(parts) > 2:
        line = ". ".join(parts[:2]).rstrip(".") + "."
    return line[:MAX_SAY_CHARS]


def build_route(to: str = "", lat=None, lon=None, mode: str = "drive",
                origin=None) -> dict:
    """A full route for the phone: line, steps and the lines Adam says.

    ``origin`` is (lat, lon); when it is None the phone's newest GPS fix
    from :mod:`sepian_navigation` is used.  Raises :class:`NoToken` or
    :class:`RoutingError` with a plain message.
    """
    import sepian_navigation

    key = token()
    if not key:
        raise NoToken("no Mapbox token")

    mode = sepian_navigation.normalize_mode(mode)
    profile = _PROFILES.get(mode, _PROFILES["drive"])

    if origin is None:
        here = sepian_navigation.latest_location()
        if not here:
            raise RoutingError("the phone has not shared its location yet")
        origin = (here["lat"], here["lon"])
    o_lat, o_lon = float(origin[0]), float(origin[1])

    dest = None
    if lat is not None and lon is not None:
        try:
            dest = {"name": "", "lat": round(float(lat), 6),
                    "lon": round(float(lon), 6)}
        except (TypeError, ValueError):
            dest = None
    if dest is None:
        dest = geocode(to, near=(o_lat, o_lon))
    elif str(to or "").strip():
        dest["name"] = " ".join(str(to).split())[:200]
    if not dest.get("name"):
        dest["name"] = f"{dest['lat']:.5f}, {dest['lon']:.5f}"

    data = _get(
        f"https://api.mapbox.com/directions/v5/{profile}/"
        f"{o_lon:.6f},{o_lat:.6f};{dest['lon']:.6f},{dest['lat']:.6f}",
        {"alternatives": "false", "geometries": "geojson", "steps": "true",
         "voice_instructions": "true", "banner_instructions": "true",
         "overview": "full", "language": "en", "access_token": key})
    routes = data.get("routes") or []
    if not routes:
        raise RoutingError("the map service found no way there")
    route = routes[0]
    coordinates = ((route.get("geometry") or {}).get("coordinates") or [])
    if len(coordinates) < 2:
        raise RoutingError("the map service sent no line to draw")
    legs = route.get("legs") or [{}]
    raw_steps = (legs[0].get("steps") or []) if legs else []

    total = float(route.get("distance") or 0.0)
    steps = []
    along = 0.0
    for index, step in enumerate(raw_steps):
        maneuver = step.get("maneuver") or {}
        location = maneuver.get("location") or []
        distance = float(step.get("distance") or 0.0)
        along += distance
        say = []
        for line in step.get("voiceInstructions") or []:
            text = _short(line.get("announcement") or "")
            if not text:
                continue
            try:
                offset = float(line.get("distanceAlongGeometry") or 0.0)
            except (TypeError, ValueError):
                offset = 0.0
            remaining = max(0.0, total - (along - distance) - offset)
            say.append({"r": round(remaining, 1), "text": text})
        primary = ((step.get("bannerInstructions") or [{}])[0]
                   .get("primary") or {})
        text = (primary.get("text") or maneuver.get("instruction")
                or step.get("name") or "")
        steps.append({
            "i": index,
            "text": " ".join(str(text).split())[:200],
            "name": " ".join(str(step.get("name") or "").split())[:120],
            "type": str(maneuver.get("type") or ""),
            "modifier": str(maneuver.get("modifier") or ""),
            "distance_m": round(distance, 1),
            "at_m": round(along, 1),
            "location": [round(float(location[0]), 6),
                         round(float(location[1]), 6)]
            if len(location) == 2 else None,
            "say": say,
        })

    return {
        "ok": True,
        "source": "mapbox",
        "profile": profile,
        "mode": mode,
        "destination": dest,
        "origin": {"lat": round(o_lat, 6), "lon": round(o_lon, 6)},
        "distance_m": round(total, 1),
        "duration_s": round(float(route.get("duration") or 0.0), 1),
        "geometry": [[round(float(p[0]), 6), round(float(p[1]), 6)]
                     for p in coordinates if len(p) == 2],
        "steps": steps,
        "created": round(time.time(), 3),
    }


def say_lines(route: dict) -> list:
    """Every line Adam will speak on this route, in order, without repeats."""
    seen = set()
    lines = []
    for step in (route or {}).get("steps") or []:
        for entry in step.get("say") or []:
            text = str(entry.get("text") or "")
            if text and text not in seen:
                seen.add(text)
                lines.append(text)
    return lines
