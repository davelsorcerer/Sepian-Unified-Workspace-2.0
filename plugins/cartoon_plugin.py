#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cartoon_plugin.py - turn Adam's portrait page into a live cartoon.

Cosmetic tools. They change only the picture on the web portrait page;
the Tk desktop head has no stage and says so.

  * `cartoon` sets a moving background and a body motion in one call.
  * `scene` draws a moving background behind his body.
  * `move` loops a body motion on top of whatever pose is showing.
  * `cast` puts a side character on stage: Puff the purple balloon
    animal, The Sorceress, or Chef Wardo. None is there until this is
    called.
  * `expression` gives one actor a face: happy, sad, angry, surprised,
    scared, silly, thinking, wink or shrug.
  * `prop` gives one actor an item to hold, or puts it on the stage:
    flower, balloon, book, gift, cake, apple, heart, star, crown, wand,
    lantern, key, umbrella, ice cream, hot drink, map or coin.
  * `table` brings out a table: a plain wooden table, a school desk or
    a picnic table. A prop with `who`: "table" sits on it, so a show can
    lay out a meal, a shop or a lesson.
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
    and an item (`item`, `item_who`). A show can run for 15 minutes. A
    step can ask a question (`ask` + `answer`): the show waits for the
    person's answer, then Adam says `correct` or `wrong`.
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

    {"tool": "CartoonPlugin", "command": "flash",
     "args": {"set": "add", "count": 5, "quiz": true}}

    {"tool": "CartoonPlugin", "command": "wide",
     "args": {"on": true}}

`cartoon` sets both parts in one round. `scene` alone keeps the motion
that is already running, and `move` alone keeps the background.

Args:
  scene    one of SCENES
  move     one of MOVES
  cast     one of CHARACTERS, or "all"
  leash    keep the pet at Adam's side (true by default)
  replace  with cast, clear the other characters first
  steps    a list of {who, do, say, to, seconds, scene} objects; the
           optional scene changes the background for that step.
           `feel` sets that actor's face; `item` puts an item in that
           actor's hands, and `item_who` (adam, pet, sorceress, chef or
           stage) says who holds it. `ask` adds a question and
           `answer` the expected answer; `correct` and `wrong` are
           what Adam says back
  who      with expression or prop, the actor: adam, pet, sorceress or
           chef (prop also takes stage and table)
  feel     with expression, one of EXPRESSIONS; a step uses the same
           name under `feel`
  item     with prop, one of ITEMS; `off` true takes it away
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

import random
import re

from sepian_plugin import SepianPlugin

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
    "kitchen": "a warm kitchen with tiles, shelves and a window",
    "garden": "a sunny garden with flowers, a fence and a tree",
    "market": "a market street with stalls and striped awnings",
    "cave": "a dark cave with dripping water and glowing crystals",
    "ship": "a ship deck with a mast, a sail and the open sea",
    "plain": "no background: his normal dark room",
}

# Body motions the page can loop. `idle` is breathing; the rest are the
# cartoon moves. They are transform cycles, so every pose and mood works.
MOVES = {
    "idle": "gentle breathing and a small sway",
    "walk": "a bouncy walk in place",
    "run": "a fast run in place, leaning forward",
    "hop": "small happy hops",
    "dance": "a side-to-side dance",
    "float": "a slow float up and down",
    "shake": "a quick nervous tremble",
    "strut": "a wide, confident strut",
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
}

