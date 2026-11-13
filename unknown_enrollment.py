#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Enroll an unknown person after asking who they are.

The person detector already tells the manager when the camera sees a face it
cannot name.  This module owns the follow-up conversation and the capture:

    1. ask for a name (spoken or typed);
    2. refuse a name that already has a face or voice profile, so a stranger
       cannot overwrite somebody the house already knows;
    3. stop the detector and release the camera;
    4. capture the required 20 face samples;
    5. stop the microphone listener and record three voice samples;
    6. restore the detector, camera and listener.

It deliberately has no Tk dependencies.  All speech and display updates go
through the manager's app/TTS, which also makes the workflow testable with
fakes.
"""

import os
import re
import subprocess
import tempfile
import threading
import time
import traceback
from pathlib import Path


FACE_SAMPLES = 20
VOICE_SAMPLES = 3
VOICE_SECONDS = 6
FACE_TIMEOUT_SECONDS = 60.0
NAME_TIMEOUT_SECONDS = 90.0
SUPPRESS_AFTER_ENROLL_SECONDS = 300.0

_CANCEL_PHRASES = {
    "no", "nope", "skip", "cancel", "stop", "not now", "never mind",
    "nevermind", "no thanks", "no thank you", "don't enroll me",
    "do not enroll me", "don't want to enroll", "i don't want to enroll",
    "leave me alone",
}

_QUESTION_STARTS = {
    "who", "what", "why", "how", "where", "when", "i", "we", "they",
    "he", "she", "it", "you", "please", "sorry", "hello", "hi", "hey",
    "no", "not", "don't", "dont", "can't", "cant", "unknown", "stranger",
    "nobody", "someone", "somebody", "nothing",
}

_NAME_PREFIX = re.compile(
    r"(?:^|\b)(?:i\s+am|i['’]m|my\s+name\s+is|call\s+me|this\s+is)\s+(.+)$",
    re.IGNORECASE,
)
_NAME_TOKEN = re.compile(r"^[A-Za-z][A-Za-z'’\-]{0,30}$")
_EDGE_PUNCTUATION = " \t\r\n,.;:!?\"'()[]{}"


class EnrollmentError(RuntimeError):
    """A capture step failed in a way worth reporting to the person."""


def _normalise_text(text):
    return " ".join(str(text or "").replace("’", "'").split()).strip()


def is_cancel_reply(text):
    """Is this a clear refusal to be enrolled?"""
    cleaned = _normalise_text(text).lower().strip(_EDGE_PUNCTUATION)
    cleaned = re.sub(r"\s+please$", "", cleaned).strip(_EDGE_PUNCTUATION)
    if cleaned in _CANCEL_PHRASES:
        return True
    if re.fullmatch(r"(?:no|nope)(?:[, ]+(?:thanks|thank you))?", cleaned):
        return True
    if re.fullmatch(r"(?:skip|cancel|stop)(?:[, ]+please)?", cleaned):
        return True
    return any(phrase in cleaned for phrase in (
        "don't enroll", "do not enroll", "don't want to enroll",
        "do not want to enroll", "leave me alone",
    ))


def parse_enrollment_name(text):
    """Extract a short display name, or return ``None``.

    The person has just been asked for a name, so plain answers ("David"),
    self-introductions ("I'm David") and short full names are accepted.
    Questions and long sentences are rejected instead of becoming a profile
    called "Who Are You".
    """
    raw = _normalise_text(text)
    if not raw:
        return None
    if len(raw) > 80:
        return None
    match = _NAME_PREFIX.search(raw)
    candidate = match.group(1) if match else raw
    candidate = candidate.strip(_EDGE_PUNCTUATION)
    candidate = re.sub(r"\s+(?:please|thanks|thank\s+you)$", "",
                       candidate, flags=re.IGNORECASE).strip()
    if not candidate or candidate.endswith("?"):
        return None
    tokens = candidate.split()
    if not 1 <= len(tokens) <= 3:
        return None
    if any(not _NAME_TOKEN.fullmatch(token) for token in tokens):
        return None
    lowered = [token.strip("'").lower() for token in tokens]
    if lowered[0] in _QUESTION_STARTS:
        return None
    if any(token in {"unknown", "stranger", "nobody", "someone",
                     "somebody", "nothing"} for token in lowered):
        return None
    display = []
    for token in tokens:
        if any(char.isupper() for char in token):
            display.append(token)
        else:
            display.append(token[:1].upper() + token[1:])
    return " ".join(display)[:40]


def record_wav(path, seconds, device):
    """Record one clean mono 16 kHz clip with arecord."""
    cmd = [
        "arecord", "-D", device or "default", "-f", "S16_LE",
        "-r", "16000", "-c", "1", "-q", "-d", str(max(2, int(seconds))),
        str(path),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        detail = detail[-1] if detail else f"arecord exited {proc.returncode}"
        raise EnrollmentError(f"microphone capture failed: {detail}")
    try:
        if os.path.getsize(path) < 1000:
            raise EnrollmentError("microphone returned an empty recording")
    except OSError as exc:
        raise EnrollmentError(f"microphone recording was not written: {exc}")


class UnknownEnrollmentCoordinator:
    """Run one ask-then-enroll conversation for an unknown face."""

    IDLE = "idle"
    AWAITING_NAME = "awaiting_name"
    CAPTURING = "capturing"

    def __init__(self, host, *, face_enroller=None, recorder=None,
                 speaker_factory=None, thread_factory=None, face_dir=None,
                 clock=None):
        self.host = host
        self._face_enroller_fn = face_enroller
        self._recorder = recorder or record_wav
        self._speaker_factory = speaker_factory
        self._thread_factory = thread_factory or (
            lambda fn, *args: threading.Thread(
                target=fn, args=args, daemon=True,
                name="sepian-enrollment").start())
        self._face_dir = face_dir
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._phase = self.IDLE
        self._name = None
        self._started_at = 0.0
        self._last_result = {}
        self._voice_was_running = False

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------
    @property
    def phase(self):
        with self._lock:
            return self._phase

    @property
    def awaiting_name(self):
        return self.phase == self.AWAITING_NAME

    @property
    def busy(self):
        return self.phase != self.IDLE

    def status(self):
        with self._lock:
            return {
                "phase": self._phase,
                "name": self._name,
                "awaiting_name": self._phase == self.AWAITING_NAME,
                "capturing": self._phase == self.CAPTURING,
                "last_result": dict(self._last_result),
            }

    # ------------------------------------------------------------------
    # Conversation
    # ------------------------------------------------------------------
    def start(self):
        """Ask who the unknown person is. Returns True if the question won."""
        with self._lock:
            if self._phase != self.IDLE:
                return False
            self._phase = self.AWAITING_NAME
            self._name = None
            self._started_at = self._clock()
        question = "I don't recognise you. What's your name?"
        print("[ENROLL] unknown face -> asking for a name", flush=True)
        try:
            self._speak(question, on_end=self._activate_listen)
        except Exception as exc:
            print(f"[ENROLL] could not ask for a name: {exc}", flush=True)
            with self._lock:
                self._phase = self.IDLE
            return False
        return True

    def handle_text(self, text, speaker=None):
        """Consume a name reply. Returns True when the turn is ours.

        A stale unanswered question is allowed to expire.  After the timeout
        the text goes to the normal assistant path instead of trapping every
        later message in the enrollment prompt.
        """
        with self._lock:
            if self._phase != self.AWAITING_NAME:
                return False
            started = self._started_at
        if self._clock() - started > NAME_TIMEOUT_SECONDS:
            print("[ENROLL] name question timed out; releasing the turn",
                  flush=True)
            self._finish()
            return False
        raw = _normalise_text(text)
        if not raw:
            return True
        self._display("User", raw)
        if is_cancel_reply(raw):
            print(f"[ENROLL] cancelled by reply: {raw[:60]!r}", flush=True)
            self._finish()
            self._speak("Okay. I won't enroll you.")
            return True
        name = parse_enrollment_name(raw)
        if not name:
            print(f"[ENROLL] no usable name in {raw[:60]!r}", flush=True)
            self._speak(
                "I didn't catch a name. Please tell me just your name.",
                on_end=self._activate_listen)
            return True
        existing = self._existing_identity(name)
        if existing:
            print(f"[ENROLL] refusing existing profile {existing!r}",
                  flush=True)
            self._speak(
                f"I already know {existing}. Please tell me a different "
                f"name; I won't overwrite that profile.",
                on_end=self._activate_listen)
            return True

        with self._lock:
            if self._phase != self.AWAITING_NAME:
                return True
            self._phase = self.CAPTURING
            self._name = name
        print(f"[ENROLL] accepted name {name!r}; starting capture", flush=True)
        # Tell the manager immediately so its monitor does not interpret the
        # detector shutdown as "person left and reset the greeting".
        try:
            hook = getattr(self.host, "_enrollment_accepted", None)
            if callable(hook):
                hook(name)
        except Exception as exc:
            print(f"[ENROLL] accepted hook failed: {exc}", flush=True)
        self._speak(
            f"Thank you, {name}. Please look at the camera. I'm going to "
            f"take twenty pictures of your face, then record your voice.")
        try:
            self._thread_factory(self._capture_worker, name)
        except Exception as exc:
            print(f"[ENROLL] could not start capture worker: {exc}", flush=True)
            self._finish()
            hook = getattr(self.host, "_enrollment_start_failed", None)
            if callable(hook):
                try:
                    hook()
                except Exception:
                    pass
            self._speak(f"Sorry, {name}; I couldn't start the enrollment: {exc}")
        return True

    def person_left(self):
        """Cancel an unanswered question when the person walks away."""
        with self._lock:
            if self._phase != self.AWAITING_NAME:
                return
        print("[ENROLL] person left before giving a name; cancelling",
              flush=True)
        self._finish()

    def cancel(self, reason="cancelled"):
        """Cancel any pending enrollment prompt."""
        with self._lock:
            phase = self._phase
        if phase == self.IDLE:
            return
        print(f"[ENROLL] cancel: {reason}", flush=True)
        self._finish()

    # ------------------------------------------------------------------
    # Capture
    # ------------------------------------------------------------------
    def _capture_worker(self, name):
        face_dir = self._face_dir_path()
        before = self._face_files(face_dir)
        face_ok = False
        face_rolled_back = False
        voice_ok = False
        error = None
        new_faces = []
        self._voice_was_running = bool(
            getattr(self._voice(), "running", False))
        resources_started = False
        try:
            # Let the "look at the camera" sentence finish before opening the
            # camera, otherwise the first samples are of somebody listening
            # rather than posing.
            self._wait_tts_idle(30.0)
            if self._voice_was_running:
                self._voice().stop()
                time.sleep(0.35)
            # Mark this before the hook returns: if the manager stopped the
            # detector and then failed halfway through suspending the camera,
            # the finally block still has to put both back.
            resources_started = True
            self._begin_capture_resources()
            time.sleep(0.5)

            print("[ENROLL] capturing 20 face samples", flush=True)
            new_faces = []
            try:
                self._get_face_enroller()(
                    name, samples=FACE_SAMPLES,
                    timeout_s=FACE_TIMEOUT_SECONDS)
                new_faces = sorted(self._face_files(face_dir) - before)
            except Exception:
                # A camera error or a Q-cancel can still leave a partial
                # profile behind.  Remove only this run's files so a retry
                # is not blocked by "that name already exists".
                new_faces = sorted(self._face_files(face_dir) - before)
                self._remove_new_faces(new_faces, face_dir)
                raise
            if len(new_faces) < FACE_SAMPLES:
                self._remove_new_faces(new_faces, face_dir)
                raise EnrollmentError(
                    f"I captured {len(new_faces)} of {FACE_SAMPLES} pictures "
                    f"of your face. Please look straight at the camera and "
                    f"try again.")
            face_ok = True
            print(f"[ENROLL] face captured: {len(new_faces)} samples",
                  flush=True)

            self._speak_wait(
                "Your face is saved. Now I need three short voice samples. "
                "I'll tell you when to speak.")
            wavs = []
            with tempfile.TemporaryDirectory(prefix="sepian-enroll-") as tmp:
                for index in range(VOICE_SAMPLES):
                    self._speak_wait(
                        f"Voice sample {index + 1} of {VOICE_SAMPLES}. "
                        f"Please say: This is my voice.")
                    time.sleep(0.45)
                    wav = Path(tmp) / f"voice-{index + 1}.wav"
                    print(f"[ENROLL] recording voice {index + 1}/"
                          f"{VOICE_SAMPLES}", flush=True)
                    self._record_with_retry(wav)
                    wavs.append(wav)
                speaker = self._make_speaker()
                speaker.enroll(name, wavs, replace=False)
            voice_ok = True
            print("[ENROLL] voice captured and enrolled", flush=True)
        except Exception as exc:
            error = exc
            print(f"[ENROLL] capture failed: {exc}", flush=True)
            traceback.print_exc()
            # Voice is part of the identity, so a face-only result is not
            # "enrolled".  Remove this run's face samples rather than leave
            # a profile that will stop the next attempt from asking again.
            if face_ok and new_faces:
                self._remove_new_faces(new_faces, face_dir)
                face_rolled_back = not any(
                    os.path.exists(path) for path in new_faces)
                if face_rolled_back:
                    print("[ENROLL] removed face profile after voice failure",
                          flush=True)
        finally:
            if resources_started:
                self._end_capture_resources(
                    success=bool(face_ok and voice_ok))
            self._finish()
            self._last_result = {
                "name": name,
                "face": face_ok,
                "face_rolled_back": face_rolled_back,
                "voice": voice_ok,
                "error": str(error) if error else "",
            }

        if face_ok and voice_ok:
            message = (f"All done, {name}. I saved twenty pictures of your "
                       f"face and your voice. I'll recognise you next time.")
        elif face_ok and face_rolled_back:
            message = (
                f"I captured twenty pictures of your face, {name}, but I "
                f"couldn't enroll your voice: {self._short(error)}. I removed "
                f"the face profile so we can try both again.")
        elif face_ok:
            message = (
                f"I saved twenty pictures of your face as {name}, but I "
                f"couldn't remove the incomplete profile or enroll your "
                f"voice: {self._short(error)}. Please ask me to forget this "
                f"profile before trying again.")
        else:
            message = f"I couldn't enroll you, {name}: {self._short(error)}."
        self._speak_wait(message)
        self._restore_voice_listener()

    def _record_with_retry(self, path):
        cfg = self._config()
        device = str(cfg.get("mic_device") or "default")
        try:
            self._recorder(path, VOICE_SECONDS, device)
        except Exception as first:
            print(f"[ENROLL] voice capture failed once ({first}); retrying",
                  flush=True)
            time.sleep(0.6)
            self._recorder(path, VOICE_SECONDS, device)

    # ------------------------------------------------------------------
    # Resource hand-off (manager owns the detector and camera)
    # ------------------------------------------------------------------
    def _begin_capture_resources(self):
        hook = getattr(self.host, "_begin_enrollment_capture", None)
        if not callable(hook):
            raise EnrollmentError("manager cannot pause the camera")
        hook()

    def _end_capture_resources(self, success=False):
        hook = getattr(self.host, "_end_enrollment_capture", None)
        if not callable(hook):
            return
        try:
            try:
                hook(success=success)
            except TypeError:
                hook()
        except Exception as exc:
            print(f"[ENROLL] restoring camera/detector failed: {exc}",
                  flush=True)

    def _restore_voice_listener(self):
        voice = self._voice()
        if not self._voice_was_running or voice is None:
            return
        try:
            voice.start()
            voice.set_mode(voice.ACTIVE_LISTEN)
            print("[ENROLL] voice listener restored", flush=True)
        except Exception as exc:
            print(f"[ENROLL] voice listener restore failed: {exc}", flush=True)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _app(self):
        return getattr(self.host, "_app", None)

    def _tts(self):
        return getattr(self.host, "_tts", None)

    def _voice(self):
        voice = getattr(self.host, "_voice", None)
        if voice is None:
            voice = getattr(self._app(), "voice", None)
        return voice

    def _config(self):
        cfg = getattr(self._app(), "cfg", None)
        return cfg if isinstance(cfg, dict) else {}

    def _display(self, sender, text, system=False):
        app = self._app()
        display = getattr(app, "_display", None)
        if callable(display):
            try:
                display(sender, text, system=system)
            except Exception as exc:
                print(f"[ENROLL] display failed: {exc}", flush=True)

    def _speak(self, text, on_end=None):
        self._display("System", text, system=True)
        tts = self._tts()
        if tts is None:
            if on_end is not None:
                on_end()
            return
        tts.speak(text, on_end=on_end)

    def _speak_wait(self, text, timeout=30.0):
        self._display("System", text, system=True)
        tts = self._tts()
        if tts is None:
            time.sleep(0.2)
            return
        try:
            tts.speak(text)
        except Exception as exc:
            print(f"[ENROLL] speech failed: {exc}", flush=True)
            return
        self._wait_tts_idle(timeout)

    def _wait_tts_idle(self, timeout):
        tts = self._tts()
        if tts is None:
            return
        deadline = self._clock() + max(0.1, float(timeout))
        time.sleep(0.1)
        while self._clock() < deadline:
            busy = getattr(tts, "busy", None)
            queue = getattr(tts, "queue", None)
            busy_now = bool(busy is not None and busy.is_set())
            queued = False
            if queue is not None:
                try:
                    queued = not queue.empty()
                except Exception:
                    queued = False
            if not busy_now and not queued:
                return
            time.sleep(0.1)
        print("[ENROLL] TTS did not become idle; continuing", flush=True)

    def _activate_listen(self):
        voice = self._voice()
        if voice is None:
            return
        try:
            voice.set_mode(voice.ACTIVE_LISTEN)
            voice._active_idle_start = self._clock()
            voice._call("on_wake_word", "[manager] unknown person enrollment")
        except Exception as exc:
            print(f"[ENROLL] could not activate listener: {exc}", flush=True)

    def _finish(self):
        with self._lock:
            self._phase = self.IDLE
            self._name = None

    def _short(self, error):
        text = " ".join(str(error or "unknown error").split())
        return text[:180]

    # ------------------------------------------------------------------
    # Profile lookup and face sample bookkeeping
    # ------------------------------------------------------------------
    def _face_dir_path(self):
        if self._face_dir:
            return os.fspath(self._face_dir)
        from face_recognizer import DEFAULT_FACE_DIR
        return os.environ.get("SEPIAN_FACE_DIR") or DEFAULT_FACE_DIR

    @staticmethod
    def _face_files(face_dir):
        found = set()
        try:
            for entry in os.scandir(face_dir):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                try:
                    for item in os.scandir(entry.path):
                        if item.is_file(follow_symlinks=False):
                            found.add(os.path.join(entry.path, item.name))
                except OSError:
                    continue
        except OSError:
            pass
        return found

    @staticmethod
    def _remove_new_faces(paths, face_dir):
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass
            try:
                parent = os.path.dirname(path)
                if os.path.isdir(parent) and not os.listdir(parent):
                    os.rmdir(parent)
            except OSError:
                pass
        try:
            if os.path.isdir(face_dir) and not os.listdir(face_dir):
                os.rmdir(face_dir)
        except OSError:
            pass

    def _existing_identity(self, name):
        from face_recognizer import profile_people, slugify_person
        slug = slugify_person(name)
        try:
            for person in profile_people(self._face_dir_path()):
                if person.get("name") == slug:
                    return str(person.get("name") or name).replace(
                        "-", " ").title()
        except Exception as exc:
            print(f"[ENROLL] face profile check failed: {exc}", flush=True)
        lowered = name.casefold()
        try:
            speaker = self._make_speaker()
            for profile_name in speaker.list_profiles():
                if str(profile_name).casefold() == lowered:
                    return str(profile_name)
        except Exception as exc:
            print(f"[ENROLL] voice profile check failed: {exc}", flush=True)
        return None

    def _make_speaker(self):
        if self._speaker_factory is not None:
            return self._speaker_factory(self._config())
        from sepian_speaker import SpeakerIdentifier
        return SpeakerIdentifier(self._config())

    def _default_face_enroller(self):
        try:
            from plugins.person_detector import enroll_face
        except ImportError:
            from person_detector import enroll_face
        return enroll_face

    def _get_face_enroller(self):
        if self._face_enroller_fn is not None:
            return self._face_enroller_fn
        enroller = self._default_face_enroller()
        self._face_enroller_fn = enroller
        return enroller
