#!/usr/bin/env python3
"""Tests for the cartoon stage: the tools, the head state and the page.

The background and the body motion are drawn by the browser, so these
checks cover the contract: the plugin validates names, the head keeps the
stage in its snapshot, the prompt teaches the tools, and the page has the
canvas, the wrapper and the motion classes they need.

Run: venv/bin/python tests/test_cartoon_plugin.py
"""
import os
import re
import shutil
import sys
import tempfile
import threading
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

import inspect

import prompts
from plugins.cartoon_plugin import (ABC_SHOW_SECONDS, ABC_SHOW_TITLE,
                                   ACTIONS, ACTOR_ACTIONS, CHARACTERS,
                                   CartoonPlugin, EXPRESSIONS, FLASH_COLORS,
                                   FLASH_SETS, FLASH_SHAPES, ITEMS, MOVES,
                                   SCENE_WORDS, SCENES, SCRIPT_MAX_SECONDS,
                                   SCRIPT_MAX_STEPS, SCRIPT_SECONDS,
                                   STAGE_SPOTS, TABLE_STYLES, USES,
                                   _flash_cards, _second_count,
                                   abc_show_steps)
from sepian_web_app import SepianWebApp, WebBridge, WebHead
from sepian_plugin import SepianPlugin

results = []


def check(name, cond, detail=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}")
    if not cond:
        results.append(name)
    if detail:
        print(f"        {detail}")


class FakeHead:
    """The methods the plugin needs from a web head."""

    def __init__(self):
        self.scene = None
        self.motion = None
        self.cast = []
        self.script = []
        self.script_id = 0
        self.calls = []
        self.board = {"title": "", "lines": [], "visible": False}
        self.wide = False
        self.feel = {}
        self.items = []
        self.tables = {}
        self.adam = True
        self.kitchen = {"sink": False, "stove": False, "oven": False,
                        "baking": False, "bake_left": 0.0,
                        "bake_seconds": 0.0}

    def set_scene(self, name, speed=None, duration=None):
        self.scene = name
        self.calls.append(("scene", name, speed, duration))
        return True

    def clear_scene(self):
        self.scene = None

    def set_motion(self, name, speed=None, frames=None, duration=None):
        self.motion = name
        self.calls.append(("move", name, speed, frames))
        return True

    def clear_motion(self):
        self.motion = None

    def set_cast(self, names, place=None, leash=None, replace=False):
        self.calls.append(("cast", list(names), place, leash, replace))
        if replace:
            self.cast = list(names)
        else:
            self.cast += [n for n in names if n not in self.cast]
        return list(self.cast)

    def dismiss(self, name=None):
        if name:
            self.cast = [c for c in self.cast if c != name]
        else:
            self.cast = []
        self.script = []
        self.script_id += 1
        return list(self.cast)

    def play_script(self, steps):
        self.script = list(steps)
        self.script_id += 1
        self.adam = any(
            step.get("who") == "adam" or step.get("item_who") == "adam"
            or step.get("give") == "adam" for step in steps)
        for step in steps:
            who = step.get("who")
            if who in ("pet", "sorceress", "chef") and who not in self.cast:
                self.cast.append(who)
        return True

    def set_adam(self, on=True):
        self.adam = bool(on)
        self.calls.append(("adam", self.adam))
        return self.adam

    def clear_cast(self):
        self.cast = []
        self.script = []
        self.script_id += 1

    def set_board(self, title=None, lines=None, add=False, show=True):
        if title is not None:
            self.board["title"] = str(title)
        clean = [str(line) for line in (lines or []) if str(line).strip()]
        if add:
            self.board["lines"] = (self.board["lines"] + clean)[-12:]
        elif lines is not None:
            self.board["lines"] = clean[:12]
        self.board["visible"] = bool(show)
        self.calls.append(("board", title, list(clean), add, show))
        return {"title": self.board["title"],
                "lines": list(self.board["lines"]),
                "visible": self.board["visible"]}

    def clear_board(self):
        self.board = {"title": "", "lines": [], "visible": False}

    def set_wide(self, on=True):
        self.wide = bool(on)
        self.calls.append(("wide", self.wide))
        return self.wide

    def set_expression(self, who, feel, duration=None):
        self.calls.append(("expression", who, feel, duration))
        if feel:
            self.feel[who] = feel
        else:
            self.feel.pop(who, None)
        return dict(self.feel)

    def clear_expression(self, who=None):
        if who is None:
            self.feel = {}
        else:
            self.feel.pop(who, None)

    def clear_expressions(self):
        self.feel = {}

    def set_item(self, item, who="stage", place="center", duration=None):
        self.calls.append(("prop", item, who, place, duration))
        if item:
            # A prop is one object: it leaves any old hand, table or floor.
            self.items = [it for it in self.items if it["item"] != item]
        if who == "table":
            self.tables.setdefault(place, "wood")
            taken = {it.get("slot", 0) for it in self.items
                     if it["who"] == "table" and it.get("place") == place}
            if item:
                slot = 0
                while slot in taken and slot < 4:
                    slot += 1
                self.items.append({"item": item, "who": "table",
                                   "place": place, "slot": slot})
            else:
                self.items = [it for it in self.items
                              if not (it["who"] == "table"
                                      and it.get("place") == place)]
            return list(self.items)
        self.items = [it for it in self.items if it["who"] != who]
        if item:
            self.items.append({"item": item, "who": who, "place": place})
        return list(self.items)

    def set_table(self, place="center", style=None):
        self.calls.append(("table", place, style))
        self.tables[place or "center"] = style or "wood"
        return dict(self.tables)

    def clear_table(self, place=None):
        if place is None:
            self.tables = {}
            self.items = [it for it in self.items if it["who"] != "table"]
        else:
            self.tables.pop(place, None)
            self.items = [it for it in self.items
                          if not (it["who"] == "table"
                                  and it.get("place") == place)]
        return dict(self.tables)

    def clear_item(self, who=None):
        if who is None:
            self.items = []
        else:
            self.items = [it for it in self.items if it["who"] != who]

    def clear_items(self):
        self.items = []

    def set_kitchen(self, sink=None, stove=None, oven=None, bake=None):
        self.calls.append(("kitchen", sink, stove, oven, bake))
        k = self.kitchen
        if sink is not None:
            k["sink"] = bool(sink)
        if stove is not None:
            k["stove"] = bool(stove)
        if oven is not None:
            k["oven"] = bool(oven)
        if bake is not None:
            if bake is True:
                k.update({"baking": True, "bake_seconds": 8.0,
                          "bake_left": 8.0, "oven": False})
            elif bake in (False, 0, 0.0):
                k.update({"baking": False, "bake_left": 0.0})
            else:
                k.update({"baking": True, "bake_seconds": float(bake),
                          "bake_left": float(bake), "oven": False})
        return dict(k)

    def clear_kitchen(self):
        self.kitchen = {"sink": False, "stove": False, "oven": False,
                        "baking": False, "bake_left": 0.0,
                        "bake_seconds": 0.0}
        self.items = [it for it in self.items
                      if it["who"] not in ("sink", "stove", "oven")]

    def snapshot(self):
        return {"scene": self.scene, "motion": self.motion,
                "motion_speed": 1, "cast": list(self.cast),
                "adam": self.adam,
                "script": list(self.script), "script_id": self.script_id,
                "board": dict(self.board, lines=list(self.board["lines"])),
                "wide": self.wide, "feel": dict(self.feel),
                "items": list(self.items), "tables": dict(self.tables),
                "kitchen": dict(self.kitchen)}


class FakeApp:
    def __init__(self, head):
        self.head = head


def make(head=None):
    plugin = CartoonPlugin()
    plugin.set_app(FakeApp(head or FakeHead()))
    return plugin


# ---- the loader finds it ------------------------------------------------
import plugins.cartoon_plugin as cartoon_module
found = [name for name, obj in inspect.getmembers(cartoon_module, inspect.isclass)
         if issubclass(obj, SepianPlugin) and obj is not SepianPlugin
         and obj.__module__ == cartoon_module.__name__]
check("the plugin loader finds one class",
      found == ["CartoonPlugin"], str(found))
check("its name is CartoonPlugin",
      CartoonPlugin().name == "CartoonPlugin", CartoonPlugin().name)

# ---- the tool surface ---------------------------------------------------
plugin = make()
check("cartoon tools are advertised",
      plugin.get_commands() == ["cartoon", "scene", "move", "cast",
                               "script", "board", "table", "kitchen",
                               "flash", "wide", "dismiss", "expression",
                               "prop", "make_prop", "make_character",
                               "delete_character", "clear"],
      str(plugin.get_commands()))
check("scenes and moves have names", len(SCENES) >= 10 and len(MOVES) >= 6,
      f"{len(SCENES)} scenes, {len(MOVES)} moves")

# ---- one call sets both -------------------------------------------------
head = FakeHead()
res = make(head).execute("cartoon", {"scene": "city", "move": "walk"})
check("cartoon sets a scene and a motion",
      res.get("ok") and head.scene == "city" and head.motion == "walk",
      str(res))
check("the stage is reported back",
      (res.get("stage") or {}).get("scene") == "city",
      str(res.get("stage")))

# ---- scene alone keeps the motion, and the other way round --------------
head = FakeHead()
p = make(head)
p.execute("cartoon", {"scene": "space", "move": "float"})
p.execute("scene", {"scene": "storm"})
check("scene alone keeps the running motion",
      head.scene == "storm" and head.motion == "float",
      f"{head.scene}/{head.motion}")
p.execute("move", {"move": "dance"})
check("move alone keeps the background",
      head.scene == "storm" and head.motion == "dance",
      f"{head.scene}/{head.motion}")

# ---- args ---------------------------------------------------------------
head = FakeHead()
make(head).execute("move", {"move": "run", "speed": 2, "frames": 12})
check("speed and frames reach the head",
      head.calls[-1] == ("move", "run", 2, 12), str(head.calls[-1]))

head = FakeHead()
make(head).execute("scene", {"name": "beach", "duration": 5})
check("`name` works for a scene", head.scene == "beach", str(head.calls))
check("duration reaches the head", head.calls[-1][3] == 5, str(head.calls))

# ---- names are checked --------------------------------------------------
head = FakeHead()
res = make(head).execute("scene", {"scene": "moonbase"})
check("an unknown scene is refused", not res.get("ok") and head.scene is None,
      str(res.get("error")))
check("the refusal lists the real scenes",
      "city" in (res.get("scenes") or []), str(res.get("scenes")))

res = make(head).execute("move", {"move": "teleport"})
check("an unknown motion is refused", not res.get("ok"),
      str(res.get("error")))

# ---- a name used as the command ----------------------------------------
head = FakeHead()
res = make(head).execute("dance", {})
check("a motion name can be the command",
      res.get("ok") and head.motion == "dance", str(res))

# ---- clear --------------------------------------------------------------
head = FakeHead()
p = make(head)
p.execute("cartoon", {"scene": "disco", "move": "strut"})
p.execute("cast", {"cast": ["pet", "sorceress"]})
p.execute("board", {"lines": ["One"]})
p.execute("wide", {})
res = p.execute("clear", {})
check("clear stops the scene, the motion and the cast",
      res.get("ok") and head.scene is None and head.motion is None
      and head.cast == [], str(res))
check("clear also erases the board and ends wide mode",
      head.board["visible"] is False and head.board["lines"] == []
      and head.wide is False, str((head.board, head.wide)))
check("clear also drops faces and props",
      head.feel == {} and head.items == [], str((head.feel, head.items)))

head = FakeHead()
res = make(head).execute("scene", {"scene": "plain"})
check("`plain` clears the background",
      res.get("ok") and head.scene is None, str(res))

# ---- a display without a stage -----------------------------------------
class PlainHead:
    pass

res = make(PlainHead()).execute("scene", {"scene": "city"})
check("a display with no stage says so", not res.get("ok"),
      str(res.get("error")))

# ---- the web head keeps the stage --------------------------------------
web = WebHead({}, lambda _event: None)
snap = web.snapshot()
check("the web head starts with a normal stage",
      snap.get("scene") is None and snap.get("motion") is None,
      str({k: snap.get(k) for k in ("scene", "motion", "motion_frames")}))
check("the head keeps Chef Wardo and his face",
      web.set_cast(["chef"]) == ["chef"]
      and web.snapshot().get("cast") == ["chef"],
      str(web.snapshot().get("cast")))
