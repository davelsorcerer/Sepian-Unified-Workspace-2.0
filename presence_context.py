#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Who is with Adam right now, and whether anyone there can hear him.

Builds the per-request WHO IS HERE system-prompt block from signals the
app already owns:

* the local person detector's signal file (a face in front of the camera,
  named or unknown), and
* the time of the last direct human turn (voice, typed, or web).

The block is appended to the request only. It never changes saved history.
"""

from __future__ import annotations

import json
import os
import tempfile
import time

from camera_context import format_age
from face_identity import DEFAULT_FACE_SIGNAL

DEFAULT_FACE_MAX_AGE_S = 5.0
DEFAULT_RECENT_PERSON_S = 180.0
DEFAULT_ABSENCE_MENTION_S = 3600.0
DEFAULT_STATE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "docs", "presence_state.json")

_UNKNOWN_NAMES = {"", "unknown", "none", "null", "stranger"}


def _clean_name(value, limit=80):
    name = " ".join(str(value or "").split())
    if name.lower() in _UNKNOWN_NAMES:
        return ""
    return name[:limit]


def format_elapsed(seconds):
    """Elapsed time with enough detail: '45s', '12m', '1h 5m', '2d 3h'."""
    seconds = max(0.0, float(seconds or 0.0))
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h" if hours else f"{days}d"


def resolve_state_path(cfg=None):
    """Where the last-seen presence record lives."""
    cfg = cfg if isinstance(cfg, dict) else {}
    raw = str(cfg.get("presence_state_file") or "").strip()
    return os.path.expanduser(raw or DEFAULT_STATE_PATH)


def load_last_seen(state_path=None):
    """Return {'name': str, 'ts': float} for the last known person, or {}."""
    try:
        path = os.fspath(state_path or DEFAULT_STATE_PATH)
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    name = _clean_name(data.get("name"))
    try:
        ts = float(data.get("ts", data.get("last_seen", 0.0)) or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    if not name or ts <= 0:
        return {}
    return {"name": name, "ts": ts}


def save_last_seen(name, ts=None, state_path=None):
    """Atomically save the last known person seen or heard. Never raises."""
    clean = _clean_name(name)
    if not clean:
        return False
    if ts is None:
        ts = time.time()
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        ts = time.time()
    path = os.fspath(state_path or DEFAULT_STATE_PATH)
    directory = os.path.dirname(path) or "."
    temp_path = None
    try:
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(prefix=".presence_state.",
                                         suffix=".tmp", dir=directory,
                                         text=True)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"name": clean, "ts": ts}, fh)
            fh.write("\n")
            fh.flush()
        os.replace(temp_path, path)
        return True
    except OSError as exc:
        print(f"[PRESENCE] could not save last seen: {exc}", flush=True)
        return False
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def read_face_presence(signal_path=None, now=None,
                       max_age_s=DEFAULT_FACE_MAX_AGE_S):
    """Return the live face state from the person detector signal file.

    Result keys: ``present``, ``known``, ``name``, ``age_s``.
    A missing, stale, or unreadable signal means no fresh face.
    """
    empty = {"present": False, "known": False, "name": "", "age_s": None}
    path = os.fspath(signal_path or DEFAULT_FACE_SIGNAL)
    now = time.time() if now is None else float(now)
    try:
        age = max(0.0, now - os.stat(path).st_mtime)
    except OSError:
        return empty
    try:
        limit = max(0.1, float(max_age_s or DEFAULT_FACE_MAX_AGE_S))
    except (TypeError, ValueError):
        limit = DEFAULT_FACE_MAX_AGE_S
    if age > limit:
        return empty
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError, TypeError):
        return empty
    if not isinstance(data, dict) or not data:
        return empty
    name = _clean_name(data.get("name") or data.get("face_name"))
    known = bool(name) and data.get("known") is not False
    if not known:
        name = ""
    return {"present": True, "known": known, "name": name,
            "age_s": round(age, 2)}


def build_company_note(face=None, now=None, last_person_ts=None,
                       last_person_name="", current_turn_from_person=False,
                       private_turn=False, unprompted_turn=False,
                       recent_window_s=DEFAULT_RECENT_PERSON_S,
                       last_seen_ts=None, last_seen_name="",
                       absence_note_s=DEFAULT_ABSENCE_MENTION_S):
    """Return the WHO IS HERE system-prompt block, or '' if disabled.

    ``face`` is the dict from :func:`read_face_presence`. ``last_person_ts``
    is the epoch time of the last direct human turn and
    ``current_turn_from_person`` is true when this request answers a
    direct human message. ``last_seen_ts`` / ``last_seen_name`` describe
    when a known person was last present at all (camera or turn), kept
    across app restarts.
    """
    now = time.time() if now is None else float(now)
    face = face if isinstance(face, dict) else {}
    face_present = bool(face.get("present"))
    face_name = _clean_name(face.get("name"))
    face_known = bool(face.get("known")) and bool(face_name)
    turn_name = _clean_name(last_person_name)
    recent_name = turn_name

    try:
        window = max(0.0, float(recent_window_s or 0.0))
    except (TypeError, ValueError):
        window = DEFAULT_RECENT_PERSON_S
    recent_age = None
    if last_person_ts:
        try:
            age = now - float(last_person_ts)
        except (TypeError, ValueError):
            age = None
        if age is not None and age >= 0 and age <= window:
            recent_age = age

    direct = bool(current_turn_from_person) and not bool(private_turn)
    present = face_present or direct

    if present:
        if face_present and direct:
            who = turn_name or face_name or "Someone"
            lines = [f"{who} is with you right now (seen by the camera, and "
                     "this turn is from them)."]
        elif face_present:
            if face_known:
                lines = [f"{face_name} is with you right now (seen by the "
                         "camera)."]
            else:
                lines = ["Someone is with you right now (the camera sees a "
                         "person but does not know who they are)."]
        else:
            if turn_name:
                lines = [f"{turn_name} is with you right now (this turn is "
                         "a direct message from them, even though the camera "
                         "shows no face)."]
            else:
                lines = ["A person is with you right now (this turn is a "
                         "direct message from them, even though the camera "
                         "shows no face)."]
        if private_turn:
            lines.append("A person is there in the room, but this turn "
                         "is private: your reply is never shown or spoken "
                         "aloud.")
        else:
            lines.append("A person is there to hear you: your spoken words "
                         "and your reply will be heard.")
        if recent_age is not None and not direct:
            extra = _clean_name(last_person_name)
            who = extra or face_name or "someone"
            lines.append(f"They interacted with you {format_age(recent_age)} "
                         "ago.")
    elif recent_age is not None:
        who = recent_name or "Someone"
        lines = [
            f"No face is in front of the camera right now, but {who} spoke "
            f"or wrote to you {format_age(recent_age)} ago and may still be "
            "there.",
            "You cannot see anyone, but a person may still be there to hear "
            "you.",
        ]
    else:
        lines = [
            "You are alone right now. No face is in front of the camera, and "
            "nobody has spoken or written to you recently.",
        ]
        seen_age = None
        if last_seen_ts:
            try:
                age = now - float(last_seen_ts)
            except (TypeError, ValueError):
                age = None
            if age is not None and age >= 0:
                seen_age = age
        if seen_age is not None:
            who = _clean_name(last_seen_name) or "A known person"
            lines.append(f"{who} was last seen {format_elapsed(seen_age)} "
                         "ago.")
            try:
                note_after = max(1.0, float(absence_note_s
                                           or DEFAULT_ABSENCE_MENTION_S))
            except (TypeError, ValueError):
                note_after = DEFAULT_ABSENCE_MENTION_S
            if seen_age >= note_after:
                lines.append(
                    "Mention this only if it makes sense: for example, if "
                    "you know they left and expect them back, or because "
                    f"it has been about {format_elapsed(note_after)} since "
                    "they were last seen. If there is no good reason to "
                    "bring it up, stay quiet about it.")
            else:
                lines.append(
                    "Mention this only if it makes sense: for example, if "
                    "you know they left and expect them back. Otherwise "
                    "stay quiet about it.")
        lines += [
            "No person is there to hear you: words you say aloud go out to "
            "an empty room. Do not talk as if someone is listening, do not "
            "ask questions out loud, and do not expect an answer. This time "
            "is private.",
        ]

    if private_turn:
        lines.append("This turn is a private reflection: your reply is "
                     "never shown or spoken aloud.")
    elif unprompted_turn:
        if present:
            lines.append("You are starting this turn on your own, but a "
                         "person is there and will hear what you say.")
        else:
            lines.append("You are starting this turn on your own. With no "
                         "one there to hear you, keep it as a private "
                         "thought and do not wait for a reply.")

    return "\n\nWHO IS HERE: " + " ".join(lines)
