#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unknown-face enrollment: ask first, then 20 face samples + voice.

No camera, microphone, pyannote model or real detector process is used here.
The coordinator is driven with fakes so the state machine and the rollback
rules can be checked deterministically.
"""
import os
import queue
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import unknown_enrollment as ue  # noqa: E402

# The capture worker has real waits only to spare the microphone and camera;
# with fake devices they just make the suite slow.
ue.time.sleep = lambda *_args, **_kwargs: None

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    if not ok and detail:
        print(f"   detail: {detail}")


class FakeTTS:
    def __init__(self):
        self.busy = threading.Event()
        self.queue = queue.Queue()
        self.spoken = []

    def speak(self, text, on_end=None, **_kwargs):
        self.spoken.append(text)
        if on_end is not None:
            on_end()


class FakeVoice:
    ACTIVE_LISTEN = "active"
    WAKE_LOOP = "wake"

    def __init__(self, running=True):
        self.running = running
        self.mode = self.WAKE_LOOP
        self.events = []
        self._active_idle_start = None

    def stop(self):
        self.running = False
        self.events.append("stop")

    def start(self):
        self.running = True
        self.events.append("start")

    def set_mode(self, mode):
        self.mode = mode
        self.events.append(f"mode:{mode}")

    def get_mode(self):
        return self.mode

    def _call(self, name, *_args):
        self.events.append(name)


class FakeCamera:
    def __init__(self):
        self.events = []

    def suspend(self, reason=""):
        self.events.append("suspend")
        return {"ok": True, "was_suspended": False}

    def resume(self):
        self.events.append("resume")
        return {"ok": True}


class FakeApp:
    def __init__(self, voice):
        self.cfg = {"mic_device": "default"}
        self.voice = voice
        self.displays = []

    def _display(self, sender, text, system=False):
        self.displays.append((sender, text, system))


class FakeHost:
    def __init__(self, voice, tts):
        self._app = FakeApp(voice)
        self._voice = voice
        self._tts = tts
        self._camera_vision = FakeCamera()
        self.events = []

    def _enrollment_accepted(self, name):
        self.events.append(("accepted", name))

    def _enrollment_start_failed(self):
        self.events.append(("start_failed",))

    def _begin_enrollment_capture(self):
        self.events.append(("begin",))

    def _end_enrollment_capture(self, success=True):
        self.events.append(("end", bool(success)))


class FakeFaceEnroller:
    def __init__(self, face_dir, count=20, raise_after=False):
        self.face_dir = Path(face_dir)
        self.count = count
        self.raise_after = raise_after
        self.calls = []

    def __call__(self, name, samples=20, timeout_s=None):
        self.calls.append((name, samples, timeout_s))
        person = self.face_dir / name.lower().replace(" ", "-")
        person.mkdir(parents=True, exist_ok=True)
        for index in range(min(self.count, samples)):
            (person / f"face_{index + 1:04d}.jpg").write_bytes(b"face")
        if self.raise_after:
            raise RuntimeError("camera unplugged")
        return 0


class FakeRecorder:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def __call__(self, path, seconds, device):
        self.calls.append((Path(path), seconds, device))
        if self.fail:
            raise RuntimeError("microphone busy")
        Path(path).write_bytes(b"RIFF" + b"\0" * 2000)


class FakeSpeaker:
    def __init__(self, profiles=None, fail_enroll=False):
        self.profiles = dict(profiles or {})
        self.fail_enroll = fail_enroll
        self.enrolled = []

    def list_profiles(self):
        return {name: {"samples": 1} for name in self.profiles}

    def enroll(self, name, wav_paths, replace=True):
        if self.fail_enroll:
            raise RuntimeError("embedding model unavailable")
        self.enrolled.append((name, list(wav_paths), replace))
        self.profiles[name] = {"samples": len(wav_paths)}
        return {"name": name, "samples": len(wav_paths), "path": "fake"}


def make_coordinator(face_dir, face=None, recorder=None, speaker=None,
                     thread_factory=None):
    tts = FakeTTS()
    voice = FakeVoice()
    host = FakeHost(voice, tts)
    face = face or FakeFaceEnroller(face_dir)
    recorder = recorder or FakeRecorder()
    speaker = speaker or FakeSpeaker()
    coord = ue.UnknownEnrollmentCoordinator(
        host,
        face_enroller=face,
        recorder=recorder,
        speaker_factory=lambda _cfg: speaker,
        thread_factory=thread_factory or (
            lambda fn, *args: fn(*args)),
        face_dir=face_dir,
    )
    return coord, host, tts, voice, face, recorder, speaker


# --------------------------------------------------------------------- #
# 1. Name parsing
# --------------------------------------------------------------------- #
check("parse: plain name", ue.parse_enrollment_name("David") == "David")
check("parse: I'm David", ue.parse_enrollment_name("I'm David.") == "David")
check("parse: my name is Mary Jane",
      ue.parse_enrollment_name("my name is Mary Jane") == "Mary Jane")
check("parse: call me Dave", ue.parse_enrollment_name("call me Dave") == "Dave")
check("parse: question rejected",
      ue.parse_enrollment_name("Who are you?") is None)
check("parse: long sentence rejected",
      ue.parse_enrollment_name("I do not want to do this right now") is None)
check("parse: empty rejected", ue.parse_enrollment_name("") is None)
check("cancel: skip", ue.is_cancel_reply("Skip, please"))
check("cancel: no thanks", ue.is_cancel_reply("No thanks"))
check("cancel: normal name is not cancel",
      not ue.is_cancel_reply("David"))

# --------------------------------------------------------------------- #
# 2. Happy path: asks first, captures exactly 20, records three clips
# --------------------------------------------------------------------- #
with tempfile.TemporaryDirectory() as tmp:
    face_dir = os.path.join(tmp, "face_profiles")
    coord, host, tts, voice, face, recorder, speaker = make_coordinator(
        face_dir)
    check("start: asks who it is", coord.start() is True)
    check("start: phase awaiting name", coord.awaiting_name)
    check("start: name question spoken",
          "what's your name" in " ".join(tts.spoken).lower())
    check("start: listener activated on question end",
          voice.mode == voice.ACTIVE_LISTEN)
    check("start: user text consumed", coord.handle_text("I'm David") is True)
    check("happy: phase idle after capture", coord.phase == coord.IDLE)
    check("happy: exactly one face-enroller call", len(face.calls) == 1)
    check("happy: face-enroller asked for 20 samples",
          face.calls[0][1] == 20, f"calls={face.calls}")
    check("happy: 20 face files on disk",
          len(ue.UnknownEnrollmentCoordinator._face_files(face_dir)) == 20)
    check("happy: three voice recordings", len(recorder.calls) == 3,
          f"calls={len(recorder.calls)}")
    check("happy: each voice clip is six seconds",
          all(call[1] == 6 for call in recorder.calls))
    check("happy: voice profile enrolled once", len(speaker.enrolled) == 1)
    check("happy: voice profile uses three wavs",
          len(speaker.enrolled[0][1]) == 3)
    check("happy: voice profile keeps the name",
          speaker.enrolled[0][0] == "David")
    check("happy: manager freed the camera",
          ("begin",) in host.events)
    check("happy: manager restored resources with success",
          ("end", True) in host.events, f"events={host.events}")
    check("happy: listener stopped then restarted",
          "stop" in voice.events and "start" in voice.events)
    check("happy: success announced",
          any("saved twenty pictures" in line.lower() for line in tts.spoken))

# --------------------------------------------------------------------- #
# 3. Existing face or voice profile is never overwritten
# --------------------------------------------------------------------- #
with tempfile.TemporaryDirectory() as tmp:
    face_dir = os.path.join(tmp, "face_profiles")
    os.makedirs(os.path.join(face_dir, "david"))
    Path(face_dir, "david", "face_0001.jpg").write_bytes(b"face")
    coord, host, tts, voice, face, _rec, _sp = make_coordinator(face_dir)
    coord.start()
    check("duplicate face: reply consumed", coord.handle_text("David") is True)
    check("duplicate face: still awaiting a different name",
          coord.awaiting_name)
    check("duplicate face: capture never started", face.calls == [])
    check("duplicate face: asks for another name",
          any("already know" in line.lower() for line in tts.spoken))

with tempfile.TemporaryDirectory() as tmp:
    face_dir = os.path.join(tmp, "face_profiles")
    speaker = FakeSpeaker({"Alex": {"samples": 1}})
    coord, host, tts, voice, face, _rec, _sp = make_coordinator(
        face_dir, speaker=speaker)
    coord.start()
    coord.handle_text("Alex")
    check("duplicate voice: still awaiting a different name",
          coord.awaiting_name)
    check("duplicate voice: capture never started", face.calls == [])

# --------------------------------------------------------------------- #
# 4. Invalid answer, cancellation, person leaving, start failure
# --------------------------------------------------------------------- #
with tempfile.TemporaryDirectory() as tmp:
    face_dir = os.path.join(tmp, "face_profiles")
    coord, host, tts, voice, face, _rec, _sp = make_coordinator(face_dir)
    coord.start()
    check("invalid: reply consumed", coord.handle_text("Who are you?") is True)
    check("invalid: still waiting for a name", coord.awaiting_name)
    check("invalid: capture not started", face.calls == [])
    check("invalid: asks again",
          any("didn't catch" in line.lower() for line in tts.spoken))

with tempfile.TemporaryDirectory() as tmp:
    face_dir = os.path.join(tmp, "face_profiles")
    coord, host, tts, voice, face, _rec, _sp = make_coordinator(face_dir)
    coord.start()
    coord.handle_text("No thanks")
    check("cancel: phase idle", coord.phase == coord.IDLE)
    check("cancel: no capture", face.calls == [] and host.events == [])

    coord.start()
    coord.person_left()
    check("person left: pending question cancelled", coord.phase == coord.IDLE)

with tempfile.TemporaryDirectory() as tmp:
    face_dir = os.path.join(tmp, "face_profiles")

    def broken_worker(_fn, *_args):
        raise RuntimeError("no thread")

    coord, host, tts, voice, face, _rec, _sp = make_coordinator(
        face_dir, thread_factory=broken_worker)
    coord.start()
    coord.handle_text("David")
    check("worker start failure: phase idle", coord.phase == coord.IDLE)
    check("worker start failure: manager guard released",
          ("start_failed",) in host.events)
    check("worker start failure: no capture", face.calls == [])

# --------------------------------------------------------------------- #
# 5. Partial face capture is removed; voice failure rolls the face back
# --------------------------------------------------------------------- #
with tempfile.TemporaryDirectory() as tmp:
    face_dir = os.path.join(tmp, "face_profiles")
    face = FakeFaceEnroller(face_dir, count=4)
    coord, host, tts, voice, face, recorder, speaker = make_coordinator(
        face_dir, face=face)
    coord.start()
    coord.handle_text("David")
    check("partial face: phase idle", coord.phase == coord.IDLE)
    check("partial face: partial files removed",
          ue.UnknownEnrollmentCoordinator._face_files(face_dir) == set())
    check("partial face: no voice recording", recorder.calls == [])
    check("partial face: no voice profile", speaker.enrolled == [])
    check("partial face: resources restored as failed",
          ("end", False) in host.events)

with tempfile.TemporaryDirectory() as tmp:
    face_dir = os.path.join(tmp, "face_profiles")
    speaker = FakeSpeaker()
    recorder = FakeRecorder(fail=True)
    coord, host, tts, voice, face, recorder, speaker = make_coordinator(
        face_dir, recorder=recorder, speaker=speaker)
    coord.start()
    coord.handle_text("David")
    check("voice failure: phase idle", coord.phase == coord.IDLE)
    check("voice failure: face profile rolled back",
          ue.UnknownEnrollmentCoordinator._face_files(face_dir) == set())
    check("voice failure: no voice profile", speaker.enrolled == [])
    check("voice failure: resources restored as failed",
          ("end", False) in host.events)
    check("voice failure: says the face profile was removed",
          any("removed the face profile" in line.lower()
              for line in tts.spoken))

# --------------------------------------------------------------------- #
# 6. App/manager wiring and the detector timeout
# --------------------------------------------------------------------- #
mgr_src = open(os.path.join(ROOT, "plugins", "manager_plugin.py")).read()
check("wiring: manager creates the coordinator",
      "UnknownEnrollmentCoordinator(self)" in mgr_src)
check("wiring: manager asks only for an unknown face",
      "not self._last_face_name" in mgr_src
      and "self._enrollment.start()" in mgr_src)
check("wiring: manager exposes the reply hook",
      "def handle_enrollment_reply" in mgr_src)
check("wiring: manager frees/restores camera for capture",
      "def _begin_enrollment_capture" in mgr_src
      and "def _end_enrollment_capture" in mgr_src)
check("wiring: manager ignores person-left while enrolling",
      "_enrolling" in mgr_src.split("if not exists:")[1]
      .split("continue")[0])
check("wiring: unknown identity must stay stable before asking",
      "UNKNOWN_STABLE_SECONDS" in mgr_src
      and "unknown_for < self.UNKNOWN_STABLE_SECONDS" in mgr_src)

# A real ManagerPlugin instance has heavy __init__ side effects (detector
# process, monitor thread), so build the object directly and exercise the two
# methods the coordinator calls.
from plugins import manager_plugin as mp  # noqa: E402


class FakeEnrollment:
    def __init__(self, start_result=True):
        self.start_result = start_result
        self.starts = 0

    def start(self):
        self.starts += 1
        return self.start_result


class AliveProc:
    def poll(self):
        return None


mgr = object.__new__(mp.ManagerPlugin)
mgr._app = type("A", (), {"cfg": {}})()
mgr._tts = FakeTTS()
mgr._voice = FakeVoice()
mgr._head = None
mgr._last_face_name = None
mgr._enrollment = FakeEnrollment(True)
mgr._auto_enroll_unknown = True
mgr._enrollment_suppress_until = 0.0
mgr._enrolling = False
mgr._greeted = False
mgr._pending_detection = False
mgr._mode = "wake"
mgr._lock = threading.Lock()
mgr._camera_vision = None
mgr._describe_camera_scene = lambda: (_ for _ in ()).throw(
    AssertionError("unknown face should not describe the scene first"))
mgr._greet_and_listen()
check("manager: unknown detection asks for a name",
      mgr._enrollment.starts == 1)

mgr._last_face_name = "David"
mgr._enrollment = FakeEnrollment(True)
mgr._describe_camera_scene = lambda: None
mgr._greet_and_listen()
check("manager: a known face is never asked to enroll",
      mgr._enrollment.starts == 0)

# Success suppresses a duplicate prompt during detector settling; failure
# leaves the next visit free to try again.
for success, expect_suppressed in ((False, False), (True, True)):
    mgr2 = object.__new__(mp.ManagerPlugin)
    mgr2._camera_vision = FakeCamera()
    mgr2._camera_was_suspended = False
    mgr2._detector_proc = AliveProc()
    mgr2._user_enabled = True
    mgr2._enrollment_suppress_until = 0.0
    mgr2._enrolling = True
    mgr2._greeted = False
    mgr2._lock = threading.Lock()
    mgr2._start_detector = lambda: None
    mgr2._end_enrollment_capture(success=success)
    check(f"manager: end(success={success}) restores camera",
          mgr2._camera_vision.events == ["resume"])
    check(f"manager: end(success={success}) suppression is correct",
          (mgr2._enrollment_suppress_until > time.time())
          is expect_suppressed)
    check(f"manager: end(success={success}) releases the monitor guard",
          mgr2._enrolling is False and mgr2._greeted is True)

app_voice = open(os.path.join(ROOT, "sepian_app_voice.py")).read()
app_llm = open(os.path.join(ROOT, "sepian_app_llm.py")).read()
app_core = open(os.path.join(ROOT, "sepian_app_core.py")).read()
check("wiring: spoken names are intercepted",
      'enrollment_reply(cmd_text, speaker)' in app_voice
      and '_handle_enrollment_reply' in app_voice)
check("wiring: typed names are intercepted",
      'enrollment_reply(text)' in app_llm
      and '_handle_enrollment_reply' in app_llm)
check("wiring: helper reaches the manager",
      'get_plugin("manager")' in app_core
      and "handle_enrollment_reply" in app_core)

det_src = open(os.path.join(ROOT, "plugins", "person_detector.py")).read()
check("detector: enrollment accepts a timeout",
      "timeout_s=None" in det_src and "Enrollment timed out" in det_src)

failed = [name for name, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
print("ALL PASS")