web.set_expression("chef", "happy")
check("the chef's face reaches the head",
      web.snapshot().get("feel", {}).get("chef") == "happy",
      str(web.snapshot().get("feel")))
check("the chef has his own voice",
      "chef" in SepianWebApp.CAST_VOICES
      and "chef" in SepianWebApp.VOICE_SETTINGS,
      str(SepianWebApp.VOICE_SETTINGS.get("chef")))
web.clear_cast()
web.set_scene("city", speed=2, duration=0)
web.set_motion("walk", speed=1.5, frames=12)
snap = web.snapshot()
check("the snapshot carries the scene",
      snap.get("scene") == "city" and snap.get("scene_speed") == 2,
      str(snap.get("scene")))
check("the snapshot carries the motion and its frames",
      snap.get("motion") == "walk" and snap.get("motion_frames") == 12,
      str(snap.get("motion")))
check("frames are clamped to a drawable range",
      web.set_motion("hop", frames=999) and web.snapshot()["motion_frames"] == 60,
      str(web.snapshot()["motion_frames"]))
web.clear_scene()
web.clear_motion()
snap = web.snapshot()
check("clear empties the stage",
      snap.get("scene") is None and snap.get("motion") is None,
      str({k: snap.get(k) for k in ("scene", "motion")}))

# ---- the prompt ---------------------------------------------------------
text = prompts.cartoon_prompt([make()]) or ""
check("the prompt describes the cartoon tools",
      "CARTOON STAGE" in text and "city" in text and "walk" in text)
check("the prompt has a usable example",
      '"command": "cartoon"' in text and '"scene": "city"' in text)
check("no cartoon plugin means no block",
      prompts.cartoon_prompt([]) is None)

# ---- the page -----------------------------------------------------------
with open(os.path.join(BASE, "web", "index.html"), encoding="utf-8") as f:
    html = f.read()
with open(os.path.join(BASE, "web", "app.css"), encoding="utf-8") as f:
    css = f.read()
with open(os.path.join(BASE, "web", "app.js"), encoding="utf-8") as f:
    js = f.read()
with open(os.path.join(BASE, "web", "sw.js"), encoding="utf-8") as f:
    sw = f.read()

_page_ver = re.search(r"app\.js\?v=(\d+)", html)
_sw_ver = re.search(r"app\.js\?v=(\d+)", sw)
check("the page and the service worker load the same app.js build",
      bool(_page_ver and _sw_ver)
      and _page_ver.group(1) == _sw_ver.group(1),
      f"page {_page_ver.group(1) if _page_ver else '?'} vs "
      f"worker {_sw_ver.group(1) if _sw_ver else '?'}")
check("cartoon voices have their own switch, on by default",
      'id="opt-cast-voice" checked' in html
      and "#opt-cast-voice" in js and "function castSoundOn" in js)
check("cartoon speech has no captions",
      'id="opt-captions"' not in html
      and 'class="cast-say' not in html
      and "function captionsOn" not in js
      and "function setBubble" not in js,
      "voice only")
check("the page has a chalkboard and a question bar",
      'id="face-board"' in html and 'id="quiz-panel"' in html
      and 'id="quiz-answer"' in html and 'id="board-lines"' in html)
check("the page has a cartoon mode button",
      'id="btn-cartoon"' in html and "Cartoon mode" in html)
check("the page reads the board, the question and wide mode",
      "applyBoard(h.board)" in js and "applyWide(h.wide)" in js
      and "function renderBoard" in js and "function renderQuiz" in js)
check("the page checks a number in digits or words",
      "function answersMatch" in js and "NUMBER_WORDS" in js
      and "firstNumber" in js)
check("a question pauses the step clock",
      "if (quiz.active) {" in js and "quiz.deadline" in js
      and "submitQuizAnswer" in js)
check("the chat box still sends to Adam while a question waits",
      "if (quiz.active) {\n    submitQuizAnswer(text);" not in js)
check("the page has the chalkboard and question styles",
      ".face-board" in css and ".quiz-panel" in css
      and "body.cartoon-wide .conversation" in css
      and "body.cartoon-wide .layout" in css)
check("cartoon mode is a full-width band shorter than it is wide",
      "body.cartoon-wide .layout {\n  grid-template-columns: minmax(0, 1fr);"
      in css
      and "max-width: none" in css
      and "height: clamp(220px, 52vh, 56vw)" in css
      and "aspect-ratio: auto" in css)

check("the page has a scene canvas", 'id="face-scene"' in html)
check("the body layers move as one wrapper",
      'id="face-body"' in html and 'class="face-body"' in html)
check("the motion cycle has its own wrapper",
      'id="face-sprite"' in html and 'class="face-sprite"' in html)
check("the page has a cast canvas", 'id="face-cast"' in html)
check("the page reads the stage from the head",
      "applyCartoon(h)" in js and "h.scene" in js and "h.motion" in js)
check("the page reads the cast from the head",
      "applyCast(h)" in js and "h.cast" in js and "h.script" in js)
check("Adam can step out of a cartoon",
      ".face-stack.adam-away #face-body" in css
      and "castState.adamOn" in js and "function syncAdamStage" in js
      and "h.adam !== false" in js)
check("the pet, The Sorceress and Chef Wardo are drawn",
      "function drawPet" in js and "function drawSorceress" in js
      and "function drawChef" in js and "function drawChefFace" in js)
check("the page knows where Chef Wardo stands and draws him",
      'const CAST_HOME = { pet: "left", sorceress: "right", '
      'chef: "left" };' in js
      and "if (chef) drawChef(c, chef, w, h, ground, t);" in js)
check("Chef Wardo has a jar of peanut butter and a spoon",
      "function drawPeanutJar" in js and "function drawChefSpoon" in js
      and 'fillText("PB"' in js and 'who === "chef" && chef' in js)
check("Chef Wardo cheers a right answer with GOT EMMM!",
      'const CHEF_CHEER = "GOT EMMM!"' in js
      and 'const CHEF_CHEER_SAID = "Got \'em!";' in js
      and "function chefCheer(ok, seconds)" in js
      and "if (!ok) return false;" in js
      and "if (!chef) return false;" in js
      and 'chef.mode = "lick"' in js
      and 'playCastLine("chef", CHEF_CHEER_SAID, 1.8)' in js
      and 'chef: { pitch:' in js,
      "the chef licks his spoon and speaks")
check("a right answer sets the chef off in the quiz",
      "chefCheer(ok, seconds)" in js.split("function submitQuizAnswer", 1)[1],
      "the cheer is wired to the quiz")
check("the script runner is in the page",
      "function nextStep" in js and "function castStep" in js)
check("the leash is drawn to the pet",
      "function drawLeash" in js and "castState.leash" in js)
check("every motion the plugin offers has a page cycle",
      all(f"move-{name}" in css for name in MOVES),
      ", ".join(name for name in MOVES if f"move-{name}" not in css))
check("every action Adam can script has a page cycle",
      all(f"move-{name}" in css for name in ACTIONS),
      ", ".join(name for name in ACTIONS if f"move-{name}" not in css))
check("the page draws every expression on the cast",
      "function drawPetFace" in js and "function drawSorceressFace" in js
      and "ch.feel" in js)
face_block = js.split("function faceForFeel", 1)[1].split("function applyHead", 1)[0]
missing_faces = [name for name in EXPRESSIONS
                 if f"{name}:" not in face_block]
check("every expression has an Adam face",
      not missing_faces, ", ".join(missing_faces))
check("the page draws items for hands and the stage",
      "function drawCastItem" in js and "function drawStageItems" in js
      and "castState.items" in js)
item_block = js.split("function drawCastItem", 1)[1].split(
    "function drawStageItems", 1)[0]
missing_items = [name for name in ITEMS if f'case "{name}"' not in item_block]
check("every item has a drawing",
      not missing_items, ", ".join(missing_items))
check("a prop draws without a side character",
      "|| castState.items.size > 0" in js
      and "castState.chars.size || castState.items.size" in js
      and "hasCast || castState.items.size > 0" in js,
      "stage gate ignores items")
check("a script step sets a face and an item",
      "step.feel !== undefined" in js and "step.item !== undefined" in js
      and "item_who" in js)
check("the page moves a prop instead of copying it",
      "function moveItem" in js and "held.name === thing" in js
      and "step.give" in js)
check("the page draws prop pictures Adam made",
      "function applyCustomProps" in js
      and "function drawCustomPropItem" in js
      and "castState.customProps" in js
      and "custom_props" in js)
check("the page draws character pictures Adam made",
      "function applyCustomChars" in js
      and "function drawCustomCharacter" in js
      and "castState.customChars" in js
      and "custom_chars" in js)
check("the page holds props in each character's hand and pose",
      'castState.items.get("pet")' in js
      and 'castState.items.get("sorceress")' in js
      and 'castState.items.get("chef")' in js
      and "function adamHandPoint" in js)
check("a show face uses Adam's own art",
      "function faceForFeel" in js and "castState.adamFeel" in js
      and "scared: \"stressed\"" in js)
painted = [name for name in SCENES if name != "plain"]
check("every scene the plugin offers has a painter",
      all(f"{name}(c, w, h" in js for name in painted),
      ", ".join(name for name in painted if f"{name}(c, w, h" not in js))
check("`plain` is the normal room, not a painted scene",
      "plain" in SCENES and "plain(c, w, h" not in js)
check("the page paints a kitchen with a working sink, stove and oven",
      "function kitchenItemsFor" in js
      and "cartoon.kitchen" in js and "k.sink" in js and "k.stove" in js
      and "k.ovenAnim" in js and "k.baking" in js
      and "function tickKitchen" in js and "applyKitchenState" in js,
      "kitchen stage missing")
check("a script step can work the kitchen",
      "step.kitchen" in js and "function applyKitchenStep" in js)
check("kitchen props sit on the appliances",
      "held.kitchen" in js and 'kitchenItemsFor("oven")' in js
      and 'kitchenItemsFor("stove")' in js
      and 'kitchenItemsFor("sink")' in js)
check("the page draws a table and the props on it",
      "function drawTable" in js and "function drawTables" in js
      and "castState.tables" in js and "held.table" in js)
check("the table gate needs no side character",
      "castState.tables.size > 0" in js
      and "|| castState.tables.size > 0" in js)
check("the page draws a flash card",
      "function drawFlashCard" in js and "function drawCardShape" in js
      and "castState.card" in js and "function cardShowsAnswer" in js)
check("a card step puts the card on the stage",
      "step.card" in js and "castState.cardRevealed" in js)
check("a quiz waits only as long as its step says",
      "Number(step.wait)" in js)
shape_block = js.split("function drawCardShape", 1)[1].split(
    "function drawFlashCard", 1)[0]
missing_shapes = [name for name in FLASH_SHAPES
                  if name not in ("star",) and f'"{name}"' not in shape_block]
check("every shape has a drawing",
      not missing_shapes and "starShape(c, x, y, r" in shape_block,
      ", ".join(missing_shapes))
check("a table item is drawn on its table, not on the floor",
      "if (held.table) continue;" in js and "held.place === place" in js)
check("the Motion option stops the body cycle",
      "body.no-motion .face-sprite" in css)

# ---- the side characters -----------------------------------------------
head = FakeHead()
p = make(head)
res = p.execute("cast", {"cast": ["pet"]})
check("`cast pet` puts the pet on stage",
      res.get("ok") and head.cast == ["pet"], str(res))
p.execute("cast", {"character": "sorceress"})
check("a second cast adds the sorceress",
      head.cast == ["pet", "sorceress"], str(head.cast))
p.execute("cast", {"cast": "Puff", "place": "right", "leash": False})
check("a known nickname works and is not duplicated",
      head.cast == ["pet", "sorceress"], str(head.cast))
check("place and leash reach the head",
      head.calls[-1] == ("cast", ["pet"], "right", False, False),
      str(head.calls[-1]))
p.execute("cast", {"character": "sorceress", "place": "left"})
check("a cast without a leash arg leaves the leash alone",
      head.calls[-1][3] is None, str(head.calls[-1]))
res = p.execute("cast", {"cast": "moon"})
check("an unknown character is refused", not res.get("ok"),
      str(res.get("error")))

res = p.execute("dismiss", {"character": "pet"})
check("`dismiss pet` takes only the pet off",
      res.get("ok") and head.cast == ["sorceress"], str(head.cast))

# ---- Chef Wardo ----------------------------------------------------------
check("Chef Wardo is one of the cast",
      set(CHARACTERS) == {"pet", "sorceress", "chef"}
      and "8" in CHARACTERS["chef"]
      and "peanut butter" in CHARACTERS["chef"].lower(),
      str(CHARACTERS.get("chef")))
