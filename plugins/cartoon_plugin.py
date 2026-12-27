#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cartoon_plugin.py - turn Adam's portrait page into a live cartoon.

Cosmetic tools. They change only the picture on the web portrait page;
the Tk desktop head has no stage and says so.

  * `cartoon` sets a moving background and a body motion in one call.
  * `scene` draws a moving background behind his body.
  * `move` loops a body motion on top of whatever pose is showing. It
    also sets a held position: sit, lie, sleep, kneel, crouch, stretch,
    jump, fly, swim, sneak, clap, cheer, nod or kick. Kitchen actions:
    stir, add_egg and pour, in a mixing bowl in front of him.
  * `cast` puts a side character on stage: Puff the purple balloon
    animal, The Sorceress, or Chef Wardo. None is there until this is
    called.
  * `expression` gives one actor a face: happy, sad, angry, surprised,
    scared, silly, thinking, wink or shrug.
  * `prop` gives one actor an item to hold, puts it on the stage or
    sets it on a table: flower, balloon, book, gift, cake, apple, heart,
    star, crown, wand, lantern, key, umbrella, ice cream, hot drink,
    map, coin, ball, party hat, kite, drum, guitar, pencil, sandwich,
    cookie, pizza, banana, bone, rocket, telescope, shield, sword, bell,
    shell, bowl, wooden spoon, egg or measuring cup. An item is one object on the stage: giving it to another
    actor, putting it on the ground or setting it on a table moves it
    there, and the old holder lets go of it. Calling `prop` with only
    `who` passes the item the giver holds (`from`, Adam by default) to
    `who`, so he can hand something over or put it down.
  * `make_prop` makes a new prop picture with ImageGenerationPlugin. Give
    it a short `name` and a `prompt` that says what it looks like. The
    picture is cut out on a clear background and saved, then it works
    like any other item: hold it, pass it, put it down or set it on a
    table.
  * `delete_character` removes a character Adam made with
    `make_character`: it leaves the stage, its picture is deleted and
    its name is taken off the cast list. Built-in characters cannot be
    deleted.
  * `table` brings out a table: a plain wooden table, a school desk or
    a picnic table. A prop with `who`: "table" sits on it, so a show can
    lay out a meal, a shop or a lesson.
  * `kitchen` works the kitchen in the `kitchen` scene: `sink` on/off
    runs the tap and washes what sits in the sink, `stove` on/off lights
    the burners, `oven` open/closed moves the oven door, and `bake` (true
    or seconds) closes the door and bakes what is inside. Put a `pan`, a
    `pot` or a `tray` on the stove or in the sink with `prop` and `who`:
    "stove" or "sink"; put something in the oven with `who`: "oven"
    while the door is open. A script step can also carry a `kitchen`
    object, such as {"oven": "open"} or {"bake": 5}. A step can do
    the same with Adam's own hands: `use` with `on`, such as
    {"who": "adam", "do": "reach", "use": "open", "on":
    "oven"} or {"use": "put_in", "on": "oven"}.
  * `flash` deals flash cards from a set: addition, subtraction,
    multiplication, division, letters, colours or shapes. Each card
    shows big on the stage. In quiz mode the show waits for the answer,
    then says the answer aloud.
  * `board` brings out a chalkboard and writes lesson lines on it.
  * `script` plays a list of moves and lines for Adam, Puff, The
    Sorceress and Chef Wardo. The cast joins automatically for every
    actor in it. A step can also change the background, so one show
    chains scenes. Each line is spoken aloud: Adam in his own voice,
    The Sorceress in her voice, Puff in a squeak and Chef Wardo in a
    child's voice. A step can also set a face (`feel`)
    and an item (`item`, `item_who`), pass the held item with `give`,
    pick an item up (`pick`) and use what the actor holds (`use`:
    show, wave, eat, drink, throw, open, close, put_in, take_out,
    bake, wash, taste, blow, read, wear, play, ring, light, ride,
    skip or kick). With `use` and `on` (oven, stove or sink) the
    actor works the kitchen with his own hands: open the oven door,
    put the tray inside, close the door, bake, then take the warm
    cookies out.
    A show can run for 15 minutes. A
    step can ask a question (`ask` + `answer`): the show waits for the
    person's answer, then Adam says `correct` or `wrong`. Adam can also
    step out of the cartoon so only the other characters act: a script
    with no step for Adam hides him by himself, and `cast` or `cartoon`
    with `adam`: false hides him too. A step for Adam, `adam`: true, or
    `clear` brings him back, and he returns when the show ends.
  * `wide` fills the screen with the stage: the chat panel steps aside.
  * `dismiss` takes one side character off stage.
  * `clear` puts the normal stage back, stops the motion, sends the
    cast away and puts the board and the wide screen away.

    {"tool": "CartoonPlugin", "command": "cartoon",
     "args": {"scene": "city", "move": "walk"}}

    {"tool": "CartoonPlugin", "command": "board",
     "args": {"title": "Maths", "lines": ["3 + 2 = ?"]}}

    {"tool": "CartoonPlugin", "command": "script",
     "args": {"steps": [
        {"scene": "city", "who": "pet", "do": "bark","say": "Squeak!"},
        {"scene": "space", "who": "sorceress", "do": "cast",
         "say": "Watch this.", "seconds": 4},
        {"who": "adam", "do": "idle", "ask": "What is 3 + 2?",
         "answer": "5", "correct": "Correct! 3 + 2 is 5.",
         "wrong": "Not quite. 3 + 2 is 5."}]}}

    {"tool": "CartoonPlugin", "command": "table",
     "args": {"place": "center", "style": "school"}}

    {"tool": "CartoonPlugin", "command": "kitchen",
     "args": {"oven": "open"}}

    {"tool": "CartoonPlugin", "command": "flash",
     "args": {"set": "add", "count": 5, "quiz": true}}

    {"tool": "CartoonPlugin", "command": "wide",
     "args": {"on": true}}

    {"tool": "CartoonPlugin", "command": "make_prop",
     "args": {"name": "toy_robot", "prompt": "a red toy robot"}}

`cartoon` sets both parts in one round. `scene` alone keeps the motion
that is already running, and `move` alone keeps the background.

Args:
  scene    one of SCENES
  move     one of MOVES
  cast     one of CHARACTERS, or "all"
  leash    keep the pet at Adam's side (true by default)
  replace  with cast, clear the other characters first
  adam     true keeps Adam on stage (the default); false hides him so
           only the other characters are in the cartoon
  steps    a list of {who, do, say, to, seconds, scene} objects; the
           optional scene changes the background for that step.
           `to` is a stage spot (far_left, left, mid_left, center,
           mid_right, right, far_right) or a position from 0 to 1;
           `x` sets an exact position from 0 to 1. `from` starts that
           actor at a spot at the start of the step. `face` turns a
           side character left, right or front. `speed` scales the
           pace of that step's move. `pick` takes an item into the
           actor's hand. `use` makes the actor use the held item:
           show, wave, eat, drink, throw (lands at `to`), open, read,
           wear, play, ring or light; eat and drink use it up.
           `feel` sets that actor's face; `item` puts an item in that
           actor's hands, and `item_who` (adam, pet, sorceress, chef,
           stage or table) says who holds it; a held item moves to that
           holder. `give` passes the item the actor holds to that
           holder without naming the item. `ask` adds a question and
           `answer` the expected answer; `correct` and `wrong` are
           what Adam says back
  who      with expression or prop, the actor: adam, pet, sorceress or
           chef (prop also takes stage, table, sink, stove and oven)
  from     with prop (no `item`), the giver whose item is passed:
           adam (default), pet, sorceress, chef, stage, table, sink,
           stove or oven
  sink     with kitchen, on or off: runs the tap and washes the sink
  stove    with kitchen, on or off: lights the stove burners
  oven     with kitchen, open or closed: moves the oven door
  bake     with kitchen, true (default 8 seconds) or seconds: closes
           the oven door and bakes what is inside. false stops it
  feel     with expression, one of EXPRESSIONS; a step uses the same
           name under `feel`
  item     with prop, one of ITEMS or a prop made with make_prop; `off`
           true takes it away. Leave it out with `who` to pass the
           giver's item to `who`
  on       with a step's `use`, the kitchen place or holder the actor
           works with the action: oven (default for open, close, bake,
           put_in and take_out), stove (default for light) or sink
           (default for wash)
  name     with make_prop, the new prop name (letters, numbers, _)
  prompt   with make_prop, what the new prop looks like
  style    with make_prop, an optional style hint
  place    with prop on the stage or a table, left, center or right
  style    with table, one of TABLE_STYLES (wood, school, picnic)
  set      with flash, one of FLASH_SETS (add, sub, mul, div, letters,
           colors, shapes)
  count    with flash, how many cards: 1 to 20, default 5
  quiz     with flash, true (default) waits for each answer; false
           reads the card and its answer
  wait     with flash, seconds to wait for an answer, default 12
  card     with a step, a card object {kind, front, answer, color,
           shape, word} shown on the stage
  title    with board, a short heading such as "Maths"
  lines    with board, the lesson lines to write (a list or one string)
  add      with board, write more lines without erasing the old ones
  show     with board, false hides it and keeps the writing
  clear    with board, erase it and put the board away
  on       with wide, true fills the screen and false puts the chat back
  speed    how fast the scene or the motion runs: 0.1 to 4, default 1
  frames   drawn steps in one motion cycle: 1 = smooth, 24 = film-like
  duration seconds to keep it, then the stage returns to normal
           (omit it to keep it until `clear` or another setting)
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import time

from sepian_plugin import SepianPlugin

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROP_DIR = os.path.join(BASE_DIR, "generated_images", "cartoon_props")
PROP_MANIFEST = "props.json"
PROP_NAME_MAX = 40
# The background words come first: the local model cuts prompts at 77
# tokens, so a background note at the end is dropped.
PROP_PROMPT_LEAD = "white background, one single cartoon prop of "
PROP_PROMPT_SUFFIX = ("centered, full object visible, simple bold shapes, "
                      "bright colours, child-friendly sticker clip art, "
                      "no backdrop, no circle, no pattern, no text, no person")
PROP_NEGATIVE_PROMPT = ("coloured background, gradient, vignette, circle, "
                        "ring, frame, scenery, table, shadow, text, "
                        "watermark, extra objects")
CHAR_DIR = os.path.join(BASE_DIR, "generated_images", "cartoon_cast")
CHAR_MANIFEST = "characters.json"
CHAR_PROMPT_LEAD = "white background, one single full-body cartoon character of "
CHAR_PROMPT_SUFFIX = ("whole body from head to feet, standing, facing the "
                      "viewer, simple friendly children's cartoon style, "
                      "bright colours, no scenery, no props, no shadow, "
                      "no text, no frame, no other people or objects")
CHAR_NEGATIVE_PROMPT = ("coloured background, gradient, vignette, circle, "
                        "ring, frame, scenery, shadow, text, watermark, "
                        "extra characters, props")

# Backgrounds the web page can paint. The name is the tool arg; the text is
# what the prompt tells the model the picture looks like.
SCENES = {
    "sky": "a bright day sky with drifting clouds, a sun and green hills",
    "sunset": "a warm sunset with slow cloud streaks and a dark skyline",
    "night": "a starry night sky with a moon and dark hills",
    "city": "a dusk city skyline with lit windows and passing car lights",
    "space": "drifting stars and a ringed planet",
    "beach": "sea waves, a sun and gulls over a bright sky",
    "forest": "trees, drifting leaves and fireflies in green light",
    "storm": "dark clouds, falling rain and flashes of lightning",
    "snow": "falling snow over pale hills",
    "disco": "a dark room with turning coloured light beams",
    "stage": "red curtains and a stage spotlight",
    "grid": "a retro neon grid moving toward the viewer",
    "lava": "glowing lava and rising embers",
    "classroom": "a bright classroom with a window, posters and a floor",
    "castle": "a castle hall with stone walls, banners and torches",
    "bedroom": "a cosy bedroom with a bed, a window and a lamp",
    "kitchen": ("a warm kitchen with a counter, a sink that runs water, "
                "a stove with lit burners and an oven that opens"),
    "garden": "a sunny garden with flowers, a fence and a tree",
    "market": "a market street with stalls and striped awnings",
    "cave": "a dark cave with dripping water and glowing crystals",
    "ship": "a ship deck with a mast, a sail and the open sea",
    "field": ("a sunny wildflower field with tall grass, a wooden fence "
              "and lots of flowers to pick"),
    "plain": "no background: his normal dark room",
}

# Other names for a scene, so a caller can say "meadow" for the field.
SCENE_WORDS = {
    "meadow": "field", "flower_field": "field", "flower_meadow": "field",
    "wildflower_field": "field", "flowers": "field",
    "grass_field": "field", "pasture": "field",
}

# Body motions the page can loop. `idle` is breathing; the rest are the
# cartoon moves. They are transform cycles, so every pose and mood works.
MOVES = {
    "idle": "gentle breathing and a small sway",
    "walk": "a steady walk in place",
    "run": "a fast run in place, leaning forward",
    "hop": "small happy hops",
    "jump": "big, bouncy jumps",
    "dance": "a side-to-side dance",
    "float": "a slow float up and down",
    "fly": "fly through the air, leaning forward",
    "swim": "paddle and sway as if swimming",
    "shake": "a quick nervous tremble",
    "strut": "a wide, confident strut",
    "sneak": "creep along on tiptoe",
    "sit": "sit down and sway gently",
    "lie": "lie down on the ground and rest",
    "sleep": "lie down and sleep with slow breathing",
    "kneel": "kneel down on one knee",
    "crouch": "crouch low and peek",
    "stretch": "stretch tall and relax",
    "clap": "clap and bounce",
    "cheer": "cheer with big bouncy jumps",
    "nod": "nod the head yes",
    "kick": "kick out with one leg",
    "wave": "wave hello",
    "bow": "take a bow",
    "spin": "spin round",
    "stir": "stir a bowl in circles with a wooden spoon",
    "add_egg": "crack an egg into a bowl",
    "pour": "pour a measuring cup into a bowl",
    "reach": "reach out with both hands to open a door or take something",
    "blow": "lean in and blow on something hot",
    "taste": "bring a hand to the mouth and taste it",
    "wipe": "wipe the counter or brow with a cloth",
}

# The three side characters. NOT on stage by default: only a `cast` call
# or a `script` step puts one there, and `dismiss` or `clear` takes it away.
CHARACTERS = {
    "pet": "Puff, a cute purple balloon animal on a leash",
    "sorceress": "his friend The Sorceress, with a pointed hat and a staff",
    "chef": ("Chef Wardo, an 8-year-old chef with a round belly, a chef's "
             "hat and a spoon in his jar of peanut butter"),
}

# Faces an actor can wear. Adam uses his own face art; the page draws the
# same expressions on the side characters. A step can set one with
# `feel`; the `expression` tool sets one on the stage.
EXPRESSIONS = {
    "happy": "a happy smile",
    "sad": "a sad face",
    "angry": "an angry frown",
    "surprised": "wide, surprised eyes",
    "scared": "a scared, worried face",
    "silly": "a silly, teasing face with a tongue out",
    "thinking": "a thinking face, with the eyes up",
    "wink": "a friendly wink",
    "shrug": "a shrug and a flat mouth",
}

