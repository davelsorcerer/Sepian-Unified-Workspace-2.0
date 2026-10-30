#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
face_mood_plugin.py - Cosmetic facial-expression tools for the model.

Every picture in <project>/sepianfacemood/ is a tool. The filename minus
its extension is the command the model calls:

    sepianfacemood/smile.png   ->  {"tool": "FaceMoodPlugin",
                                    "command": "smile",
                                    "args": {"duration": 30}}

Every SUBFOLDER of it is an animation tool instead: its pictures play as
a sequence, one frame per 0.75 s, looping, for 30 seconds by default.
Frames are taken in natural filename order, so this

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
        return ("Cosmetic facial expressions: each command is a picture in "
                "sepianfacemood/ (filename = tool name) or a subfolder "
                "there, whose pictures play as a looping animation.")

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

    def get_commands(self):
        """One command per picture, one per animation folder, plus `clear`."""
        moods = self._list_moods()
        anims = self._list_anims()
        return moods + anims + (["clear"] if (moods or anims) else [])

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
        available = moods + anims + ["clear"]

        cmd = str(command or "").strip()
        if not cmd:
            return {"ok": False, "error": "missing mood name",
                    "available": available}

        # Accept "smile", "smile.png", "Smile.PNG", "turn", "turn/" — and
        # any spelling of the clear command.
        stem = _anim_key(cmd)     # same normalisation for both kinds
        by_lower = {m.lower(): m for m in moods}

        if stem in _CLEAR_ALIASES:
            head.clear_mood()
            clear_anim = getattr(head, "clear_anim", None)
            if callable(clear_anim):
                clear_anim()
            return {"ok": True, "mood": None, "cleared": True,
                    "available": available}

        # A subfolder = a frame sequence: plays one frame per 0.75s,
        # looping, for `duration` seconds (default 30).
        if stem in anims:
            duration = args.get("duration", args.get("seconds"))
            if not head.set_anim(stem, duration):
                return {"ok": False,
                        "error": f"'{stem}' is not loaded by the head",
                        "available": available}
            return {"ok": True, "animation": stem,
                    "frames": len(getattr(head, "anim_images",
                                          {}).get(stem, [])),
                    "duration": duration if duration not in (None, "")
                    else None,
                    "available": available}

        if stem not in by_lower:
            return {
                "ok": False,
                "error": (f"no mood picture or animation folder named "
                          f"'{cmd}' in {self._mood_dir()}"),
                "available": available,
            }

        mood = by_lower[stem]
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