head = FakeHead()
p = make(head)
res = p.execute("cast", {"cast": "Chef Wardo"})
check("`cast Chef Wardo` puts the chef on stage",
      res.get("ok") and head.cast == ["chef"], str(res))
res = p.execute("cast", {"cast": "all"})
check("cast all brings every character",
      res.get("ok") and head.cast == ["chef", "pet", "sorceress"],
      str(head.cast))
res = p.execute("script", {"steps": [{"who": "chef", "do": "wave",
                                      "say": "GOT EMMM!",
                                      "seconds": 2}]})
check("the chef can act in a script", res.get("ok"), str(res))
res = p.execute("script", {"steps": [{"who": "chef", "do": "cast"}]})
check("the chef cannot cast a spell", not res.get("ok"),
      str(res.get("error")))
res = p.execute("expression", {"who": "chef", "feel": "happy"})
check("the chef can wear a face",
      res.get("ok") and head.feel.get("chef") == "happy", str(res))
res = p.execute("dismiss", {"character": "wardo"})
check("`dismiss wardo` takes the chef off",
      res.get("ok") and head.cast == ["pet", "sorceress"], str(head.cast))

# ---- faces and props ----------------------------------------------------
check("there are many faces and items",
      len(EXPRESSIONS) >= 8 and len(ITEMS) >= 12,
      f"{len(EXPRESSIONS)} faces, {len(ITEMS)} items")
head = FakeHead()
p = make(head)
res = p.execute("expression", {"who": "sorceress", "feel": "happy"})
check("an expression reaches the head",
      res.get("ok") and head.feel.get("sorceress") == "happy", str(res))
res = p.execute("expression", {"who": "pet", "expression": "scared"})
check("the expression alias works for the pet",
      res.get("ok") and head.feel.get("pet") == "scared", str(res))
res = p.execute("expression", {"who": "adam"})
check("a bare expression puts Adam's face to rest",
      res.get("ok") and "adam" not in head.feel, str(res))
res = p.execute("expression", {"who": "adam", "feel": "furious"})
check("a face synonym maps to the real one",
      res.get("ok") and head.feel.get("adam") == "angry", str(res))
res = p.execute("expression", {"who": "moon", "feel": "happy"})
check("an unknown face actor is refused", not res.get("ok"),
      str(res.get("error")))
res = p.execute("expression", {"who": "adam", "feel": "glowing"})
check("an unknown expression is refused",
      not res.get("ok") and "happy" in str(res.get("expressions")), str(res))

head = FakeHead()
p = make(head)
res = p.execute("prop", {"item": "flower", "who": "adam"})
check("an item reaches the head",
      res.get("ok") and head.items and head.items[0]["item"] == "flower"
      and head.items[0]["who"] == "adam", str(res))
res = p.execute("prop", {"prop": "present", "who": "stage",
                         "place": "right"})
check("a gift synonym goes on the stage",
      res.get("ok") and head.items[-1]["item"] == "gift"
      and head.items[-1]["place"] == "right", str(res))
res = p.execute("prop", {"item": "moonstone"})
check("an unknown item is refused",
      not res.get("ok") and "flower" in str(res.get("items")), str(res))
res = p.execute("prop", {"item": "flower", "who": "moon"})
check("an unknown prop holder is refused", not res.get("ok"),
      str(res.get("error")))
res = p.execute("prop", {"item": "flower", "who": "adam", "off": True})
check("a prop can be put away",
      res.get("ok") and all(it["who"] != "adam" for it in head.items),
      str(head.items))
p.execute("prop", {"item": "balloon", "who": "pet"})
p.execute("prop", {"item": "cake", "who": "sorceress"})
p.execute("prop", {"item": "heart", "who": "adam"})
p.execute("prop", {"item": "star", "who": "stage"})
res = p.execute("clear", {})
check("clear puts every prop away", res.get("ok") and head.items == [],
      str(head.items))

# ---- passing and putting down a prop -----------------------------------
head = FakeHead()
p = make(head)
p.execute("prop", {"item": "flower", "who": "adam"})
res = p.execute("prop", {"who": "pet"})
check("a prop-only call passes Adam's item to another character",
      res.get("ok") and res.get("passed") is True
      and res.get("from") == "adam" and res.get("who") == "pet"
      and [it for it in head.items if it["item"] == "flower"]
      == [{"item": "flower", "who": "pet", "place": "center"}],
      str((res, head.items)))
res = p.execute("prop", {"who": "stage", "place": "left",
                         "from": "pet"})
check("a prop-only call puts an item down on the stage",
      res.get("ok") and res.get("from") == "pet"
      and [it for it in head.items if it["item"] == "flower"]
      == [{"item": "flower", "who": "stage", "place": "left"}],
      str((res, head.items)))
res = p.execute("prop", {"who": "adam"})
check("a pass with nothing in the giver's hand is refused",
      not res.get("ok"), str(res.get("error")))
head = FakeHead()
p = make(head)
p.execute("prop", {"item": "cake", "who": "table", "place": "center"})
res = p.execute("prop", {"item": "cake", "who": "pet"})
check("taking a table prop gives it to the hand and clears the table",
      res.get("ok") and head.items == [{"item": "cake", "who": "pet",
                                        "place": "center"}],
      str(head.items))
res = p.execute("script", {"steps": [
    {"who": "adam", "do": "wave", "item": "flower"},
    {"who": "adam", "do": "idle", "give": "pet"}]})
check("a script step can pass the held item with give",
      res.get("ok") and head.script[1].get("give") == "pet"
      and "item" not in head.script[1], str(head.script))

# ---- making a new prop picture -----------------------------------------
from PIL import Image as PILImage


class FakeImagePlugin:
    enabled = True

    def __init__(self, src):
        self.src = src
        self.calls = []

    def execute(self, command, args):
        self.calls.append((command, args))
        if command == "generate":
            return {"ok": True, "image_path": self.src, "provider": "test"}
        return {"ok": False, "error": "local not needed"}


class FakePluginManager:
    def __init__(self, plugin):
        self.plugin = plugin

    def get_plugin(self, name):
        if name == "ImageGenerationPlugin":
            return self.plugin
        return None


work = tempfile.mkdtemp(prefix="cartoon_prop_test_")
src = os.path.join(work, "gen.png")
art = PILImage.new("RGB", (80, 80), (255, 255, 255))
art.paste((220, 50, 50), (22, 14, 58, 66))
art.save(src)
web = WebHead({}, lambda _event: None)
plugin = CartoonPlugin()
plugin.prop_dir = os.path.join(work, "props")
plugin.custom_props = {}
fake_image = FakeImagePlugin(src)
plugin.set_app(type("App", (), {
    "head": web, "plugin_manager": FakePluginManager(fake_image)})())
res = plugin.execute("make_prop", {"name": "Toy Robot",
                                   "prompt": "a red toy robot"})
check("make_prop makes a new cartoon prop",
      res.get("ok") and res.get("prop") == "toy_robot"
      and fake_image.calls
      and "cartoon prop" in fake_image.calls[0][1].get("prompt", ""),
      str(res))
prop_file = plugin.prop_image_path("toy_robot")
with PILImage.open(prop_file) as cut:
    check("the new prop is cut out on a clear background",
          prop_file.endswith(".png") and cut.mode == "RGBA"
          and cut.getpixel((0, 0))[3] == 0,
          str((prop_file, cut.mode, cut.getpixel((0, 0)))))
snap = web.snapshot()
check("the head carries the new prop picture",
      (snap.get("custom_props") or {}).get("toy_robot", {}).get("url")
      == "/api/cartoon/prop?name=toy_robot", str(snap.get("custom_props")))
res = plugin.execute("prop", {"item": "toy_robot", "who": "adam"})
held = [it for it in web.snapshot()["items"] if it["item"] == "toy_robot"]
check("the new prop can be held",
      res.get("ok") and held and held[0]["who"] == "adam", str(res))
plugin.custom_props["magic_wand"] = {
    "name": "magic_wand", "file": "magic_wand.png", "prompt": "a wand"}
plugin._register_props_on_head(web)
res = plugin.execute("prop", {"item": "magic wand", "who": "adam"})
held = [it for it in web.snapshot()["items"] if it["item"] == "magic_wand"]
check("a made prop keeps its name when a spelling alias exists",
      res.get("ok") and res.get("item") == "magic_wand"
      and held and held[0]["who"] == "adam", str((res, held)))
res = plugin.execute("script", {"steps": [
    {"who": "adam", "do": "wave", "item": "magic wand"}]})
check("a made prop keeps its name in a script step",
      res.get("ok")
      and web.snapshot()["script"][0].get("item") == "magic_wand",
      str(res))
res = plugin.execute("prop", {"item": "toy_robot", "who": "adam"})
res = plugin.execute("prop", {"who": "pet"})
held = [it for it in web.snapshot()["items"] if it["item"] == "toy_robot"]
check("the new prop can be passed to another character",
      res.get("ok") and res.get("passed") is True
      and held and held[0]["who"] == "pet", str((res, held)))
res = plugin.execute("script", {"steps": [
    {"who": "adam", "do": "wave", "item": "toy_robot"}]})
check("the new prop works in a script step",
      res.get("ok") and web.snapshot()["script"][0].get("item") == "toy_robot",
      str(res))
res = plugin.execute("prop", {"item": "toy_robot", "who": "stage",
                              "place": "right"})
check("the new prop can be put down on the stage",
      res.get("ok") and [it for it in web.snapshot()["items"]
                         if it["item"] == "toy_robot"][0]["who"] == "stage",
      str(res))
res = plugin.execute("make_prop", {"name": "flower", "prompt": "x"})
check("make_prop will not overwrite a built-in prop",
      not res.get("ok"), str(res.get("error")))
reloaded = CartoonPlugin()
reloaded.prop_dir = plugin.prop_dir
reloaded._load_props()
check("a made prop is kept after a reload",
      "toy_robot" in reloaded.custom_props
      and reloaded.prop_image_path("toy_robot"), str(reloaded.custom_props))
off = CartoonPlugin()
off.prop_dir = os.path.join(work, "props2")
off.custom_props = {}
off.set_app(FakeApp(web))
res = off.execute("make_prop", {"name": "x1", "prompt": "a box"})
check("make_prop says when image generation is off",
      not res.get("ok") and "ImageGenerationPlugin" in str(res.get("error")),
      str(res.get("error")))

# ---- characters made for the stage -------------------------------------
plugin.char_dir = os.path.join(work, "cast")
plugin.custom_chars = {}
plugin.set_app(type("App", (), {
    "head": web, "plugin_manager": FakePluginManager(fake_image)})())
res = plugin.execute("make_character", {
    "name": "Robin", "prompt": "a cheerful girl explorer", "place": "left"})
check("make_character makes a new cartoon character",
      res.get("ok") and res.get("character") == "robin"
      and "cartoon character" in fake_image.calls[-1][1].get("prompt", ""),
      str(res))
char_file = plugin.character_image_path("robin")
check("the new character is cut out and comes on stage",
      char_file and char_file.endswith(".png")
      and "robin" in (res.get("cast") or [])
      and "robin" in web.snapshot()["cast"]
      and web.snapshot()["cast_place"].get("robin") == "left",
      str((char_file, res, web.snapshot().get("cast"))))
snap = web.snapshot()
check("the head carries the new character picture",
      (snap.get("custom_chars") or {}).get("robin", {}).get("url")
      == "/api/cartoon/character?name=robin", str(snap.get("custom_chars")))
res = plugin.execute("prop", {"item": "toy_robot", "who": "robin"})
held = [it for it in web.snapshot()["items"] if it["item"] == "toy_robot"]
check("a made character can hold a prop",
      res.get("ok") and held and held[0]["who"] == "robin",
      str((res, held)))
res = plugin.execute("script", {"steps": [
    {"who": "robin", "do": "wave", "say": "Hello!",
     "item": "toy_robot", "item_who": "robin"}]})
check("a made character works in a script step",
      res.get("ok") and web.snapshot()["script"][0].get("who") == "robin",
      str(res))
res = plugin.execute("dismiss", {"character": "robin"})
check("a made character can leave the stage",
      res.get("ok") and "robin" not in web.snapshot()["cast"], str(res))
res = plugin.execute("make_character", {"name": "chef", "prompt": "x"})
check("make_character will not overwrite a built-in character",
      not res.get("ok"), str(res.get("error")))
