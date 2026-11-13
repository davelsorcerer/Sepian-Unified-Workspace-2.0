#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""house_plugin.py - let Adam walk between the rooms of his house.

The house itself (rooms, doors, pathfinding, current position) lives in
house.py and is shared with the web UI, so a move asked for here shows up
on the floor plan in the browser and the other way round.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from sepian_plugin import SepianPlugin
from house import get_house


class HousePlugin(SepianPlugin):
    """Rooms Adam can walk to, and where he is right now."""

    def __init__(self):
        super().__init__()
        self.name = "HousePlugin"

    def get_description(self) -> str:
        return ("Adam's house: walk to a room on the floor plan, say which "
                "room he is in, or list the rooms.")

    def get_commands(self) -> List[str]:
        return ["go", "where", "rooms", "map"]

    def execute(self, command: str, args: Dict[str, Any]) -> Dict[str, Any]:
        house = get_house()
        cmd = str(command or "").strip().lower()

        if cmd in ("go", "walk", "move", "go_to_room"):
            room = str(args.get("room") or args.get("name")
                       or args.get("to") or "").strip()
            if not room:
                return {"ok": False, "error": "which room?",
                        "rooms": house.room_names()}
            result = house.move_to(room)
            if result.get("ok"):
                landing = result.get("target") or result.get("room")
                result["image"] = house.room_image(landing)
                result["spoken"] = (result.get("message")
                                    or f"Walking to the {result.get('target_name')}.")
            return result

        if cmd in ("where", "location"):
            where = house.where()
            where["image"] = house.room_image(
                where.get("target") or where.get("room"))
            where["spoken"] = (f"Walking to the {where['target_name']}."
                               if where["walking"] else
                               f"I'm in the {where['name']}.")
            return where

        if cmd in ("rooms", "list"):
            return {"ok": True, "rooms": house.room_names()}

        if cmd == "map":
            snap = house.snapshot()
            return {"ok": True, "has_plan": snap["has_plan"],
                    "plan": snap["plan"], "room": snap["room_name"],
                    "rooms": [r["name"] for r in snap["rooms"]]}

        return {"ok": False, "error": f"unknown command: {command!r}"}

    def handle_voice_command(self, text: str) -> Optional[str]:
        t = (text or "").strip().lower().rstrip(" .!?")
        if not t:
            return None

        m = re.match(r"(?:go|walk|head|move)(?:\s+on)?\s+(?:in\s+)?to\s+"
                     r"(?:the\s+)?(.+)$", t)
        if m:
            result = self.execute("go", {"room": m.group(1)})
            return result.get("spoken") or result.get("error")

        if re.match(r"where (?:are you|is adam)\b", t):
            return self.execute("where", {}).get("spoken")

        if re.match(r"(?:what|which) rooms\b", t):
            rooms = self.execute("rooms", {}).get("rooms") or []
            return ("Rooms: " + ", ".join(rooms)) if rooms else "The house has no rooms yet."

        return None


def get_plugin_class():
    return HousePlugin
