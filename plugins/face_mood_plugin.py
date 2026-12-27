#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
face_mood_plugin.py - Cosmetic facial-expression tools for the model.

Every picture in <project>/sepianfacemood/ is a tool. The filename minus
its extension is the command the model calls. A one-picture expression
holds for 10 seconds by default:

    sepianfacemood/smile.png   ->  {"tool": "FaceMoodPlugin",
                                    "command": "smile",
                                    "args": {"duration": 10}}

Every SUBFOLDER of it is an animation tool instead: its pictures play as
a sequence, one frame per 0.75 s, looping, for 30 seconds by default.
A folder with combo.json is a base-swapping combo (the portrait web
`wave/` and `shrug/`): the browser replaces the body, or paints its
frames over a named `base`, and defaults to a 3-second run unless the
combo names its own `duration`. Frames are taken in natural filename order, so this

    sepianfacemood/turn/turn1.png
    sepianfacemood/turn/turn2.png
    sepianfacemood/turn/turn3.png

is one command named "turn" that plays turn1 -> turn2 -> turn3 -> turn1 ...

Behaviour notes:
  * Purely cosmetic — nothing is written, nothing outside the face
    changes, no approval modal. The head keeps the overlay until another
    expression replaces it, `clear` is called, or `duration` expires.
  * These calls are recognised as cosmetic by SepianApp, run LAST in a
    tool round, and deliberately do NOT start the tool-wait chair
    animation (see SepianApp._mood_only_calls / _mood_calls_last).
  * The overlay is drawn by VisualHead on its own layer, so it shows in
    every head state while he is quiet, and steps aside while he is
    actually speaking so lip sync stays readable.
