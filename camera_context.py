"""Background camera context from a small local vision model.

While image generation is not running, a daemon thread captures a frame from
CameraVisionPlugin's camera and asks the small local vision model (the
plugin's configured ``moonbeam_url`` / ``vision_model``) for a short
description. The newest descriptions are kept in memory and loaded into the
answering model's system prompt as a CAMERA VIEW block. The stored chat
history is not changed.

The watcher is paused while image generation is active (``generation_active``
on the app), because the image model and the local vision model share the
model box GPU. When generation ends, it resumes the camera if image
generation had suspended it.
"""

from __future__ import annotations

import re
import threading
import time

DEFAULT_PROMPT = (
    "Describe what the camera sees in one or two short sentences. Mention "
    "any people, what they are doing, objects, and the general scene."
)
DEFAULT_INTERVAL_S = 20.0
MIN_INTERVAL_S = 5.0
DEFAULT_HISTORY = 3
MAX_HISTORY = 10
DEFAULT_MAX_CHARS = 600
DEFAULT_REACT_COOLDOWN_S = 120.0
DEFAULT_REACT_REPEAT_S = 1800.0
DEFAULT_ERROR_BACKOFF_MAX_S = 300.0

# People are always watched, independent of the configurable watch list.
# When a person appears (the view changes from no person to a person), the
# camera sends a turn that asks Adam to check who is around and who it is.
PEOPLE_LABEL = "someone"
DEFAULT_PEOPLE_TERMS = (
    "person", "people", "someone", "anyone", "man", "woman", "boy",
    "girl", "child", "guy", "lady", "face", "figure", "human",
    "stranger", "intruder",
)

_NEGATION_RE = re.compile(
    r"(?<![a-z0-9])(?:no|not|without|never|none|isn't|aren't|"
    r"doesn't|don't|didn't)\b(?:\s+\w+){0,2}\s*$")


def parse_watch_items(raw):
    """Turn the watch-list config into ``[(label, [terms]), ...]``.

    Accepts a list of lines or one newline-separated string. Each line is
    one watch item; commas separate alternative words or phrases for that
    same item, for example ``"fire, smoke, flames"``.
    """
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, (list, tuple)):
        return []
    items = []
    for line in raw:
        label = " ".join(str(line or "").split())
        if not label:
            continue
        terms = []
        for term in re.split(r"[,|]", label):
            term = " ".join(term.lower().split())
            if term and term not in terms:
                terms.append(term)
        if terms:
            items.append((label, terms))
    return items


def _is_negated(text, start):
    before = text[max(0, start - 28):start]
    return bool(_NEGATION_RE.search(before))


def match_watch_item(description, watch_items):
    """Return the first watch-item label seen in a description, or ''."""
    text = " " + " ".join(str(description or "").lower().split()) + " "
    if not text.strip():
        return ""
    for label, terms in watch_items or []:
        for term in terms:
            pattern = r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])"
            for found in re.finditer(pattern, text):
                if not _is_negated(text, found.start()):
                    return label
    return ""


def format_age(seconds):
    """Short human age for a camera observation: '12s', '3m', '2h'."""
    seconds = max(0.0, float(seconds or 0.0))
    if seconds < 60:
        return f"{int(seconds)}s"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h"


def build_context_note(recent, now, max_chars=DEFAULT_MAX_CHARS):
    """System-prompt block from recent camera descriptions, or ''.

    ``recent`` is a list of ``{"ts": float, "text": str}``, oldest first.
    """
    items = [it for it in (recent or [])
             if isinstance(it, dict) and str(it.get("text") or "").strip()]
    if not items:
        return ""
    latest = items[-1]
    text = str(latest.get("text") or "").strip()[:max_chars]
    age = format_age(now - float(latest.get("ts") or now))
    note = (
        "\n\nCAMERA VIEW (a short snapshot from the local vision model, "
        f"evaluated {age} ago. It is not live video and can be wrong. Use "
        "it when it is relevant; call CameraVisionPlugin.describe_camera for "
        "a fresh description, CameraVisionPlugin.ask_camera to ask the "
        "vision model a question about the picture, or send_snapshot when "
        "you need a picture in chat):\n"
        + text
    )
    earlier = items[:-1]
    if earlier:
        lines = ["Earlier camera views:"]
        for it in reversed(earlier):
            line = str(it.get("text") or "").strip()[:max_chars]
            if not line:
                continue
            line_age = format_age(now - float(it.get("ts") or now))
            lines.append(f"- {line_age} ago: {line}")
        if len(lines) > 1:
            note += "\n" + "\n".join(lines)
    return note