# Things an actor can hold, or the stage can show. The page draws each
# one, so no picture file is needed.
ITEMS = {
    "flower": "a flower with a green stem",
    "balloon": "a round balloon on a string",
    "book": "a small open book",
    "gift": "a wrapped gift with a bow",
    "cake": "a cake with a candle",
    "apple": "a red apple",
    "heart": "a red love heart",
    "star": "a shining gold star",
    "crown": "a gold crown",
    "wand": "a star-tipped magic wand",
    "lantern": "a glowing lantern",
    "key": "a brass key",
    "umbrella": "an open umbrella",
    "ice_cream": "an ice cream cone",
    "mug": "a mug of a hot drink",
    "map": "a treasure map",
    "coin": "a gold coin",
    "ball": "a bouncy striped ball",
    "party_hat": "a tall striped party hat",
    "kite": "a diamond kite with a tail",
    "drum": "a red drum with two drumsticks",
    "guitar": "a small wooden guitar",
    "pencil": "a yellow pencil",
    "sandwich": "a triangle sandwich",
    "cookie": "a chocolate chip cookie",
    "pizza": "a slice of pizza",
    "banana": "a ripe yellow banana",
    "bone": "a dog bone",
    "rocket": "a toy rocket",
    "telescope": "a brass telescope",
    "shield": "a round wooden shield",
    "sword": "a toy sword",
    "bell": "a shiny hand bell",
    "shell": "a seashell",
    "bowl": "a mixing bowl",
    "wooden_spoon": "a wooden spoon",
    "egg": "an egg",
    "measuring_cup": "a measuring cup",
    "pan": "a frying pan",
    "pot": "a cooking pot with a lid",
    "tray": "a baking tray",
    "plate": "a dinner plate",
    "dough": "a ball of cookie dough with flour on top",
    "oven_mitt": "a red oven mitt",
    "bicycle": "a red bicycle with two wheels and handlebars",
    "jump_rope": "a skipping rope with two wooden handles",
    "soccer_ball": "a black and white soccer ball",
    "basket": "a wicker basket for picked flowers",
}

# What an actor can do in a script step.
ACTIONS = {
    "idle": "stand still",
    "walk": "walk to a place",
    "run": "run to a place",
    "float": "float in the air",
    "hop": "hop",
    "jump": "big happy jumps",
    "wave": "wave",
    "dance": "dance",
    "sit": "sit down",
    "lie": "lie down on the ground",
    "sleep": "lie down and sleep",
    "kneel": "kneel down",
    "crouch": "crouch low",
    "stretch": "stretch tall",
    "fly": "fly in the air",
    "swim": "swim",
    "sneak": "sneak on tiptoe",
    "clap": "clap",
    "cheer": "cheer with jumps",
    "nod": "nod the head",
    "kick": "kick a ball",
    "cast": "cast a spell (the Sorceress raises her staff)",
    "bow": "bow",
    "bark": "jump and squeak (the pet)",
    "spin": "spin round",
    "stir": "stir a bowl in circles with a wooden spoon",
    "add_egg": "crack an egg into a bowl",
    "pour": "pour a measuring cup into a bowl",
    "reach": "reach out to open a door or take something",
    "blow": "blow on hot food",
    "taste": "taste the food",
    "wipe": "wipe the counter or brow",
}

# Tables a show can bring out. A prop with `who`: "table" sits on the
# table of that place, so an actor can lay a meal or a lesson out on it.
TABLE_STYLES = {
    "wood": "a plain wooden table",
    "school": "a school desk with a pencil pot",
    "picnic": "a picnic table with a checked cloth",
}

# Flash cards. Every set is built here, so a card needs no picture file:
# the page draws the card face and the word.
FLASH_SETS = {
    "add": "simple addition, such as 3 + 2",
    "sub": "simple subtraction, such as 6 - 2",
    "mul": "times tables, such as 2 x 3",
    "div": "simple sharing, such as 6 / 2",
    "letters": "the alphabet, one letter on a card",
    "colors": "colour names, with the colour on the card",
    "shapes": "shape names, with the shape drawn on the card",
}

# Spellings the model may use for a flash card set.
FLASH_WORDS = {
    "addition": "add", "adding": "add", "plus": "add", "sum": "add",
    "sums": "add", "maths_add": "add",
    "subtraction": "sub", "subtract": "sub", "minus": "sub",
    "take_away": "sub", "taking_away": "sub", "sums_minus": "sub",
    "multiplication": "mul", "multiply": "mul", "times": "mul",
    "times_tables": "mul", "multiples": "mul",
    "division": "div", "divide": "div", "dividing": "div",
    "sharing": "div", "share": "div",
    "letter": "letters", "alphabet": "letters", "abc": "letters",
    "phonics": "letters", "reading": "letters",
    "color": "colors", "colour": "colors", "colours": "colors",
    "color_names": "colors", "colour_names": "colors",
    "shape": "shapes", "shape_names": "shapes",
}

# A letter card carries a word that starts with the letter.
FLASH_LETTER_WORDS = {
    "A": "apple", "B": "ball", "C": "cat", "D": "dog", "E": "egg",
    "F": "fish", "G": "goat", "H": "hat", "I": "ink", "J": "jam",
    "K": "kite", "L": "leg", "M": "mug", "N": "net", "O": "orange",
    "P": "pig", "Q": "queen", "R": "rat", "S": "sun", "T": "top",
    "U": "umbrella", "V": "van", "W": "web", "X": "box", "Y": "yak",
    "Z": "zoo",
}

# A colour card shows this colour, so the page never guesses the shade.
FLASH_COLORS = {
    "red": "#e84545", "blue": "#3b7dd8", "green": "#3fa757",
    "yellow": "#f2c744", "orange": "#f08a3c", "purple": "#8b5cf6",
    "pink": "#f472b6", "brown": "#a1704a", "black": "#2b2b33",
    "grey": "#9aa0aa", "white": "#f8f8ff",
}

FLASH_SHAPES = ("circle", "square", "triangle", "star", "heart",
                "rectangle", "diamond", "oval")

PLACES = ("left", "center", "right")

# Where an actor can stand across the stage, from far left (0.0) to far
# right (1.0). left, center and right are the classic places. The extra
# spots let a show spread the cast out and move them in small steps.
STAGE_SPOTS = {
    "far_left": 0.08,
    "left": 0.16,
    "mid_left": 0.32,
    "center": 0.50,
    "mid_right": 0.68,
    "right": 0.84,
    "far_right": 0.92,
}

# What an actor can do with an item (`use` on a script step).
USES = {
    "show": "hold it up to show it",
    "wave": "wave it in the air",
    "eat": "eat it",
    "drink": "drink from it",
    "throw": "throw it to the place in `to`",
    "open": "open it, or open the place named by `on` (the oven door)",
    "close": "close it, or close the place named by `on` (the oven door)",
    "put_in": "put the held item in the `on` place (oven, stove or sink)",
    "take_out": "take the item out of the `on` place into the hand",
    "bake": "close the oven door and bake what is inside for the step's seconds",
    "wash": "wash it, or run the tap at the `on` sink",
    "taste": "taste it or take a small bite (it stays in the hand)",
    "blow": "blow on it to cool it",
    "read": "read it",
    "wear": "put it on",
    "play": "play it",
    "ring": "ring or shake it",
    "light": "light it or switch it on",
    "ride": "ride it across the stage (a bicycle)",
    "skip": "skip with it (a jump rope)",
    "kick": "kick it across the stage (a ball)",
}

_USE_WORDS = {
    "hold": "show", "lift": "show", "lift_up": "show",
    "show_it": "show", "display": "show", "raise": "show",
    "waving": "wave", "wave_it": "wave",
    "eat_it": "eat", "bite": "eat", "munch": "eat",
    "drinking": "drink", "sip": "drink", "drink_from": "drink",
    "throw_it": "throw", "toss": "throw", "chuck": "throw",
    "open_it": "open", "unlock": "open", "unwrap": "open",
    "opening": "open", "open_door": "open", "open_oven": "open",
    "close_it": "close", "shut": "close", "shut_it": "close",
    "close_door": "close", "close_oven": "close",
    "put_inside": "put_in", "place_in": "put_in", "slide_in": "put_in",
    "insert": "put_in", "load": "put_in", "put_in_oven": "put_in",
    "take_from": "take_out", "remove": "take_out", "lift_out": "take_out",
    "pull_out": "take_out", "unload": "take_out",
    "take_out_oven": "take_out", "take_off": "take_out",
    "baking": "bake", "cook": "bake", "bake_it": "bake",
    "clean": "wash", "rinse": "wash", "scrub": "wash",
    "wash_it": "wash", "run_water": "wash",
    "taste_it": "taste", "try": "taste", "sample": "taste",
    "blow_it": "blow", "blow_on": "blow", "cool": "blow",
    "reading": "read", "read_it": "read",
    "wear_it": "wear", "put_on": "wear", "dress": "wear",
    "playing": "play", "play_it": "play",
    "shake": "ring", "jingle": "ring", "ring_it": "ring",
    "turn_on": "light", "switch_on": "light", "light_it": "light",
    "riding": "ride", "cycle": "ride", "bike": "ride",
    "pedal": "ride", "ride_it": "ride",
    "skipping": "skip", "skip_it": "skip", "jump_rope": "skip",
    "kicking": "kick", "kick_it": "kick", "punt": "kick",
}

# A show is made of steps. Each step holds a scene for up to a minute;
# the whole show lasts at most 15 minutes. The page tracks the same
# table and the same line-length rule, so a step ends when the words do.
SCRIPT_MAX_STEPS = 240
SCRIPT_MAX_SECONDS = 900.0
STEP_MAX_SECONDS = 60.0
SCRIPT_SECONDS = {
    "idle": 1.5, "walk": 1.9, "run": 1.3, "float": 5.0, "hop": 1.3,
    "jump": 1.4, "wave": 1.6, "dance": 2.4, "sit": 2.6,
    "lie": 2.6, "sleep": 4.0, "kneel": 2.2, "crouch": 2.2,
    "stretch": 2.2, "fly": 4.0, "swim": 2.4, "sneak": 2.0,
    "clap": 1.8, "cheer": 1.6, "nod": 1.4, "kick": 1.4,
    "cast": 2.4, "bow": 1.6, "bark": 1.3, "spin": 1.7,
    "stir": 2.6, "add_egg": 2.4, "pour": 2.6,
    "reach": 1.6, "blow": 1.8, "taste": 1.8, "wipe": 2.0,
}

# The chalkboard holds a short lesson, not a page of text. The page
# truncates the same way, so a reload shows exactly what the tool wrote.
BOARD_MAX_LINES = 12
BOARD_LINE_CHARS = 90

# What each actor can really do. The page has a motion for every Adam
# action, Puff waves a paw and wags, and the Sorceress raises her staff;
# a bark from the Sorceress or a spell from Puff is refused, not silently
# ignored.
ADAM_ACTIONS = tuple(sorted(ACTIONS))
PET_ACTIONS = ("bark", "blow", "cheer", "clap", "crouch", "dance", "hop",
               "idle", "jump", "kick", "lie", "nod", "reach", "run", "sit",
               "sleep", "sneak", "spin", "stretch", "swim", "taste", "walk",
               "wave", "wipe")
SORCERESS_ACTIONS = ("blow", "bow", "cast", "cheer", "clap", "crouch",
                     "dance", "fly", "hop", "idle", "jump", "kneel", "lie",
                     "nod", "reach", "run", "sit", "sleep", "sneak", "spin",
                     "stretch", "swim", "taste", "walk", "wave", "wipe")
CHEF_ACTIONS = ("blow", "bow", "cheer", "clap", "crouch", "dance", "hop",
                "idle", "jump", "kick", "kneel", "lie", "nod", "reach", "run",
                "sit", "sleep", "sneak", "spin", "stretch", "swim", "taste",
                "walk", "wave", "wipe")
CUSTOM_CHAR_ACTIONS = ("blow", "bow", "cheer", "clap", "crouch", "dance",
                       "fly", "hop", "idle", "jump", "kick", "kneel", "lie",
                       "nod", "reach", "run", "sit", "sleep", "sneak", "spin",
                       "stretch", "swim", "taste", "walk", "wave", "wipe")
ACTOR_ACTIONS = {"adam": ADAM_ACTIONS, "pet": PET_ACTIONS,
                 "sorceress": SORCERESS_ACTIONS, "chef": CHEF_ACTIONS}

# Spellings the model or a person may use for the same tool.
COMMAND_ALIASES = {
    "cartoon": "cartoon",
    "scene": "scene", "background": "scene", "bg": "scene",
    "set_scene": "scene", "backdrop": "scene",
    "move": "move", "motion": "move", "animate": "move",
    "movement": "move", "body": "move",
    "cast": "cast", "character": "cast", "characters": "cast",
    "add": "cast", "bring": "cast", "summon": "cast",
    "script": "script", "perform": "script", "act": "script",
    "sequence": "script", "scene_script": "script",
    "dismiss": "dismiss", "leave": "dismiss", "remove": "dismiss",
    "board": "board", "chalkboard": "board", "chalk": "board",
    "write": "board", "lesson": "board", "teach": "board",
    "wide": "wide", "cartoon_wide": "wide", "cartoon_mode": "wide",
    "full_width": "wide", "fullwidth": "wide", "widescreen": "wide",
    "clear": "clear", "stop": "clear", "reset": "clear",
    "off": "clear", "normal": "clear",
    "expression": "expression", "feel": "expression", "face": "expression",
    "make_face": "expression", "mood": "expression",
    "prop": "prop", "item": "prop", "hold": "prop", "give": "prop",
    "object": "prop", "show_item": "prop",
    "pass": "prop", "hand_over": "prop", "handover": "prop",
    "put_down": "prop", "drop": "prop", "set_down": "prop",
    "make_prop": "make_prop", "new_prop": "make_prop",
    "create_prop": "make_prop", "draw_prop": "make_prop",
    "prop_image": "make_prop", "make_item": "make_prop",
    "generate_prop": "make_prop",
    "make_character": "make_character", "new_character": "make_character",
    "create_character": "make_character", "draw_character": "make_character",
    "generate_character": "make_character", "character_image": "make_character",
    "make_cast": "make_character", "new_cast": "make_character",
    "delete_character": "delete_character",
    "remove_character": "delete_character",
    "drop_character": "delete_character",
    "forget_character": "delete_character",
    "delete_cast": "delete_character", "remove_cast": "delete_character",
    "table": "table", "desk": "table", "bench": "table",
    "put_table": "table", "set_table": "table",
    "flash": "flash", "flashcards": "flash", "flash_cards": "flash",
    "flashcard": "flash", "cards": "flash", "card": "flash",
    "deck": "flash", "quiz_cards": "flash",
    "stir": "stir", "stirring": "stir", "stir_ingredients": "stir",
    "mix": "stir", "mix_ingredients": "stir",
    "add_egg": "add_egg", "add_an_egg": "add_egg",
    "crack_egg": "add_egg", "crack_an_egg": "add_egg",
    "pour": "pour", "pouring": "pour", "pour_in": "pour",
    "kitchen": "kitchen", "cook": "kitchen", "cooking": "kitchen",
    "appliance": "kitchen", "appliances": "kitchen",
    "sink": "kitchen", "faucet": "kitchen", "tap": "kitchen",
    "stove": "kitchen", "hob": "kitchen", "burner": "kitchen",
    "oven": "kitchen", "bake": "kitchen", "baking": "kitchen",
}

# Spellings the model may use for an expression or an item.
_FACE_WORDS = {
    "glad": "happy", "joyful": "happy", "smile": "happy", "cheerful": "happy",
    "unhappy": "sad", "cry": "sad", "gloomy": "sad",
    "mad": "angry", "cross": "angry", "furious": "angry",
    "shocked": "surprised", "amazed": "surprised", "wide_eyed": "surprised",
    "afraid": "scared", "frightened": "scared", "nervous": "scared",
    "worried": "scared", "fear": "scared",
    "goofy": "silly", "cheeky": "silly", "joking": "silly",
    "think": "thinking", "puzzled": "thinking", "curious": "thinking",
    "winking": "wink", "wink_eye": "wink",
    "shrugging": "shrug",
}

