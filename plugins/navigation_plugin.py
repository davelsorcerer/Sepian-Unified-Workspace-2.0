#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""navigation_plugin.py -- Adam reads the phone GPS and opens directions.

The owner's HoMo Phone app (android/Owner) sends the phone's GPS position
to the owner site (``/api/location``) and collects directions requests
(``/api/navigation``).  This file is only the tool surface:

Commands:
  where     args: {} -- the phone's newest latitude, longitude, accuracy
            and age, with a map link.
  navigate  args: to (address or place name) or lat + lon, and optional
            mode (drive, walk, bike, transit).  Opens turn-by-turn
            directions in the phone's maps app (Google Maps when it is
            on the phone).  Google Maps uses the phone GPS itself.
  stop      args: {} -- cancels a directions request before the phone
            opens it.

If the phone has not shared a position yet, ``where`` says so: the owner
must open HoMo Phone and allow location.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

try:
    from sepian_plugin import SepianPlugin
except Exception:  # pragma: no cover - standalone import
    SepianPlugin = object

import sepian_navigation
import sepian_routing
import sepian_nav_voice


PLUGIN_NAME = "NavigationPlugin"


class NavigationPlugin(SepianPlugin):
    """The owner phone's GPS position and turn-by-turn directions."""

    def __init__(self) -> None:
        super().__init__()
        self.name = PLUGIN_NAME
        self.enabled = True
        self.config = self.get_default_config()

    # -- SepianPlugin surface ------------------------------------------

    def get_description(self) -> str:
        return ("The owner's phone GPS location and directions. Adam can "
                "read where the phone is and open turn-by-turn directions "
                "to a place on the phone with Google Maps.")

    def get_commands(self) -> List[str]:
        return ["where", "navigate", "stop"]

    def get_default_config(self) -> Dict[str, Any]:
        return {"enabled": True}

    # -- commands -------------------------------------------------------

    def execute(self, command: str,
                args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        args = args if isinstance(args, dict) else {}
        cmd = str(command or "").strip().lower()
        if not self.enabled:
            return {"ok": False, "error": "the navigation plugin is disabled"}
        if cmd in ("where", "location", "locate"):
            return self._where()
        if cmd in ("navigate", "directions", "go"):
            return self._navigate(args)
        if cmd in ("stop", "cancel", "clear"):
            sepian_navigation.cancel_navigation()
            return {"ok": True,
                    "message": "Directions request cleared."}
        return {"ok": False, "error": f"unknown command: {command!r}"}

    def _where(self) -> Dict[str, Any]:
        loc = sepian_navigation.latest_location()
        if not loc:
            return {
                "ok": False,
                "error": ("The phone has not shared its location yet. Open "
                          "HoMo Phone and allow location, then ask again."),
            }
        lat, lon = loc["lat"], loc["lon"]
        parts = [f"{lat:.5f}, {lon:.5f}"]
        if loc.get("accuracy") is not None:
            parts.append(f"within {loc['accuracy']:.0f} m")
        age = loc.get("age_s")
        if age is not None:
            parts.append("just now" if age < 2 else f"updated {age:.0f} s ago")
        if loc.get("heading") is not None:
            parts.append(f"heading {loc['heading']:.0f} degrees")
        result = {
            "ok": True,
            "latitude": lat,
            "longitude": lon,
            "maps_url": f"https://www.google.com/maps?q={lat:.6f},{lon:.6f}",
            "message": "The phone is at " + ", ".join(parts) + ".",
        }
        for key in ("accuracy", "age_s", "heading", "speed", "provider"):
            if loc.get(key) is not None:
                result[key] = loc[key]
        return result

    def _navigate(self, args: Dict[str, Any]) -> Dict[str, Any]:
        to = (args.get("to") or args.get("destination")
              or args.get("place") or args.get("address") or "")
        lat = args.get("lat", args.get("latitude"))
        lon = args.get("lon", args.get("lng", args.get("longitude")))
        mode = args.get("mode") or "drive"

        # Adam guides the owner himself when Mapbox can give a route.
        route = None
        trouble = ""
        try:
            route = sepian_routing.build_route(
                to=to, lat=lat, lon=lon, mode=mode)
        except sepian_routing.NoToken:
            trouble = ("There is no Mapbox token on this machine, so Adam "
                       "cannot make his own route yet.")
        except (sepian_routing.RoutingError, ValueError) as exc:
            trouble = f"Adam could not make a route: {exc}."

        if route:
            sepian_nav_voice.warm(sepian_routing.say_lines(route))
        try:
            request = sepian_navigation.request_navigation(
                to=to, lat=lat, lon=lon, mode=mode, route=route)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        label = (request.get("to")
                 or f"{request.get('lat')}, {request.get('lon')}")
        if route:
            km = route["distance_m"] / 1000.0
            mins = int(round(route["duration_s"] / 60.0))
            return {
                "ok": True,
                "request": {k: v for k, v in request.items()
                            if k != "route"},
                "route": {
                    "destination": route["destination"],
                    "distance_km": round(km, 1),
                    "minutes": mins,
                    "steps": len(route["steps"]),
                },
                "message": (f"Adam guides you to {label} ({request['mode']}): "
                            f"{km:.1f} km, about {mins} min, {len(route['steps'])} "
                            "turns. The phone shows Adam's own map and he "
                            "says each turn in his own voice. It opens "
                            "within a few seconds."),
            }
        return {
            "ok": True,
            "request": request,
            "message": (f"Opening directions to {label} on the phone "
                        f"({request['mode']}). {trouble} Adam says the "
                        "destination out loud, then the maps app opens. The "
                        "phone picks this up within a few seconds.").strip(),
        }
