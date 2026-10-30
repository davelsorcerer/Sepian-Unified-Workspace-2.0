#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_detector_toggle.py -- the Detector menu on/off switch.

The OpenCV person detector is the heaviest process Adam runs (~150% of a
core at 15fps on this 4-core box, load average 13), and that CPU
contention is what pushed whisper transcription past realtime during
Messenger calls -- replies then arrived only after hang-up. The toggle
lets David free that CPU without editing config files.

What must hold:

  1. The menu item exists and is a checkbutton bound to
     cfg["person_detector_enabled"].
  2. set_enabled(False) kills the process AND deletes the presence
     signal file -- SIGTERM skips person_detector's own `finally`, so a
     stale file would read as "person still standing there" forever
     (gaze frozen, greeting state stuck, voice held in ACTIVE_LISTEN).
  3. set_enabled(False) is a STANDING DECISION: the revive watchdog
     (_maybe_restart_detector) must not relaunch the detector within
     its 15s window, otherwise the menu would appear to be broken.
  4. set_enabled(True) starts it again.
  5. The choice survives restarts: ManagerPlugin reads
     cfg["person_detector_enabled"] from disk in __init__ (before
     set_app can hand it the app), so a saved OFF does not come back
     ON at boot.
  6. Turning the detector off must never drop an in-progress call back
     to the wake word: the monitor's "person left -> WAKE_LOOP" path
     now checks voice._in_call first.