reloaded_chars = CartoonPlugin()
reloaded_chars.char_dir = plugin.char_dir
reloaded_chars._load_chars()
check("a made character is kept after a reload",
      "robin" in reloaded_chars.custom_chars
      and reloaded_chars.character_image_path("robin"),
      str(reloaded_chars.custom_chars))
res = plugin.execute("delete_character", {"name": "chef"})
check("delete_character will not delete a built-in character",
      not res.get("ok"), str(res.get("error")))
res = plugin.execute("delete_character", {"name": "nobody"})
check("delete_character reports an unknown made character",
      not res.get("ok") and "nobody" in str(res.get("error")),
      str(res.get("error")))
res = plugin.execute("delete_character", {"name": "Robin"})
check("delete_character deletes a made character",
      res.get("ok") and res.get("deleted") == "robin"
      and "robin" not in plugin.custom_chars
      and "robin" not in web.snapshot().get("custom_chars", {})
      and "robin" not in web.snapshot()["cast"]
      and not os.path.exists(char_file),
      str((res, plugin.custom_chars, web.snapshot().get("custom_chars"))))
check("delete_character removes the character picture from disk",
      not os.path.exists(char_file), str(char_file))
reloaded_after = CartoonPlugin()
reloaded_after.char_dir = plugin.char_dir
reloaded_after._load_chars()
check("a deleted character stays gone after a reload",
      "robin" not in reloaded_after.custom_chars
      and not reloaded_after.character_image_path("robin"),
      str(reloaded_after.custom_chars))
shutil.rmtree(work, ignore_errors=True)

# ---- tables and flash cards --------------------------------------------
check("there are story backgrounds",
      all(name in SCENES for name in ("classroom", "castle", "bedroom",
                                      "kitchen", "garden", "market",
                                      "cave", "ship")),
      ", ".join(name for name in ("classroom", "castle", "bedroom",
                                  "kitchen", "garden", "market", "cave",
                                  "ship") if name not in SCENES))
head = FakeHead()
p = make(head)
res = p.execute("table", {"place": "left", "style": "school"})
check("a table reaches the head",
      res.get("ok") and head.tables.get("left") == "school", str(res))
res = p.execute("table", {"style": "rocket"})
check("an unknown table style is refused",
      not res.get("ok") and "wood" in str(res.get("styles")), str(res))
res = p.execute("table", {"place": "left", "off": True})
check("a table can be put away",
      res.get("ok") and "left" not in head.tables, str(head.tables))
check("the three table styles are real",
      sorted(TABLE_STYLES) == ["picnic", "school", "wood"],
      str(sorted(TABLE_STYLES)))

head = FakeHead()
p = make(head)
res = p.execute("prop", {"item": "cake", "who": "table",
                         "place": "center"})
check("a prop can sit on a table",
      res.get("ok") and head.items[-1]["who"] == "table"
      and head.items[-1]["place"] == "center", str(res))
res = p.execute("prop", {"item": "apple", "who": "desk",
                         "place": "right"})
check("a desk is a table for a prop",
      res.get("ok") and head.items[-1]["who"] == "table"
      and head.items[-1]["place"] == "right", str(res))
res = p.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "item": "cake",
     "item_who": "table", "to": "left"}]})
check("a step can put an item on a table",
      res.get("ok") and head.script[-1].get("item_who") == "table",
      str(head.script[-1]))

head = FakeHead()
p = make(head)
res = p.execute("flash", {"set": "add", "count": 4})
cards = res.get("cards") or []
check("a flash card show plays",
      res.get("ok") and len(cards) == 4, str(res.get("error")))
check("every addition card has a sum and an answer",
      all(card.get("kind") == "math" and "+" in card.get("front", "")
          and card.get("answer") for card in cards), str(cards))
check("a quiz card waits for an answer",
      all(step.get("ask") and step.get("answer") and step.get("wait")
          for step in head.script), str(head.script[:1]))
check("a flash card rides in its step",
      all(isinstance(step.get("card"), dict) for step in head.script),
      str(head.script[:1]))
check("a flash show is silent like a script",
      res.get("silent") is True, str(res))
res = p.execute("flash", {"set": "times", "count": 3, "quiz": False})
check("a reading card says its answer",
      res.get("ok") and all("ask" not in step for step in head.script)
      and all(step.get("say") and step["card"].get("reveal_after")
              for step in head.script), str(head.script[:1]))
res = p.execute("flash", {"set": "rocket"})
check("an unknown flash card set is refused",
      not res.get("ok") and "add" in str(res.get("sets")), str(res))

for name, kind in (("sub", "math"), ("mul", "math"), ("div", "math"),
                   ("letters", "letter"), ("colors", "color"),
                   ("shapes", "shape")):
    deck = _flash_cards(name, 6)
    check(f"the {name} deck deals real cards",
          name in FLASH_SETS and len(deck) == 6
          and all(card.get("kind") == kind and card.get("front")
                  and card.get("answer") for card in deck),
          str(deck[:1]))
colour_cards = _flash_cards("colors", 3)
check("a colour card carries its shade",
      all(card.get("color") in FLASH_COLORS.values() for card in colour_cards),
      str(colour_cards[:1]))
shape_cards = _flash_cards("shapes", 4)
check("a shape card names a shape",
      all(card.get("shape") in FLASH_SHAPES for card in shape_cards),
      str(shape_cards[:1]))
letter_cards = _flash_cards("letters", 5)
check("a letter card carries a word",
      all(card.get("word") and card.get("answer") for card in letter_cards),
      str(letter_cards[:1]))

# ---- the script ---------------------------------------------------------
head = FakeHead()
p = make(head)
steps = [
    {"who": "pet", "do": "bark", "say": "Squeak!"},
    {"who": "sorceress", "do": "cast", "say": "Watch this."},
    {"who": "adam", "do": "walk", "to": "right", "seconds": 3},
]
res = p.execute("script", {"steps": steps})
check("a script is accepted", res.get("ok"), str(res.get("error")))

class MarkerApp(FakeApp):
    def __init__(self, head):
        super().__init__(head)
        self.marked = 0

    def mark_cartoon_performance(self):
        self.marked += 1

marker = MarkerApp(FakeHead())
marker_plugin = CartoonPlugin()
marker_plugin.set_app(marker)
marker_res = marker_plugin.execute("script", {
    "steps": [{"who": "adam", "do": "idle", "say": "Hi"}]})
check("a script tells the page to silence the explanation",
      marker_res.get("ok") and marker.marked == 1,
      str(marker.marked))
check("a script result asks the chat not to print it",
      marker_res.get("silent") is True, str(marker_res))
check("the script adds its actors to the cast",
      head.cast == ["pet", "sorceress"], str(head.cast))
check("the script keeps the steps in order",
      [s.get("who") for s in head.script] == ["pet", "sorceress", "adam"],
      str(head.script))

check("a step keeps its line and place",
      head.script[0].get("say") == "Squeak!"
      and head.script[2].get("to") == "right"
      and head.script[2].get("seconds") == 3, str(head.script))

fhead = FakeHead()
fp = make(fhead)
res = fp.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "feel": "happy", "say": "Hello!"},
    {"who": "sorceress", "do": "cast", "feel": "furious",
     "item": "wand", "say": "Watch!"},
    {"who": "pet", "do": "bark", "item": "present",
     "item_who": "adam", "say": "Squeak!"},
    {"who": "adam", "do": "idle", "item": "star",
     "item_who": "stage", "to": "left", "say": "Look."},
]})
check("a step keeps its face",
      res.get("ok") and fhead.script[0].get("feel") == "happy"
      and fhead.script[1].get("feel") == "angry", str(fhead.script))
check("a step keeps its item and holder",
      fhead.script[1].get("item") == "wand"
      and fhead.script[1].get("item_who") == "sorceress"
      and fhead.script[2].get("item") == "gift"
      and fhead.script[2].get("item_who") == "adam", str(fhead.script))
check("a stage item is placed on the stage",
      fhead.script[3].get("item") == "star"
      and fhead.script[3].get("item_who") == "stage"
      and fhead.script[3].get("to") == "left", str(fhead.script[3]))
res = fp.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "feel": "glowing"}]})
check("an unknown face in a step is refused", not res.get("ok"),
      str(res.get("error")))
res = fp.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "item": "moonstone"}]})
check("an unknown item in a step is refused", not res.get("ok"),
      str(res.get("error")))

res = p.execute("script", {"steps": [{"who": "dragon", "do": "idle"}]})
check("an unknown actor is refused", not res.get("ok"),
      str(res.get("error")))
res = p.execute("script", {"steps": [{"who": "pet", "do": "fly"}]})
check("an unknown action is refused", not res.get("ok"),
      str(res.get("error")))
res = p.execute("script", {"steps": [{"who": "pet", "do": "walk",
                                       "to": "moon"}]})
check("an unknown place is refused", not res.get("ok"),
      str(res.get("error")))
res = p.execute("script", {"steps": [{"who": "sorceress", "do": "cast a spell"}]})
check("a wordy action maps to a real one",
      res.get("ok") and head.script[-1]["do"] == "cast", str(res))
res = p.execute("script", {"steps": [{"who": "pet", "do": "cast"}]})
check("a spell from the pet is refused, not ignored",
      not res.get("ok") and "pet" in str(res.get("error")), str(res))
res = p.execute("script", {"steps": [{"who": "sorceress",
                                       "do": "bark"}]})
check("a bark from the sorceress is refused",
      not res.get("ok"), str(res.get("error")))
res = p.execute("script", {"steps": [{"who": "adam", "do": "wave"}]})
check("Adam can wave in a script",
      res.get("ok") and head.script[-1]["do"] == "wave", str(res))
res = p.execute("script", {"steps": [{"who": "pet", "do": "wave"}]})
check("the pet can wave a paw", res.get("ok"), str(res.get("error")))

# ---- chained scenes and a 15-minute show -------------------------------
head = FakeHead()
p = make(head)
res = p.execute("script", {"steps": [
    {"scene": "city", "who": "sorceress", "do": "walk",
     "say": "Look at the lights."},
    {"scene": "space", "who": "adam", "do": "float",
     "say": "Now we fly!"},
]})
check("a step can change the scene",
      res.get("ok") and [s.get("scene") for s in head.script]
      == ["city", "space"], str(head.script))
check("the result reports the show length",
      res.get("steps") == 2 and res.get("seconds", 0) > 0, str(res))
res = make(FakeHead()).execute("script", {"steps": [
    {"scene": "moonbase", "who": "adam", "do": "idle"}]})
check("an unknown scene in a step is refused", not res.get("ok"),
      str(res.get("error")))
head = FakeHead()
res = make(head).execute("script", {"steps": [
    {"who": "adam", "do": "idle", "seconds": 999}]})
check("a step is capped at 60 seconds",
      res.get("ok") and head.script[-1]["seconds"] == 60,
      str(head.script[-1]))

fifteen = [{"who": "adam", "do": "idle", "seconds": 60}
           for _ in range(15)]
res = make(FakeHead()).execute("script", {"steps": fifteen})
check("a 15-minute show is accepted",
      res.get("ok") and res.get("seconds") == 900, str(res.get("error")))
res = make(FakeHead()).execute("script", {"steps": fifteen + [
    {"who": "adam", "do": "idle", "seconds": 60}]})
check("a show longer than 15 minutes is refused",
      not res.get("ok") and "900" in str(res.get("error")),
      str(res.get("error")))
res = make(FakeHead()).execute("script", {"steps": [
    {"who": "adam", "do": "idle"}
    for _ in range(SCRIPT_MAX_STEPS + 1)]})
check("a show with too many steps is refused", not res.get("ok"),
      str(res.get("error")))
check("the limits are 15 minutes and 240 steps",
      SCRIPT_MAX_SECONDS == 900 and SCRIPT_MAX_STEPS == 240,
      f"{SCRIPT_MAX_SECONDS}/{SCRIPT_MAX_STEPS}")
check("the step length rule is shared with the page and the head",
      _second_count({"do": "idle", "say": "x" * 100})
      == WebHead._step_seconds({"do": "idle", "say": "x" * 100}),
      f"{_second_count({'do': 'idle', 'say': 'x' * 100})} vs "
      f"{WebHead._step_seconds({'do': 'idle', 'say': 'x' * 100})}")