_ITEM_WORDS = {
    "present": "gift", "box": "gift", "parcel": "gift",
    "icecream": "ice_cream", "ice-cream": "ice_cream", "ice_cream": "ice_cream",
    "magic_wand": "wand", "stick": "wand", "wizarding_wand": "wand",
    "rose": "flower", "bloom": "flower", "flower_pot": "flower",
    "money": "coin", "gold_coin": "coin", "dollar": "coin",
    "cup": "mug", "tea": "mug", "coffee": "mug", "drink": "mug",
    "treasure_map": "map", "scroll": "map", "parchment": "map",
    "bday_cake": "cake", "birthday_cake": "cake",
    "love_heart": "heart", "valentine": "heart",
    "beach_ball": "ball", "toy_ball": "ball",
    "football": "soccer_ball", "soccer_ball": "soccer_ball",
    "soccer": "soccer_ball", "footy": "soccer_ball",
    "footy_ball": "soccer_ball", "soccer_ball_toy": "soccer_ball",
    "bike": "bicycle", "cycle": "bicycle", "push_bike": "bicycle",
    "bicycle": "bicycle", "bike_bicycle": "bicycle",
    "skipping_rope": "jump_rope", "skip_rope": "jump_rope",
    "rope": "jump_rope", "jump_rope": "jump_rope",
    "wicker_basket": "basket", "picnic_basket": "basket",
    "flower_basket": "basket", "basket": "basket",
    "flowers": "flower",
    "hat": "party_hat", "top_hat": "party_hat", "cap": "party_hat",
    "partyhat": "party_hat", "cone_hat": "party_hat",
    "pen": "pencil", "biscuit": "cookie", "spaceship": "rocket",
    "space_rocket": "rocket", "spyglass": "telescope",
    "seashell": "shell", "sea_shell": "shell",
    "drum_sticks": "drum",
    "mixing_bowl": "bowl", "bowl_ingredients": "bowl",
    "spoon": "wooden_spoon", "wood_spoon": "wooden_spoon",
    "measure_cup": "measuring_cup", "measuring_jug": "measuring_cup",
    "jug": "measuring_cup", "cup_measure": "measuring_cup",
    "frying_pan": "pan", "skillet": "pan", "saucepan": "pot",
    "cooking_pot": "pot", "casserole": "pot",
    "baking_tray": "tray", "cookie_sheet": "tray", "sheet": "tray",
    "baking_sheet": "tray", "tin": "tray",
    "dish": "plate", "platter": "plate", "dinner_plate": "plate",
    "cookie_dough": "dough", "biscuit_dough": "dough",
    "dough_ball": "dough", "pastry": "dough",
    "mitt": "oven_mitt", "oven_mitt": "oven_mitt", "oven_glove": "oven_mitt",
    "baking_mitt": "oven_mitt", "glove": "oven_mitt",
}

_ACTION_WORDS = {
    "say": "idle", "talk": "idle", "stand": "idle", "wait": "idle",
    "walk": "walk", "move": "walk", "move_to": "walk", "go": "walk",
    "run": "run", "jump": "jump", "leap": "jump", "spring": "jump",
    "hop": "hop", "bounce": "hop", "wave": "wave", "greet": "wave",
    "dance": "dance", "sit": "sit", "sitting": "sit",
    "lie": "lie", "lie_down": "lie", "liedown": "lie",
    "lying": "lie", "recline": "lie", "lay_down": "lie",
    "sleep": "sleep", "nap": "sleep", "doze": "sleep",
    "kneel": "kneel", "kneeling": "kneel",
    "crouch": "crouch", "squat": "crouch", "duck": "crouch",
    "stretch": "stretch", "yawn": "stretch",
    "fly": "fly", "flying": "fly", "swim": "swim", "swimming": "swim",
    "sneak": "sneak", "creep": "sneak", "tiptoe": "sneak",
    "clap": "clap", "applaud": "clap", "applause": "clap",
    "cheer": "cheer", "celebrate": "cheer", "yay": "cheer",
    "nod": "nod", "agree": "nod", "kick": "kick",
    "spell": "cast", "cast_spell": "cast", "magic": "cast",
    "bow": "bow", "bark": "bark", "squeak": "bark",
    "spin": "spin", "turn": "spin", "twirl": "spin",
    "stir": "stir", "stirring": "stir", "mix": "stir",
    "stir_ingredients": "stir", "stir_the_bowl": "stir",
    "add_egg": "add_egg", "crack": "add_egg", "crack_egg": "add_egg",
    "crack_an_egg": "add_egg", "add_an_egg": "add_egg",
    "egg": "add_egg", "add_eggs": "add_egg",
    "pour": "pour", "pouring": "pour", "pour_in": "pour",
    "pour_ingredients": "pour", "pour_the_cup": "pour",
    "reach": "reach", "reach_out": "reach", "grab": "reach",
    "blow": "blow", "blow_on": "blow", "cool": "blow",
    "taste": "taste", "taste_it": "taste", "sample": "taste",
    "wipe": "wipe", "wipe_table": "wipe", "wipe_counter": "wipe",
    "wipe_brow": "wipe", "clean": "wipe",
}


def _actor(raw, extra_cast=None):
    """Normalise an actor name: 'Puff' and 'the Sorceress' both work."""
    key = _key(raw)
    if key in ("sorceress", "the_sorceress", "witch", "sorceror"):
        return "sorceress"
    if key in ("chef", "chef_wardo", "wardo", "little_chef", "cook"):
        return "chef"
    if key in ("pet", "puff", "balloon_animal", "balloon_dog"):
        return "pet"
    if key in ("adam", "me", "self", "himself"):
        return "adam"
    if key in set(extra_cast or ()):
        return key
    return ""


def _holder(raw, extra_cast=None):
    """Normalise a prop holder: an actor, the stage, a table or kitchen."""
    key = _key(raw)
    if key in ("table", "desk", "bench"):
        return "table"
    if key in ("stage", "floor", "ground"):
        return "stage"
    if key in ("sink", "faucet", "tap", "basin"):
        return "sink"
    if key in ("stove", "hob", "cooktop", "cooker", "burner", "range"):
        return "stove"
    if key == "oven":
        return "oven"
    return _actor(raw, extra_cast)


def _prop_name(raw):
    """A safe name for a made-up prop: 'Toy Robot' -> 'toy_robot'."""
    return _key(raw)[:PROP_NAME_MAX].strip("_")


def _item_name(raw, extra_items=None):
    """Resolve an item name. A made prop wins over a spelling alias."""
    key = _key(raw)
    if key in set(extra_items or ()):
        return key
    return _ITEM_WORDS.get(key, key)


