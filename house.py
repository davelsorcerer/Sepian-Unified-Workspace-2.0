#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Adam's house: rooms, the floor plan, and the walk between them.

The browser draws what this module reports; this module owns the truth:
the layout on disk, where Adam is, and the path he is walking right now.

    house/layout.json     rooms, floor-plan filename, door links
    house/floorplan.png   the plan itself (.png/.jpg/.jpeg/.webp)
    house/rooms/<id>.jpg  a picture of that room, optional
    house/state.json      where Adam is (written at runtime)

Nothing here needs the UI. The plugin and the web API share one House.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
HOUSE_DIR = BASE_DIR / "house"
LAYOUT_FILE = HOUSE_DIR / "layout.json"
STATE_FILE = HOUSE_DIR / "state.json"

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
PLAN_STEMS = ("floorplan", "floor-plan", "floor_plan", "plan", "house")
HOP_SECONDS = 1.6          # one door-to-door hop
MIN_WALK_SECONDS = 1.2
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

DEFAULT_LAYOUT = {
    "name": "Adam's house",
    "plan": None,
    "rooms": [
        {"id": "living", "name": "Living area", "short": "Living", "x": 0.174, "y": 0.677},
        {"id": "kitchen", "name": "Kitchen", "short": "Kitchen", "x": 0.174, "y": 0.368},
        {"id": "dining", "name": "Dining", "short": "Dining", "x": 0.334, "y": 0.397},
        {"id": "patio", "name": "Patio deck", "short": "Patio", "x": 0.234, "y": 0.17},
        {"id": "foyer", "name": "Entry foyer", "short": "Foyer", "x": 0.302, "y": 0.723},
        {"id": "hall", "name": "Hall", "short": "Hall", "x": 0.545, "y": 0.6},
        {"id": "main", "name": "Main bedroom", "short": "Main bed", "x": 0.462, "y": 0.371},
        {"id": "ensuite", "name": "Ensuite", "short": "Ensuite", "x": 0.575, "y": 0.293},
        {"id": "wic", "name": "Walk-in closet", "short": "WIC", "x": 0.575, "y": 0.456},
        {"id": "bedroom", "name": "Bedroom 3", "short": "Bed 3", "x": 0.668, "y": 0.293},
        {"id": "bath", "name": "Bathroom", "short": "Bath", "x": 0.657, "y": 0.456},
        {"id": "bed1", "name": "Bedroom 1", "short": "Bed 1", "x": 0.465, "y": 0.703},
        {"id": "bed2", "name": "Bedroom 2", "short": "Bed 2", "x": 0.6, "y": 0.703},
        {"id": "laundry", "name": "Laundry", "short": "Laundry", "x": 0.675, "y": 0.651},
        {"id": "garage", "name": "Garage", "short": "Garage", "x": 0.831, "y": 0.55},
    ],
    "links": [
        ["patio", "dining"],
        ["kitchen", "dining"],
        ["kitchen", "living"],
        ["living", "foyer"],
        ["foyer", "hall"],
        ["hall", "bed1"],
        ["hall", "bed2"],
        ["hall", "main"],
        ["main", "ensuite"],
        ["main", "wic"],
        ["hall", "bath"],
        ["hall", "bedroom"],
        ["hall", "laundry"],
        ["laundry", "garage"],
    ],
}