check("every action has the same run time in the plugin and the head",
      SCRIPT_SECONDS == WebHead.STEP_DURATIONS,
      str({k: (v, WebHead.STEP_DURATIONS.get(k))
           for k, v in SCRIPT_SECONDS.items()
           if WebHead.STEP_DURATIONS.get(k) != v}))

# ---- the ready-made 15-minute ABC cartoon ------------------------------
abc_steps = abc_show_steps()
abc_total = sum(_second_count(step) for step in abc_steps)
check("the ABC cartoon runs exactly 15 minutes",
      abc_total == ABC_SHOW_SECONDS == 900.0
      and len(abc_steps) <= SCRIPT_MAX_STEPS,
      f"{abc_total}s, {len(abc_steps)} steps")
check("the ABC cartoon has a title for Adam and his friends",
      "ABC" in ABC_SHOW_TITLE and "Adam" in ABC_SHOW_TITLE
      and "Friends" in ABC_SHOW_TITLE, ABC_SHOW_TITLE)
check("the ABC cartoon stars Adam and all three friends",
      {step["who"] for step in abc_steps}
      == {"adam", "pet", "sorceress", "chef"},
      str({step["who"] for step in abc_steps}))
letter_cards = {step["card"]["front"][0] for step in abc_steps
                if step.get("card")
                and step["card"].get("kind") == "letter"}
check("the ABC cartoon shows all 26 letters on cards",
      letter_cards == set("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
      str(sorted(letter_cards)))
check("the ABC cartoon pauses for the child to say each letter",
      sum(1 for step in abc_steps
          if step.get("say", "").startswith("Your turn! Say"))
      >= 26,
      "no say-it pause per letter")
check("the ABC cartoon visits the lesson scenes",
      {"classroom", "garden", "kitchen", "stage"}
      <= {step.get("scene") for step in abc_steps},
      str({step.get("scene") for step in abc_steps}))
check("the button-started ABC show is a real 15-minute script",
      make(FakeHead()).execute("script", {"steps": abc_steps}).get("ok")
      and make(FakeHead()).execute("script", {"steps": abc_steps})
      .get("seconds") == 900,
      "the plugin refused the ABC script")

abc_web = WebHead({}, lambda _event: None)
abc_web.play_script(abc_steps[:1], hold_reply=False)
check("a button-started show leaves the chat reply alone",
      abc_web.snapshot().get("script_hold") is False,
      str(abc_web.snapshot().get("script_hold")))
abc_web.play_script(abc_steps[:1])
check("a chat-started show still holds its written reply",
      abc_web.snapshot().get("script_hold") is True,
      str(abc_web.snapshot().get("script_hold")))

# ---- the chalkboard -----------------------------------------------------
head = FakeHead()
p = make(head)
res = p.execute("board", {"title": "Maths",
                          "lines": ["3 + 2 = ?", "Count the stars."]})
check("the board writes a title and lines",
      res.get("ok") and head.board["title"] == "Maths"
      and head.board["lines"] == ["3 + 2 = ?", "Count the stars."]
      and head.board["visible"] is True, str(res))
check("the board is reported in the result",
      (res.get("board") or {}).get("visible") is True, str(res.get("board")))
p.execute("board", {"add": ["Well done!"]})
check("add writes more lines and keeps the old ones",
      head.board["lines"] == ["3 + 2 = ?", "Count the stars.",
                              "Well done!"], str(head.board))
p.execute("board", {"lines": ["One more."], "add": True})
check("add: true appends lines passed under lines",
      head.board["lines"][-1] == "One more."
      and len(head.board["lines"]) == 4, str(head.board))
p.execute("board", {"hide": True})
check("hide puts the board away and keeps the writing",
      head.board["visible"] is False
      and len(head.board["lines"]) == 4, str(head.board))
p.execute("chalkboard", {"lines": "one\ntwo"})
check("the chalkboard alias works and a string splits into lines",
      head.board["visible"] is True and head.board["lines"] == ["one", "two"],
      str(head.board))
p.execute("board", {"clear": True})
check("board clear erases it",
      head.board["lines"] == [] and head.board["visible"] is False,
      str(head.board))
p.execute("board", {"add": True})
check("a bare add does not write a boolean",
      head.board["lines"] == [], str(head.board))
check("the board refuses a display without one",
      not make(PlainHead()).execute("board", {"lines": ["Hi"]}).get("ok"))
check("the board limits agree in the plugin and the head",
      cartoon_module.BOARD_MAX_LINES == WebHead.BOARD_MAX_LINES
      and cartoon_module.BOARD_LINE_CHARS == WebHead.BOARD_LINE_CHARS,
      f"{cartoon_module.BOARD_MAX_LINES}/{WebHead.BOARD_MAX_LINES}, "
      f"{cartoon_module.BOARD_LINE_CHARS}/{WebHead.BOARD_LINE_CHARS}")

# ---- cartoon mode -------------------------------------------------------
head = FakeHead()
p = make(head)
res = p.execute("wide", {})
check("wide fills the screen",
      res.get("ok") and res.get("wide") is True and head.wide is True,
      str(res))
res = p.execute("cartoon_mode", {"on": False})
check("cartoon_mode off brings the chat back",
      res.get("ok") and res.get("wide") is False and head.wide is False,
      str(res))
check("the display reports wide state",
      make(FakeHead()).execute("wide", {}).get("ok") is True)

# ---- a lesson question in a script -------------------------------------
head = FakeHead()
p = make(head)
res = p.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "ask": "What is 3 + 2?",
     "answer": "5"}]})
check("a script step can ask a question",
      res.get("ok") and head.script[0].get("ask") == "What is 3 + 2?"
      and head.script[0].get("answer") == "5", str(head.script))
check("the question is also the spoken line",
      head.script[0].get("say") == "What is 3 + 2?", str(head.script[0]))
res = p.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "ask": "What is 3 + 2?",
     "answer": "5|five", "correct": "Yes! Five.",
     "wrong": "No. It is five."}]})
check("a quiz keeps alternatives and its replies",
      res.get("ok") and head.script[0]["answer"] == "5|five"
      and head.script[0]["correct"] == "Yes! Five."
      and head.script[0]["wrong"] == "No. It is five.", str(head.script))
res = p.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "ask": "What is 3 + 2?"}]})
check("a question without an answer is refused",
      not res.get("ok"), str(res.get("error")))
res = p.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "answer": "5"}]})
check("an answer without a question is refused",
      not res.get("ok"), str(res.get("error")))

# ---- the web head keeps the cast and the script ------------------------
web = WebHead({}, lambda _event: None)
web.set_cast(["pet", "sorceress"], leash=True)
web.play_script([{"who": "pet", "do": "bark", "say": "Yip!"}])
snap = web.snapshot()
check("the snapshot carries the cast",
      snap.get("cast") == ["pet", "sorceress"], str(snap.get("cast")))
check("the snapshot carries the script",
      snap.get("script") and snap["script"][0].get("say") == "Yip!",
      str(snap.get("script")))
check("a script step adds its actor to the cast",
      "pet" in web.snapshot()["cast"], str(web.snapshot()["cast"]))
first_id = web.snapshot()["script_id"]
web.play_script([{"who": "adam", "do": "walk"}])
check("a new script gets a new id",
      web.snapshot()["script_id"] == first_id + 1,
      str(web.snapshot()["script_id"]))
web.dismiss("pet")
check("dismiss takes one off and stops the script",
      web.snapshot()["cast"] == ["sorceress"]
      and web.snapshot()["script"] == [], str(web.snapshot()["cast"]))
web.set_cast(["pet"], replace=True)
web.dismiss("dragon")
check("an unknown dismiss leaves the cast alone",
      web.snapshot()["cast"] == ["pet"], str(web.snapshot()["cast"]))
web.clear_cast()
check("clear_cast empties the stage",
      web.snapshot()["cast"] == [], str(web.snapshot()["cast"]))

# ---- Adam can step out so only the other characters act ----------------
head = FakeHead()
p = make(head)
res = p.execute("cartoon", {"scene": "disco", "adam": False})
check("cartoon with adam: false hides Adam",
      res.get("ok") and head.adam is False, str(res))
res = p.execute("clear", {})
check("clear brings Adam back on stage",
      res.get("ok") and head.adam is True, str(res))
head = FakeHead()
p = make(head)
res = p.execute("cast", {"cast": "pet sorceress", "without_adam": True})
check("cast without_adam hides Adam",
      res.get("ok") and head.adam is False
      and head.cast == ["pet", "sorceress"], str(res))
res = p.execute("script", {"adam": False,
                          "steps": [{"who": "adam", "do": "wave"}]})
check("a hidden Adam cannot have a script step",
      not res.get("ok"), str(res.get("error")))
head = FakeHead()
p = make(head)
res = p.execute("script", {"steps": [
    {"who": "pet", "do": "bark", "say": "Yip!"}]})
check("a pet-only script hides Adam on the head",
      res.get("ok") and head.adam is False, str(res))

web = WebHead({}, lambda _event: None)
check("the web head starts with Adam on stage",
      web.snapshot().get("adam") is True, str(web.snapshot().get("adam")))
web.play_script([{"who": "pet", "do": "bark", "say": "Yip!"}])
check("a script with no Adam step hides Adam",
      web.snapshot().get("adam") is False, str(web.snapshot().get("adam")))
web.play_script([{"who": "pet", "do": "bark"},
                 {"who": "adam", "do": "wave"}])
check("a script with an Adam step shows Adam",
      web.snapshot().get("adam") is True, str(web.snapshot().get("adam")))
web.play_script([{"who": "sorceress", "do": "cast"}])
web.clear_cast()
check("clear_cast brings Adam back",
      web.snapshot().get("adam") is True, str(web.snapshot().get("adam")))
web.set_adam(False)
check("set_adam hides Adam in the snapshot",
      web.snapshot().get("adam") is False, str(web.snapshot().get("adam")))
web.end_cartoon()
check("ending a cartoon brings Adam back",
      web.snapshot().get("adam") is True, str(web.snapshot().get("adam")))

web = WebHead({}, lambda _event: None)
web.set_expression("sorceress", "happy")
web.set_expression("adam", "wink")
web.set_item("flower", "pet", "left")
web.set_item("gift", "stage", "right")
snap = web.snapshot()
check("a face or an item brings its side character on stage",
      snap.get("cast") == ["sorceress", "pet"], str(snap.get("cast")))
check("the snapshot carries the faces",
      snap.get("feel") == {"sorceress": "happy", "adam": "wink"},
      str(snap.get("feel")))
check("the snapshot carries the props",
      len(snap.get("items") or []) == 2
      and {it["item"] for it in snap["items"]} == {"flower", "gift"},
      str(snap.get("items")))
web.set_item("cake", "pet", "center")
check("a new item replaces that holder's old one",
      [it["item"] for it in web.snapshot()["items"]
       if it["who"] == "pet"] == ["cake"], str(web.snapshot()["items"]))
web.set_item("cake", "stage", "left")
check("giving an item away takes it out of the old hand",
      [it for it in web.snapshot()["items"] if it["item"] == "cake"]
      == [{"item": "cake", "who": "stage", "place": "left", "slot": 0}],
      str(web.snapshot()["items"]))
web.clear_expression("sorceress")
web.clear_item("stage")
check("one face and one item can be cleared alone",
      "sorceress" not in web.snapshot()["feel"]
      and all(it["who"] != "stage" for it in web.snapshot()["items"]),
      str((web.snapshot()["feel"], web.snapshot()["items"])))
web.clear_expressions()
web.clear_items()
check("all faces and props can be cleared",
      web.snapshot()["feel"] == {} and web.snapshot()["items"] == [],
      str((web.snapshot()["feel"], web.snapshot()["items"])))
web.set_cast(["pet", "sorceress"])
web.set_expression("pet", "silly")
web.set_item("bone", "pet")
web.dismiss("pet")
check("dismiss takes that actor's face and item too",
      web.snapshot()["feel"] == {}
      and all(it["who"] != "pet" for it in web.snapshot()["items"]),
      str((web.snapshot()["feel"], web.snapshot()["items"])))

# ---- the web head keeps the board and cartoon mode --------------------
web = WebHead({}, lambda _event: None)
snap = web.snapshot()
check("the web head starts with the board away and the chat shown",
      snap.get("board") == {"title": "", "lines": [], "visible": False}
      and snap.get("wide") is False, str((snap.get("board"), snap.get("wide"))))
web.set_board(title="Maths", lines=["3 + 2 = ?"], show=True)
snap = web.snapshot()
check("the snapshot carries the board",
      snap["board"]["title"] == "Maths"
      and snap["board"]["lines"] == ["3 + 2 = ?"]
      and snap["board"]["visible"] is True, str(snap.get("board")))