def _drop_ground_shadow(image):
    """Clear a flat dark shadow under the feet that touches empty space."""
    from collections import deque
    from PIL import Image
    rgba = image.convert("RGBA")
    w, h = rgba.size
    px = rgba.load()
    alpha = rgba.getchannel("A")
    ap = alpha.load()
    band = int(h * 0.72)
    clear = bytearray(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            if ap[x, y] == 0:
                clear[row + x] = 1

    def is_shadow(c):
        spread = max(c[:3]) - min(c[:3])
        return spread <= 20 and 30 <= sum(c[:3]) // 3 <= 140

    queue = deque()
    for y in range(max(0, band), h):
        row = y * w
        for x in range(w):
            idx = row + x
            if clear[idx] or not is_shadow(px[x, y]):
                continue
            if ((x > 0 and clear[idx - 1]) or (x < w - 1 and clear[idx + 1])
                    or (y > 0 and clear[idx - w])
                    or (y < h - 1 and clear[idx + w])):
                clear[idx] = 1
                queue.append((x, y))
    while queue:
        x, y = queue.popleft()
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < w and band <= ny < h:
                idx = ny * w + nx
                if not clear[idx] and is_shadow(px[nx, ny]):
                    clear[idx] = 1
                    queue.append((nx, ny))
    for y in range(h):
        row = y * w
        for x in range(w):
            if clear[row + x]:
                ap[x, y] = 0
    rgba.putalpha(alpha)
    box = alpha.getbbox()
    if box:
        rgba = rgba.crop(box)
    pad = max(2, int(max(rgba.size) * 0.05))
    canvas = Image.new("RGBA", (rgba.width + pad * 2, rgba.height + pad * 2),
                       (0, 0, 0, 0))
    canvas.paste(rgba, (pad, pad), rgba)
    return canvas


def _store_prop_picture(src_path, directory, name, ground_shadow=False):
    """Cut a prop out of its background and save it as a PNG.

    The background colour is the median of the border ring. A pixel is
    background only when it is close to that colour AND has about the
    same chroma (colourfulness). So a pale pink stem or a coloured
    backdrop stays solid even when its brightness is near the backdrop.
    A neutral watermark in the bottom-right corner is painted out first.

    The background is cleared only where it touches the border. Then the
    subject is closed and its holes are filled, so white parts that melt
    into a white backdrop (a butterfly body, a white belly) come back
    whole. The empty edge is trimmed and the result is a transparent PNG.
    """
    try:
        from PIL import Image
        import numpy as np
        import cv2
    except Exception:
        return ""
    os.makedirs(directory, exist_ok=True)
    out_name = f"{name}.png"
    out_path = os.path.join(directory, out_name)
    with Image.open(src_path) as src:
        rgb = np.array(src.convert("RGB"))
    h, w = rgb.shape[:2]
    if w < 8 or h < 8:
        raise ValueError("prop picture is too small")
    # Median colour of the border ring is the background colour.
    step_x = max(1, w // 32)
    step_y = max(1, h // 32)
    edge = np.concatenate([
        rgb[0, ::step_x], rgb[h - 1, ::step_x],
        rgb[::step_y, 0], rgb[::step_y, w - 1],
    ])
    bg = np.median(edge, axis=0)
    bg_u8 = np.round(bg).astype(np.uint8)
    bg_chroma = int(bg.max() - bg.min())
    tol = 60
    chroma_tol = 14
    chroma_limit = bg_chroma + chroma_tol

    # A neutral watermark or soft floor shadow in the bottom-right corner
    # is not part of the subject; paint it with the background colour.
    y0, x0 = int(h * 0.94), int(w * 0.70)
    corner = rgb[y0:, x0:].astype(np.int16)
    corner_chroma = corner.max(axis=2) - corner.min(axis=2)
    corner[corner_chroma <= chroma_limit] = bg_u8
    rgb[y0:, x0:] = corner.astype(np.uint8)

    rgb16 = rgb.astype(np.int16)
    diff = np.abs(rgb16 - bg_u8.astype(np.int16)).max(axis=2)
    chroma = rgb16.max(axis=2) - rgb16.min(axis=2)
    near = (diff <= tol) & (chroma <= chroma_limit)

    # Clear the background that touches the border of the picture.
    count, labels = cv2.connectedComponents(
        near.astype(np.uint8), connectivity=4)
    rim = np.unique(np.concatenate([
        labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]]))
    clear = np.isin(labels, rim[rim != 0])
    solid = (~clear).astype(np.uint8) * 255

    # Close narrow gaps, then fill enclosed holes: a white body on a
    # white background is open to the flood, but its outline still
    # surrounds it, so the hole fill puts it back.
    radius = max(3, int(max(w, h) * 0.016))
    kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (radius * 2 + 1, radius * 2 + 1))
    solid = cv2.morphologyEx(solid, cv2.MORPH_CLOSE, kernel)
    count, labels = cv2.connectedComponents(
        (solid == 0).astype(np.uint8), connectivity=4)
    rim = np.unique(np.concatenate([
        labels[0, :], labels[-1, :], labels[:, 0], labels[:, -1]]))
    filled = (~np.isin(labels, rim[rim != 0])).astype(np.uint8)

    # Keep the main subject only: drop floating specks and leftover text.
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        filled, connectivity=8)
    if count > 1:
        best = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        filled = (labels == best).astype(np.uint8)

    rgba = np.dstack([rgb, filled * 255])
    ys, xs = np.nonzero(filled)
    if len(xs):
        rgba = rgba[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        canvas = Image.fromarray(rgba, "RGBA")
    else:
        canvas = Image.fromarray(rgba, "RGBA")
    pad = max(2, int(max(canvas.size) * 0.05))
    framed = Image.new("RGBA",
                       (canvas.width + pad * 2, canvas.height + pad * 2),
                       (0, 0, 0, 0))
    framed.paste(canvas, (pad, pad), canvas)
    if ground_shadow:
        framed = _drop_ground_shadow(framed)
    framed.save(out_path, format="PNG")
    return out_name


def _cast_list(raw, extra_cast=None):
    if isinstance(raw, (list, tuple)):
        items = [str(item) for item in raw]
    else:
        items = str(raw or "").replace(",", " ").replace(";", " ").split()
    out = []
    for item in items:
        who = _actor(item, extra_cast)
        if who and who not in out:
            out.append(who)
    return out


def _place(raw):
    key = _key(raw)
    if key in ("left", "l"):
        return "left"
    if key in ("center", "centre", "middle", "mid", "c"):
        return "center"
    if key in ("right", "r"):
        return "right"
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value < 0.33:
        return "left"
    if value > 0.67:
        return "right"
    return "center" if 0 <= value <= 1 else None


def _spot(raw):
    """A stage place: a name from STAGE_SPOTS or a 0..1 position.

    Returns (name, x): name is the canonical place, or x is the float
    position when the caller gave a number. None means unclear.
    """
    if isinstance(raw, bool) or raw in (None, ""):
        return None
    key = _key(raw)
    if key in ("middle", "centre", "mid", "c"):
        key = "center"
    elif key in ("l",):
        key = "left"
    elif key in ("r",):
        key = "right"
    if key in STAGE_SPOTS:
        return key, None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if 0.0 <= value <= 1.0:
        return "", round(value, 3)
    return None


def _use_word(raw):
    """Normalise a use action: 'hold' -> 'show', 'toss' -> 'throw'."""
    key = _key(raw)
    return _USE_WORDS.get(key, key)


def _board_lines(raw):
    """Clean board lines; None means the call did not change the lines."""
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = raw.replace("\r", "").split("\n")
    if not isinstance(raw, (list, tuple)):
        raw = [raw]
    lines = []
    for item in raw:
        text = " ".join(str(item).split())[:BOARD_LINE_CHARS]
        if text:
            lines.append(text)
    return lines[:BOARD_MAX_LINES]


def _second_count(step):
    """How long a step runs: the same rule the server and page use."""
    try:
        seconds = float(step.get("seconds") or 0)
    except (TypeError, ValueError):
        seconds = 0.0
    if seconds > 0:
        return min(STEP_MAX_SECONDS, max(0.4, seconds))
    base = SCRIPT_SECONDS.get(str(step.get("do") or "idle"), 1.5)
    return max(base, 1.2 + len(str(step.get("say") or "")) * 0.07)


def _number_of(value, fallback=0.0):
    """A float from an arg, or `fallback` when it is not a number."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def _flash_cards(kind, count=5, biggest=None):
    """Build a deck: a list of card dicts the page can draw."""
    try:
        count = int(count)
    except (TypeError, ValueError):
        count = 5
    count = max(1, min(20, count))
    cards = []
    rand = random.Random()
    if kind in ("add", "sub", "mul", "div"):
        top = 10 if biggest in (None, "") else int(_number_of(biggest, 10))
        if kind in ("add", "sub"):
            top = max(2, min(20, top))
        else:
            top = max(2, min(12, top))
        seen = set()
        tries = 0
        while len(cards) < count and tries < 600:
            tries += 1
            if kind == "add":
                a, b = rand.randint(1, top), rand.randint(1, top)
                front, value, say = f"{a} + {b}", a + b, f"{a} plus {b}"
            elif kind == "sub":
                a = rand.randint(2, top + 2)
                b = rand.randint(1, a - 1)
                front, value, say = f"{a} - {b}", a - b, f"{a} take away {b}"
            elif kind == "mul":
                a, b = rand.randint(1, top), rand.randint(1, top)
                front, value, say = f"{a} x {b}", a * b, f"{a} times {b}"
            else:
                b = rand.randint(2, max(2, top))
                value = rand.randint(1, max(2, top))
                a = b * value
                front, say = f"{a} / {b}", f"{a} shared by {b}"
            if (front, value) in seen:
                continue
            seen.add((front, value))
            cards.append({"kind": "math", "front": front,
                          "answer": str(value), "say": say,
                          "question": f"What is {say}?"})
    elif kind == "letters":
        pool = list(FLASH_LETTER_WORDS)
        rand.shuffle(pool)
        while len(cards) < count:
            for letter in pool:
                word = FLASH_LETTER_WORDS[letter]
                cards.append({"kind": "letter",
                              "front": f"{letter} {letter.lower()}",
                              "word": word, "answer": letter,
                              "say": f"The letter {letter}",
                              "question": "Which letter is this?"})
                if len(cards) >= count:
                    break
    elif kind == "colors":
        pool = list(FLASH_COLORS)
        rand.shuffle(pool)
        while len(cards) < count:
            for name in pool:
                cards.append({"kind": "color", "front": name,
                              "color": FLASH_COLORS[name], "answer": name,
                              "say": f"The colour {name}",
                              "question": "What colour is this?"})
                if len(cards) >= count:
                    break
    else:
        pool = list(FLASH_SHAPES)
        rand.shuffle(pool)
        while len(cards) < count:
            for name in pool:
                cards.append({"kind": "shape", "front": name,
                              "shape": name, "answer": name,
                              "say": f"A {name}",
                              "question": "What shape is this?"})
                if len(cards) >= count:
                    break
    return cards


def _flash_says(card):
    """The line a reading card says aloud: the card, then its answer."""
    kind = card.get("kind")
    answer = str(card.get("answer") or "")
    front = str(card.get("front") or "")
    spoken = f"{answer[:1].upper()}{answer[1:]}" if answer else ""
    if kind == "math":
        return f"{card.get('say') or front} is {answer}."
    if kind == "letter":
        word = card.get("word")
        return f"{spoken}. {spoken} for {word}." if word else f"{spoken}."
    if kind == "color":
        return f"{spoken}."
    if kind == "shape":
        article = "An" if answer[:1].lower() in "aeiou" else "A"
        return f"{article} {answer}."
    return f"{front}. {spoken}."


def _flash_steps(cards, quiz=True, wait=12.0, scene="classroom",
                 who="adam"):
    """Turn a deck into show steps: one card a step, answer spoken."""
    steps = []
    for index, card in enumerate(cards):
        answer = str(card.get("answer") or "")
        question = card.get("question") or "What is this?"
        step = {"who": who, "do": "idle", "card": dict(card)}
        if index == 0 and scene:
            step["scene"] = scene
        if quiz:
            spoken = answer[:1].upper() + answer[1:]
            step["say"] = question
            step["ask"] = question
            step["answer"] = answer
            step["correct"] = f"Yes! {spoken}."
            step["wrong"] = f"The answer is {spoken}."
            step["wait"] = wait
        else:
            step["say"] = _flash_says(card)
            step["card"] = dict(card, reveal_after=1.6)
        steps.append(step)
    return steps


def _steps(raw, extra_items=None, extra_cast=None):
    """Validate a script: a list of {who, do, say, to, seconds, scene}.

    `extra_items` are names made with make_prop, accepted like ITEMS.
    `extra_cast` are names made with make_character, accepted like cast.
    """
    extra = set(extra_items or ())
    extra_cast = set(extra_cast or ())
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        return None, "`script` needs a list of steps"
    if len(raw) > SCRIPT_MAX_STEPS:
        return None, (f"a show can have at most {SCRIPT_MAX_STEPS} steps "
                      f"(15 minutes)")
    steps = []
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            return None, f"step {index} must be an object"
        who = _actor(item.get("who") or item.get("character") or "adam",
                     extra_cast)
        if not who:
            return None, (f"step {index}: who must be adam, pet, "
                          "sorceress, chef or a made character")
        action = _key(item.get("do") or item.get("action")
                      or item.get("move") or "idle")
        action = _ACTION_WORDS.get(action, action)
        if action not in ACTIONS:
            first = action.split("_")[0]
            action = _ACTION_WORDS.get(first, first)
        allowed = (CUSTOM_CHAR_ACTIONS if who in extra_cast
                   else ACTOR_ACTIONS[who])
        if action not in allowed:
            return None, (f"step {index}: {who} cannot do '{action}'; "
                          f"{who} can do "
                          + ", ".join(allowed))
        say = str(item.get("say") or item.get("line")
                  or item.get("text") or "").strip()
        if len(say) > 160:
            say = say[:157] + "..."
        step = {"who": who, "do": action}
        if say:
            step["say"] = say
        raw_feel = (item.get("feel") or item.get("expression")
                    or item.get("mood"))
        if raw_feel in (None, ""):
            # `face` can also name a direction (left, right, front); only
            # a feeling word in it is an expression.
            face_raw = item.get("face")
            if _key(face_raw) not in ("left", "l", "west", "right", "r",
                                      "east", "front", "forward",
                                      "camera", "viewer", "audience"):
                raw_feel = face_raw
        feel = _key(raw_feel)
        if feel:
            feel = _FACE_WORDS.get(feel, feel)
            if feel in ("none", "clear", "off", "rest"):
                step["feel"] = ""
            elif feel not in EXPRESSIONS:
                return None, (f"step {index}: no expression '{feel}'; "
                              + ", ".join(sorted(EXPRESSIONS)))
            else:
                step["feel"] = feel
        raw_item = item.get("item")
        if raw_item in (None, ""):
            raw_item = item.get("prop")
        if raw_item in (None, ""):
            raw_item = item.get("object")
        if raw_item not in (None, ""):
            thing = _item_name(raw_item, extra)
            if thing in ("none", "clear", "off", "remove", "empty"):
                step["item"] = ""
            elif thing not in ITEMS and thing not in extra:
                return None, (f"step {index}: no item '{thing}'; "
                              + ", ".join(sorted(ITEMS) + sorted(extra)))
            else:
                raw_holder = (item.get("item_who") or item.get("holder")
                              or item.get("give"))
                holder = _holder(raw_holder, extra_cast) \
                    if raw_holder not in (None, "") else who
                if not holder:
                    return None, (f"step {index}: item_who must be adam, "
                                  "pet, sorceress, chef, a made character, "
                                  "stage, table, sink, stove or oven")
                step["item"] = thing
                step["item_who"] = holder
        else:
            # `give` without `item` passes whatever the actor holds.
            raw_give = (item.get("give") or item.get("item_to")
                        or item.get("pass_to") or item.get("item_who")
                        or item.get("holder"))
            if raw_give not in (None, ""):
                give_to = _holder(raw_give, extra_cast)
                if not give_to:
                    return None, (f"step {index}: give must be adam, pet, "
                                  "sorceress, chef, a made character, "
                                  "stage, table, sink, stove or oven")
                step["give"] = give_to
        raw_card = item.get("card") or item.get("flash")
        if raw_card not in (None, ""):
            if isinstance(raw_card, str):
                front, _, answer = raw_card.partition("|")
                raw_card = {"kind": "text", "front": front,
                            "answer": answer}
            if not isinstance(raw_card, dict):
                return None, f"step {index}: card must be an object"
            front = " ".join(str(raw_card.get("front") or "").split())[:24]
            if not front:
                return None, f"step {index}: card needs a front"
            card = {"kind": _key(raw_card.get("kind") or "text") or "text",
                    "front": front}
            for label in ("answer", "word", "color", "shape"):
                value = " ".join(str(raw_card.get(label) or "").split())[:24]
                if value:
                    card[label] = value
            if "colour" in raw_card and "color" not in card:
                value = " ".join(str(raw_card.get("colour") or "").split())[:24]
                if value:
                    card["color"] = value
            try:
                reveal = float(raw_card.get("reveal_after") or 0)
            except (TypeError, ValueError):
                reveal = 0.0
            if 0 < reveal <= 30:
                card["reveal_after"] = round(reveal, 1)
            step["card"] = card
        wait = _number(item, "wait")
        if wait not in (None, ""):
            try:
                value = float(wait)
            except (TypeError, ValueError):
                return None, f"step {index}: wait must be a number"
            step["wait"] = min(120.0, max(2.0, value))
        scene = _key(item.get("scene") or item.get("background")
                     or item.get("bg"))
        scene = SCENE_WORDS.get(scene, scene)
        if scene:
            if scene not in SCENES:
                return None, (f"step {index}: no cartoon scene '{scene}'; "
                              + ", ".join(sorted(SCENES)))
            step["scene"] = scene
            scene_speed = _number(item, "scene_speed")
            if scene_speed not in (None, ""):
                try:
                    rate = float(scene_speed)
                except (TypeError, ValueError):
                    return None, (f"step {index}: scene_speed must be a "
                                  "number")
                step["scene_speed"] = min(4.0, max(0.1, rate))
        raw_kitchen = item.get("kitchen")
        if isinstance(raw_kitchen, dict):
            step_kitchen = {}
            for part in ("sink", "stove"):
                if raw_kitchen.get(part) not in (None, ""):
                    flag = _kitchen_flag(raw_kitchen.get(part))
                    if flag is None:
                        return None, (f"step {index}: {part} must be on "
                                      "or off")
                    step_kitchen[part] = flag
            if raw_kitchen.get("oven") not in (None, ""):
                flag = _kitchen_flag(raw_kitchen.get("oven"))
                if flag is None:
                    return None, (f"step {index}: oven must be open "
                                  "or closed")
                step_kitchen["oven"] = flag
            if raw_kitchen.get("bake") not in (None, ""):
                raw_bake = raw_kitchen.get("bake")
                if isinstance(raw_bake, bool):
                    step_kitchen["bake"] = (DEFAULT_BAKE_SECONDS
                                            if raw_bake else 0.0)
                elif isinstance(raw_bake, (int, float)):
                    step_kitchen["bake"] = min(60.0, max(1.0,
                                                         float(raw_bake)))
                else:
                    keyed = _key(raw_bake)
                    if keyed in ("off", "false", "no", "0", "stop", "none"):
                        step_kitchen["bake"] = 0.0
                    elif keyed in ("on", "true", "yes", "1", "start",
                                   "bake"):
                        step_kitchen["bake"] = DEFAULT_BAKE_SECONDS
                    else:
                        try:
                            step_kitchen["bake"] = min(
                                60.0, max(1.0, float(raw_bake)))
                        except (TypeError, ValueError):
                            return None, (f"step {index}: bake must be "
                                          "true, false or seconds")
            if step_kitchen:
                step["kitchen"] = step_kitchen
        elif raw_kitchen not in (None, ""):
            return None, (f"step {index}: kitchen must be an object "
                          'such as {"oven": "open"}')
        place = item.get("to") or item.get("place") or item.get("at")
        if place not in (None, ""):
            spot = _spot(place)
            if spot is None:
                return None, (f"step {index}: to must be a stage place "
                              f"({', '.join(STAGE_SPOTS)}) or a number "
                              "from 0 to 1")
            where, x_at = spot
            if where:
                step["to"] = where
            else:
                step["to_x"] = x_at
        raw_x = None
        for name in ("x", "to_x", "at_x"):
            if item.get(name) not in (None, ""):
                raw_x = item.get(name)
                break
        if raw_x not in (None, ""):
            if isinstance(raw_x, bool):
                raw_x = None
            try:
                value = float(raw_x)
            except (TypeError, ValueError):
                return None, (f"step {index}: x must be a number from 0 "
                              "to 1")
            if not 0.0 <= value <= 1.0:
                return None, (f"step {index}: x must be a number from 0 "
                              "to 1")
            step["to_x"] = round(value, 3)
        raw_start = item.get("from")
        if raw_start in (None, ""):
            raw_start = item.get("start")
        if raw_start not in (None, ""):
            spot = _spot(raw_start)
            if spot is None:
                return None, (f"step {index}: from must be a stage place "
                              f"({', '.join(STAGE_SPOTS)}) or a number "
                              "from 0 to 1")
            where, x_at = spot
            if where:
                step["from"] = where
            else:
                step["from_x"] = x_at
        raw_from_x = item.get("from_x")
        if raw_from_x not in (None, "") and not isinstance(raw_from_x, bool):
            try:
                value = float(raw_from_x)
            except (TypeError, ValueError):
                return None, (f"step {index}: from_x must be a number "
                              "from 0 to 1")
            if not 0.0 <= value <= 1.0:
                return None, (f"step {index}: from_x must be a number "
                              "from 0 to 1")
            step["from_x"] = round(value, 3)
        raw_face = (item.get("face") or item.get("facing")
                    or item.get("look"))
        if raw_face not in (None, ""):
            look = _key(raw_face)
            if look in ("left", "l", "west"):
                step["face"] = "left"
            elif look in ("right", "r", "east"):
                step["face"] = "right"
            elif look in ("front", "forward", "camera", "viewer",
                          "audience"):
                step["face"] = "front"
            else:
                return None, (f"step {index}: face must be left, right "
                              "or front")
        raw_speed = item.get("speed")
        if raw_speed in (None, ""):
            raw_speed = item.get("pace")
        if raw_speed not in (None, ""):
            try:
                value = float(raw_speed)
            except (TypeError, ValueError):
                return None, f"step {index}: speed must be a number"
            step["speed"] = round(min(4.0, max(0.1, value)), 2)
        raw_pick = None
        for name in ("pick", "pick_up", "take", "grab"):
            if item.get(name) not in (None, ""):
                raw_pick = item.get(name)
                break
        if raw_pick not in (None, ""):
            if isinstance(raw_pick, bool):
                return None, (f"step {index}: pick needs the name of an "
                              "item")
            thing = _item_name(raw_pick, extra)
            if thing in ("none", "clear", "off", "remove", "empty"):
                return None, (f"step {index}: pick needs the name of an "
                              "item")
            if thing not in ITEMS and thing not in extra:
                return None, (f"step {index}: no item '{thing}'; "
                              + ", ".join(sorted(ITEMS) + sorted(extra)))
            step["pick"] = thing
        raw_use = None
        for name in ("use", "use_item", "use_action"):
            if item.get(name) not in (None, ""):
                raw_use = item.get(name)
                break
        if raw_use not in (None, ""):
            word = _use_word(raw_use)
            if word not in USES:
                return None, (f"step {index}: use must be one of "
                              + ", ".join(sorted(USES)))
            step["use"] = word
        raw_on = None
        for name in ("on", "onto", "into", "use_on"):
            if item.get(name) not in (None, ""):
                raw_on = item.get(name)
                break
        if raw_on not in (None, ""):
            part = _holder(raw_on, extra_cast)
            if not part:
                return None, (f"step {index}: on must be oven, stove, sink, "
                              "table, stage or an actor")
            step["on"] = part
        seconds = _number(item, "seconds", "duration", "time")
        if seconds not in (None, ""):
            try:
                value = float(seconds)
            except (TypeError, ValueError):
                return None, f"step {index}: seconds must be a number"
            step["seconds"] = min(STEP_MAX_SECONDS, max(0.4, value))
        ask = str(item.get("ask") or item.get("question") or "").strip()
        expected = item.get("answer", item.get("answers"))
        if expected not in (None, "") and not ask:
            return None, (f"step {index}: answer needs an ask question "
                          "on the same step")
        if ask:
            if len(ask) > 160:
                ask = ask[:157] + "..."
            if expected in (None, ""):
                return None, f"step {index}: ask needs an answer"
            if isinstance(expected, (list, tuple)):
                choices = [str(value).strip() for value in expected]
            else:
                choices = str(expected).split("|")
            choices = [value[:60] for value in choices if value.strip()]
            if not choices:
                return None, f"step {index}: ask needs an answer"
            step["ask"] = ask
            step["answer"] = "|".join(choices)[:160]
            if not say:
                step["say"] = ask
            correct = str(item.get("correct") or item.get("right")
                          or "").strip()
            if correct:
                step["correct"] = correct[:160]
            wrong = str(item.get("wrong") or item.get("incorrect")
                        or item.get("retry") or "").strip()
            if wrong:
                step["wrong"] = wrong[:200]
        steps.append(step)
    total = sum(_second_count(step) for step in steps)
    if total > SCRIPT_MAX_SECONDS:
        return None, (f"this show runs {total:.0f} seconds; the longest is "
                      f"{SCRIPT_MAX_SECONDS:.0f} seconds (15 minutes). "
                      "Use fewer or shorter steps.")
    return steps, ""


# A ready-made 15-minute lesson for the page's ABC cartoon button. Adam and
# his three friends say every letter, its sound and a word, with a pause
# after each letter for the child to say it too. The show ends with a
# letter game, a slow alphabet echo and the alphabet song.
ABC_SHOW_TITLE = "The ABC Cartoon with Adam and Friends"
ABC_SHOW_SECONDS = 900.0
ABC_LETTERS = (
    ("A", "apple", "ah"), ("B", "ball", "buh"), ("C", "cat", "kuh"),
    ("D", "dog", "duh"), ("E", "egg", "eh"), ("F", "fish", "fff"),
    ("G", "goat", "guh"), ("H", "hat", "huh"), ("I", "igloo", "ih"),
    ("J", "jam", "juh"), ("K", "kite", "kuh"), ("L", "leg", "lll"),
    ("M", "mug", "mmm"), ("N", "net", "nnn"), ("O", "orange", "ah"),
    ("P", "pig", "puh"), ("Q", "queen", "kwuh"), ("R", "rat", "rrr"),
    ("S", "sun", "sss"), ("T", "top", "tuh"), ("U", "umbrella", "uh"),
    ("V", "van", "vvv"), ("W", "web", "wuh"), ("X", "box", "ks"),
    ("Y", "yak", "yuh"), ("Z", "zoo", "zzz"),
)
ABC_FRIENDS = ("pet", "sorceress", "chef")
ABC_FRIEND_ACTIONS = {
    "pet": ("bark", "hop", "wave", "dance", "spin"),
    "sorceress": ("cast", "wave", "dance", "hop", "spin", "bow"),
    "chef": ("wave", "hop", "dance", "spin", "bow"),
}
ABC_HOMES = {"pet": "left", "sorceress": "right", "chef": "left"}
ABC_ADAM_ACTS = ("wave", "hop", "dance", "wave")


def _abc_seconds(say):
    """Enough time for a short line, then a little room for a reply."""
    raw = 1.2 + len(say) * 0.075 + 0.5
    return max(2.0, int(raw * 2 + 0.999999) / 2.0)


def _abc_step(who, do, say="", to=None, seconds=None, **extra):
    step = {"who": who, "do": do}
    if to:
        step["to"] = to
    if say:
        step["say"] = say
    step["seconds"] = (float(seconds) if seconds is not None
                       else _abc_seconds(say))
    step.update(extra)
    return step


def _abc_show_plan():
    """Build the unvalidated steps for the 15-minute ABC lesson."""
    steps = []

    def add(who, do, say="", to=None, seconds=None, **extra):
        steps.append(_abc_step(who, do, say, to, seconds, **extra))

    # Opening and the alphabet song.
    add("adam", "wave", "Hello, friends! Welcome to the ABC cartoon!",
        "center", feel="happy", scene="classroom")
    add("sorceress", "wave",
        "Hello! I am the Sorceress. Let's learn A to Z!", "right",
        feel="happy")
    add("pet", "bark", "Squeak! I am Puff, and I love letters!",
        "left", feel="happy")
    add("chef", "wave", "And I am Chef Wardo! I love letters too!",
        "left", feel="happy")
    add("adam", "hop", "Today we learn to say our ABCs together.",
        "center", feel="happy")
    add("adam", "dance", "Listen first. Then say each letter with us!")
    add("pet", "hop", "Let's start with A, B, C!")
    add("adam", "wave", "Here is the alphabet song. Sing along with us!")
    add("adam", "dance", "A, B, C, D, E, F, G.")
    add("sorceress", "dance", "H, I, J, K, L, M, N, O, P.", seconds=6.0)
    add("chef", "dance", "Q, R, S, T, U and V.", seconds=5.0)
    add("pet", "dance", "W, X, Y and Z!", seconds=3.0)
    add("adam", "hop", "Now I know my ABCs. Next time, sing with me!",
        feel="happy")
    add("sorceress", "dance",
        "That was great! Now let's learn each letter.")

    # A to Z: five short steps for each letter.
    for i, (letter, word, sound) in enumerate(ABC_LETTERS):
        friend = ABC_FRIENDS[i % 3]
        other = ABC_FRIENDS[(i + 1) % 3]
        acts = ABC_FRIEND_ACTIONS[friend]
        act = acts[(i // 3) % len(acts)]
        other_acts = ABC_FRIEND_ACTIONS[other]
        other_act = other_acts[(i // 4) % len(other_acts)]
        feel = "happy" if i % 2 == 0 else "silly"
        card = {"kind": "letter", "front": f"{letter} {letter.lower()}",
                "word": word}
        group = (0 if letter <= "G" else 1 if letter <= "N"
                 else 2 if letter <= "T" else 3)
        scene = ("classroom", "garden", "kitchen", "classroom")[group]
        extra = {"scene": scene} if i in (0, 7, 14, 20) else {}
        add("adam", ABC_ADAM_ACTS[i % len(ABC_ADAM_ACTS)],
            f"This is {letter}. {letter} is for {word}.",
            "center", feel="happy", card=dict(card), **extra)
        add(friend, act, f"{letter} says {sound}, like in {word}.",
            ABC_HOMES[friend], feel=feel, card=dict(card))
        add("adam", "idle", f"Now you say it. {letter}!", "center",
            seconds=4.5, feel="happy", card=dict(card))
        add(other, other_act,
            f"Your turn! Say {letter}. Take your time.",
            ABC_HOMES[other], seconds=4.5, feel="happy", card=dict(card))
        praise = "hop" if i % 2 == 0 else "wave"
        add(friend, praise,
            f"{letter}! {letter} is for {word}. Great job!",
            ABC_HOMES[friend], feel="happy", card=dict(card))

        if letter == "D":
            add("adam", "wave", "Let's check A, B, C and D!",
                "center", feel="happy")
            add("pet", "bark", "A is for apple!", feel="happy")
            add("sorceress", "cast", "B is for ball!", "right",
                feel="happy")
            add("chef", "hop", "C is for cat!", feel="happy")
            add("adam", "hop", "And D is for dog! Woof, woof!",
                "center", feel="silly")
        elif letter == "G":
            add("adam", "dance",
                "You know A to G! Let's say them together!", "center",
                feel="happy")
            add("pet", "dance", "A, B, C, D, E, F, G! Squeak!",
                seconds=4.5, feel="happy")
            add("chef", "hop", "Got 'em! A to G is easy!", feel="happy")
            add("sorceress", "cast",
                "Which letter starts apple? Think!",
                "right", seconds=5.0, feel="thinking")
            add("pet", "bark", "A! A is for apple!", feel="happy")
            add("adam", "wave",
                "Yes! A is for apple. Let's go to the garden!",
                "center", feel="happy")
            add("sorceress", "walk", "Off to the garden we go!",
                "center", scene="garden", feel="happy")
        elif letter == "N":
            add("adam", "dance", "H to N! You are doing so well!",
                "center", feel="happy")
            add("chef", "dance", "H, I, J, K, L, M, N! Got 'em!",
                seconds=5.0, feel="happy")
            add("sorceress", "cast",
                "Which letter starts net? Think!",
                "right", seconds=5.0, feel="thinking")
            add("chef", "hop", "N! N is for net!", feel="happy")
            add("pet", "bark", "N! N for net! Squeak!", feel="happy")
            add("adam", "wave",
                "Great! N is for net. Now let's visit the kitchen!",
                "center", feel="happy")
            add("chef", "run", "To the kitchen! I will bring my spoon!",
                "center", scene="kitchen", feel="happy")
        elif letter == "T":
            add("adam", "dance", "O to T! Let's sing them fast!",
                "center", feel="happy")
            add("sorceress", "dance", "O, P, Q, R, S, T!",
                seconds=4.5, feel="happy")
            add("pet", "dance", "O, P, Q, R, S, T! Squeak!", feel="happy")
            add("adam", "idle", "Which letter starts top? Think!",
                "center", seconds=5.0, feel="thinking")
            add("sorceress", "cast", "T! T is for top!", "right",
                feel="happy")
            add("chef", "hop", "T! T for top! Got 'em!", feel="happy")
            add("adam", "wave",
                "Yes! T is for top. Back to the classroom!",
                "center", feel="happy")
            add("sorceress", "walk", "Back to the classroom!",
                "center", scene="classroom", feel="happy")
        elif letter == "Z":
            add("adam", "dance",
                "You know A to Z! What a great job!", "center",
                feel="happy")
            add("pet", "bark", "A to Z! Squeak! Squeak!", feel="happy")
            add("chef", "hop", "Got 'em! We did it!", feel="happy")
            add("sorceress", "cast",
                "A to Z! You are a letter star!", "right", feel="happy")

    # Letter game.
    add("adam", "wave", "Now let's play a letter game!", "center",
        scene="stage", feel="happy")
    add("adam", "idle",
        "I say a word. You say the first letter. Ready?")
    add("adam", "idle", "Apple! ... A! A is for apple.", seconds=5.0,
        card={"kind": "letter", "front": "A a", "word": "apple"})
    add("pet", "bark", "Ball! ... B! B is for ball!", feel="happy",
        card={"kind": "letter", "front": "B b", "word": "ball"})
    add("sorceress", "cast", "Cat! ... C! C is for cat!", feel="happy",
        card={"kind": "letter", "front": "C c", "word": "cat"})
    add("chef", "hop", "Dog! ... D! D is for dog!", feel="happy",
        card={"kind": "letter", "front": "D d", "word": "dog"})
    add("adam", "idle", "Your turn! Sun! ... Say the first letter.",
        seconds=5.0,
        card={"kind": "letter", "front": "S s", "word": "sun"})
    add("sorceress", "wave", "S! S is for sun. Well done!", feel="happy",
        card={"kind": "letter", "front": "S s", "word": "sun"})
    add("adam", "idle", "Your turn! Zoo! ... Say the first letter.",
        seconds=5.0,
        card={"kind": "letter", "front": "Z z", "word": "zoo"})
    add("pet", "bark", "Z! Z is for zoo. Squeak!", feel="happy",
        card={"kind": "letter", "front": "Z z", "word": "zoo"})

    # Slow alphabet echo, twice through the alphabet.
    add("adam", "wave",
        "One last time, nice and slow. Say each letter with us.",
        "center", feel="happy")
    add("adam", "dance", "A, B, C, D.")
    add("adam", "idle", "Now you say: A, B, C, D.", seconds=5.0)
    add("sorceress", "dance", "E, F, G.")
    add("sorceress", "idle", "Your turn: E, F, G.", "right", seconds=4.0)
    add("chef", "dance", "H, I, J, K.")
    add("chef", "idle", "Your turn: H, I, J, K.", seconds=4.0)
    add("pet", "dance", "L, M, N, O, P.")
    add("pet", "idle", "Your turn: L, M, N, O, P.", seconds=4.5)
    add("adam", "dance", "Q, R, S, T.")
    add("adam", "idle", "Your turn: Q, R, S, T.", "center", seconds=4.5)
    add("sorceress", "dance", "U, V, W.")
    add("sorceress", "idle", "Your turn: U, V, W.", seconds=4.0)
    add("adam", "dance", "X, Y and Z!", seconds=3.0)
    add("adam", "idle", "Your turn: X, Y and Z!", seconds=4.5)
    add("adam", "hop", "Wonderful! You said the whole alphabet!",
        "center", feel="happy")

    # Fast song and goodbye.
    add("adam", "dance",
        "Let's sing the whole alphabet one more time!",
        "center", feel="happy")
    add("pet", "dance", "A, B, C, D, E, F, G!", feel="happy")
    add("sorceress", "dance", "H, I, J, K, L, M, N!", seconds=5.0,
        feel="happy")
    add("chef", "dance", "O, P, Q, R, S, T!", feel="happy")
    add("adam", "dance", "U, V, W, X, Y and Z!", seconds=4.0,
        feel="happy")
    add("adam", "hop", "Now I know my ABCs. Next time, sing with me!",
        feel="happy")
    add("sorceress", "dance",
        "One more time, faster! A, B, C, D, E, F, G!",
        seconds=7.0, feel="happy")
    add("chef", "dance", "H, I, J, K, L, M, N, O, P!", feel="happy")
    add("pet", "dance", "Q, R, S, T, U, V!", feel="happy")
    add("adam", "dance", "W, X, Y and Z!", seconds=3.0, feel="happy")
    add("adam", "bow", "You did it! You know your ABCs!", feel="happy")
    add("chef", "hop", "Got 'em!", feel="happy")
    add("pet", "bark", "Squeak! Great job!", feel="happy")
    add("sorceress", "wave",
        "Let's say goodbye. A, B, C, you did great!", "right",
        seconds=5.5, feel="happy")
    add("adam", "wave", "Goodbye, friends! Keep saying your ABCs!",
        "center", feel="happy")
    add("adam", "dance", "The End!", seconds=8.0, feel="happy")
    return steps


def abc_show_steps():
    """Return the ready-made 15-minute ABC cartoon, cleaned and checked."""
    steps, error = _steps(_abc_show_plan())
    if error:
        raise ValueError(error)
    total = sum(_second_count(step) for step in steps)
    if abs(total - ABC_SHOW_SECONDS) > 1e-6:
        raise ValueError(
            f"the ABC show is {total:.1f}s, not {ABC_SHOW_SECONDS:.0f}s")
    return steps


_CLEAR_WORDS = {"clear", "stop", "reset", "off", "normal", "none", "plain"}
DEFAULT_BAKE_SECONDS = 8.0


def _kitchen_flag(value):
    """Yes/no for a kitchen part: returns True, False or None if unclear."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    key = _key(value)
    if key in ("off", "false", "no", "0", "stop", "none", "close",
               "closed", "shut"):
        return False
    if key in ("on", "true", "yes", "1", "start", "open", "opened",
               "heat", "hot", "run", "running"):
        return True
    return None


def _key(value):
    """Normalise a scene or motion name: 'City Night' -> 'city_night'."""
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")


def _number(args, *names):
    """First numeric arg present under any of `names`, else None."""
    for name in names:
        if name in args and args.get(name) not in (None, ""):
            return args.get(name)
    return None


def _flag(value, default=True):
    """A yes/no arg that also accepts 'false', 'no', 'off' and '0'."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


def _adam_wanted(args):
    """True = show Adam, False = hide him, None = the call does not say.

    `adam`: false hides Adam for the cartoon. The other spellings make
    the same wish easy for the model to say in its own words.
    """
    if "adam" in args and args.get("adam") not in (None, ""):
        return _flag(args.get("adam"), True)
    for name in ("without_adam", "no_adam", "hide_adam", "adam_off"):
        if _flag(args.get(name), False):
            return False
    for name in ("with_adam", "show_adam", "adam_on"):
        if _flag(args.get(name), False):
            return True
    return None


class CartoonPlugin(SepianPlugin):
    """Moving backgrounds and looping body motions for the portrait page."""

    def __init__(self):
        super().__init__()
        self.app = None
        # Pictures Adam made for new props and characters. Kept on disk
        # so a restart keeps every prop he can hold and every friend he
        # can bring on stage.
        self.prop_dir = PROP_DIR
        self.custom_props = {}
        self._load_props()
        self.char_dir = CHAR_DIR
        self.custom_chars = {}
        self._load_chars()

    def set_app(self, app):
        self.app = app
        self._register_assets_on_head(getattr(app, "head", None))

    # ---- pictures made for new props ---------------------------------
    def _manifest_path(self):
        return os.path.join(self.prop_dir, PROP_MANIFEST)

    def _load_props(self):
        self.custom_props = {}
        try:
            with open(self._manifest_path(), encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = {}
        if not isinstance(data, dict):
            return
        for raw_name, info in data.items():
            name = _prop_name(raw_name)
            if not name or name in ITEMS or not isinstance(info, dict):
                continue
            file_name = os.path.basename(str(info.get("file") or ""))
            if not file_name:
                continue
            if not os.path.isfile(os.path.join(self.prop_dir, file_name)):
                continue
            self.custom_props[name] = {
                "name": name,
                "file": file_name,
                "prompt": str(info.get("prompt") or ""),
                "created": info.get("created") or "",
            }

    def _save_props(self):
        path = self._manifest_path()
        try:
            os.makedirs(self.prop_dir, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.custom_props, fh, indent=2)
            os.replace(tmp, path)
            return True
        except Exception as exc:
            print(f"[CartoonPlugin] could not save prop list: {exc}",
                  flush=True)
            return False

    @staticmethod
    def prop_url(name):
        from urllib.parse import quote
        return f"/api/cartoon/prop?name={quote(str(name), safe='')}"

    def prop_image_path(self, name):
        """The picture file for a prop Adam made, or None."""
        key = _prop_name(name)
        info = self.custom_props.get(key)
        if not info:
            return None
        root = os.path.abspath(self.prop_dir)
        path = os.path.abspath(os.path.join(root, info["file"]))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            return None
        return path

    def _public_props(self, name=None):
        names = [name] if name is not None else list(self.custom_props)
        out = {}
        for key in names:
            info = self.custom_props.get(key)
            if info:
                out[key] = {"name": key, "url": self.prop_url(key),
                            "prompt": info.get("prompt", "")}
        return out

    def _register_props_on_head(self, head=None):
        head = head or (getattr(self.app, "head", None)
                        if self.app is not None else None)
        register = getattr(head, "set_custom_prop", None)
        if not callable(register):
            return
        for key, info in self.custom_props.items():
            try:
                register(key, self.prop_url(key), info.get("prompt", ""))
            except Exception:
                pass

    # ---- pictures made for new characters ----------------------------
    def _char_manifest_path(self):
        return os.path.join(self.char_dir, CHAR_MANIFEST)

    def _load_chars(self):
        self.custom_chars = {}
        try:
            with open(self._char_manifest_path(), encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = {}
        if not isinstance(data, dict):
            return
        for raw_name, info in data.items():
            name = _prop_name(raw_name)
            if not name or not isinstance(info, dict):
                continue
            if _actor(name) or name in ("stage", "table"):
                continue
            file_name = os.path.basename(str(info.get("file") or ""))
            if not file_name:
                continue
            if not os.path.isfile(os.path.join(self.char_dir, file_name)):
                continue
            self.custom_chars[name] = {
                "name": name,
                "file": file_name,
                "prompt": str(info.get("prompt") or ""),
                "created": info.get("created") or "",
            }

    def _save_chars(self):
        path = self._char_manifest_path()
        try:
            os.makedirs(self.char_dir, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.custom_chars, fh, indent=2)
            os.replace(tmp, path)
            return True
        except Exception as exc:
            print(f"[CartoonPlugin] could not save character list: {exc}",
                  flush=True)
            return False

    @staticmethod
    def character_url(name):
        from urllib.parse import quote
        return f"/api/cartoon/character?name={quote(str(name), safe='')}"

    def character_image_path(self, name):
        """The picture file for a character Adam made, or None."""
        key = _prop_name(name)
        info = self.custom_chars.get(key)
        if not info:
            return None
        root = os.path.abspath(self.char_dir)
        path = os.path.abspath(os.path.join(root, info["file"]))
        if not path.startswith(root + os.sep) or not os.path.isfile(path):
            return None
        return path

    def _public_chars(self, name=None):
        names = [name] if name is not None else list(self.custom_chars)
        out = {}
        for key in names:
            info = self.custom_chars.get(key)
            if info:
                out[key] = {"name": key, "url": self.character_url(key),
                            "prompt": info.get("prompt", "")}
        return out

    def _register_chars_on_head(self, head=None):
        head = head or (getattr(self.app, "head", None)
                        if self.app is not None else None)
        register = getattr(head, "set_custom_character", None)
        if not callable(register):
            return
        for key, info in self.custom_chars.items():
            try:
                register(key, self.character_url(key), info.get("prompt", ""))
            except Exception:
                pass

    def _register_assets_on_head(self, head=None):
        self._register_props_on_head(head)
        self._register_chars_on_head(head)

    def _image_plugin(self):
        manager = getattr(self.app, "plugin_manager", None)
        get_plugin = getattr(manager, "get_plugin", None)
        if not callable(get_plugin):
            return None
        try:
            plugin = get_plugin("ImageGenerationPlugin")
        except Exception:
            return None
        if plugin is None or not getattr(plugin, "enabled", True):
            return None
        return plugin

    def get_description(self):
        return ("Puts Adam in a live cartoon on the portrait page: a moving "
                "background (classroom, castle, kitchen, garden, city, "
                "space, storm, stage...), a looping body motion or position "
                "(walk, hop, dance, sit, lie down, sleep, crouch, jump, fly, "
                "swim, cheer...) and a cast (Puff the pet, The Sorceress and "
                "Chef Wardo, who shouts GOT EMMM! and licks his spoon after "
                "every right answer) with spoken lines, change a face (happy, "
                "sad, angry, surprised, scared, silly, thinking, wink, shrug) "
                "and hold an item (flower, balloon, book, gift, cake, apple, "
                "heart, star, crown, wand, lantern, key, umbrella, ice cream, "
                "mug, map, coin, ball, party hat, kite, drum, guitar, pencil, "
                "sandwich, cookie, pizza, banana, bone, rocket, telescope, "
                "shield, sword, bell, shell, bowl, wooden spoon, egg, "
                "measuring cup, pan, pot, tray, plate), stir a bowl with a "
                "wooden spoon (stir), "
                "crack an egg into a bowl (add_egg) or pour a measuring "
                "cup into a bowl (pour), work the kitchen in the kitchen "
                "scene (sink water on/off and washes the sink props, stove "
                "burners on/off, oven door open/closed, bake what is in "
                "the oven, and put a pan, pot or tray on the stove, sink "
                "or oven), make a new prop picture "
                "with make_prop, or make a new character picture with "
                "make_character and use it on stage with cast, expression, "
                "prop and script, or delete one with delete_character. "
                "A table can hold "
                "props, and flash cards teach addition, subtraction, times, sharing, "
                "letters, colours and shapes with a spoken answer. He can "
                "also write on a chalkboard, ask a question in the show and "
                "answer it, and make the stage fill the screen. The props "
                "include cookie dough and an oven mitt, and Adam works the "
                "oven, stove and sink with `use` and `on` (open, close, "
                "put_in, take_out, bake, wash, light), so he can open the "
                "oven door, put the cookies in, bake and take them out. "
                "More moves: reach, blow, taste, wipe. The props "
                "include a bicycle (ride), a jump rope (skip), a soccer "
                "ball (kick) and a basket, and the field scene has flowers "
                "Adam can pick. A step "
                "can move an actor to seven stage spots or an exact "
                "position (`to`, `x`, `from`), turn a side character "
                "(`face`), set the pace (`speed`), pick up an item "
                "(`pick`) and use it (`use`: show, wave, eat, drink, "
                "throw, open, read, wear, play, ring, light). He can step "
                "out of a cartoon so only the other characters act (a show "
                "with no step for Adam, or `adam`: false on cast, cartoon or "
                "scene). Cosmetic: no approval.")

    def get_commands(self):
        return ["cartoon", "scene", "move", "cast", "script", "board",
                "table", "kitchen", "flash", "wide", "dismiss",
                "expression", "prop", "make_prop", "make_character",
                "delete_character", "clear"]

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------
    def execute(self, command, args):
        args = args or {}
        head = getattr(self.app, "head", None) if self.app else None
        if head is None:
            return {"ok": False,
                    "error": "CartoonPlugin is not bound to the app yet"}

        set_scene = getattr(head, "set_scene", None)
        set_motion = getattr(head, "set_motion", None)
        if not callable(set_scene) or not callable(set_motion):
            return {
                "ok": False,
                "error": ("This display has no cartoon stage. The moving "
                          "backgrounds and body motion work on the web "
                          "portrait page."),
                "scenes": sorted(SCENES),
                "moves": sorted(MOVES),
            }

        cmd = str(command or "").strip().lower()
        cmd = COMMAND_ALIASES.get(cmd, cmd)
        if not cmd:
            return {"ok": False, "error": "missing command",
                    "available": self.get_commands()}

        clear_scene = getattr(head, "clear_scene", None)
        clear_motion = getattr(head, "clear_motion", None)

        if cmd == "clear":
            if callable(clear_scene):
                clear_scene()
            if callable(clear_motion):
                clear_motion()
            clear_cast = getattr(head, "clear_cast", None)
            if callable(clear_cast):
                clear_cast()
            clear_board = getattr(head, "clear_board", None)
            if callable(clear_board):
                clear_board()
            clear_feel = getattr(head, "clear_expressions", None)
            if callable(clear_feel):
                clear_feel()
            clear_items = getattr(head, "clear_items", None)
            if callable(clear_items):
                clear_items()
            clear_table = getattr(head, "clear_table", None)
            if callable(clear_table):
                clear_table()
            clear_kitchen = getattr(head, "clear_kitchen", None)
            if callable(clear_kitchen):
                clear_kitchen()
            set_adam = getattr(head, "set_adam", None)
            if callable(set_adam):
                set_adam(True)
            set_wide = getattr(head, "set_wide", None)
            if callable(set_wide):
                set_wide(False)
            return {"ok": True, "cleared": True,
                    "stage": ("normal background, body at rest, cast and "
                              "props gone, faces at rest, board and wide "
                              "screen away")}

        # -- the chalkboard ---------------------------------------------
        if cmd == "board":
            set_board = getattr(head, "set_board", None)
            clear_board = getattr(head, "clear_board", None)
            if not callable(set_board):
                return {"ok": False,
                        "error": "this display has no chalkboard"}
            if _flag(args.get("clear"), False):
                if callable(clear_board):
                    clear_board()
                return {"ok": True, "board": None, "cleared": True}
            raw_lines = None
            for name in ("lines", "line", "text", "write", "add"):
                value = args.get(name)
                if isinstance(value, bool) or value in (None, ""):
                    continue
                raw_lines = value
                break
            board_lines = _board_lines(raw_lines)
            add = bool(board_lines) and _flag(args.get("add"), False)
            title = args.get("title") or args.get("heading") or None
            show = _flag(args.get("show"), True)
            if _flag(args.get("hide"), False):
                show = False
            board = set_board(title=title, lines=board_lines, add=add,
                              show=show)
            return {"ok": True, "board": board, "visible": bool(
                (board or {}).get("visible"))}

        # -- the wide cartoon stage -------------------------------------
        if cmd == "wide":
            set_wide = getattr(head, "set_wide", None)
            if not callable(set_wide):
                return {"ok": False,
                        "error": "this display has no wide cartoon mode"}
            on = _flag(args.get("on", args.get("wide", args.get("mode"))),
                       True)
            state = set_wide(on)
            return {"ok": True, "wide": bool(state),
                    "note": ("the stage fills the screen" if state else
                             "the chat panel is back")}

        # -- the side characters ----------------------------------------
        if cmd == "cast":
            set_cast = getattr(head, "set_cast", None)
            leave = getattr(head, "dismiss", None)
            if not callable(set_cast):
                return {"ok": False,
                        "error": "this display has no cartoon cast"}
            raw = (args.get("cast") or args.get("characters")
                   or args.get("character") or args.get("who")
                   or args.get("name"))
            words = _key(raw if isinstance(raw, str) else " ".join(
                str(item) for item in (raw or [])))
            if args.get("off") is True or args.get("on") is False \
                    or words in ("none", "off", "nobody", "empty", "clear"):
                left = [n for n in (leave(None) or [])] \
                    if callable(leave) else []
                return {"ok": True, "cast": left}
            names = list(CHARACTERS) if words in (
                "all", "everyone", "everybody", "whole_cast") \
                else _cast_list(raw, self.custom_chars)
            if not names:
                return {"ok": False,
                        "error": ("cast needs a character: pet, sorceress, "
                                  "chef, a made character or all"),
                        "characters": (sorted(CHARACTERS)
                                       + sorted(self.custom_chars))}
            place = args.get("place") or args.get("to") or args.get("at")
            if place not in (None, ""):
                where = _place(place)
                if where is None:
                    return {"ok": False,
                            "error": "place must be left, center or right"}
                place = where
            # Leave the leash alone unless the call names it, so a later
            # cast of the sorceress does not put Puff back on the lead.
            leash = _flag(args["leash"], None) if "leash" in args else None
            replace = _flag(args.get("replace"), False)
            on = set_cast(names, place, leash, replace=replace)
            wanted_adam = _adam_wanted(args)
            set_adam = getattr(head, "set_adam", None)
            if wanted_adam is not None and callable(set_adam):
                set_adam(wanted_adam)
            stage = {}
            snapshot = getattr(head, "snapshot", None)
            if callable(snapshot):
                try:
                    stage = snapshot()
                except Exception:
                    stage = {}
            return {"ok": True, "cast": on,
                    "characters": (sorted(CHARACTERS)
                                   + sorted(self.custom_chars)),
                    "custom_characters": sorted(self.custom_chars),
                    "leash": stage.get("leash", True)}

        if cmd == "dismiss":
            leave = getattr(head, "dismiss", None)
            if not callable(leave):
                return {"ok": False,
                        "error": "this display has no cartoon cast"}
            raw = (args.get("character") or args.get("who")
                   or args.get("name"))
            who = _actor(raw or "", self.custom_chars)
            if raw not in (None, "") and not who:
                return {"ok": False,
                        "error": ("dismiss needs pet, sorceress, chef, a "
                                  "made character or all"),
                        "characters": (sorted(CHARACTERS)
                                       + sorted(self.custom_chars))}
            left = leave(who or None)
            if who is None:
                set_adam = getattr(head, "set_adam", None)
                if callable(set_adam):
                    set_adam(True)
            return {"ok": True, "cast": left}

        # -- a face for one actor ---------------------------------------
        if cmd == "expression":
            set_feel = getattr(head, "set_expression", None)
            if not callable(set_feel):
                return {"ok": False,
                        "error": "this display has no cartoon faces"}
            raw_who = (args.get("who") or args.get("character")
                       or args.get("actor") or "adam")
            who = _actor(raw_who, self.custom_chars)
            if not who:
                return {"ok": False,
                        "error": ("who must be adam, pet, sorceress, chef "
                                  "or a made character"),
                        "characters": (["adam"] + sorted(CHARACTERS)
                                       + sorted(self.custom_chars))}
            raw_feel = (args.get("feel") or args.get("expression")
                        or args.get("face") or args.get("mood"))
            feel = _FACE_WORDS.get(_key(raw_feel), _key(raw_feel))
            if feel in ("", "none", "clear", "off", "rest") \
                    or _flag(args.get("off"), False):
                clear = getattr(head, "clear_expression", None)
                if callable(clear):
                    clear(who)
                return {"ok": True, "who": who, "feel": None}
            if feel not in EXPRESSIONS:
                return {"ok": False, "error": f"no expression '{feel}'",
                        "expressions": sorted(EXPRESSIONS)}
            set_feel(who, feel, args.get("duration") or args.get("seconds"))
            return {"ok": True, "who": who, "feel": feel,
                    "expressions": sorted(EXPRESSIONS)}

        # -- a new prop picture made for the stage ----------------------
        if cmd == "make_prop":
            raw_name = (args.get("name") or args.get("prop")
                        or args.get("item") or "")
            raw_prompt = (args.get("prompt") or args.get("description")
                          or args.get("text") or args.get("about") or "")
            prompt = " ".join(str(raw_prompt).split())[:500]
            name = _prop_name(raw_name)
            if not name and prompt:
                name = _prop_name(prompt)[:24].strip("_")
            if not name:
                return {"ok": False,
                        "error": ("make_prop needs a name and a prompt, "
                                  "such as {\"name\": \"toy_robot\", "
                                  "\"prompt\": \"a red toy robot\"}")}
            if name in ITEMS:
                return {"ok": False,
                        "error": (f"'{name}' is already a built-in prop; "
                                  "pick a new name"),
                        "items": sorted(ITEMS)}
            if not prompt:
                existing = self.custom_props.get(name)
                if existing:
                    self._register_props_on_head(head)
                    return {"ok": True, "prop": name, "existing": True,
                            "url": self.prop_url(name),
                            "prompt": existing.get("prompt", ""),
                            "note": (f"'{name}' is ready to use as an item")}
                return {"ok": False,
                        "error": (f"make_prop needs a prompt that "
                                  f"describes what '{name}' looks like")}
            image_plugin = self._image_plugin()
            if image_plugin is None:
                return {"ok": False,
                        "error": ("image generation is not available: "
                                  "ImageGenerationPlugin is not loaded "
                                  "or is disabled")}
            style = " ".join(str(args.get("style") or "").split())[:80]
            look = f"{prompt}, {style}" if style else prompt
            image_prompt = (PROP_PROMPT_LEAD + look + ", "
                            + PROP_PROMPT_SUFFIX)
            gen_args = {"prompt": image_prompt, "width": 512,
                        "height": 512,
                        "negative_prompt": PROP_NEGATIVE_PROMPT}
            try:
                result = image_plugin.execute("generate", gen_args)
            except Exception as exc:
                result = {"ok": False, "error": str(exc)}
            if not (isinstance(result, dict) and result.get("ok")):
                try:
                    local = image_plugin.execute("local_generate", gen_args)
                except Exception as exc:
                    local = {"ok": False, "error": str(exc)}
                if isinstance(local, dict) and local.get("ok"):
                    result = local
            if not (isinstance(result, dict) and result.get("ok")):
                error = str((result or {}).get("error")
                            or "image generation failed")
                return {"ok": False,
                        "error": f"could not make the prop: {error}"}
            src = str(result.get("image_path") or result.get("path") or "")
            if src and not os.path.isabs(src):
                src = os.path.join(BASE_DIR, src)
            if not src or not os.path.isfile(src):
                return {"ok": False,
                        "error": "the image plugin returned no picture file"}
            try:
                os.makedirs(self.prop_dir, exist_ok=True)
                file_name = _store_prop_picture(src, self.prop_dir, name)
                if not file_name:
                    ext = os.path.splitext(src)[1].lower() or ".jpg"
                    file_name = f"{name}{ext}"
                    shutil.copyfile(src,
                                    os.path.join(self.prop_dir, file_name))
            except Exception as exc:
                return {"ok": False,
                        "error": f"could not save the prop picture: {exc}"}
            self.custom_props[name] = {
                "name": name,
                "file": file_name,
                "prompt": prompt,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            self._save_props()
            self._register_props_on_head(head)
            print(f"[CartoonPlugin] New prop: {name} -> {file_name}",
                  flush=True)
            return {"ok": True, "prop": name, "url": self.prop_url(name),
                    "prompt": prompt,
                    "provider": result.get("provider") or "",
                    "note": (f"the new prop '{name}' is ready: use it as "
                             f"`item`: \"{name}\" in prop or a script "
                             "step")}

        # -- a new character picture made for the stage ----------------
        if cmd == "make_character":
            raw_name = (args.get("name") or args.get("character")
                        or args.get("who") or "")
            raw_prompt = (args.get("prompt") or args.get("description")
                          or args.get("text") or args.get("about") or "")
            prompt = " ".join(str(raw_prompt).split())[:500]
            name = _prop_name(raw_name)
            if not name and prompt:
                name = _prop_name(prompt)[:24].strip("_")
            if not name:
                return {"ok": False,
                        "error": ("make_character needs a name and a "
                                  "prompt, such as {\"name\": \"robin\", "
                                  "\"prompt\": \"a cheerful girl explorer\"}")}
            if _actor(name) or name in ("stage", "table", "all", "everyone",
                                        "everybody", "nobody", "clear", "none",
                                        "off", "remove", "empty"):
                return {"ok": False,
                        "error": (f"'{name}' is a built-in character name; "
                                  "pick a new name"),
                        "characters": sorted(CHARACTERS)}
            if not prompt:
                existing = self.custom_chars.get(name)
                if existing:
                    self._register_chars_on_head(head)
                    return {"ok": True, "character": name, "existing": True,
                            "url": self.character_url(name),
                            "prompt": existing.get("prompt", ""),
                            "note": (f"'{name}' is ready: use it as `who` "
                                     "in cast, expression, prop or script")}
                return {"ok": False,
                        "error": (f"make_character needs a prompt that "
                                  f"describes what '{name}' looks like")}
            image_plugin = self._image_plugin()
            if image_plugin is None:
                return {"ok": False,
                        "error": ("image generation is not available: "
                                  "ImageGenerationPlugin is not loaded "
                                  "or is disabled")}
            style = " ".join(str(args.get("style") or "").split())[:80]
            look = f"{prompt}, {style}" if style else prompt
            image_prompt = (CHAR_PROMPT_LEAD + look + ", "
                            + CHAR_PROMPT_SUFFIX)
            gen_args = {"prompt": image_prompt, "width": 512,
                        "height": 512,
                        "negative_prompt": CHAR_NEGATIVE_PROMPT}
            try:
                result = image_plugin.execute("generate", gen_args)
            except Exception as exc:
                result = {"ok": False, "error": str(exc)}
            if not (isinstance(result, dict) and result.get("ok")):
                try:
                    local = image_plugin.execute("local_generate", gen_args)
                except Exception as exc:
                    local = {"ok": False, "error": str(exc)}
                if isinstance(local, dict) and local.get("ok"):
                    result = local
            if not (isinstance(result, dict) and result.get("ok")):
                error = str((result or {}).get("error")
                            or "image generation failed")
                return {"ok": False,
                        "error": f"could not make the character: {error}"}
            src = str(result.get("image_path") or result.get("path") or "")
            if src and not os.path.isabs(src):
                src = os.path.join(BASE_DIR, src)
            if not src or not os.path.isfile(src):
                return {"ok": False,
                        "error": "the image plugin returned no picture file"}
            try:
                os.makedirs(self.char_dir, exist_ok=True)
                file_name = _store_prop_picture(src, self.char_dir, name,
                                                ground_shadow=True)
                if not file_name:
                    ext = os.path.splitext(src)[1].lower() or ".jpg"
                    file_name = f"{name}{ext}"
                    shutil.copyfile(src,
                                    os.path.join(self.char_dir, file_name))
            except Exception as exc:
                return {"ok": False,
                        "error": f"could not save the character picture: {exc}"}
            self.custom_chars[name] = {
                "name": name,
                "file": file_name,
                "prompt": prompt,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            self._save_chars()
            self._register_chars_on_head(head)
            print(f"[CartoonPlugin] New character: {name} -> {file_name}",
                  flush=True)
            place = args.get("place") or args.get("to") or args.get("at")
            where = _place(place) if place not in (None, "") else None
            if place not in (None, "") and where is None:
                return {"ok": False,
                        "error": "place must be left, center or right"}
            cast_names = []
            set_cast = getattr(head, "set_cast", None)
            if callable(set_cast):
                cast_names = set_cast([name], where)
            return {"ok": True, "character": name,
                    "url": self.character_url(name), "prompt": prompt,
                    "provider": result.get("provider") or "",
                    "cast": cast_names,
                    "custom_characters": sorted(self.custom_chars),
                    "note": (f"the new character '{name}' is on stage: "
                             f"use `who`: \"{name}\" in cast, expression, "
                             "prop and script steps")}

        # -- remove a character picture Adam made -----------------------
        if cmd == "delete_character":
            raw_name = (args.get("character") or args.get("name")
                        or args.get("who") or args.get("cast") or "")
            name = _prop_name(raw_name)
            if not name:
                return {"ok": False,
                        "error": ("delete_character needs the name of a "
                                  "character Adam made"),
                        "custom_characters": sorted(self.custom_chars)}
            if _actor(name) or name in ("stage", "table", "all", "everyone",
                                        "everybody", "nobody", "clear", "none",
                                        "off", "remove", "empty"):
                return {"ok": False,
                        "error": (f"'{name}' is a built-in character; "
                                  "only a made character can be deleted"),
                        "characters": sorted(CHARACTERS)}
            info = self.custom_chars.get(name)
            if not info:
                return {"ok": False,
                        "error": f"no made character named '{name}'",
                        "custom_characters": sorted(self.custom_chars)}
            path = self.character_image_path(name)
            del self.custom_chars[name]
            if not self._save_chars():
                self.custom_chars[name] = info
                return {"ok": False,
                        "error": ("could not save the character list; "
                                  f"'{name}' was not deleted")}
            file_removed = False
            if path:
                try:
                    os.remove(path)
                    file_removed = True
                except OSError as exc:
                    print(f"[CartoonPlugin] could not delete character "
                          f"picture {path}: {exc}", flush=True)
            remove = getattr(head, "remove_custom_character", None)
            if callable(remove):
                try:
                    remove(name)
                except Exception:
                    remove = None
            if not callable(remove):
                leave = getattr(head, "dismiss", None)
                if callable(leave):
                    leave(name)
                clear_chars = getattr(head, "clear_custom_chars", None)
                register = getattr(head, "set_custom_character", None)
                if callable(clear_chars) and callable(register):
                    clear_chars()
                    self._register_chars_on_head(head)
            print(f"[CartoonPlugin] Deleted character: {name}", flush=True)
            stage = {}
            snapshot = getattr(head, "snapshot", None)
            if callable(snapshot):
                try:
                    stage = snapshot()
                except Exception:
                    stage = {}
            return {"ok": True, "deleted": name, "character": name,
                    "file_removed": file_removed,
                    "cast": list(stage.get("cast") or []),
                    "custom_characters": sorted(self.custom_chars),
                    "note": (f"the made character '{name}' is deleted: "
                             "it is off stage and its picture is gone")}

        # -- an item in a hand or on the stage --------------------------
        if cmd == "prop":
            set_item = getattr(head, "set_item", None)
            if not callable(set_item):
                return {"ok": False,
                        "error": "this display has no cartoon props"}
            raw_item = (args.get("item") or args.get("prop")
                        or args.get("thing") or args.get("object")
                        or args.get("name"))
            thing = _item_name(raw_item, self.custom_props)
            raw_who = (args.get("who") or args.get("holder")
                       or args.get("actor") or "")
            holder = (_holder(raw_who, self.custom_chars) if raw_who
                      else "stage")
            if not holder:
                return {"ok": False,
                        "error": ("who must be adam, pet, sorceress, "
                                  "chef, a made character, stage, table, "
                                  "sink, stove or oven"),
                        "characters": ["adam"] + sorted(CHARACTERS)
                        + sorted(self.custom_chars)
                        + ["stage", "table", "sink", "stove", "oven"]}
            place = args.get("place") or args.get("to") or args.get("at")
            if place not in (None, ""):
                spot = _spot(place)
                if spot is None or not spot[0]:
                    return {"ok": False,
                            "error": ("place must be a stage spot: "
                                      + ", ".join(STAGE_SPOTS))}
                place = spot[0]
                if holder == "table":
                    # A table stands at the classic three places.
                    place = _place(place) or "center"
            off = (_flag(args.get("off"), False)
                   or _flag(args.get("remove"), False))
            thing = _item_name(raw_item, self.custom_props)
            if not raw_item and not off:
                # Only `who` was given: move the giver's item there. This
                # passes it to another actor or puts it down on the stage
                # or a table. `from` names the giver; Adam is the default.
                raw_from = (args.get("from") or args.get("giver")
                            or args.get("passed_from") or "adam")
                giver = _holder(raw_from, self.custom_chars)
                if not giver:
                    return {"ok": False,
                            "error": ("from must be adam, pet, sorceress, "
                                      "chef, a made character, stage, "
                                      "table, sink, stove or oven"),
                            "characters": ["adam"] + sorted(CHARACTERS)
                            + sorted(self.custom_chars)
                            + ["stage", "table", "sink", "stove", "oven"]}
                held = []
                snapshot = getattr(head, "snapshot", None)
                if callable(snapshot):
                    try:
                        held = list(snapshot().get("items") or [])
                    except Exception:
                        held = []
                if giver == "table":
                    if place:
                        found = [it.get("item") for it in held
                                 if it.get("who") == "table"
                                 and it.get("place") == place]
                    else:
                        found = [it.get("item") for it in held
                                 if it.get("who") == "table"]
                else:
                    found = [it.get("item") for it in held
                             if it.get("who") == giver]
                found = [name for name in found if name]
                if not found:
                    return {"ok": False,
                            "error": f"{giver} holds no item to pass"}
                thing = found[0]
                if holder == "oven":
                    snap_fn = getattr(head, "snapshot", None)
                    kitchen_now = {}
                    if callable(snap_fn):
                        try:
                            kitchen_now = snap_fn().get("kitchen") or {}
                        except Exception:
                            kitchen_now = {}
                    if not kitchen_now.get("oven"):
                        return {"ok": False,
                                "error": ("the oven door is closed: open "
                                          "the oven first with the kitchen "
                                          "tool"),
                                "kitchen": kitchen_now}
                placed = set_item(thing, holder, place or "center",
                                  args.get("duration") or args.get("seconds"))
                return {"ok": True, "item": thing, "who": holder,
                        "from": giver, "passed": True,
                        "place": place or "center", "items": placed,
                        "note": ("the item moves to the new holder; the old "
                                 "holder lets go of it")}
            if thing in ("none", "clear", "off", "remove", "empty") \
                    or off:
                clear = getattr(head, "clear_item", None)
                if callable(clear):
                    clear(None if not raw_who
                          or _flag(args.get("all"), False) else holder)
                return {"ok": True, "item": None, "who": holder}
            if thing not in ITEMS and thing not in self.custom_props:
                return {"ok": False, "error": f"no item '{thing}'",
                        "items": sorted(ITEMS) + sorted(self.custom_props)}
            if holder == "oven":
                snap_fn = getattr(head, "snapshot", None)
                kitchen_now = {}
                if callable(snap_fn):
                    try:
                        kitchen_now = snap_fn().get("kitchen") or {}
                    except Exception:
                        kitchen_now = {}
                if not kitchen_now.get("oven"):
                    return {"ok": False,
                            "error": ("the oven door is closed: open the "
                                      "oven first with the kitchen tool "
                                      "(`{\"oven\": \"open\"}`)"),
                            "kitchen": kitchen_now}
            placed = set_item(thing, holder, place or "center",
                              args.get("duration") or args.get("seconds"))
            return {"ok": True, "item": thing, "who": holder,
                    "place": place or "center", "items": placed,
                    "note": ("an item is one object: if someone else held "
                             "it, it moves from them to this holder")}

        # -- a table for props ------------------------------------------
        if cmd == "table":
            set_table = getattr(head, "set_table", None)
            if not callable(set_table):
                return {"ok": False,
                        "error": "this display has no cartoon table"}
            clear_table = getattr(head, "clear_table", None)
            place = args.get("place") or args.get("to") or args.get("at")
            where = _place(place) if place not in (None, "") else None
            if place not in (None, "") and where is None:
                return {"ok": False,
                        "error": "place must be left, center or right"}
            style = _key(args.get("style") or args.get("table")
                         or args.get("name") or "wood")
            if _flag(args.get("off"), False) or _flag(args.get("clear"), False) \
                    or style in ("none", "off", "clear", "remove"):
                tables = {}
                if callable(clear_table):
                    tables = clear_table(where) or {}
                return {"ok": True, "tables": tables, "cleared": True}
            if style not in TABLE_STYLES:
                return {"ok": False, "error": f"no table style '{style}'",
                        "styles": sorted(TABLE_STYLES)}
            tables = set_table(where or "center", style)
            return {"ok": True, "table": style, "place": where or "center",
                    "tables": tables, "styles": sorted(TABLE_STYLES),
                    "note": ("a prop with who 'table' sits on it")}

        # -- the kitchen stage (sink, stove and oven) --------------------
        if cmd == "kitchen":
            set_kitchen = getattr(head, "set_kitchen", None)
            if not callable(set_kitchen):
                return {"ok": False,
                        "error": "this display has no kitchen"}
            raw_cmd = _key(command)
            opts = {"sink": None, "stove": None, "oven": None}
            sink_raw = None
            for name in ("sink", "faucet", "tap", "water"):
                if args.get(name) not in (None, ""):
                    sink_raw = args.get(name)
                    break
            if sink_raw is not None:
                flag = _kitchen_flag(sink_raw)
                if flag is None:
                    return {"ok": False,
                            "error": "sink must be on or off"}
                opts["sink"] = flag
            stove_raw = None
            for name in ("stove", "hob", "cooktop", "burner", "burners",
                         "range"):
                if args.get(name) not in (None, ""):
                    stove_raw = args.get(name)
                    break
            if stove_raw is not None:
                flag = _kitchen_flag(stove_raw)
                if flag is None:
                    return {"ok": False,
                            "error": "stove must be on or off"}
                opts["stove"] = flag
            oven_raw = args.get("oven")
            if oven_raw in (None, ""):
                oven_raw = args.get("door")
            if oven_raw not in (None, ""):
                flag = _kitchen_flag(oven_raw)
                if flag is None:
                    return {"ok": False,
                            "error": "oven must be open or closed"}
                opts["oven"] = flag
            bake_raw = (args.get("bake") if "bake" in args
                        else args.get("baking"))
            bake_seconds = None
            if bake_raw not in (None, ""):
                if isinstance(bake_raw, bool):
                    bake_seconds = (DEFAULT_BAKE_SECONDS if bake_raw
                                    else 0.0)
                elif isinstance(bake_raw, (int, float)):
                    bake_seconds = float(bake_raw)
                else:
                    keyed = _key(bake_raw)
                    if keyed in ("off", "false", "no", "0", "stop", "none"):
                        bake_seconds = 0.0
                    elif keyed in ("on", "true", "yes", "1", "start",
                                   "bake"):
                        bake_seconds = DEFAULT_BAKE_SECONDS
                    else:
                        try:
                            bake_seconds = float(bake_raw)
                        except (TypeError, ValueError):
                            return {"ok": False,
                                    "error": ("bake must be true, false "
                                              "or a number of seconds")}
            # A bare command such as {"command": "oven",
            # "args": {"open": true}} picks its part from the command.
            if raw_cmd in ("sink", "faucet", "tap", "stove", "hob",
                           "burner", "oven", "bake", "baking"):
                if raw_cmd in ("sink", "faucet", "tap"):
                    target = "sink"
                elif raw_cmd in ("stove", "hob", "burner"):
                    target = "stove"
                elif raw_cmd == "oven":
                    target = "oven"
                else:
                    target = "bake"
                generic = None
                for name in ("on", "off", "open", "close", "state",
                             "value"):
                    if args.get(name) not in (None, ""):
                        generic = (name, args.get(name))
                        break
                if target == "bake":
                    if bake_seconds is None:
                        seconds_in = args.get("seconds", args.get("duration"))
                        if generic and _kitchen_flag(generic[1]) is False:
                            bake_seconds = 0.0
                        elif seconds_in not in (None, ""):
                            try:
                                bake_seconds = float(seconds_in)
                            except (TypeError, ValueError):
                                return {"ok": False,
                                        "error": ("bake seconds must be a "
                                                  "number")}
                        else:
                            bake_seconds = DEFAULT_BAKE_SECONDS
                elif opts[target] is None and generic:
                    flag = _kitchen_flag(generic[1])
                    if flag is None:
                        return {"ok": False,
                                "error": (f"{target} must be on/off or "
                                          "open/closed")}
                    opts[target] = flag
            snapshot = getattr(head, "snapshot", None)
            current = {}
            items_now = []
            if callable(snapshot):
                try:
                    snap = snapshot() or {}
                    current = snap.get("kitchen") or {}
                    items_now = snap.get("items") or []
                except Exception:
                    current = {}
                    items_now = []
            if all(value is None for value in opts.values()) \
                    and bake_seconds is None:
                return {"ok": True, "kitchen": current,
                        "note": ("say which part to use: sink, stove, oven "
                                 "or bake")}
            if bake_seconds is not None and bake_seconds > 0:
                oven_items = [it for it in items_now
                              if str(it.get("who")) == "oven"]
                if not oven_items:
                    return {"ok": False,
                            "error": ("the oven is empty: open the oven and "
                                      "put something in it with prop and "
                                      "who: \"oven\" before you bake"),
                            "kitchen": current}
                opts["bake"] = min(60.0, max(1.0, bake_seconds))
            elif bake_seconds is not None:
                opts["bake"] = False
            state = set_kitchen(sink=opts["sink"], stove=opts["stove"],
                                oven=opts["oven"], bake=opts.get("bake"))
            scene_now = ""
            if callable(snapshot):
                try:
                    scene_now = str(snapshot().get("scene") or "")
                except Exception:
                    scene_now = ""
            result = {"ok": True, "kitchen": state,
                      "sink": state.get("sink"),
                      "stove": state.get("stove"),
                      "oven": state.get("oven"),
                      "baking": state.get("baking")}
            if bake_seconds is not None and bake_seconds > 0:
                result["bake_seconds"] = opts["bake"]
                result["note"] = ("the oven door is closed and baking has "
                                  "started; when it ends the food is baked")
            else:
                result["note"] = ("the kitchen changes show in the "
                                  "`kitchen` scene"
                                  if scene_now != "kitchen" else
                                  "the kitchen changed")
            return result

        # -- flash cards -------------------------------------------------
        if cmd == "flash":
            play = getattr(head, "play_script", None)
            if not callable(play):
                return {"ok": False,
                        "error": "this display cannot show flash cards"}
            raw_set = (args.get("set") or args.get("deck")
                       or args.get("cards") or args.get("kind")
                       or args.get("topic") or "add")
            kind = _key(raw_set)
            kind = FLASH_WORDS.get(kind, kind)
            if kind not in FLASH_SETS:
                return {"ok": False, "error": f"no flash card set '{kind}'",
                        "sets": sorted(FLASH_SETS)}
            cards = _flash_cards(kind, args.get("count") or args.get("cards"),
                                 args.get("biggest") or args.get("max"))
            quiz = _flag(args.get("quiz", args.get("ask")), True)
            wait = _number_of(args.get("wait") or args.get("seconds"), 12.0)
            wait = min(120.0, max(3.0, wait))
            scene = _key(args.get("scene") or "classroom")
            scene = SCENE_WORDS.get(scene, scene)
            if scene not in SCENES:
                scene = "classroom"
            who = _actor(args.get("who") or "adam") or "adam"
            steps, error = _steps(_flash_steps(cards, quiz, wait, scene, who),
                                  self.custom_props, self.custom_chars)
            if error:
                return {"ok": False, "error": error}
            if not play(steps):
                return {"ok": False, "error": "the display refused the cards"}
            mark = getattr(self.app, "mark_cartoon_performance", None)
            if callable(mark):
                mark()
            return {"ok": True, "set": kind, "cards": cards,
                    "steps": len(steps), "quiz": quiz, "silent": True,
                    "sets": sorted(FLASH_SETS),
                    "voices": {"adam": "his own voice"},
                    "note": ("the cards play now; each one waits for the "
                             "person's answer" if quiz else
                             "the cards play now and say each answer")}

        if cmd == "script":
            play = getattr(head, "play_script", None)
            if not callable(play):
                return {"ok": False,
                        "error": "this display cannot play a cartoon script"}
            raw = (args.get("steps") or args.get("script")
                   or args.get("lines") or args.get("sequence"))
            steps, error = _steps(raw, self.custom_props, self.custom_chars)
            if error:
                return {"ok": False, "error": error,
                        "characters": (sorted(CHARACTERS)
                                       + sorted(self.custom_chars)),
                        "actions": sorted(ACTIONS),
                        "places": list(PLACES),
                        "max_seconds": SCRIPT_MAX_SECONDS,
                        "max_steps": SCRIPT_MAX_STEPS}
            wanted_adam = _adam_wanted(args)
            if wanted_adam is False:
                adam_steps = [index for index, step in enumerate(steps, 1)
                              if step.get("who") == "adam"]
                if adam_steps:
                    return {"ok": False,
                            "error": ("Adam is hidden in this show "
                                      "(`adam`: false), so no step can be "
                                      "his; give every step to another "
                                      "character, such as pet, sorceress or "
                                      "chef"),
                            "steps": adam_steps}
            if not play(steps):
                return {"ok": False, "error": "the display refused the script"}
            # A show with no step for Adam leaves him out; an explicit
            # `adam` arg sets the stage the caller asked for.
            set_adam = getattr(head, "set_adam", None)
            if wanted_adam is not None and callable(set_adam):
                set_adam(wanted_adam)
            # The performance is the answer. The web page drops the
            # separate chat explanation and its voice for this turn.
            mark = getattr(self.app, "mark_cartoon_performance", None)
            if callable(mark):
                mark()
            current = []
            snapshot = getattr(head, "snapshot", None)
            if callable(snapshot):
                try:
                    current = list(snapshot().get("cast") or [])
                except Exception:
                    current = []
            total = sum(_second_count(step) for step in steps)
            adam_on = True
            snapshot = getattr(head, "snapshot", None)
            if callable(snapshot):
                try:
                    adam_on = snapshot().get("adam", True) is not False
                except Exception:
                    adam_on = True
            result = {"ok": True, "steps": len(steps),
                      "seconds": round(total, 1), "script": steps[:40],
                      "cast": current, "adam": adam_on,
                      "actions": sorted(ACTIONS),
                      "places": sorted(STAGE_SPOTS),
                      "uses": sorted(USES),
                      "expressions": sorted(EXPRESSIONS),
                      "items": sorted(ITEMS),
                      "custom_items": sorted(self.custom_props),
                      "custom_characters": sorted(self.custom_chars),
                      "max_seconds": SCRIPT_MAX_SECONDS,
                      "silent": True,
                      "voices": {"adam": "his own voice",
                                 "sorceress": "her voice",
                                 "pet": "a squeak",
                                 "chef": "a child's voice"}}
            if len(steps) > 40:
                result["truncated"] = len(steps) - 40
                result["note"] = ("the full show is playing; only the "
                                  "first 40 steps are shown here")
            return result

        name_in = _key(args.get("name"))
        scene_in = _key(args.get("scene") or args.get("background")
                        or args.get("bg"))
        scene_in = SCENE_WORDS.get(scene_in, scene_in)
        move_in = _key(args.get("move") or args.get("motion")
                       or args.get("action") or args.get("animate"))
        if name_in:
            if cmd == "scene" and not scene_in:
                scene_in = name_in
            elif cmd == "move" and not move_in:
                move_in = name_in
        speed = _number(args, "speed", "rate")
        duration = _number(args, "duration", "seconds")
        frames = _number(args, "frames", "steps")

        if cmd in ("scene", "move") and not (scene_in or move_in):
            # A bare call names the thing itself: {"command": "walk"}
            # arrives as command "move" only when the model used the tool
            # name, so nothing to set here.
            return {"ok": False,
                    "error": f"{cmd} needs a name",
                    "scenes": sorted(SCENES), "moves": sorted(MOVES)}

        # Which parts this call changes. `cartoon` can set one or both.
        scene_arg = scene_in if cmd in ("scene", "cartoon") else ""
        move_arg = move_in if cmd in ("move", "cartoon") else ""

        if cmd not in ("cartoon", "scene", "move", "cast", "script",
                       "dismiss"):
            # The model may pass a scene name as the command itself:
            # {"tool": "CartoonPlugin", "command": "city"}
            direct = _key(cmd)
            if direct in SCENES:
                scene_arg = direct
            elif direct in SCENE_WORDS:
                scene_arg = SCENE_WORDS[direct]
            elif direct in MOVES:
                move_arg = direct
            else:
                return {"ok": False,
                        "error": f"no cartoon command or name '{command}'",
                        "available": self.get_commands(),
                        "scenes": sorted(SCENES), "moves": sorted(MOVES)}

        if scene_arg and scene_arg not in SCENES and scene_arg not in _CLEAR_WORDS:
            return {"ok": False, "error": f"no cartoon scene '{scene_arg}'",
                    "scenes": sorted(SCENES)}
        if move_arg and move_arg not in MOVES and move_arg not in _CLEAR_WORDS:
            return {"ok": False, "error": f"no body motion '{move_arg}'",
                    "moves": sorted(MOVES)}

        result = {"ok": True}
        scene_speed = speed if cmd in ("scene", "cartoon") else None
        move_speed = speed if cmd in ("move", "cartoon") else None

        if scene_arg:
            if scene_arg in _CLEAR_WORDS:
                if callable(clear_scene):
                    clear_scene()
                result["scene"] = None
            else:
                set_scene(scene_arg, scene_speed, duration)
                result["scene"] = scene_arg
        if move_arg:
            if move_arg in _CLEAR_WORDS:
                if callable(clear_motion):
                    clear_motion()
                result["move"] = None
            else:
                set_motion(move_arg, move_speed, frames, duration)
                result["move"] = move_arg

        if not scene_arg and not move_arg:
            # `cartoon` with no args just reports the stage.
            result["note"] = "nothing changed; give a scene or a move"

        wanted_adam = _adam_wanted(args)
        set_adam = getattr(head, "set_adam", None)
        if wanted_adam is not None and callable(set_adam):
            result["adam"] = bool(set_adam(wanted_adam))

        snapshot = getattr(head, "snapshot", None)
        if callable(snapshot):
            try:
                stage = snapshot()
                result["stage"] = {"scene": stage.get("scene"),
                                   "motion": stage.get("motion"),
                                   "speed": stage.get("motion_speed")}
            except Exception:
                pass
        result["scenes"] = sorted(SCENES)
        result["moves"] = sorted(MOVES)
        return result


def get_plugin():
    return CartoonPlugin()