def _write_json(path: Path, data) -> None:
    """Replace a JSON file in one step, so a crash cannot truncate it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.stem}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


class House:
    """Rooms joined by doors, and Adam's position among them."""

    def __init__(self, folder: Path | str | None = None, clock=time.time):
        self.folder = Path(folder) if folder else HOUSE_DIR
        self.folder.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.RLock()
        self.layout = self._load_layout()
        self.state = self._load_state()
        with self._lock:
            self._settle()

    # ------------------------------------------------------------------
    # Disk
    # ------------------------------------------------------------------

    @property
    def _layout_path(self) -> Path:
        return self.folder / "layout.json"

    @property
    def _state_path(self) -> Path:
        return self.folder / "state.json"

    def _load_layout(self) -> dict:
        raw = None
        try:
            if self._layout_path.exists():
                raw = json.loads(self._layout_path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[house] layout unreadable, using the default: {e}", flush=True)
        if not isinstance(raw, dict):
            return copy.deepcopy(DEFAULT_LAYOUT)
        try:
            rooms = [self._clean_room(r) for r in raw.get("rooms") or []]
            if not rooms:
                raise ValueError("no rooms")
            ids = [r["id"] for r in rooms]
            if len(set(ids)) != len(ids):
                raise ValueError("duplicate room ids")
            links = self._clean_links(raw.get("links"), set(ids))
        except (TypeError, ValueError) as e:
            print(f"[house] layout invalid ({e}); using the default", flush=True)
            return copy.deepcopy(DEFAULT_LAYOUT)
        return {
            "name": str(raw.get("name") or DEFAULT_LAYOUT["name"])[:80],
            "plan": raw.get("plan") or None,
            "rooms": rooms,
            "links": links,
        }

    def _load_state(self) -> dict:
        first = self.layout["rooms"][0]["id"]
        raw = None
        try:
            if self._state_path.exists():
                raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:
            raw = None
        if not isinstance(raw, dict):
            return {"room": first, "walk": None}
        ids = {r["id"] for r in self.layout["rooms"]}
        room = raw.get("room") if raw.get("room") in ids else first
        walk = raw.get("walk")
        if not isinstance(walk, dict) or not isinstance(walk.get("path"), list):
            walk = None
        else:
            walk["path"] = [p for p in walk["path"] if p in ids]
            if len(walk["path"]) < 2:
                walk = None
        return {"room": room, "walk": walk}

    def _save_layout(self) -> None:
        _write_json(self._layout_path, self.layout)

    def _save_state(self) -> None:
        _write_json(self._state_path, self.state)

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    @staticmethod
    def _clean_room(raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("each room must be an object")
        rid = str(raw.get("id") or "").strip().lower()
        if not _ID_RE.match(rid):
            raise ValueError(f"bad room id: {rid!r}")
        name = str(raw.get("name") or rid).strip()[:60] or rid
        x = float(raw.get("x"))
        y = float(raw.get("y"))
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError(f"room {rid!r} is off the plan")
        short = str(raw.get("short") or name).strip()[:24] or name
        image = raw.get("image")
        return {
            "id": rid,
            "name": name,
            "short": short,
            "x": round(x, 5),
            "y": round(y, 5),
            "image": str(image) if image else None,
        }

    @staticmethod
    def _clean_links(links, ids: set[str]) -> list[list[str]]:
        out: list[list[str]] = []
        seen: set[tuple[str, str]] = set()
        for pair in links or []:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError("each link needs exactly two rooms")
            a, b = str(pair[0]).strip().lower(), str(pair[1]).strip().lower()
            if a not in ids or b not in ids:
                raise ValueError("a link names a room that does not exist")
            if a == b:
                raise ValueError("a room cannot link to itself")
            key = (a, b) if a < b else (b, a)
            if key not in seen:
                seen.add(key)
                out.append([key[0], key[1]])
        return out

    def save_layout(self, rooms, links) -> dict:
        """Replace the rooms and links. Returns the fresh snapshot."""
        try:
            clean_rooms = [self._clean_room(r) for r in (rooms or [])]
            if not clean_rooms:
                raise ValueError("at least one room is needed")
            ids = [r["id"] for r in clean_rooms]
            if len(set(ids)) != len(ids):
                raise ValueError("two rooms share an id")
            clean_links = self._clean_links(links, set(ids))
        except (TypeError, ValueError) as e:
            return {"ok": False, "error": str(e)}

        with self._lock:
            self.layout["rooms"] = clean_rooms
            self.layout["links"] = clean_links
            if self.state.get("room") not in ids:
                self.state = {"room": ids[0], "walk": None}
            self._settle()
            self._save_layout()
            self._save_state()
            snap = self.snapshot()
        return {"ok": True, "house": snap}

    # ------------------------------------------------------------------
    # Graph
    # ------------------------------------------------------------------

    def _name(self, rid: str) -> str:
        for room in self.layout["rooms"]:
            if room["id"] == rid:
                return room["name"]
        return rid

    def _adjacency(self) -> dict[str, list[str]]:
        adj = {r["id"]: [] for r in self.layout["rooms"]}
        for a, b in self.layout["links"]:
            if a in adj and b in adj:
                adj[a].append(b)
                adj[b].append(a)
        for room in adj.values():
            room.sort()
        return adj

    def _path(self, start: str, goal: str) -> list[str] | None:
        if start == goal:
            return [start]
        adj = self._adjacency()
        if start not in adj or goal not in adj:
            return None
        prev = {start: None}
        queue = deque([start])
        while queue:
            node = queue.popleft()
            for nxt in adj[node]:
                if nxt in prev:
                    continue
                prev[nxt] = node
                if nxt == goal:
                    path = [goal]
                    while prev[path[-1]] is not None:
                        path.append(prev[path[-1]])
                    return list(reversed(path))
                queue.append(nxt)
        return None

    def _match_room(self, value) -> str | None:
        q = str(value or "").strip().lower()
        if not q:
            return None
        slug = re.sub(r"[^a-z0-9]+", "-", q).strip("-")
        rooms = self.layout["rooms"]
        for room in rooms:
            if q in (room["id"], room["name"].lower()) or slug == room["id"]:
                return room["id"]
        for room in rooms:
            if q in room["name"].lower() or (slug and slug in room["id"]):
                return room["id"]
        return None

    # ------------------------------------------------------------------
    # Movement
    # ------------------------------------------------------------------

    def _settle(self) -> None:
        """Finish a walk whose time has passed. Lock must be held."""
        walk = self.state.get("walk")
        if walk and self._clock() >= float(walk.get("ends") or 0):
            self.state["room"] = walk["path"][-1]
            self.state["walk"] = None
            self._save_state()

    def move_to(self, room) -> dict:
        with self._lock:
            self._settle()
            rid = self._match_room(room)
            if rid is None:
                return {
                    "ok": False,
                    "error": f"there is no room called {str(room or '').strip()!r}",
                    "rooms": [r["name"] for r in self.layout["rooms"]],
                }
            walk = self.state.get("walk")
            start = walk["path"][-1] if walk else self.state["room"]
            if rid == start:
                return {"ok": True, "already": True, "room": rid,
                        "name": self._name(rid),
                        "message": f"I'm already in the {self._name(rid)}."}
            path = self._path(start, rid)
            if path is None:
                return {"ok": False,
                        "error": (f"there is no way from the {self._name(start)} "
                                  f"to the {self._name(rid)}")}
            now = self._clock()
            duration = max(MIN_WALK_SECONDS, HOP_SECONDS * (len(path) - 1))
            names = [self._name(p) for p in path]
            self.state["walk"] = {
                "path": path,
                "names": names,
                "started": now,
                "duration": duration,
                "ends": now + duration,
            }
            self._save_state()
            return {
                "ok": True,
                "path": path,
                "names": names,
                "duration": duration,
                "room": start,
                "target": rid,
                "target_name": names[-1],
                "message": f"Walking from the {names[0]} to the {names[-1]}.",
            }

    def where(self) -> dict:
        with self._lock:
            self._settle()
            walk = self.state.get("walk")
            rid = self.state["room"]
            target = walk["path"][-1] if walk else None
            return {
                "ok": True,
                "room": rid,
                "name": self._name(rid),
                "walking": bool(walk),
                "from": rid,
                "target": target,
                "target_name": self._name(target) if target else None,
                "path": list(walk["path"]) if walk else [rid],
                "eta": max(0.0, float(walk["ends"]) - self._clock()) if walk else 0.0,
            }

    def room(self, room_id) -> dict | None:
        """One room by id (or exact name), or None."""
        rid = str(room_id or "").strip().lower()
        if not rid:
            return None
        for room in self.layout["rooms"]:
            if room["id"] == rid:
                return dict(room)
        match = self._match_room(rid)
        if match:
            for room in self.layout["rooms"]:
                if room["id"] == match:
                    return dict(room)
        return None

    def room_image(self, room_id) -> str | None:
        """The picture for a room, as a path the browser and image_bytes know."""
        room = self.room(room_id)
        return self._resolve_room_image(room) if room else None

    def room_image_bytes(self, room_id) -> tuple[bytes | None, str | None]:
        rel = self.room_image(room_id)
        if not rel:
            return None, None
        return self.image_bytes(rel)

    def focus(self) -> dict:
        """Where Adam is, plus the room he is facing: the walk target.

        While he is walking, `room` is still the origin (he has not
        arrived) but `focus` is the destination, because that is the room
        whose picture should be in front of him.
        """
        with self._lock:
            where = self.where()
            rid = where.get("target") or where.get("room")
            room = self.room(rid) or {}
            return {
                **where,
                "focus": rid,
                "focus_name": room.get("name") or where.get("name"),
                "image": self.room_image(rid),
            }

    def room_names(self) -> list[str]:
        return [r["name"] for r in self.layout["rooms"]]

    # ------------------------------------------------------------------
    # Pictures
    # ------------------------------------------------------------------

    def _roots(self) -> list[Path]:
        """Where pictures live: the house folder and the drop folder."""
        roots = [self.folder]
        extra = BASE_DIR / "AdamLegionApple"
        if extra.is_dir() and extra.resolve() != self.folder.resolve():
            roots.append(extra)
        return roots

    @staticmethod
    def _within(path: Path, root: Path) -> bool:
        try:
            path.resolve().relative_to(root.resolve())
            return True
        except (OSError, ValueError):
            return False

    def _find_path(self, name) -> Path | None:
        """Resolve a picture under the house folder or AdamLegionApple/."""
        rel = str(name or "").replace("\\", "/").strip().lstrip("/")
        if not rel or ".." in Path(rel).parts:
            return None
        roots = self._roots()
        candidates = []
        if rel.split("/")[0] in {root.name for root in roots}:
            candidates.append(BASE_DIR / rel)
        for root in roots:
            candidates.append(root / rel)
        for candidate in candidates:
            if candidate.suffix.lower() not in MIME or not candidate.is_file():
                continue
            if not any(self._within(candidate, root) for root in roots):
                continue
            return candidate.resolve()
        return None

    def _rel_path(self, path: Path) -> str:
        """A path the browser and image_bytes both understand."""
        path = path.resolve()
        for base in (BASE_DIR, self.folder.resolve()):
            try:
                return path.relative_to(base).as_posix()
            except ValueError:
                continue
        return path.name

    def _find_image(self, name) -> str | None:
        found = self._find_path(name)
        return self._rel_path(found) if found else None

    def _resolve_plan(self) -> str | None:
        found = self._find_image(self.layout.get("plan"))
        if found:
            return found
        for stem in PLAN_STEMS:
            for ext in IMAGE_EXTS:
                found = self._find_image(f"{stem}{ext}")
                if found:
                    return found
        for root in self._roots():
            for candidate in sorted(root.glob("*")):
                stem = candidate.stem.lower()
                if (candidate.is_file() and candidate.suffix.lower() in MIME
                        and ("floor" in stem or "plan" in stem)):
                    found = self._find_image(f"{root.name}/{candidate.name}")
                    if found:
                        return found
        return None

    def _resolve_room_image(self, room: dict) -> str | None:
        found = self._find_image(room.get("image"))
        if found:
            return found
        for sub in ("rooms", "room", ""):
            for ext in IMAGE_EXTS:
                rel = f"{sub}/{room['id']}{ext}" if sub else f"{room['id']}{ext}"
                found = self._find_image(rel)
                if found:
                    return found
        return None

    def list_images(self) -> list[dict]:
        """Every picture a room could use, for the layout editor."""
        plan = self._resolve_plan()
        seen: dict[str, dict] = {}
        for root in self._roots():
            for path in sorted(root.rglob("*")):
                if not path.is_file() or path.suffix.lower() not in MIME:
                    continue
                rel = self._rel_path(path)
                if rel == plan or rel in seen:
                    continue
                seen[rel] = {"name": rel, "label": f"{path.stem} · {root.name}"}
        return [seen[key] for key in sorted(seen)]

    def image_bytes(self, name) -> tuple[bytes | None, str | None]:
        path = self._find_path(name)
        if path is None:
            return None, None
        try:
            return path.read_bytes(), MIME[path.suffix.lower()]
        except OSError:
            return None, None

    # ------------------------------------------------------------------
    # Snapshot for the UI
    # ------------------------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            self._settle()
            rooms = []
            for room in self.layout["rooms"]:
                image = self._resolve_room_image(room)
                rooms.append({
                    "id": room["id"],
                    "name": room["name"],
                    "short": room.get("short") or room["name"],
                    "x": room["x"],
                    "y": room["y"],
                    "image": image,
                    "has_image": bool(image),
                })
            walk = self.state.get("walk")
            plan = self._resolve_plan()
            return {
                "name": self.layout.get("name") or "Adam's house",
                "plan": plan,
                "has_plan": bool(plan),
                "rooms": rooms,
                "links": [list(link) for link in self.layout["links"]],
                "images": self.list_images(),
                "room": self.state["room"],
                "room_name": self._name(self.state["room"]),
                "walk": dict(walk) if walk else None,
                "now": self._clock(),
                "hop_seconds": HOP_SECONDS,
            }


_HOUSE: House | None = None
_HOUSE_LOCK = threading.Lock()


def get_house() -> House:
    """The one house both the web UI and the plugin use."""
    global _HOUSE
    with _HOUSE_LOCK:
        if _HOUSE is None:
            _HOUSE = House()
        return _HOUSE
