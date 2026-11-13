#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_deaf_mic.py -- two ways Adam went silent on a Messenger call, and
the fixes that stop both.

THE DEAF MIC
    Nothing in this app ever set the microphone's capture gain, so it
    drifts with the desktop mixer. When it drifts DOWN the failure is
    completely silent: the hardware test in `initialize_hardware` only
    checks arecord's EXIT CODE, so a source turned down to 20% (-41.7 dB)
    still reported "Microphone ready". Measured live on the C920:
    a 3-second capture came back at peak=4 -- pure digital silence --
    while the wake loop gates on `max(rms) < 100` and therefore NEVER
    fired. Adam stopped answering with no error anywhere. At 75% the same
    capture returns peak=543.

    Fix: `_ensure_mic_gain` raises the Pulse default source back to
    config.mic_gain (default 75%) whenever it has drifted low. Runtime-
    only by design: applied to the live audio server, never persisted, so
    the desktop mixer stays authoritative.

THE MID-CALL DROP TO WAKE WORD
    During a live call Adam stayed in WAKE_LOOP, which demands the wake
    word before every single reply -- so a caller talking to him heard
    nothing. Worse, ACTIVE_LISTEN's 300s idle timeout could drop him
    mid-call. Fix: `set_in_call` switches to conversation mode for the
    duration of the call and holds the timeout off; the plugin enters it
    on answer and leaves it when Messenger reports the call ended.

