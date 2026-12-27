"""Focused check for Adam's nod expression.

Run with ./venv/bin/python tests/test_nod_expression.py
"""
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
sys.path.insert(0, os.path.join(BASE, "plugins"))

from face_mood_plugin import FaceMoodPlugin  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        failures.append(name)
        if detail:
            print(f"        {detail}")


folder = os.path.join(BASE, "sepianfacemood", "nod")
frames = sorted(name for name in os.listdir(folder)
                if name.lower().endswith(".png"))
combo_path = os.path.join(folder, "combo.json")
combo = json.load(open(combo_path, encoding="utf-8")) if os.path.isfile(combo_path) else {}

check("nod folder has five frames", len(frames) == 5, str(frames))
check("nod is an expression command",
      "nod" in FaceMoodPlugin().get_commands())
check("nod combo runs once and holds the neutral body",
      combo.get("mode") == "base" and combo.get("frames") == 5
      and combo.get("once") is True and combo.get("still") is True
      and combo.get("duration") == 1.5, str(combo))

app_js = open(os.path.join(BASE, "web", "app.js"), encoding="utf-8").read()
check("web page sets nod frame time", "nod: 260" in app_js)

prompts_py = open(os.path.join(BASE, "prompts.py"), encoding="utf-8").read()
check("prompt describes nod", "`nod` is a quick full-body nod" in prompts_py)
check("nod line is included in the expression prompt",
      "shrug_line + bow_line + shake_line + nod_line" in prompts_py
      or "bow_line + shake_line + nod_line" in prompts_py)

if failures:
    print(f"\nfailures: {len(failures)}")
    raise SystemExit(1)
print("\nfailures: 0")