web.set_board(lines=["4 + 1 = ?"], add=True)
check("the head appends board lines",
      web.snapshot()["board"]["lines"] == ["3 + 2 = ?", "4 + 1 = ?"],
      str(web.snapshot()["board"]))
web.set_board(show=False)
check("hiding the board keeps its writing",
      web.snapshot()["board"]["visible"] is False
      and len(web.snapshot()["board"]["lines"]) == 2,
      str(web.snapshot()["board"]))
web.set_wide(True)
check("the snapshot carries cartoon mode",
      web.snapshot()["wide"] is True, str(web.snapshot().get("wide")))
web.clear_board()
web.set_wide(False)
check("clear_board empties it and wide can go back",
      web.snapshot()["board"]["lines"] == []
      and web.snapshot()["wide"] is False,
      str((web.snapshot()["board"], web.snapshot()["wide"])))
web.play_script([{"who": "adam", "do": "idle",
                  "ask": "Ready?", "answer": "yes"}])
check("a quiz step keeps the script alive for an answer",
      web._script_until > time.time() + 80,
      str(web._script_until - time.time()))

# A finished show must not replay for a page that connects later.
web.set_cast(["pet"])
web.play_script([{"who": "pet", "do": "bark", "say": "Yip"}])
check("a script records when it ends",
      web._script_until is not None and web._script_until > time.time(),
      str(web._script_until))
web._script_until = time.time() - 1
check("a finished script expires",
      web.snapshot()["script"] == [], str(web.snapshot()["script"]))

# A show keeps its scene steps and stays alive for its full run.
web = WebHead({}, lambda _event: None)
web.set_cast(["pet"])
web.play_script([{"scene": "space", "who": "adam", "do": "float",
                  "seconds": 30}])
snap = web.snapshot()
check("the web head keeps a step's scene",
      snap["script"] and snap["script"][0].get("scene") == "space",
      str(snap["script"]))
check("a long show stays alive for its run",
      web._script_until > time.time() + 25,
      str(web._script_until - time.time()))
check("the web head refuses a show over 15 minutes",
      web.play_script([{"who": "adam", "do": "idle", "seconds": 60}
                       for _ in range(16)]) is False)

# ---- the kitchen stage: sink, stove and oven ---------------------------
head = FakeHead()
p = make(head)
res = p.execute("kitchen", {"sink": "on"})
check("turning the sink on reaches the head",
      res.get("ok") and head.kitchen.get("sink") is True, str(res))
res = p.execute("kitchen", {"stove": "on", "sink": "off"})
check("the stove and sink can change in one call",
      res.get("ok") and head.kitchen.get("stove") is True
      and head.kitchen.get("sink") is False, str(res))
res = p.execute("kitchen", {"oven": "closed"})
check("a closed oven refuses food",
      p.execute("prop", {"item": "cake", "who": "oven"}).get("ok") is False,
      str(res))
p.execute("kitchen", {"oven": "open"})
res = p.execute("prop", {"item": "cake", "who": "oven"})
check("an open oven takes something to bake",
      res.get("ok") and any(it["item"] == "cake" and it["who"] == "oven"
                           for it in head.items), str(res))
res = p.execute("prop", {"item": "pan", "who": "stove"})
check("a pan can sit on the stove",
      res.get("ok") and any(it["item"] == "pan" and it["who"] == "stove"
                           for it in head.items), str(res))
res = p.execute("prop", {"item": "plate", "who": "sink"})
check("a plate can go in the sink",
      res.get("ok") and any(it["item"] == "plate" and it["who"] == "sink"
                           for it in head.items), str(res))
res = p.execute("kitchen", {"bake": 5})
check("bake starts with seconds and closes the door",
      res.get("ok") and head.kitchen.get("baking") is True
      and head.kitchen.get("oven") is False
      and res.get("bake_seconds") == 5.0, str(res))
res = p.execute("kitchen", {"sink": "sideways"})
check("a bad kitchen value is refused", not res.get("ok"), str(res))
res = p.execute("kitchen", {"oven": "open"})
check("opening the oven stops baking",
      res.get("ok") and head.kitchen.get("oven") is True, str(res))
res = p.execute("prop", {"item": "pan", "who": "adam", "from": "stove"})
check("a pan can be taken off the stove",
      res.get("ok") and any(it["item"] == "pan" and it["who"] == "adam"
                           for it in head.items), str(res))
res = p.execute("clear", {})
check("clear turns the kitchen off and takes its props",
      res.get("ok") and head.kitchen.get("sink") is False
      and head.kitchen.get("stove") is False
      and head.kitchen.get("oven") is False
      and not [it for it in head.items
               if it["who"] in ("sink", "stove", "oven")],
      str((head.kitchen, head.items)))
check("a display without a kitchen says so",
      not make(PlainHead()).execute("kitchen", {"sink": "on"}).get("ok"))
head = FakeHead()
p = make(head)
res = p.execute("kitchen", {"bake": 5})
check("baking with an empty oven is refused",
      not res.get("ok") and head.kitchen.get("baking") is False,
      str(res.get("error")))
res = p.execute("script", {"steps": [
    {"scene": "kitchen", "who": "adam", "do": "idle",
     "kitchen": {"oven": "open"}, "say": "Open!"},
    {"who": "adam", "do": "idle", "item": "cake", "item_who": "oven",
     "kitchen": {"oven": "closed"}},
    {"who": "adam", "do": "idle", "kitchen": {"bake": 3}}]})
check("a script step can work the kitchen",
      res.get("ok") and head.script[0].get("kitchen", {}).get("oven") is True
      and head.script[1].get("item_who") == "oven"
      and head.script[2].get("kitchen", {}).get("bake") == 3.0,
      str(res))
res = p.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "kitchen": "open"}]})
check("a bad kitchen step is refused", not res.get("ok"), str(res.get("error")))

web = WebHead({}, lambda _event: None)
web_k = CartoonPlugin()
web_k.set_app(FakeApp(web))
res = web_k.execute("kitchen", {"sink": "on", "stove": "on",
                              "oven": "open"})
snap = web.snapshot()
check("the web head keeps the kitchen state",
      res.get("ok") and snap["kitchen"].get("sink") is True
      and snap["kitchen"].get("stove") is True
      and snap["kitchen"].get("oven") is True, str(snap.get("kitchen")))
web.set_item("cake", "oven", "center")
web_k.execute("kitchen", {"bake": 3})
web._kitchen["bake_until"] = time.time() - 1
snap = web.snapshot()
baked = [it for it in snap["items"] if it["who"] == "oven"]
check("baking finishes and marks the food baked",
      snap["kitchen"].get("baking") is False and baked
      and baked[0].get("baked") is True, str((snap["kitchen"], baked)))
web.set_item("plate", "sink", "center")
web_k.execute("kitchen", {"sink": "on"})
web._kitchen["wash_until"] = time.time() - 1
snap = web.snapshot()
washed = [it for it in snap["items"] if it["who"] == "sink"]
check("the sink washes what sits in it",
      washed and washed[0].get("clean") is True, str(washed))
web.set_kitchen(bake=10)
check("baking moves into the oven",
      web.snapshot()["kitchen"].get("baking") is True,
      str(web.snapshot().get("kitchen")))
web.set_kitchen(oven=True)
check("opening the door lets the heat out",
      web.snapshot()["kitchen"].get("baking") is False
      and web.snapshot()["kitchen"].get("oven") is True,
      str(web.snapshot().get("kitchen")))
web.clear_cast()
check("clear_cast resets the kitchen",
      web.snapshot()["kitchen"].get("oven") is False
      and web.snapshot()["kitchen"].get("sink") is False
      and not [it for it in web.snapshot()["items"]
               if it["who"] in ("sink", "stove", "oven")],
      str((web.snapshot().get("kitchen"), web.snapshot().get("items"))))

# ---- the prompt names the characters -----------------------------------
text = prompts.cartoon_prompt([make()]) or ""
check("the prompt names the pet and The Sorceress",
      "Puff" in text and "Sorceress" in text and "script" in text)
check("the prompt says Adam can step out for the other characters",
      "step out of a cartoon" in text and "`adam`: false" in text)
check("the prompt lists the script actions",
      "bark" in text and "cast" in text)
check("the prompt says every line is spoken",
      "spoken aloud" in text and "squeak" in text)
check("the prompt allows a 15-minute show",
      "15 minutes" in text and "240" in text)
check("the prompt says the script is the whole answer",
      "whole answer" in text and "do not write or speak" in text)
check("the prompt shows a scene change in a script",
      '\"scene\": \"city\"' in text and '\"scene\": \"space\"' in text)
web = WebHead({}, lambda _event: None)
web.play_script([{"who": "adam", "do": "idle", "item": "flower",
                  "item_who": "pet"}])
check("a step's item holder joins the cast",
      "pet" in web.snapshot()["cast"], str(web.snapshot()["cast"]))

web = WebHead({}, lambda _event: None)
web.set_table("left", "school")
check("the head keeps a table on the stage",
      web.snapshot().get("tables", {}).get("left") == "school",
      str(web.snapshot().get("tables")))
web.set_item("cake", "table", "left")
web.set_item("apple", "table", "left")
slots = sorted(it.get("slot", 0) for it in web.snapshot()["items"]
               if it["who"] == "table")
check("a table holds more than one prop", slots == [0, 1], str(slots))
web.set_item("", "table", "left")
check("a table prop can be cleared by place",
      not [it for it in web.snapshot()["items"] if it["who"] == "table"],
      str(web.snapshot()["items"]))
web.set_item("flower", "table", "center")
web.clear_table()
check("clearing the tables takes their props too",
      not web.snapshot()["tables"]
      and not [it for it in web.snapshot()["items"]
               if it["who"] == "table"], str(web.snapshot()["items"]))

check("the prompt lists faces and items",
      "`happy`" in text and "`flower`" in text and "`item_who`" in text,
      "faces/items missing")
check("the prompt teaches the expression and prop tools",
      '"command": "expression"' not in text and "`expression`" in text
      and "`prop`" in text)
check("the prompt shows a face and an item in a step",
      '"feel\": \"happy\"' in text and '"item\": \"flower\"' in text)
check("the prompt teaches the chalkboard",
      "chalkboard" in text.lower() and '"command": "board"' in text
      and '"lines"' in text)
check("the prompt teaches a question step",
      '"ask"' in text and '"answer"' in text
      and "`correct`" in text and "`wrong`" in text)
check("the prompt teaches cartoon mode",
      "`wide`" in text and '"command": "wide"' in text)
check("the prompt tells him to act it out, not narrate",
      "ACT IT OUT" in text and "DO NOT NARRATE" in text
      and "Never describe the picture" in text, "acting rules missing")
check("the prompt keeps each line short",
      "twelve words" in text)
check("the prompt asks for a start, a middle and an end",
      "a start, a middle and an end" in text)
check("the prompt lists the story backgrounds",
      all(f"`{name}`" in text for name in ("classroom", "castle",
                                           "kitchen", "garden")),
      "story scenes missing")
check("the prompt teaches tables",
      "`table`" in text and '"command": "table"' in text
      and "`picnic`" in text and 'who": "table"' in text,
      "tables missing")
check("the prompt teaches the kitchen stage",
      "`kitchen`" in text and '"command": "kitchen"' in text
      and "sink" in text and "stove" in text and "oven" in text
      and "bake" in text and "`pan`" in text,
      "kitchen stage missing from the prompt")
check("the prompt teaches flash cards",
      "flash card" in text.lower() and '"command": "flash"' in text
      and "`add`" in text and "`shapes`" in text and "`quiz`" in text,
      "flash cards missing")
check("the prompt shows an acted-out story",
      '"to": "center"' in text and '"do": "hop"' in text
      and '"command": "flash"' in text)
check("the prompt says to vary moves instead of bouncing",
      "Do not hop or bounce on every step" in text
      and "match the move to the moment" in text,
      "move variety missing")
check("the prompt asks for natural motion with a wind-up",
      "wind-up and a landing" in text and '"do": "crouch"' in text
      and '"do": "jump"' in text,
      "natural motion missing")
check("the prompt lists the action moves",
      all(f"`{name}`" in text for name in ("sneak", "kick", "spin",
                                           "crouch", "stretch", "clap",
                                           "fly", "swim", "jump")),
      "action moves missing")