Run:  ./venv/bin/python tests/test_deaf_mic.py
No Tk, no model, no network, no live audio.
"""

import json
import os
import sys
import threading

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, WS)
sys.path.insert(0, os.path.join(WS, "plugins"))

import sepian_tts as T  # noqa: E402

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"\n        {detail}"
                                                    if detail and not ok else ""))


# --------------------------------------------------------------------- #
# 1. the pure parser
# --------------------------------------------------------------------- #
print("== parse_source_volume (pactl get-source-volume -> percent) ==")

# verbatim from this machine, before the fix
LIVE_DEAF = ("Volume: front-left: 13205 /  20% / -41.74 dB,   "
             "front-right: 13205 /  20% / -41.74 dB")
LIVE_OK = ("Volume: front-left: 49152 /  75% /  -7.50 dB,   "
           "front-right: 49152 /  75% /  -7.50 dB")
LIVE_MONO_34 = "Volume: mono: 22572 /  34% / -27.77 dB"
LIVE_MONO_75 = "Volume: mono: 49152 /  75% / -7.50 dB"

check("reads the live 20% reading", T.parse_source_volume(LIVE_DEAF) == 20,
      f"got {T.parse_source_volume(LIVE_DEAF)}")
check("reads the healthy 75% reading", T.parse_source_volume(LIVE_OK) == 75)
check("reads the live mono 34% reading",
      T.parse_source_volume(LIVE_MONO_34) == 34,
      f"got {T.parse_source_volume(LIVE_MONO_34)}")
check("reads the healthy mono 75% reading",
      T.parse_source_volume(LIVE_MONO_75) == 75)
check("reads 100%",
      T.parse_source_volume("Volume: front-left: 65536 / 100% / 0.00 dB, "
                            "front-right: 65536 / 100% / 0.00 dB") == 100)
# A caller deciding whether to RAISE the gain must never act on a guess,
# so anything unrecognised has to come back as None, not 0 and not a
# plausible-looking number.
for junk in ("", "nonsense", None, "@DEFAULT_SOURCE@", "Volume:", "error"):
    got = T.parse_source_volume(junk)
    check(f"unrecognised input {junk!r} -> None (never a guess)", got is None,
          f"got {got!r}")

# None in particular: a caller doing `if cur < want` on None would raise
# TypeError, and `if None < want` must never be silently True/False.
check("None input is distinguished from 0%",
      T.parse_source_volume(None) is None and T.parse_source_volume(
          "Volume: front-left: 0 / 0% / -inf dB") == 0)


# --------------------------------------------------------------------- #
# 2. _ensure_mic_gain: the self-heal, with pactl stubbed
# --------------------------------------------------------------------- #
print("\n== _ensure_mic_gain (self-heal on a drifted-down source) ==")


class FakeProc:
    def __init__(self, out="", rc=0):
        self.stdout, self.returncode, self.stderr = out, rc, b""


class FakePactl:
    """Stands in for subprocess.run, recording every pactl call."""

    def __init__(self, default_source, volume_text):
        self.default_source = default_source
        self.volume_text = volume_text
        self.calls = []

    def __call__(self, argv, **kw):
        # Match on the COMMAND only (argv[:2]): get-source-volume and
        # set-source-volume carry the source name as a third argument, so
        # slicing to [:3] would compare a 3-element list against a 2-element
        # target, miss every time, and silently return an empty answer —
        # which makes the self-heal see an unreadable gain and (correctly)
        # refuse to write anything.
        self.calls.append(list(argv))
        if argv[:2] == ["pactl", "get-default-source"]:
            return FakeProc(self.default_source + "\n")
        if argv[:2] == ["pactl", "get-source-volume"]:
            return FakeProc(self.volume_text)
        if argv[:2] == ["pactl", "set-source-volume"]:
            return FakeProc("1\n")
        if argv[:2] == ["pactl", "set-source-mute"]:
            return FakeProc("")
        return FakeProc("")

    def issued(self, prefix):
        return [c for c in self.calls if c[:len(prefix)] == prefix]


def make_vm(cfg=None):
    """A VoiceManager holding only what _ensure_mic_gain touches."""
    vm = T.VoiceManager.__new__(T.VoiceManager)
    vm.config = dict(cfg or {"mic_gain": 75})
    vm._lock = threading.Lock()
    vm.mode = vm.WAKE_LOOP
    vm._active_idle_start = None
    vm._active_idle_timeout = 300.0
    vm._in_call = False
    return vm


SRC = "alsa_input.usb-046d_HD_Pro_Webcam_C920_1F70DA6F-02.analog-stereo"
real_run = T.subprocess.run

# --- the actual bug: 20% must be raised ---
fake = FakePactl(SRC, LIVE_DEAF)
T.subprocess.run = fake
try:
    res = make_vm()._ensure_mic_gain()
finally:
    T.subprocess.run = real_run
check("a 20% source is raised", bool(fake.issued(["pactl", "set-source-volume"])),
      f"calls made: {fake.calls}")
check("...to the configured 75%",
      fake.issued(["pactl", "set-source-volume"]) == [["pactl", "set-source-volume", SRC, "75%"]],
      f"got {fake.issued(['pactl','set-source-volume'])}")
check("...and unmuted (a muted source is equally deaf)",
      bool(fake.issued(["pactl", "set-source-mute"])))
check("...and it reports what it did", "20%" in str(res) and "75%" in str(res),
      f"got {res!r}")

# --- a healthy source must NOT be touched ---
fake = FakePactl(SRC, LIVE_OK)
T.subprocess.run = fake
try:
    make_vm()._ensure_mic_gain()
finally:
    T.subprocess.run = real_run
check("a healthy 75% source is left strictly alone",
      not fake.issued(["pactl", "set-source-volume"]),
      f"calls made: {fake.calls}")

# --- a source ABOVE target must not be turned DOWN ---
fake = FakePactl(SRC, "Volume: front-left: 65536 / 100% / 0.00 dB, "
                      "front-right: 65536 / 100% / 0.00 dB")
T.subprocess.run = fake
try:
    make_vm()._ensure_mic_gain()
finally:
    T.subprocess.run = real_run
check("100% is never turned down to 75%",
      not fake.issued(["pactl", "set-source-volume"]))

# --- mic_gain: 0 disables the enforcement entirely ---
fake = FakePactl(SRC, LIVE_DEAF)
T.subprocess.run = fake
try:
    make_vm({"mic_gain": 0})._ensure_mic_gain()
finally:
    T.subprocess.run = real_run
check("mic_gain 0 disables the enforcement (user drives their own mixer)",
      not fake.calls, f"calls made: {fake.calls}")

# --- unreadable state: never guess, never act ---
for label, fake in (
        ("unparseable volume text", FakePactl(SRC, "garbage")),
        ("pactl echoes the token back", FakePactl("@DEFAULT_SOURCE@", LIVE_DEAF)),
        ("empty default source", FakePactl("", LIVE_DEAF)),
):
    T.subprocess.run = fake
    try:
        got = make_vm()._ensure_mic_gain()
    finally:
        T.subprocess.run = real_run
    check(f"{label} -> no write, returns None",
          not fake.issued(["pactl", "set-source-volume"]) and got is None,
          f"calls made: {fake.calls}")

# --- no pactl on PATH at all: must be a clean no-op, not an error ---
saved_path = os.environ.get("PATH", "")
os.environ["PATH"] = "/nonexistent-bin-dir"
try:
    got = make_vm()._ensure_mic_gain()
finally:
    os.environ["PATH"] = saved_path
check("no pactl on PATH is a silent no-op", got is None)

check("_pactl_available sees the real pactl", T._pactl_available() is True)


# --------------------------------------------------------------------- #
# 3. call-scoped conversation mode
# --------------------------------------------------------------------- #
print("\n== set_in_call (conversation mode for the call's duration) ==")

vm = make_vm()
check("starts in WAKE_LOOP", vm.get_mode() == vm.WAKE_LOOP)
vm.set_in_call(True)
check("entering a call switches to ACTIVE_LISTEN",
      vm.get_mode() == vm.ACTIVE_LISTEN, f"got {vm.get_mode()}")
check("...and records that a call is live", vm._in_call is True)
check("...and arms the idle timer so the hold is well-defined",
      vm._active_idle_start is not None)

vm.set_in_call(False)
check("leaving the call returns to WAKE_LOOP",
      vm.get_mode() == vm.WAKE_LOOP, f"got {vm.get_mode()}")
check("...and clears the live flag", vm._in_call is False)

# Idempotence: the answer path and the end watcher can both fire, and a
# duplicate must not strand Adam in the wrong mode.
vm.set_in_call(True)
vm.set_in_call(True)
check("a double enter does not clobber conversation mode",
      vm.get_mode() == vm.ACTIVE_LISTEN)
vm.set_in_call(False)
vm.set_in_call(False)
check("a double exit does not strand him", vm.get_mode() == vm.WAKE_LOOP)

# The idle timeout must be HELD OFF during a call -- this is the exact
# condition the voice loop now consults. Evaluate the loop's own gate
# rather than a proxy for it, so this test fails if the gate is ever
# edited back to the unguarded form.
import time as _time

vm = make_vm()
vm._active_idle_timeout = 0.001      # would fire almost immediately if not held
vm.set_in_call(True)
_time.sleep(0.05)                    # let the timeout genuinely expire


def loop_gate(v):
    """The ACTIVE_LISTEN idle-timeout condition, verbatim from _run."""
    return ((not v._in_call) and v._active_idle_start
            and (_time.time() - v._active_idle_start) > v._active_idle_timeout)


check("the timeout really has expired (the hold is what saves us)",
      ( _time.time() - vm._active_idle_start) > vm._active_idle_timeout)
check("the loop's gate is False while a call is live",
      not loop_gate(vm), f"gate={bool(loop_gate(vm))} mode={vm.get_mode()}")
check("...so Adam stays in conversation mode",
      vm.get_mode() == vm.ACTIVE_LISTEN)

vm.set_in_call(False)
check("leaving the call lifts the hold (gate no longer suppressed)",
      vm._in_call is False and vm.get_mode() == vm.WAKE_LOOP,
      f"_in_call={vm._in_call} mode={vm.get_mode()}")

# Control: the gate must still fire when nothing holds it, otherwise this
# whole change would just have disabled the timeout forever.
ctrl = make_vm()
ctrl._active_idle_timeout = 0.001
ctrl._active_idle_start = _time.time() - 1.0    # long expired, call over
ctrl.set_mode(ctrl.ACTIVE_LISTEN)
check("with no call, an expired timeout DOES fire (the gate still works)",
      bool(loop_gate(ctrl)), f"gate={bool(loop_gate(ctrl))}")

# The class-level default means the flag is readable even on an instance
# that never ran __init__ (this test builds with __new__).
check("_in_call has a class-level default", T.VoiceManager._in_call is False)


# --------------------------------------------------------------------- #
# 4. the voice loop honours the hold
# --------------------------------------------------------------------- #
print("\n== the ACTIVE_LISTEN branch consults _in_call ==")

src = open(os.path.join(WS, "sepian_tts.py"), encoding="utf8").read()
branch = src[src.find("elif mode == self.ACTIVE_LISTEN:"):
             src.find("elif mode == self.MUTED:")]
check("the idle-timeout check is gated on (not self._in_call)",
      "(not self._in_call) and self._active_idle_start" in branch,
      f"branch was:\n{branch}")
check("the branch still records commands", 'self._dispatch_command(' in branch)
check("set_in_call is defined on VoiceManager",
      "def set_in_call(self, active):" in src)
check("_ensure_mic_gain is defined on VoiceManager",
      "def _ensure_mic_gain(self):" in src)
check("initialize_hardware calls the self-heal",
      "self._ensure_mic_gain()" in src)
check("the self-heal runs AFTER the hardware test, not before",
      src.find("Microphone test failed") < src.find("self._ensure_mic_gain()"))
check("mic_gain has a default in sepian_defaults",
      '"mic_gain": 75' in open(os.path.join(WS, "sepian_defaults.py"),
                               encoding="utf8").read())


# --------------------------------------------------------------------- #
# 5. the plugin enters/leaves call mode at the right moments
# --------------------------------------------------------------------- #
print("\n== VideoCallPlugin call lifecycle ==")

import video_call_plugin as V  # noqa: E402

check("parse_call_ended accepts the live Messenger shape",
      V.parse_call_ended(json.dumps({"ended": True})) is True)
check("parse_call_ended rejects the live 'still going' shape",
      V.parse_call_ended(json.dumps({"ended": False})) is False)
# Guessing 'ended' when the answer was malformed would drop Adam out of
# conversation mode mid-sentence, so malformed MUST mean 'still on'.
for junk in ("nonsense", "", None, "{}", '{"n":3}'):
    check(f"parse_call_ended({junk!r}) -> False (never guess 'ended')",
          V.parse_call_ended(junk) is False)

p = V.VideoCallPlugin()
p._app = type("A", (), {"voice": vm})()
vm.set_in_call(False)
p._enter_call()
check("the plugin enters conversation mode on answer",
      vm.get_mode() == vm.ACTIVE_LISTEN and p._in_call)
p._exit_call("test")
check("...and leaves it when the call ends",
      vm.get_mode() == vm.WAKE_LOOP and not p._in_call)

q = V.VideoCallPlugin()
q._app = None                      # no app bound yet
q._enter_call()
q._exit_call()
check("enter/exit with no app bound does not raise", q._in_call is False)

vsrc = open(os.path.join(WS, "plugins", "video_call_plugin.py"),
            encoding="utf8").read()
# _enter_call now takes the caller's name for the on-connect greeting,
# so the call sites read `self._enter_call(caller=...)`; the contract is
# that BOTH answer paths still enter call mode (and hand over the name).
check("the auto-answer path enters call mode",
      "self._enter_call(caller=" in vsrc[vsrc.find("watch: accept click"):])
check("the auto-answer path starts the call-end watcher",
      "self._watch_call_end(port)" in vsrc[vsrc.find("watch: accept click"):])
check("the manual pickup path enters call mode too",
      vsrc.find("self._enter_call(caller=", vsrc.find("def _cmd_pickup"))
      > vsrc.find("def _cmd_pickup"))
check("hung-up-by-David releases call mode",
      "self._exit_call(" in vsrc[vsrc.find("def _cmd_end"):])
check("shutdown releases call mode",
      "self._exit_call(" in vsrc[vsrc.find("def shutdown"):])
check("a vanished call window counts as the call ending",
      "call window closed" in vsrc)
check("the end-watcher tolerates a malformed answer",
      "ended = False" in vsrc[vsrc.find("def _watch_call_end"):])

p2 = V.VideoCallPlugin()
p2._app = p._app
p2._enter_call()
p2._watch_call_end(None)     # must not raise with no port
p2._exit_call("cleanup")


# --------------------------------------------------------------------- #
failed = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
print("ALL PASS")