class CameraContext:
    """Background camera evaluator and prompt-context source."""

    def __init__(self, app, clock=time.time):
        self.app = app
        self._clock = clock
        self._lock = threading.Lock()
        self._recent = []
        self._stop_event = threading.Event()
        self._thread = None
        self._last_error = ""
        self._logged_pause = ""
        self._last_react_ts = 0.0
        self._watch_reacted_at = {}
        self._people_present = False
        self._failures = 0
        self._retry_after = 0.0

    # -- lifecycle --------------------------------------------------------

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="CameraContext", daemon=True)
        self._thread.start()

    def stop(self, timeout=1.5):
        self._stop_event.set()
        thread = self._thread
        if (thread is not None and thread.is_alive()
                and thread is not threading.current_thread()):
            thread.join(timeout=timeout)
        self._thread = None

    # -- configuration ----------------------------------------------------

    def _cfg(self):
        cfg = getattr(self.app, "cfg", None)
        return cfg if isinstance(cfg, dict) else {}

    def enabled(self):
        return bool(self._cfg().get("camera_context_enabled", True))

    def _interval(self):
        try:
            value = float(self._cfg().get(
                "camera_context_interval_s", DEFAULT_INTERVAL_S))
        except (TypeError, ValueError):
            value = DEFAULT_INTERVAL_S
        return max(MIN_INTERVAL_S, value)

    def _history_size(self):
        try:
            value = int(self._cfg().get(
                "camera_context_history", DEFAULT_HISTORY))
        except (TypeError, ValueError):
            value = DEFAULT_HISTORY
        return max(1, min(MAX_HISTORY, value))

    def _max_chars(self):
        try:
            value = int(self._cfg().get(
                "camera_context_max_chars", DEFAULT_MAX_CHARS))
        except (TypeError, ValueError):
            value = DEFAULT_MAX_CHARS
        return max(80, value)

    def _react_cooldown(self):
        try:
            value = float(self._cfg().get(
                "camera_react_cooldown_s", DEFAULT_REACT_COOLDOWN_S))
        except (TypeError, ValueError):
            value = DEFAULT_REACT_COOLDOWN_S
        return max(0.0, value)

    def _react_repeat_s(self):
        try:
            value = float(self._cfg().get(
                "camera_react_repeat_s", DEFAULT_REACT_REPEAT_S))
        except (TypeError, ValueError):
            value = DEFAULT_REACT_REPEAT_S
        return max(0.0, value)

    def _camera(self):
        manager = getattr(self.app, "plugin_manager", None)
        getter = getattr(manager, "get_plugin", None)
        if not callable(getter):
            return None
        try:
            return getter("CameraVisionPlugin")
        except Exception:
            return None

    def _face_presence(self):
        """The face detector's current verdict, or {} when it has none."""
        manager = getattr(self.app, "plugin_manager", None)
        getter = getattr(manager, "get_plugin", None)
        if not callable(getter):
            return {}
        try:
            plugin = getter("ManagerPlugin")
            who = getattr(plugin, "who_is_here", None) if plugin else None
            if callable(who):
                result = who() or {}
                if isinstance(result, dict) and result.get("present"):
                    return result
        except Exception:
            pass
        return {}

    # -- scheduling -------------------------------------------------------

    def blocked_reason(self):
        """Why the camera cannot be evaluated right now, or ''.

        An image-generation suspend is undone once generation is over, so
        the background evaluation continues by itself after a render.
        """
        if getattr(self.app, "_shutting_down", False):
            return "shutting down"
        if getattr(self.app, "generation_active", False):
            return "image generation is running"
        # Camera checks are background work. Never run them while a reply or
        # a conversation turn is under way, or while the user is awake and
        # talking to Adam. The last camera view stays in the prompt.
        if getattr(self.app, "_turn_active", False):
            return "a conversation turn is running"
        voice = getattr(self.app, "voice", None)
        if voice is not None:
            tts_active = getattr(voice, "_tts_active", None)
            try:
                if tts_active is not None and tts_active.is_set():
                    return "Adam is speaking"
            except Exception:
                pass
            get_mode = getattr(voice, "get_mode", None)
            if callable(get_mode):
                try:
                    mode = get_mode()
                    wake = getattr(voice, "WAKE_LOOP", "WAKE_LOOP")
                    if mode and mode != wake:
                        return "the user is awake or talking"
                except Exception:
                    pass
        plugin = self._camera()
        if plugin is None:
            return "camera plugin is not loaded"
        if not getattr(plugin, "enabled", True):
            return "camera plugin is disabled"
        if getattr(plugin, "_suspended", False):
            reason = getattr(plugin, "_suspended_reason", "")
            if reason == "image generation":
                try:
                    plugin.resume()
                except Exception as exc:
                    return f"camera resume failed: {exc}"
            else:
                return "camera is suspended"
        return ""

    def _tick(self):
        """One scheduling step. Returns the blocked reason or ''."""
        if not self.enabled():
            return "disabled"
        reason = self.blocked_reason()
        if reason:
            if reason != self._logged_pause:
                print(f"[CameraContext] paused: {reason}", flush=True)
                self._logged_pause = reason
            return reason
        if self._logged_pause:
            print("[CameraContext] camera evaluation resumed", flush=True)
            self._logged_pause = ""
        if self._failures > 0:
            try:
                now = float(self._clock())
            except Exception:
                now = time.time()
            if now < self._retry_after:
                return ""
        self.evaluate()
        return ""

    def _retry_delay(self):
        try:
            base = max(MIN_INTERVAL_S, float(self._interval()))
        except Exception:
            base = DEFAULT_INTERVAL_S
        exponent = min(max(0, self._failures), 5)
        return min(base * (2 ** exponent), DEFAULT_ERROR_BACKOFF_MAX_S)

    def _next_wait(self, reason):
        if reason:
            # Poll faster while paused so the camera comes back soon after
            # generation ends, the user stops talking, or the plugin resumes.
            return min(self._interval(), 5.0)
        if self._failures > 0:
            try:
                remaining = self._retry_after - float(self._clock())
            except Exception:
                remaining = 0.0
            if remaining > 0:
                return max(1.0, min(remaining, DEFAULT_ERROR_BACKOFF_MAX_S))
        return self._interval()

    def _run(self):
        while not self._stop_event.is_set():
            try:
                reason = self._tick()
            except Exception as exc:
                self._note_error(f"{type(exc).__name__}: {exc}")
                reason = "error"
            self._stop_event.wait(self._next_wait(reason))

    # -- evaluation -------------------------------------------------------

    def evaluate(self):
        """Capture one frame and ask the local vision model to describe it."""
        plugin = self._camera()
        if plugin is None:
            self._note_error("camera plugin is not loaded")
            return None
        prompt = str(self._cfg().get("camera_context_prompt")
                     or DEFAULT_PROMPT)
        result = plugin.execute("describe_camera", {"prompt": prompt})
        if not isinstance(result, dict) or not result.get("ok"):
            error = (str(result.get("error"))
                     if isinstance(result, dict)
                     else "camera evaluation failed")
            self._note_error(error or "camera evaluation failed")
            return None
        text = " ".join(str(result.get("description") or "").split())
        if not text:
            self._note_error("the vision model returned an empty description")
            return None
        self.record_observation(text)
        return text

    def record_observation(self, text):
        """Store a camera description from any caller and check it.

        Used by the background loop and by ManagerPlugin's person-detection
        camera description, so a sighting reaches Adam at once instead of
        waiting for the next poll.
        """
        text = " ".join(str(text or "").split())
        if not text:
            return False
        self._record(text)
        self._last_error = ""
        self._failures = 0
        self._retry_after = 0.0
        print(f"[CameraContext] {text[:160]}", flush=True)
        self._check_watch(text)
        return True

    def _check_watch(self, text):
        """Start a camera turn when a person appears or a watch item is seen.

        People are always watched: a new person in view (not a person who was
        already in the last view) starts a turn that asks Adam to look and
        find out who is around. Other watch-list items still trigger, but the
        turn says the item was seen instead of telling Adam he is watching
        for it.
        """
        if not bool(self._cfg().get("camera_react_enabled", True)):
            return False
        items = parse_watch_items(self._cfg().get("camera_watch_items"))
        item_label = match_watch_item(text, items) if items else ""
        face = self._face_presence()
        person_seen = bool(face) or bool(match_watch_item(
            text, [(PEOPLE_LABEL, list(DEFAULT_PEOPLE_TERMS))]))
        with self._lock:
            was_present = self._people_present
            self._people_present = person_seen
        people_turn = person_seen and not was_present
        if not people_turn and not item_label:
            return False
        react = getattr(self.app, "camera_event", None)
        if not callable(react):
            return False
        now = float(self._clock())
        with self._lock:
            if (self._last_react_ts
                    and now - self._last_react_ts < self._react_cooldown()):
                return False
            if not people_turn:
                seen_at = self._watch_reacted_at.get(item_label)
                if (seen_at is not None
                        and now - seen_at < self._react_repeat_s()):
                    return False
            self._last_react_ts = now
            self._watch_reacted_at[
                PEOPLE_LABEL if people_turn else item_label] = now
        if people_turn:
            label = PEOPLE_LABEL
            whisper = ("Camera check (silent, do not speak aloud): see if "
                       "there is anyone around and find out who it is. "
                       "Do not call camera tools (describe_camera, "
                       "ask_camera, capture_frame, send_snapshot); this is "
                       "a quick note, not a conversation. The camera "
                       "shows: " + text[:220])
            who = str(face.get("name") or "").strip() if face else ""
            if who:
                whisper += " The face detector recognizes " + who + "."
            if item_label:
                whisper += " (Also on the watch list: " + item_label + ")"
        else:
            label = item_label
            whisper = ("Camera watch (silent, do not speak aloud): " + label +
                       " was just seen. Do not call camera tools "
                       "(describe_camera, ask_camera, capture_frame, "
                       "send_snapshot); this is a quick note. The camera "
                       "shows: " + text[:220])
        try:
            react(whisper)
        except Exception as exc:
            print(f"[CameraContext] could not deliver reaction: {exc}",
                  flush=True)
            return False
        print(f"[CameraContext] camera reaction: {label}", flush=True)
        return True

    def _note_error(self, error):
        self._failures += 1
        try:
            now = float(self._clock())
        except Exception:
            now = time.time()
        self._retry_after = now + self._retry_delay()
        if error != self._last_error:
            self._last_error = error
            print(f"[CameraContext] evaluation failed: {error}",
                  flush=True)
        if self._failures > 1:
            delay = max(0.0, self._retry_after - now)
            print(f"[CameraContext] backing off camera checks for "
                  f"{int(delay)}s", flush=True)

    def _record(self, text):
        text = text[:self._max_chars()]
        now = float(self._clock())
        with self._lock:
            if (self._recent
                    and self._recent[-1]["text"].lower() == text.lower()):
                # Same scene as last time: keep the newest timestamp only.
                self._recent[-1]["ts"] = now
            else:
                self._recent.append({"ts": now, "text": text})
            keep = self._history_size()
            if len(self._recent) > keep:
                del self._recent[:-keep]

    def recent(self):
        with self._lock:
            return [dict(item) for item in self._recent]

    def context_note(self):
        """The CAMERA VIEW block for the answering model, or ''."""
        recent = self.recent()
        if not recent:
            return ""
        return build_context_note(recent, float(self._clock()),
                                  self._max_chars())