"""

import json
import os
import re

from sepian_plugin import SepianPlugin

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")

# <project>/sepianfacemood — this file lives in <project>/plugins/.
MOOD_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sepianfacemood",
)

# Commands that restore the normal face.
_CLEAR_ALIASES = {"clear", "none", "reset", "neutral", "normal", "off"}

# The kit items are transparent overlays, not pictures. These commands edit
# the display's worn set; the page draws the layers over whatever body or
# mood is on screen. The staff also puts the plain staff-pose body underneath
# so the hand closes round the shaft.
KIT_COMMANDS = {
    "wear_hat": ("hat", True),
    "take_off_hat": ("hat", False),
    "wear_coat": ("coat", True),
    "take_off_coat": ("coat", False),
    "carry_keys": ("keys", True),
    "take_off_keys": ("keys", False),
    "hold_staff": ("staff", True),
    "put_down_staff": ("staff", False),
    "dress": ("dress", True),
    "undress": (None, False),
}


def _natural_key(name):
    """Sort key where digits compare as numbers: turn2 < turn10.

    Each part is tagged so text and numbers never compare against each
    other (Python can't order str against int)."""
    return [(1, int(p)) if p.isdigit() else (0, p.lower())
            for p in re.split(r"(\d+)", str(name))]


def _anim_key(name):
    """Normalise an animation tool name exactly the way VisualHead does:
    'turn', 'turn/', 'Turn.png' and ' turn' all mean the folder 'turn'."""
    return os.path.splitext(str(name or "").strip().rstrip("/"))[0].lower()


class FaceMoodPlugin(SepianPlugin):
    """Swaps the face overlay to a picture from sepianfacemood/, or plays
    a subfolder's pictures as a looping frame sequence."""

    def __init__(self):
        super().__init__()
        self.app = None

    def set_app(self, app):
        self.app = app

    def get_description(self):
        return ("Facial expressions and moods that help clarify meaning: "
                "each command is a picture in sepianfacemood/ (filename = "
                "tool name) or a subfolder there, whose pictures play as an "
                "animation; a one-frame base combo holds a still body pose. "
                "Cosmetic in side effects only: use a fitting expression to "
                "show tone and intent.")

    # ------------------------------------------------------------------
    # Discovery
    # ------------------------------------------------------------------
    def _mood_dir(self):
        """Folder to scan. Honours the app's face_mood_dir setting, then
        this plugin's own config, then <project>/sepianfacemood."""
        app_cfg = getattr(getattr(self.app, "cfg", None), "get", None)
        if callable(app_cfg):
            try:
                configured = (app_cfg("face_mood_dir") or "").strip()
                if configured:
                    return configured
            except Exception:
                pass
        return (self.config.get("mood_dir") or "").strip() or MOOD_DIR

    def _list_moods(self):
        """Picture filenames minus extension, in natural filename order."""
        folder = self._mood_dir()
        try:
            entries = sorted(os.listdir(folder), key=_natural_key)
        except OSError:
            return []
        moods = []
        for name in entries:
            stem, ext = os.path.splitext(name)
            if stem and ext.lower() in IMAGE_EXTS and \
                    os.path.isfile(os.path.join(folder, name)):
                moods.append(stem)
        return moods

    def _list_anims(self):
        """Subfolders holding at least one picture: folder name -> normalised
        tool name. This is what makes sepianfacemood/turn/turn1.png a
        command called `turn`."""
        folder = self._mood_dir()
        try:
            entries = sorted(os.listdir(folder))
        except OSError:
            return []
        anims = []
        for name in entries:
            path = os.path.join(folder, name)
            if not os.path.isdir(path):
                continue
            try:
                inner = os.listdir(path)
            except OSError:
                continue
            if not any(os.path.splitext(f)[1].lower() in IMAGE_EXTS
                       and os.path.isfile(os.path.join(path, f))
                       for f in inner):
                continue          # an empty folder is not a tool
            key = _anim_key(name)
            if key and key not in anims:
                anims.append(key)
        return sorted(anims, key=_natural_key)

    def _anim_combo(self, stem):
        """Return the combo.json dict for a subfolder tool, or {}."""
        folder = self._mood_dir()
        try:
            entries = os.listdir(folder)
        except OSError:
            return {}
        for name in entries:
            path = os.path.join(folder, name)
            if not os.path.isdir(path) or _anim_key(name) != stem:
                continue
            try:
                with open(os.path.join(path, "combo.json"),
                          "r", encoding="utf-8") as f:
                    combo = json.load(f)
            except (OSError, ValueError):
                return {}
            return combo if isinstance(combo, dict) else {}
        return {}

    def _anim_default_duration(self, stem):
        """A combo's own hold time, used when the caller omits duration."""
        try:
            seconds = float(self._anim_combo(stem).get("duration"))
        except (TypeError, ValueError):
            return None
        return seconds if seconds > 0 else None

    def get_commands(self):
        """One command per picture, one per animation folder, plus `clear`.

        When the display exposes a FaceAssets manifest (the web app), keep
        only art that display can actually draw. The Tk head has no such
        manifest and keeps the original unfiltered list.
        """
        moods = self._list_moods()
        anims = self._list_anims()
        head = getattr(self.app, "head", None) if self.app else None
        assets = getattr(head, "face_assets", None)
        if assets is not None:
            try:
                manifest = assets.manifest
                valid = {str(k).lower()
                         for k in (manifest.get("moods") or {})}
                valid |= {str(k).lower()
                          for k in (manifest.get("anims") or {})}
            except Exception:
                valid = set()
            moods = [m for m in moods if m.lower() in valid]
            anims = [a for a in anims if a.lower() in valid]
        # The staff grip is an internal pose for the kit overlay; it is not a
        # feeling and the user never calls it by name.
        anims = [a for a in anims if a.lower() not in ("staff_body",)]
        commands = moods + anims + (["clear"] if (moods or anims) else [])
        if callable(getattr(head, "wear_kit", None)):
            for name in KIT_COMMANDS:
                if name not in commands:
                    commands.append(name)
        if callable(getattr(head, "play_sequence", None)):
            if "sequence" not in commands:
                commands.append("sequence")
        # A name can be both a mood picture and a folder (shrug, stressed,
        # surprised); the face wins, so list each command only once.
        commands = list(dict.fromkeys(commands))
        return commands

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------
    def execute(self, command, args):
        args = args or {}
        head = getattr(self.app, "head", None) if self.app else None
        if head is None:
            return {"ok": False,
                    "error": "FaceMoodPlugin is not bound to the app yet"}

        moods = self._list_moods()
        anims = self._list_anims()
        available = self.get_commands()

        cmd = str(command or "").strip()
        if not cmd:
            return {"ok": False, "error": "missing mood name",
                    "available": available}

        # Accept "smile", "smile.png", "Smile.PNG", "turn", "turn/" — and
        # any spelling of the clear command.
        stem = _anim_key(cmd)     # same normalisation for both kinds
        by_lower = {m.lower(): m for m in moods}

        # The kit tools edit the worn overlay set; they are not pictures.
        wear = getattr(head, "wear_kit", None)
        if stem in KIT_COMMANDS and callable(wear):
            item, on = KIT_COMMANDS[stem]
            worn = wear(item, on)
            return {"ok": True, "equipment": worn, "available": available}

        # A chain: faces play in order; clothing items go on at once.
        if stem in ("sequence", "chain"):
            play = getattr(head, "play_sequence", None)
            if not callable(play):
                return {"ok": False,
                        "error": "this display cannot chain actions",
                        "available": available}
            raw = args.get("faces") or args.get("steps") or []
            if isinstance(raw, str):
                raw = [raw]
            faces = []
            for item in raw:
                name = _anim_key(str(item))
                if name:
                    faces.append(name)
            wear_items = args.get("wear") or []
            if isinstance(wear_items, str):
                wear_items = [wear_items]
            off_items = args.get("take_off") or args.get("remove") or []
            if isinstance(off_items, str):
                off_items = [off_items]
            played = play(faces)
            speedo = getattr(head, "wear_speedo", None)
            if callable(wear):
                for item in wear_items:
                    key = _anim_key(str(item))
                    if key == "speedo" and callable(speedo):
                        speedo(True)
                    else:
                        wear(key, True)
                for item in off_items:
                    key = _anim_key(str(item))
                    if key == "speedo" and callable(speedo):
                        speedo(False)
                    else:
                        wear(key, False)
            return {"ok": True, "sequence": played,
                    "equipment": sorted(getattr(head, "equipment", []) or []),
                    "available": available}

        if stem in _CLEAR_ALIASES:
            # Drop the waiting chain first: clearing the current picture
            # would otherwise let the next queued action start.
            clear_queue = getattr(head, "clear_queue", None)
            if callable(clear_queue):
                clear_queue()
            head.clear_mood()
            clear_anim = getattr(head, "clear_anim", None)
            if callable(clear_anim):
                clear_anim()
            clear_worn = getattr(head, "clear_worn", None)
            if callable(clear_worn):
                clear_worn()
            if callable(wear):
                wear(None, False)
            return {"ok": True, "mood": None, "cleared": True,
                    "available": available}

        # On a display with a portrait art manifest, a mood picture wins
        # over a combo folder of the same name (happy, sad, angry,
        # surprised, stressed, shrug). A mood picture keeps his face on
        # screen while he speaks, because the browser has per-mood mouth
        # frames for it; a still combo freezes the mouth. Other combos
        # (wave, bow, laugh, slap and so on) still play as actions.
        assets = getattr(head, "face_assets", None)
        mood_pictures = set()
        if assets is not None:
            try:
                mood_pictures = {str(k).lower()
                                 for k in (assets.manifest.get("moods") or {})}
            except Exception:
                mood_pictures = set()
        prefer_mood = stem in mood_pictures

        # A subfolder = a frame sequence: plays one frame per 0.75s,
        # looping, for `duration` seconds (default 30). A combo.json
        # duration gives a base pose its own default hold.
        if stem in anims and not prefer_mood:
            duration = args.get("duration", args.get("seconds"))
            if duration in (None, ""):
                duration = self._anim_default_duration(stem)
            if not head.set_anim(stem, duration):
                return {"ok": False,
                        "error": f"'{stem}' is not loaded by the head",
                        "available": available}
            counter = getattr(head, "anim_frame_count", None)
            try:
                frame_count = (counter(stem) if callable(counter) else
                               len(getattr(head, "anim_images", {}).get(stem, [])))
            except Exception:
                frame_count = 0
            return {"ok": True, "animation": stem,
                    "frames": frame_count,
                    "duration": duration if duration not in (None, "")
                    else None,
                    "available": available}

        if stem not in by_lower and not prefer_mood:
            return {
                "ok": False,
                "error": (f"no mood picture or animation folder named "
                          f"'{cmd}' in {self._mood_dir()}"),
                "available": available,
            }

        mood = by_lower.get(stem, stem)
        duration = args.get("duration", args.get("seconds"))
        if not head.set_mood(mood, duration):
            return {"ok": False,
                    "error": f"'{mood}' is not loaded by the head",
                    "available": available}

        return {"ok": True, "mood": mood,
                "duration": duration if duration not in (None, "") else None,
                "available": available}


def get_plugin():
    return FaceMoodPlugin()