check("the prompt sets the pace with speed",
      "Use `speed` to set the pace" in text
      and "above 1 for a run, a chase" in text,
      "speed guidance missing")
check("the prompt teaches making new props",
      "`make_prop`" in text and '"command": "make_prop"' in text
      and "ImageGenerationPlugin" in text, "make_prop missing")

# ---- real voices --------------------------------------------------------
check("the page asks the host for a voice line",
      '"/api/say"' in js and "function requestCastVoice" in js
      and "function playCastLine" in js)
check("the page falls back to a voice per character",
      "CAST_VOICE_STYLE" in js and "browserVoiceFor" in js
      and "speakCastLine" in js)
check("a blocked first line is retried on a tap",
      "let castPendingLine" in js and "castPendingLine.ready" in js
      and "function unlockCastSound" in js, "tap retry")
check("a script chains scenes in the page",
      "step.scene" in js and "function setCartoonScene" in js
      and "function restoreStageScene" in js)
check("a script runs without a cast or a scene",
      "castState.script.length > 0" in js
      and "castState.chars.size || castState.script.length" in js,
      "solo Adam timeline")
check("the step clock runs on a timer, not on frames",
      "function showTick" in js and "function startShowTimer" in js
      and "setInterval(showTick, 100)" in js
      and "showTick owns the step clock" in js)
check("the show waits for a voice clip, up to a cap",
      "voicePending" in js and "CAST_VOICE_WAIT_MS = 10000" in js
      and "stepUntil + CAST_VOICE_WAIT_MS" in js)
check("a failed clip is asked for again next time",
      "castVoiceCache.delete(key)" in js)
check("the page unlocks sound on a tap",
      "function unlockCastSound" in js and "castAudioUnlocked" in js
      and "data:audio/wav" in js)
check("a blocked clip tells the person to tap once",
      "function warnCastVoiceBlocked" in js and "Tap the page once" in js)
check("a script hides the chat explanation",
      "function startShowHold" in js and "function holdShowReplyItems" in js
      and "msg-held" in js and "msg-held" in css
      and "function markSilentReply" in js and "msg-silent" in js
      and "msg-silent" in css, "performance only")
check("a script drops its spoken explanation",
      "if (castState.replyHold) return;" in js
      and "stopHostAudio();" in js
      and "window.speechSynthesis.cancel()" in js)
check("the old explanation stays hidden",
      "releaseShowHold" not in js
      and "castState.replyHold = false;" in js)
check("a new question only frees the new answer",
      "function releaseIfNewUser" in js and "holdUserId" in js
      and "releaseIfNewUser();" in js and "lastUserId()" in js)

with open(os.path.join(BASE, "sepian_web.py"), encoding="utf-8") as f:
    web_py = f.read()
with open(os.path.join(BASE, "sepian_web_app.py"), encoding="utf-8") as f:
    app_py = f.read()
check("the voice endpoint exists and is open to the chat page",
      'async def api_say' in web_py
      and 'server.router.add_post("/api/say", api_say)' in web_py
      and '"/api/say"' in web_py)
check("the cartoon mode endpoint exists and is open to the chat page",
      'async def api_wide' in web_py
      and 'server.router.add_post("/api/wide", api_wide)' in web_py
      and '"/api/say", "/api/wide"' in web_py,
      "route or CHAT_OPEN missing")
check("the page has a button to launch the ABC cartoon",
      'id="btn-abc-cartoon"' in html
      and 'Play ABC cartoon (15 min)' in html,
      "ABC launch button missing")
check("the button asks the server to start the ABC show",
      'const abcBtn = $("#btn-abc-cartoon")' in js
      and '"/api/cartoon/abc"' in js
      and "h.script_hold !== false" in js,
      "button hookup missing")
check("the ABC endpoint exists and is open to the chat page",
      'async def api_cartoon_abc' in web_py
      and 'server.router.add_post("/api/cartoon/abc", api_cartoon_abc)'
      in web_py
      and '"/api/cartoon/abc"' in web_py,
      "route or CHAT_OPEN missing")
check("the new prop endpoint exists and is open to the chat page",
      'async def api_cartoon_prop' in web_py
      and 'server.router.add_get("/api/cartoon/prop", api_cartoon_prop)'
      in web_py
      and '"/api/cartoon/prop"' in web_py,
      "route or CHAT_OPEN missing")
check("the host makes a clip for each actor",
      "def cast_voice" in app_py and "def _espeak_voice_clip" in app_py
      and '"sorceress"' in app_py and '"pet"' in app_py
      and "en+f4" in app_py and "en+m3" in app_py)
check("the Sorceress has her own voice, not Adam's",
      SepianWebApp.VOICE_SETTINGS["sorceress"]["voice"] == "en+f4"
      and SepianWebApp.VOICE_SETTINGS["adam"]["voice"] == "en+m3"
      and SepianWebApp.VOICE_SETTINGS["sorceress"]["pitch"]
      != SepianWebApp.VOICE_SETTINGS["adam"]["pitch"],
      str(SepianWebApp.VOICE_SETTINGS))
check("show clips have their own locked cache",
      '"_cast_clips"' in app_py and "_clip_lock" in app_py)
check("the server marks the script turn's chat rows",
      "def mark_cartoon_performance" in app_py
      and "_cartoon_silent" in app_py
      and 'item["silent"] = True' in app_py, "no silent marker")
check("the server drops the script turn's later text and speech",
      'if tag == "ai" and getattr(self, "_cartoon_silent", False):' in app_py
      and 'not getattr(self, "_cartoon_silent", False)' in app_py
      and 'if getattr(self, "_cartoon_silent", False):' in app_py)

class SilentBridge(WebBridge):
    def __init__(self):
        self._web_lock = threading.RLock()
        self._chats = {}
        self._default_chat = "main"
        self._turn_chat = "u-test"
        self._cartoon_silent = False
        self._shutting_down = False
        _key, state = self._chat_state("u-test")
        state["transcript"] = [
            {"id": 1, "tag": "user", "text": "An old question"},
            {"id": 2, "tag": "ai", "text": "An old answer"},
            {"id": 3, "tag": "user", "text": "Tell a story"},
            {"id": 4, "tag": "ai", "text": "The explanation"},
        ]
        state["stream_item"] = state["transcript"][-1]
        state["stream_tag"] = "ai"

    def publish(self, event):
        pass

silent = SilentBridge()
silent.mark_cartoon_performance()
state = silent._chats["u-test"]
check("the marker silences only the current turn",
      state["transcript"][1].get("silent") is None
      and state["transcript"][3].get("silent") is True,
      str(state["transcript"]))
check("the marker closes the open AI stream",
      state["stream_item"] is None
      and state["transcript"][3].get("streaming") is False,
      str(state["stream_item"]))
silent._display("Sepian", "The explanation")
check("the silence drops the AI explanation",
      len(silent._chats["u-test"]["transcript"]) == 4,
      str(len(silent._chats["u-test"]["transcript"])))
silent._display("User", "A new question")
check("a new user message ends the silence",
      silent._cartoon_silent is False,
      str(silent._cartoon_silent))
check("tool follow-ups keep the silence",
      "def _query_llm" not in app_py
      and 'if tag == "user":' in app_py
      and "self._cartoon_silent = False" in app_py,
      "a per-model-call reset would let the explanation back")
with open(os.path.join(BASE, "sepian_app_llm.py"), encoding="utf-8") as fh:
    llm_py = fh.read()
check("a silent tool result is not printed in chat",
      'res.get("silent")' in llm_py, "tool result would show the script")

# ---- face calls survive the re-query; the last face call wins ----------
# A bare FaceMoodPlugin call has no prose, so the model is asked again; the
# re-query sets THINKING. That must not wipe the face that was just called.
web = WebHead({}, lambda _event: None)
web.set_anim("happy", 3)
web.set_state("THINKING")
check("a FaceMoodPlugin face survives the THINKING re-query",
      web.snapshot().get("anim") == "happy",
      str(web.snapshot().get("anim")))
web.reset_face_actions()
snap = web.snapshot()
check("a new user turn clears the old face action",
      snap.get("anim") is None and snap.get("mood") is None,
      str((snap.get("anim"), snap.get("mood"))))
check("_begin_user_turn resets the web face",
      'reset_faces = getattr(self.head, "reset_face_actions", None)'
      in llm_py, "the web-only reset is not wired into _begin_user_turn")
web.set_expression("adam", "happy")
web.set_anim("happy", 3)
snap = web.snapshot()
check("a FaceMoodPlugin call clears Adam's sticky stage face",
      "adam" not in (snap.get("feel") or {}), str(snap.get("feel")))
web.set_expression("adam", "sad")
snap = web.snapshot()
check("a stage face clears the FaceMoodPlugin action",
      snap.get("anim") is None and snap.get("mood") is None
      and (snap.get("feel") or {}).get("adam") == "sad",
      str((snap.get("anim"), snap.get("mood"), snap.get("feel"))))

if shutil.which("espeak-ng"):
    clip = SepianWebApp._espeak_voice_clip(
        "Hello from The Sorceress.", "sorceress")
    check("The Sorceress can make a real voice clip",
          bool(clip) and clip[0][:4] == b"RIFF" and clip[1] == "audio/wav",
          f"{len(clip[0])} bytes" if clip else "no clip")
    pet_clip = SepianWebApp._espeak_voice_clip("Squeak!", "pet")
    check("Puff can make a real squeak clip",
          bool(pet_clip) and pet_clip[0][:4] == b"RIFF",
          f"{len(pet_clip[0])} bytes" if pet_clip else "no clip")

    # The cache and the URL work without starting the full app.
    class VoiceHost:
        _voice_lock = threading.Lock()
        _clip_lock = threading.Lock()
        CAST_VOICES = SepianWebApp.CAST_VOICES
        CAST_CACHE_SIZE = SepianWebApp.CAST_CACHE_SIZE
        VOICE_SETTINGS = SepianWebApp.VOICE_SETTINGS
        _store_tts_clip = SepianWebApp._store_tts_clip
        _espeak_voice_clip = SepianWebApp._espeak_voice_clip
        cast_voice = SepianWebApp.cast_voice

        def _web_tts_clip(self, text):
            return None

    host = VoiceHost()
    spoken = host.cast_voice("sorceress", "Watch this.")
    check("a voice request returns a playable URL",
          spoken.get("ok")
          and spoken.get("url", "").startswith("/api/tts?k=")
          and "seconds" in spoken, str(spoken))
    again = host.cast_voice("sorceress", "Watch this.")
    check("the same line reuses one clip",
          again.get("url") == spoken.get("url"), str(again))
    fallback = VoiceHost().cast_voice("adam", "My own voice.")
    check("Adam still speaks if his host voice is off",
          fallback.get("ok") and fallback.get("voice") == "espeak"
          and fallback.get("url", "").startswith("/api/tts?k="),
          str(fallback))
else:
    print("[SKIP] espeak-ng is not installed; voice clip checks skipped")

# ---- moving on the stage and using items -------------------------------
check("the stage has more spots than left, center and right",
      all(name in STAGE_SPOTS for name in ("far_left", "mid_left",
                                           "mid_right", "far_right"))
      and STAGE_SPOTS["left"] < STAGE_SPOTS["center"]
      < STAGE_SPOTS["right"], str(STAGE_SPOTS))
check("the stage spots agree in the plugin and the head",
      STAGE_SPOTS == WebHead.STAGE_SPOTS, "spot maps differ")
stagehead = FakeHead()
stageplugin = make(stagehead)
stageplugin.custom_chars["robin"] = {
    "name": "robin", "file": "robin.png", "prompt": "a girl explorer"}
res = stageplugin.execute("script", {"steps": [
    {"who": "adam", "do": "walk", "to": "far_left", "speed": 1.5},
    {"who": "adam", "do": "run", "to": 0.8, "face": "right"},
    {"who": "pet", "do": "sneak", "from": "right", "to": "mid_left",
     "face": "left", "speed": 0.5},
    {"who": "adam", "do": "idle", "x": 0.25},
    {"who": "adam", "do": "wave", "pick": "cake"},
    {"who": "adam", "do": "idle", "pick": "apple", "use": "eat"},
    {"who": "adam", "do": "idle", "use": "throw", "to": "right"},
    {"who": "robin", "do": "walk", "to": "mid_right",
     "face": "left", "pick": "flower", "use": "wave"},
]})
steps = stagehead.script
check("a step can walk to a named spot, a number or an exact x",
      res.get("ok") and steps[0].get("to") == "far_left"
      and steps[1].get("to_x") == 0.8 and steps[3].get("to_x") == 0.25,
      str(res.get("error") or steps[:4]))