No real detector process is spawned: _start_detector/_start_monitor are
stubbed on the class for the whole suite.
"""
import ast
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "plugins"))

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    if not ok and detail:
        print(f"   detail: {detail}")


class FakeProc:
    """Stands in for subprocess.Popen of the detector."""

    def __init__(self, alive=True):
        self._alive = alive
        self.terminated = False
        self.returncode = None if alive else 0

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True
        self._alive = False
        self.returncode = 0


# --------------------------------------------------------------------- #
# 1. UI wiring: checkbutton + config key + handler
# --------------------------------------------------------------------- #
ui_src = open(os.path.join(ROOT, "sepian_app_ui.py")).read()
check("ui: 'Person detector' checkbutton in Detector menu",
      'label="Person detector"' in ui_src)
check("ui: bound to cfg person_detector_enabled",
      'self.cfg.get("person_detector_enabled", True)' in ui_src)
check("ui: command is _toggle_person_detector",
      "command=self._toggle_person_detector" in ui_src)

core_src = open(os.path.join(ROOT, "sepian_app_core.py")).read()
check("core: _toggle_person_detector handler exists",
      "def _toggle_person_detector" in core_src)
check("core: handler persists the choice (survives restart)",
      'self.cfg["person_detector_enabled"] = on' in core_src)

defaults_src = open(os.path.join(ROOT, "sepian_defaults.py")).read()
check("defaults: person_detector_enabled default True (today's behaviour)",
      '"person_detector_enabled": True' in defaults_src)

# --------------------------------------------------------------------- #
# 2. Source contracts on the manager plugin
# --------------------------------------------------------------------- #
mgr_path = os.path.join(ROOT, "plugins", "manager_plugin.py")
mgr_src = open(mgr_path).read()
ast.parse(mgr_src)  # must still parse

check("mgr: set_enabled/get_enabled methods",
      "def set_enabled" in mgr_src and "def get_enabled" in mgr_src)
check("mgr: boot reads saved state from disk (before set_app)",
      "def _load_saved_enabled" in mgr_src)
check("mgr: _stop_detector removes the stale signal file",
      "os.remove(self._signal_file)" in mgr_src)
check("mgr: revive watchdog respects the user's off decision",
      "_user_enabled" in mgr_src.split("def _maybe_restart_detector")[1]
      .split("def ")[0])
check("mgr: commands exposed (set_enabled/get_enabled)",
      '"manager:set_enabled"' in mgr_src.split("def get_commands")[1]
      .split("]")[0])
check("mgr: live execute dispatches manager:set_enabled",
      'command == "manager:set_enabled"' in mgr_src)
# The class defines execute() twice; the SECOND one wins (first is dead
# code shadowed by the later def). Assert our dispatch sits in the live
# one — if someone reorders the class, the toggle would silently stop
# responding to manager:set_enabled. (Split on the paren so
# execute_command doesn't count as a third def.)
parts = mgr_src.split("def execute(")
check("mgr: dispatch lives in the live (2nd of shadowed pair) execute",
      len(parts) == 3 and
      'command == "manager:set_enabled"' in parts[2] and
      'command == "manager:set_enabled"' not in parts[1])

check("mgr: monitor's person-left path checks _in_call before WAKE_LOOP",
      "not getattr(self._voice, \"_in_call\", False)" in mgr_src)

# --------------------------------------------------------------------- #
# 3. Behaviour: enable/disable lifecycle with stubbed process control
# --------------------------------------------------------------------- #
import manager_plugin as mp  # noqa: E402  (path set above)

_started = []
mp.ManagerPlugin._start_detector = lambda self: (
    _started.append("start"), setattr(self, "_detector_proc", FakeProc()))[-1]
mp.ManagerPlugin._start_monitor = lambda self: None


def make_plugin(saved_enabled=True):
    """Build a ManagerPlugin with disk/boot side effects stubbed."""
    orig = mp.ManagerPlugin._load_saved_enabled
    mp.ManagerPlugin._load_saved_enabled = lambda self: saved_enabled
    try:
        return mp.ManagerPlugin()
    finally:
        mp.ManagerPlugin._load_saved_enabled = orig


# 5a. boot honours a saved OFF
calls = []
_started[:] = []
p = make_plugin(saved_enabled=False)
check("boot: saved OFF -> detector not started",
      p._detector_proc is None and _started == [],
      f"_started={_started}")
check("boot: _user_enabled False after boot-off", p._user_enabled is False)

# 5b. boot honours a saved ON (today's default)
_started[:] = []
p = make_plugin(saved_enabled=True)
check("boot: saved ON -> detector started",
      isinstance(p._detector_proc, FakeProc) and _started == ["start"])

# 2. OFF kills the process AND clears the presence file
import tempfile  # noqa: E402
tmpdir = tempfile.mkdtemp()
signal = os.path.join(tmpdir, "sepian_person_signal")
with open(signal, "w") as f:
    f.write('{"x": 0.5}')
p._signal_file = signal
res = p.set_enabled(False)
check("set_enabled(False): returns ok",
      isinstance(res, dict) and res.get("ok") is True)
check("set_enabled(False): process terminated",
      p._detector_proc is None)
check("set_enabled(False): stale signal file removed",
      not os.path.exists(signal))

# 3. watchdog must NOT revive it (the 15s auto-restart path)
p._last_detector_restart = 0.0
restarted = []
mp.ManagerPlugin._start_detector = lambda self: restarted.append("revive")
p._maybe_restart_detector()
mp.ManagerPlugin._start_detector = lambda self: (
    _started.append("start"), setattr(self, "_detector_proc", FakeProc()))[-1]
check("watchdog: does NOT revive after a deliberate off",
      restarted == [], f"restarted={restarted}")

# 3b. but it still revives a genuine crash when ON
p2 = make_plugin(saved_enabled=True)
p2._detector_proc = FakeProc(alive=False)  # crashed
p2._last_detector_restart = 0.0
revived = []
mp.ManagerPlugin._start_detector = lambda self: revived.append("revive")
p2._maybe_restart_detector()
mp.ManagerPlugin._start_detector = lambda self: (
    _started.append("start"), setattr(self, "_detector_proc", FakeProc()))[-1]
check("watchdog: still revives a crash while enabled",
      revived == ["revive"], f"revived={revived}")

# 4. ON starts it again
p3 = make_plugin(saved_enabled=False)
p3._detector_proc = FakeProc()
_started[:] = []
mp.ManagerPlugin._start_detector = lambda self: (
    _started.append("start"), setattr(self, "_detector_proc", FakeProc()))[-1]
res = p3.set_enabled(True)
check("set_enabled(True): returns ok and starts",
      res.get("ok") is True and p3._user_enabled is True and
      isinstance(p3._detector_proc, FakeProc))
check("set_enabled(True): _stop_detector was not called on a live proc",
      p3._detector_proc.terminated is False)

# execute() dispatch round-trip (the LLM/plugin-facing surface)
p4 = make_plugin(saved_enabled=True)
r_off = p4.execute("manager:set_enabled", {"enabled": False})
r_get = p4.execute("manager:get_enabled", {})
r_bad = p4.execute("manager:set_enabled", {"enabled": True})  # back on
check("execute: set_enabled off -> ok, get_enabled False",
      r_off.get("ok") is True and r_get.get("enabled") is False)
check("execute: set_enabled on -> ok, get_enabled True",
      r_bad.get("ok") is True and
      p4.execute("manager:get_enabled", {}).get("enabled") is True)
check("execute: unknown command still rejected",
      p4.execute("manager:nope", {}).get("ok") is False)

# 6. persona: off must not break an in-flight call — covered by the
#    source check above (monitor tests _in_call before WAKE_LOOP); also
#    assert set_in_call exists so the guard can't rot if renamed.
tts_src = open(os.path.join(ROOT, "sepian_tts.py")).read()
check("voice: set_in_call / _in_call still present (guard target)",
      "def set_in_call" in tts_src and "_in_call = False" in tts_src)

# --------------------------------------------------------------------- #
failed = [n for n, ok in RESULTS if not ok]
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
if failed:
    print("FAILED:", failed)
    sys.exit(1)
print("ALL PASS")
