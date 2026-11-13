#!/usr/bin/env python3
"""House context checks: the room picture reaches the model's turn.

Run with ./venv/bin/python tests/test_house_context.py
"""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import house as house_mod  # noqa: E402
from house import House  # noqa: E402
from llm_utils import convert_messages_for_server  # noqa: E402
from sepian_app_llm import AppLLM  # noqa: E402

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


from PIL import Image  # noqa: E402


def room_picture(path):
    Image.new("RGB", (8, 6), (120, 90, 60)).save(path)


class Clock:
    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "rooms").mkdir()
        room_picture(root / "rooms" / "living.png")
        room_picture(root / "rooms" / "kitchen.png")
        clock = Clock()
        house_mod._HOUSE = House(root, clock=clock)

        app = object.__new__(AppLLM)
        app.cfg = {"image_max_size": 512, "image_jpeg_quality": 85}
        app.messages = [{"role": "user", "content": "Where are you?"}]

        app._house_inject_room()
        msg = app.messages[-1]
        check("room picture attached to the user turn",
              isinstance(msg.get("images"), list) and len(msg["images"]) == 1,
              str(list(msg.keys())))
        check("attachment is tagged with the room",
              msg.get("_house_room") == "living", str(msg.get("_house_room")))
        check("caption says where he is",
              "[location]" in msg.get("content", "")
              and "Living area" in msg.get("content", ""),
              msg.get("content", "")[-120:])
        check("system note names the room",
              "YOUR LOCATION" in app._house_location_note()
              and "Living area" in app._house_location_note(),
              app._house_location_note())

        app._house_inject_room()
        check("same room is not attached twice",
              len(app.messages[-1].get("images") or []) == 1,
              str(len(app.messages[-1].get("images") or [])))

        wire = convert_messages_for_server(
            app.messages, "openai", {"enable_context_capping": False})
        parts = wire[-1].get("content")
        check("OpenAI format carries the image",
              isinstance(parts, list)
              and any(p.get("type") == "image_url"
                      and str(p.get("image_url", {}).get("url", "")).startswith(
                          "data:image/")
                      for p in parts),
              str(parts)[:160] if isinstance(parts, list) else str(parts)[:160])

        print("walking")
        from plugins.house_plugin import HousePlugin  # noqa: E402
        res = HousePlugin().execute("go", {"room": "Kitchen"})
        check("move accepted as a tool call", res.get("ok") is True, str(res))
        check("the tool result names the room picture",
              res.get("image") == "rooms/kitchen.png", str(res.get("image")))
        check("system note says he is walking",
              "walking" in app._house_location_note()
              and "Kitchen" in app._house_location_note(),
              app._house_location_note())
        app._house_inject_room()
        msg = app.messages[-1]
        check("destination picture attached before arrival",
              len(msg.get("images") or []) == 2
              and msg.get("_house_room") == "kitchen",
              str(len(msg.get("images") or [])) + " " + str(msg.get("_house_room")))
        check("caption says he is walking in",
              "walking into the Kitchen" in msg.get("content", ""),
              msg.get("content", "")[-160:])

        print("room without a picture")
        clock.t += 10
        res = house_mod.get_house().move_to("Garage")
        check("move to the garage accepted", res.get("ok") is True, str(res))
        before = len(app.messages[-1].get("images") or [])
        app._house_inject_room()
        check("no picture is invented for a room without one",
              len(app.messages[-1].get("images") or []) == before,
              str(len(app.messages[-1].get("images") or [])))
        check("the room is still named in the prompt",
              "Garage" in app._house_location_note(),
              app._house_location_note())
        house_mod._HOUSE = None

    print()
    if FAIL:
        print(f"failures: {FAIL}")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