check("a step can start at a spot, turn and set its own pace",
      res.get("ok") and steps[2].get("from") == "right"
      and steps[2].get("face") == "left" and steps[2].get("speed") == 0.5
      and steps[0].get("speed") == 1.5, str(steps[2]))
check("a step can pick up an item and use the held item",
      res.get("ok") and steps[4].get("pick") == "cake"
      and steps[5].get("pick") == "apple"
      and steps[5].get("use") == "eat"
      and steps[6].get("use") == "throw", str(steps[4:7]))
check("a made character can move to a spot and use an item",
      res.get("ok") and steps[7].get("who") == "robin"
      and steps[7].get("use") == "wave", str(steps[7:8]))
check("a use synonym maps to the real action",
      cartoon_module._use_word("toss") == "throw"
      and cartoon_module._use_word("hold") == "show"
      and "show" in USES and "throw" in USES, str(USES))
res = stageplugin.execute("script", {"steps": [
    {"who": "adam", "do": "walk", "to": "moon"}]})
check("an unknown stage spot is refused", not res.get("ok"),
      str(res.get("error")))
res = stageplugin.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "x": 2}]})
check("a position outside the stage is refused", not res.get("ok"),
      str(res.get("error")))
res = stageplugin.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "face": "sideways"}]})
check("an unknown face direction is refused", not res.get("ok"),
      str(res.get("error")))
res = stageplugin.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "use": "juggle"}]})
check("an unknown item use is refused", not res.get("ok"),
      str(res.get("error")))
res = stageplugin.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "pick": "moonstone"}]})
check("picking up an unknown item is refused", not res.get("ok"),
      str(res.get("error")))
stageweb = WebHead({}, lambda _event: None)
stageplug = CartoonPlugin()
stageplug.set_app(FakeApp(stageweb))
res = stageplug.execute("prop", {"item": "cake", "who": "stage",
                                   "place": "mid_left"})
check("a stage prop can sit at any stage spot",
      res.get("ok") and any(it["item"] == "cake"
                            and it["who"] == "stage"
                            and it["place"] == "mid_left"
                            for it in stageweb.snapshot()["items"]),
      str(res))
stageweb.play_script([{"who": "adam", "do": "walk", "to_x": 0.7,
                       "pick": "cake", "use": "wave"}])
ssnap = stageweb.snapshot()
check("the head keeps a step's spot, pick and use",
      ssnap["script"][0].get("to_x") == 0.7
      and ssnap["script"][0].get("pick") == "cake"
      and ssnap["script"][0].get("use") == "wave", str(ssnap["script"]))
check("the page has the stage spot map and travel rate",
      "const STAGE_SPOTS = Object.keys(CAST_PLACES);" in js
      and "function spotOf(value)" in js
      and "function travelRate(action, speed)" in js
      and "function castStep(dt, now)" in js)
check("the page moves actors by the step speed and facing",
      "dt * (castState.adamTravel || 0.28)" in js
      and "dt * (actor.travel || 0.26)" in js
      and 'faceKind === "left"' in js and 'faceKind === "front"' in js)
check("two actors never share one stage spot",
      "const ACTOR_GAP" in js and "function spotBusy(x, who)" in js
      and "function freeSpot(x, who)" in js
      and "const dest = freeSpot(targetX, who)" in js
      and 'freeSpot(targetX, "adam")' in js
      and "const free = freeSpot(actor.x, name)" in js)
check("the page picks up and uses items with a visible effect",
      "function startItemUse" in js and "function finishItemUse" in js
      and "function drawItemUse" in js and "step.pick" in js
      and "step.use" in js and 'use.action === "throw"' in js
      and "castState.items.delete(use.who)" in js)
check("the prompt teaches stage spots, picking up and using items",
      "`far_left`" in text and "`pick`" in text and "`use`" in text
      and "`throw`" in text and "`eat`" in text,
      "new movement/use guidance missing")

# ---- play props and the flower field -----------------------------------
check("the playground props are items",
      all(name in ITEMS for name in ("bicycle", "jump_rope",
                                     "soccer_ball", "basket")),
      str(sorted(ITEMS)))
check("play words map to the right props",
      cartoon_module._item_name("bike") == "bicycle"
      and cartoon_module._item_name("football") == "soccer_ball"
      and cartoon_module._item_name("skipping rope") == "jump_rope"
      and cartoon_module._item_name("flowers") == "flower",
      "item aliases missing")
check("the new uses are real",
      all(name in USES for name in ("ride", "skip", "kick"))
      and cartoon_module._use_word("pedal") == "ride"
      and cartoon_module._use_word("skipping") == "skip"
      and cartoon_module._use_word("punt") == "kick", str(USES))
check("the field scene exists with other names",
      "field" in SCENES and SCENE_WORDS.get("meadow") == "field"
      and SCENE_WORDS.get("flower_field") == "field", str(SCENES))
playhead = FakeHead()
playplugin = make(playhead)
res = playplugin.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "scene": "meadow"},
    {"who": "adam", "do": "idle", "pick": "flowers",
     "use": "show", "say": "A flower!"},
    {"who": "adam", "do": "walk", "to": "right", "use": "ride",
     "say": "My bike!"},
    {"who": "pet", "do": "jump", "use": "skip", "say": "Squeak!"},
    {"who": "adam", "do": "kick", "pick": "soccer_ball",
     "use": "kick", "to": "far_right", "say": "Goal!"},
]})
psteps = playhead.script
check("a step can use the field, a bike, a rope and a ball",
      res.get("ok") and psteps[0].get("scene") == "field"
      and psteps[1].get("pick") == "flower" and psteps[1].get("use") == "show"
      and psteps[2].get("use") == "ride"
      and psteps[3].get("use") == "skip"
      and psteps[4].get("use") == "kick"
      and psteps[4].get("to") == "far_right",
      str(res.get("error") or psteps))
res = playplugin.execute("cartoon", {"scene": "flower_field"})
check("a scene alias works on its own", res.get("ok")
      and playhead.scene == "field", str(res))
res = playplugin.execute("prop", {"item": "bike", "who": "adam"})
check("a bike alias works as a prop", res.get("ok")
      and playhead.items and playhead.items[0]["item"] == "bicycle",
      str(res))
check("the page draws the new props",
      'case "bicycle"' in js and 'case "jump_rope"' in js
      and 'case "soccer_ball"' in js and 'case "basket"' in js)
check("the page paints the flower field and flowers disappear when picked",
      "field(c, w, h, t, p)" in js and "cartoon.fieldPicked" in js
      and "function setCartoonScene" in js)
check("the page shows riding, skipping and kicking",
      "function drawBikeShape" in js and "function drawBikeRide" in js
      and "function drawRopeSkip" in js and 'use.action === "ride"' in js
      and 'use.action === "skip"' in js
      and 'use.action === "kick"' in js)
check("the prompt mentions the field and play props",
      "`field`" in text and "`bicycle`" in text and "`jump_rope`" in text
      and "`soccer_ball`" in text and "`ride`" in text
      and "`skip`" in text and "`kick`" in text)

# ---- props that work the world: the oven, cookies and natural talk ------
check("the kitchen actions are stage actions",
      all(name in ACTIONS and name in MOVES
          for name in ("reach", "blow", "taste", "wipe")),
      str(sorted(ACTIONS)))
check("Adam and the cast can reach, blow, taste and wipe",
      all(name in ACTOR_ACTIONS[who]
          for who in ("adam", "pet", "sorceress", "chef")
          for name in ("reach", "blow", "taste", "wipe")),
      str({who: ACTOR_ACTIONS[who] for who in ("pet", "chef")}))
check("the new moves have page cycles",
      all(f"move-{name}" in css for name in ("reach", "blow", "taste", "wipe"))
      and all(f"@keyframes adam-{name}" in css
              for name in ("reach", "blow", "taste", "wipe")))
check("the new kitchen uses are real",
      all(name in USES for name in ("close", "put_in", "take_out", "bake",
                                    "wash", "taste", "blow"))
      and cartoon_module._use_word("shut") == "close"
      and cartoon_module._use_word("put_inside") == "put_in"
      and cartoon_module._use_word("pull_out") == "take_out"
      and cartoon_module._use_word("rinse") == "wash",
      str(sorted(USES)))
check("cookie dough and an oven mitt are props",
      "dough" in ITEMS and "oven_mitt" in ITEMS
      and cartoon_module._item_name("cookie dough") == "dough"
      and cartoon_module._item_name("mitt") == "oven_mitt"
      and 'case "dough"' in item_block and 'case "oven_mitt"' in item_block)
cookhead = FakeHead()
cookplugin = make(cookhead)
res = cookplugin.execute("script", {"steps": [
    {"scene": "kitchen", "who": "adam", "do": "reach",
     "use": "open", "on": "oven", "say": "Cookie time!"},
    {"who": "adam", "do": "idle", "item": "cookie",
     "say": "I made the cookie dough!"},
    {"who": "adam", "do": "reach", "pick": "cookie", "use": "put_in",
     "on": "oven", "say": "In you go!"},
    {"who": "adam", "do": "reach", "use": "close", "on": "oven",
     "say": "Shut the door."},
    {"who": "adam", "do": "idle", "use": "bake", "on": "oven",
     "seconds": 4, "say": "Bake, bake, bake!"},
    {"who": "adam", "do": "reach", "use": "open", "on": "oven",
     "say": "Mmm! Smell that!"},
    {"who": "adam", "do": "reach", "use": "take_out", "on": "oven",
     "say": "Careful, they are hot!"},
    {"who": "adam", "do": "blow", "use": "blow", "say": "Blow, blow..."},
    {"who": "adam", "do": "taste", "use": "taste",
     "say": "Best cookie ever!"},
]})
csteps = cookhead.script
check("a cookie show keeps the oven place on each hands-on step",
      res.get("ok") and csteps[0].get("on") == "oven"
      and csteps[0].get("use") == "open"
      and csteps[2].get("pick") == "cookie"
      and csteps[2].get("use") == "put_in"
      and csteps[4].get("use") == "bake"
      and csteps[6].get("use") == "take_out"
      and csteps[7].get("do") == "blow"
      and csteps[8].get("use") == "taste",
      str(res.get("error") or csteps[:3]))
check("a kitchen use can name the sink or the stove",
      cookplugin.execute("script", {"steps": [
          {"who": "adam", "do": "idle", "use": "wash", "on": "sink"},
          {"who": "adam", "do": "idle", "use": "light", "on": "stove"}]})
      .get("ok"))
res = cookplugin.execute("script", {"steps": [
    {"who": "adam", "do": "idle", "use": "open", "on": "moon"}]})
check("an unknown use place is refused", not res.get("ok"),
      str(res.get("error")))
check("the page settles kitchen uses at the end of the step",
      "step.on" in js and "useOn" in js
      and 'action === "put_in"' in js and 'action === "take_out"' in js
      and 'action === "bake"' in js and "k.oven = true" in js
      and "k.bakeUntil = use.until" in js
      and 'kitchenItemsFor("oven")' in js)
check("the page brings the kitchen out for a kitchen use",
      'cartoon.scene !== "kitchen"' in js
      and 'setCartoonScene("kitchen")' in js)
check("the page draws the new actions and food props",
      "adam-reach" in css and "adam-blow" in css
      and "adam-taste" in css and "adam-wipe" in css
      and 'case "dough"' in js and 'case "oven_mitt"' in js
      and 'action === "blow"' in js and 'action === "taste"' in js)
check("the prompt teaches hands-on kitchen props",
      '"use": "open"' in text and '"on": "oven"' in text
      and "`put_in`" in text and "`take_out`" in text
      and "`bake`" in text and "`oven_mitt`" in text
      and "`dough`" in text, "kitchen prop guidance missing")
check("the prompt asks for natural dialogue",
      "Write natural dialogue" in text and "contractions" in text
      and "Let one actor answer" in text
      and "instead of" in text and "stage direction" in text,
      "natural dialogue guidance missing")
check("the prompt shows a cookie show with the oven door",
      "bakes cookies" in text and '"say": "Cookie time!"' in text
      and '"take_out"' in text and '"Best cookie ever!"' in text
      and "Save one for me!" in text,
      "cookie example missing")

print()
if results:
    print(f"{len(results)} FAILED: {', '.join(results)}")
    sys.exit(1)
print("All cartoon stage checks passed.")
