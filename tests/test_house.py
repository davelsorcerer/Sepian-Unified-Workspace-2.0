#!/usr/bin/env python3
"""House model checks: layout validation, paths, timed walks, image safety.

Run with ./venv/bin/python tests/test_house.py
"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from house import House  # noqa: E402

PASS = 0
FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label} {detail}")


class Clock:
    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t


PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d4944415478da63fcffff3f030005fe02fea735c1a40000000049454e44ae426082"
)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        clock = Clock()
        house = House(root, clock=clock)

        print("default layout")
        names = house.room_names()
        check("fifteen rooms", len(names) == 15, str(names))
        check("starts in the living area", house.where()["name"] == "Living area")

        print("pathfinding")
        check("kitchen opens onto the living area",
              house._path("living", "kitchen") == ["living", "kitchen"])
        path = house._path("living", "garage")
        check("living -> foyer -> hall -> laundry -> garage",
              path == ["living", "foyer", "hall", "laundry", "garage"], str(path))
        check("unknown room is refused", house._path("living", "cellar") is None)

        print("walking")
        res = house.move_to("Garage")
        check("move accepted", res.get("ok") is True, str(res))
        check("route walks the doors",
              res.get("path") == ["living", "foyer", "hall", "laundry", "garage"],
              str(res.get("path")))
        check("duration is for four hops", abs(res.get("duration", 0) - 6.4) < 0.001,
              str(res.get("duration")))
        mid = house.where()
        check("still in the living room while walking", mid["room"] == "living", str(mid))
        check("where reports the target",
              mid["walking"] is True and mid["target"] == "garage"
              and mid["target_name"] == "Garage", str(mid))
        clock.t += 10
        done = house.snapshot()
        check("arrived in the garage", done["room"] == "garage", str(done["room"]))
        check("walk cleared after arrival", done["walk"] is None)
        check("state survived a reload", House(root, clock=clock).where()["room"] == "garage")

        print("layout editing")
        bad = house.save_layout([{"id": "a", "name": "A", "x": 1.4, "y": 0.5}], [])
        check("off-plan room rejected", bad.get("ok") is False, str(bad))
        dup = house.save_layout(
            [{"id": "a", "name": "A", "x": 0.1, "y": 0.1},
             {"id": "a", "name": "B", "x": 0.2, "y": 0.2}], [])
        check("duplicate ids rejected", dup.get("ok") is False, str(dup))
        loop = house.save_layout(
            [{"id": "a", "name": "A", "x": 0.1, "y": 0.1},
             {"id": "b", "name": "B", "x": 0.2, "y": 0.2}], [["a", "a"]])
        check("self link rejected", loop.get("ok") is False, str(loop))
        ghost = house.save_layout(
            [{"id": "a", "name": "A", "x": 0.1, "y": 0.1}], [["a", "z"]])
        check("link to unknown room rejected", ghost.get("ok") is False, str(ghost))

        ok = house.save_layout(
            [{"id": "a", "name": "A", "x": 0.1, "y": 0.1},
             {"id": "b", "name": "B", "x": 0.2, "y": 0.2}],
            [["a", "b"], ["b", "a"]])
        check("layout saved", ok.get("ok") is True, str(ok))
        check("short label defaults to the name", ok["house"]["rooms"][0].get("short") == "A",
              str(ok["house"]["rooms"][0]))
        check("duplicate links collapsed", ok["house"]["links"] == [["a", "b"]],
              str(ok["house"]["links"]))
        check("position reset to a real room", ok["house"]["room"] == "a",
              str(ok["house"]["room"]))
        on_disk = json.loads((root / "layout.json").read_text())
        check("layout written to disk", on_disk["rooms"][1]["id"] == "b")

        print("pictures")
        (root / "rooms").mkdir()
        (root / "rooms" / "a.png").write_bytes(PNG)
        (root / "floorplan.png").write_bytes(PNG)
        house = House(root, clock=clock)
        snap = house.snapshot()
        check("floor plan found",
              snap["has_plan"] is True and snap["plan"] == "floorplan.png",
              str(snap["plan"]))
        room_a = [r for r in snap["rooms"] if r["id"] == "a"][0]
        check("room picture found by id", room_a["image"] == "rooms/a.png", str(room_a))
        check("room_image resolves the same picture",
              house.room_image("a") == "rooms/a.png", str(house.room_image("a")))
        check("focus starts in the current room",
              house.focus()["focus"] == "a", str(house.focus()))
        names = [img["name"] for img in snap["images"]]
        check("picture list includes the room shot", "rooms/a.png" in names,
              str(names)[:160])
        check("floor plan is not offered as a room picture", "floorplan.png" not in names)
        room_b = [r for r in snap["rooms"] if r["id"] == "b"][0]
        check("room without a picture says so", room_b["has_image"] is False)
        data, mime = house.image_bytes("rooms/a.png")
        check("image bytes served", data == PNG and mime == "image/png")
        for unsafe in ("../layout.json", "/etc/passwd", "rooms/../../layout.json", "nope.png"):
            data, mime = house.image_bytes(unsafe)
            check(f"refused {unsafe!r}", data is None and mime is None)

        print("focus follows a walk")
        (root / "rooms" / "b.png").write_bytes(PNG)
        res = house.move_to("B")
        mid = house.focus()
        check("move to b accepted", res.get("ok") is True, str(res))
        check("focus is the destination while walking",
              mid["focus"] == "b" and mid["walking"] is True, str(mid))
        check("focus carries the destination picture",
              mid["image"] == "rooms/b.png", str(mid.get("image")))
        data, mime = house.room_image_bytes("b")
        check("room picture bytes served by id", data == PNG and mime == "image/png")
        clock.t += 10
        check("focus is the room after arrival",
              house.focus()["focus"] == "b" and house.focus()["walking"] is False,
              str(house.focus()))

    print()
    if FAIL:
        print(f"failures: {FAIL}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
