#!/usr/bin/env python3
"""Focused tests for the no-dialog desktop input plugin.

These tests never move the real pointer or press a real key. The approval
and dry-run paths are exercised directly, and target grounding uses a fake
image and fake vision reply.
"""

import json
import os
import sys
import tempfile
import time

from PIL import Image

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from plugins.desktop_input_plugin import DesktopInputPlugin, _point_from_reply
from prompts import build_system_prompt
from sepian_text import is_vision_model

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


print("Desktop input: metadata and commands")
p = DesktopInputPlugin()
check("description names desktop input",
      "desktop input" in p.get_description().lower())
check("all desktop commands are exposed",
      {"status", "screenshot", "find_target", "click", "move", "type",
       "key", "hotkey", "scroll"}.issubset(set(p.get_commands())))
check("status reports a backend",
      p.execute("status", {}).get("ok") is True and
      "backend" in p.execute("status", {}))

print("Desktop input: main vision model")


class FakeApp:
    server_url = "http://main-model.test:11434/"
    model_name = "gemma4:cloud"
    server_type = "ollama"
    cfg = {}


check("gemma4 is recognized as a vision model",
      is_vision_model("gemma4:cloud") is True)
p = DesktopInputPlugin()
p.set_app(FakeApp())
settings = p._vision_settings()
check("grounding uses the multimodal main model by default",
      settings[:3] == ("http://main-model.test:11434", "gemma4:cloud",
                       "ollama"), settings)
p.set_config({
    "vision_model": "moondream:latest",
    "vision_url": "http://vision.test:11434",
    "vision_server_type": "ollama",
})
check("an explicit vision model still wins",
      p._vision_settings()[:3] ==
      ("http://vision.test:11434", "moondream:latest", "ollama"),
      p._vision_settings())
check("OpenAI vision endpoint is built correctly",
      p._vision_endpoint("http://main.test/v1", "openai") ==
      "http://main.test/v1/chat/completions")
check("Ollama vision endpoint is built correctly",
      p._vision_endpoint("http://main.test", "ollama") ==
      "http://main.test/api/chat")

p = DesktopInputPlugin()
p.set_app(FakeApp())
p._capture_screenshot = lambda: (Image.new("RGB", (200, 100)), "fake")
p._save_screenshot = lambda image, prefix="desktop": "/tmp/fake-shot.png"
shot = p.execute("screenshot", {})
check("screenshot is attached to a multimodal main model",
      shot.get("ok") is True and shot.get("show_to_model") is True, shot)
check("screenshot carries its image kind",
      shot.get("image_kind") == "desktop_screenshot", shot)

print("Desktop input: trusted-face authorization")
with tempfile.TemporaryDirectory(prefix="desktop_face_") as td:
    signal_path = os.path.join(td, "sepian_person_signal")

    def write_face(name="david", confidence=0.9, known=True):
        with open(signal_path, "w", encoding="utf-8") as fh:
            json.dump({"state": "PERSON_DETECTED", "known": known,
                       "name": name, "confidence": confidence}, fh)

    p = DesktopInputPlugin()
    p.set_app(FakeApp())
    p.set_config({
        "approval_required": True,
        "face_authorization": True,
        "face_signal_file": signal_path,
        "face_trusted_names": ["david"],
        "face_min_confidence": 0.25,
        "face_max_age_s": 3.0,
        "face_authorized_actions": ["click", "move", "scroll"],
    })

    write_face()
    check("a trusted face authorizes a click",
          p._face_authorization("click").get("mode") == "face",
          p._face_authorization("click"))
    check("a trusted face does not authorize typing",
          not p._face_authorization("type"))
    check("a trusted face does not authorize key presses",
          not p._face_authorization("key"))

    write_face(name="alex", confidence=0.99)
    check("a non-trusted enrolled face does not authorize",
          not p._face_authorization("click"))

    write_face(name="david", confidence=0.2)
    check("a low-confidence face does not authorize",
          not p._face_authorization("click"))

    write_face(name="david", confidence=0.26)
    check("a calibrated genuine match authorizes",
          p._face_authorization("click").get("mode") == "face",
          p._face_authorization("click"))

    write_face(name="david", confidence=0.9)
    old = time.time() - 10
    os.utime(signal_path, (old, old))
    check("a stale face does not authorize",
          not p._face_authorization("click"))

    write_face()
    approval_seen = []
    executed = []
    p.set_approval_callback(
        lambda payload: (approval_seen.append(payload) or
                         {"ok": True, "decision": "approve"}))
    p._do_click = lambda *args: executed.append(args)
    r = p.execute("click", {"x": 10, "y": 20})
    check("face-authorized click skips the dialog",
          r.get("ok") is True and not approval_seen and executed,
          (r, approval_seen, executed))
    check("face-authorized click reports its authorization",
          r.get("authorization", {}).get("mode") == "face", r)

    approval_seen.clear()
    executed.clear()
    p._do_type = lambda text: executed.append(text)
    r = p.execute("type", {"text": "secret"})
    check("a trusted face still cannot bypass typing",
          r.get("ok") is True and approval_seen and executed,
          (r, approval_seen, executed))

    os.remove(signal_path)
    approval_seen.clear()
    executed.clear()
    r = p.execute("click", {"x": 10, "y": 20})
    check("no face falls back to the approval dialog",
          r.get("ok") is True and approval_seen and executed,
          (r, approval_seen, executed))

    status = p.execute("status", {})
    check("status exposes the face policy",
          status.get("face_authorization", {}).get("enabled") is True and
          "click" in status.get("face_authorization", {}).get("actions", []),
          status.get("face_authorization"))