# What an actor can do in a script step.
ACTIONS = {
    "idle": "stand still",
    "walk": "walk to a place",
    "run": "run to a place",
    "float": "float in the air",
    "hop": "hop",
    "wave": "wave",
    "dance": "dance",
    "sit": "sit down",
    "cast": "cast a spell (the Sorceress raises her staff)",
    "bow": "bow",
    "bark": "jump and squeak (the pet)",
    "spin": "spin round",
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

# A show is made of steps. Each step holds a scene for up to a minute;
# the whole show lasts at most 15 minutes. The page tracks the same
# table and the same line-length rule, so a step ends when the words do.
SCRIPT_MAX_STEPS = 240
SCRIPT_MAX_SECONDS = 900.0
STEP_MAX_SECONDS = 60.0
SCRIPT_SECONDS = {
    "idle": 1.5, "walk": 1.9, "run": 1.3, "float": 5.0, "hop": 1.3,
    "wave": 1.6, "dance": 2.4, "sit": 2.6, "cast": 2.4, "bow": 1.6,
    "bark": 1.3, "spin": 1.7,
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
PET_ACTIONS = ("bark", "dance", "hop", "idle", "run", "sit", "spin",
               "walk", "wave")
SORCERESS_ACTIONS = ("bow", "cast", "dance", "hop", "idle", "run",
                     "sit", "spin", "walk", "wave")
CHEF_ACTIONS = ("bow", "dance", "hop", "idle", "run", "sit", "spin",
                "walk", "wave")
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
    "table": "table", "desk": "table", "bench": "table",
    "put_table": "table", "set_table": "table",
    "flash": "flash", "flashcards": "flash", "flash_cards": "flash",
    "flashcard": "flash", "cards": "flash", "card": "flash",
    "deck": "flash", "quiz_cards": "flash",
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
}

_ACTION_WORDS = {
    "say": "idle", "talk": "idle", "stand": "idle", "wait": "idle",
    "walk": "walk", "move": "walk", "move_to": "walk", "go": "walk",
    "run": "run", "jump": "hop", "hop": "hop", "wave": "wave",
    "dance": "dance", "sit": "sit", "spell": "cast",
    "cast_spell": "cast", "magic": "cast", "bow": "bow",
    "bark": "bark", "squeak": "bark", "spin": "spin", "turn": "spin",
}


def _actor(raw):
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
    return ""


def _cast_list(raw):
    if isinstance(raw, (list, tuple)):
        items = [str(item) for item in raw]
    else:
        items = str(raw or "").replace(",", " ").replace(";", " ").split()
    out = []
    for item in items:
        who = _actor(item)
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


def _steps(raw):
    """Validate a script: a list of {who, do, say, to, seconds, scene}."""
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
        who = _actor(item.get("who") or item.get("character") or "adam")
        if not who:
            return None, (f"step {index}: who must be adam, pet, "
                          "sorceress or chef")
        action = _key(item.get("do") or item.get("action")
                      or item.get("move") or "idle")
        action = _ACTION_WORDS.get(action, action)
        if action not in ACTIONS:
            first = action.split("_")[0]
            action = _ACTION_WORDS.get(first, first)
        if action not in ACTOR_ACTIONS[who]:
            return None, (f"step {index}: {who} cannot do '{action}'; "
                          f"{who} can do "
                          + ", ".join(ACTOR_ACTIONS[who]))
        say = str(item.get("say") or item.get("line")
                  or item.get("text") or "").strip()
        if len(say) > 160:
            say = say[:157] + "..."
        step = {"who": who, "do": action}
        if say:
            step["say"] = say
        raw_feel = (item.get("feel") or item.get("expression")
                    or item.get("mood") or item.get("face"))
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
            thing = _ITEM_WORDS.get(_key(raw_item), _key(raw_item))
            if thing in ("none", "clear", "off", "remove", "empty"):
                step["item"] = ""
            elif thing not in ITEMS:
                return None, (f"step {index}: no item '{thing}'; "
                              + ", ".join(sorted(ITEMS)))
            else:
                raw_holder = (item.get("item_who") or item.get("holder")
                              or item.get("give"))
                if _key(raw_holder) in ("table", "desk", "bench"):
                    holder = "table"
                elif _key(raw_holder) in ("stage", "floor", "ground"):
                    holder = "stage"
                elif raw_holder not in (None, ""):
                    holder = _actor(raw_holder)
                else:
                    holder = who
                if not holder:
                    return None, (f"step {index}: item_who must be adam, "
                                  "pet, sorceress, chef or stage")
                step["item"] = thing
                step["item_who"] = holder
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
        place = item.get("to") or item.get("place") or item.get("at")
        if place not in (None, ""):
            where = _place(place)
            if where is None:
                return None, (f"step {index}: to must be left, center or right")
            step["to"] = where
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

_CLEAR_WORDS = {"clear", "stop", "reset", "off", "normal", "none", "plain"}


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


class CartoonPlugin(SepianPlugin):
    """Moving backgrounds and looping body motions for the portrait page."""

    def __init__(self):
        super().__init__()
        self.app = None

    def set_app(self, app):
        self.app = app

    def get_description(self):
        return ("Puts Adam in a live cartoon on the portrait page: a moving "
                "background (classroom, castle, kitchen, garden, city, "
                "space, storm, stage...), a looping body motion (walk, hop, "
                "dance...) and a cast (Puff the pet, The Sorceress and "
                "Chef Wardo, who shouts GOT EMMM! and licks his spoon after "
                "every right answer) with spoken lines, change a face (happy, "
                "sad, "
                "angry, surprised, scared, silly, thinking, wink, shrug) "
                "and hold an item (flower, balloon, book, gift, cake, apple, "
                "heart, star, crown, wand, lantern, key, umbrella, ice cream, "
                "mug, map, coin). A table can hold props, and flash cards "
                "teach addition, subtraction, times, sharing, letters, "
                "colours and shapes with a spoken answer. He can also write "
                "on a "
                "chalkboard, ask a question in the show and answer it, and "
                "make the stage fill the screen. Cosmetic: no approval.")

    def get_commands(self):
        return ["cartoon", "scene", "move", "cast", "script", "board",
                "table", "flash", "wide", "dismiss", "expression", "prop",
                "clear"]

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
                else _cast_list(raw)
            if not names:
                return {"ok": False,
                        "error": ("cast needs a character: pet, sorceress, "
                                  "chef or all"),
                        "characters": sorted(CHARACTERS)}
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
            stage = {}
            snapshot = getattr(head, "snapshot", None)
            if callable(snapshot):
                try:
                    stage = snapshot()
                except Exception:
                    stage = {}
            return {"ok": True, "cast": on, "characters": sorted(CHARACTERS),
                    "leash": stage.get("leash", True)}

        if cmd == "dismiss":
            leave = getattr(head, "dismiss", None)
            if not callable(leave):
                return {"ok": False,
                        "error": "this display has no cartoon cast"}
            raw = (args.get("character") or args.get("who")
                   or args.get("name"))
            who = _actor(raw or "")
            if raw not in (None, "") and not who:
                return {"ok": False,
                        "error": ("dismiss needs pet, sorceress, chef or "
                                  "all"),
                        "characters": sorted(CHARACTERS)}
            left = leave(who or None)
            return {"ok": True, "cast": left}

        # -- a face for one actor ---------------------------------------
        if cmd == "expression":
            set_feel = getattr(head, "set_expression", None)
            if not callable(set_feel):
                return {"ok": False,
                        "error": "this display has no cartoon faces"}
            raw_who = (args.get("who") or args.get("character")
                       or args.get("actor") or "adam")
            who = _actor(raw_who)
            if not who:
                return {"ok": False,
                        "error": "who must be adam, pet, sorceress or chef",
                        "characters": ["adam"] + sorted(CHARACTERS)}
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

        # -- an item in a hand or on the stage --------------------------
        if cmd == "prop":
            set_item = getattr(head, "set_item", None)
            if not callable(set_item):
                return {"ok": False,
                        "error": "this display has no cartoon props"}
            raw_item = (args.get("item") or args.get("prop")
                        or args.get("thing") or args.get("object")
                        or args.get("name"))
            thing = _ITEM_WORDS.get(_key(raw_item), _key(raw_item))
            raw_who = (args.get("who") or args.get("holder")
                       or args.get("actor") or "")
            if _key(raw_who) in ("table", "desk", "bench"):
                holder = "table"
            elif _key(raw_who) in ("stage", "floor", "ground"):
                holder = "stage"
            elif raw_who:
                holder = _actor(raw_who)
            else:
                holder = "stage"
            if not holder:
                return {"ok": False,
                        "error": ("who must be adam, pet, sorceress, "
                                  "chef, stage or table"),
                        "characters": ["adam"] + sorted(CHARACTERS)
                        + ["stage", "table"]}
            if thing in ("none", "clear", "off", "remove", "empty") \
                    or _flag(args.get("off"), False) \
                    or _flag(args.get("remove"), False):
                clear = getattr(head, "clear_item", None)
                if callable(clear):
                    clear(None if not raw_who
                          or _flag(args.get("all"), False) else holder)
                return {"ok": True, "item": None, "who": holder}
            if thing not in ITEMS:
                return {"ok": False, "error": f"no item '{thing}'",
                        "items": sorted(ITEMS)}
            place = args.get("place") or args.get("to") or args.get("at")
            if place not in (None, ""):
                where = _place(place)
                if where is None:
                    return {"ok": False,
                            "error": "place must be left, center or right"}
                place = where
            placed = set_item(thing, holder, place or "center",
                              args.get("duration") or args.get("seconds"))
            return {"ok": True, "item": thing, "who": holder,
                    "place": place or "center", "items": placed}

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
            if scene not in SCENES:
                scene = "classroom"
            who = _actor(args.get("who") or "adam") or "adam"
            steps, error = _steps(_flash_steps(cards, quiz, wait, scene, who))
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
            steps, error = _steps(raw)
            if error:
                return {"ok": False, "error": error,
                        "characters": sorted(CHARACTERS),
                        "actions": sorted(ACTIONS),
                        "places": list(PLACES),
                        "max_seconds": SCRIPT_MAX_SECONDS,
                        "max_steps": SCRIPT_MAX_STEPS}
            if not play(steps):
                return {"ok": False, "error": "the display refused the script"}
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
            result = {"ok": True, "steps": len(steps),
                      "seconds": round(total, 1), "script": steps[:40],
                      "cast": current, "actions": sorted(ACTIONS),
                      "expressions": sorted(EXPRESSIONS),
                      "items": sorted(ITEMS),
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