print("Desktop input: dry-run plans do not touch the desktop")
p = DesktopInputPlugin()
p.set_config({"dry_run": True, "approval_required": True})
for command, args, marker in [
    ("move", {"x": 10, "y": 20}, "would"),
    ("click", {"x": 10, "y": 20}, "would"),
    ("type", {"text": "hello"}, "would"),
    ("key", {"key": "ctrl+c"}, "would"),
    ("scroll", {"amount": 3}, "would"),
]:
    r = p.execute(command, args)
    check(f"{command} returns a dry-run plan", r.get("ok") and marker in r)
    check(f"{command} reports dry_run", r.get("dry_run") is True)

print("Desktop input: denial stops before any input")
p = DesktopInputPlugin()
p.set_config({"dry_run": False, "approval_required": True, "backend": "xlib"})
seen = []
p.set_approval_callback(
    lambda payload: (seen.append(payload) or
                     {"ok": False, "decision": "deny"}))
r = p.execute("type", {"text": "should-not-type"})
check("denied type fails", r.get("ok") is False and r.get("denied") is True)
check("denial carries the desktop approval kind",
      seen and seen[0].get("kind") == "desktop_input", seen)
check("denial shows the requested action",
      seen and seen[0].get("action") == "type", seen)

print("Desktop input: approval reaches the backend")
p = DesktopInputPlugin()
p.set_config({"dry_run": False, "approval_required": True, "backend": "xlib"})
p.set_approval_callback(lambda payload: {"ok": True, "decision": "approve"})
seen = []
p._do_type = lambda text: seen.append(text)
r = p.execute("type", {"text": "approved text"})
check("approved type executes once", r.get("ok") is True and
      seen == ["approved text"], (r, seen))

print("Desktop input: natural-language target grounding")
p = DesktopInputPlugin()
p.set_config({"dry_run": True, "approval_required": True})
p._capture_screenshot = lambda: (Image.new("RGB", (200, 100)), "fake")
p._save_screenshot = lambda image, prefix="desktop": "/tmp/fake-shot.png"
p._call_vision = lambda data, prompt: {
    "ok": True,
    "text": '{"found": true, "x": 100, "y": 50, "label": "Save"}',
    "model": "fake-vision",
}
r = p.execute("find_target", {"target": "the Save button"})
check("vision coordinates are returned", r.get("ok") is True and
      (r.get("x"), r.get("y")) == (100, 50), r)
check("the label is preserved", r.get("label") == "Save", r)

p._call_vision = lambda data, prompt: {
    "ok": True,
    "text": '{"found": true, "x": 0.5, "y": 0.5}',
    "model": "fake-vision",
}
r = p.execute("find_target", {"target": "the middle"})
check("normalized coordinates are scaled", r.get("ok") is True and
      (r.get("x"), r.get("y")) == (100, 50), r)

p._call_vision = lambda data, prompt: {
    "ok": True,
    "text": "no idea",
    "model": "fake-vision",
}
r = p.execute("find_target", {"target": "the missing button"})
check("an unparseable vision reply is an error", r.get("ok") is False, r)

point = _point_from_reply('{"x": 12, "y": 34, "label": "ok"}')
check("coordinate parser accepts JSON", point == (12.0, 34.0, "ok"), point)

print("Desktop input: prompt exposure")
p = DesktopInputPlugin()
prompt = build_system_prompt({}, [p])
check("system prompt explains desktop input",
      "DESKTOP INPUT" in prompt and "DesktopInputPlugin" in prompt)
check("system prompt includes the target-click workflow",
      "find_target" in prompt and "without a dialog" in prompt.lower()
      and "asks for approval" not in prompt.lower())

print()
if results:
    print(f"{len(results)} FAILURE(S):")
    for item in results:
        print("  -", item)
    sys.exit(1)
print("ALL PASS")
