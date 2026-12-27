#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify mood-driven initiative and whisper feedback learning.

Run:  ./venv/bin/python tests/test_supervisor_mood_feedback.py
No Tk, no model, no network: clock, RNG, mood state and feedback file are
all local fakes/temp files.
"""

import json
import os
import sys
import tempfile
import threading

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from supervisor import Supervisor

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class Rng:
    def __init__(self, values):
        self.values = list(values)
        self.i = 0

    def random(self):
        v = self.values[min(self.i, len(self.values) - 1)]
        self.i += 1
        return v


class Recorder:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def __call__(self, prompt):
        self.calls += 1
        return self.reply


def act(whisper="Finish the pending deb build.", urgency=0.7):
    return json.dumps({"act": True, "urgency": urgency,
                       "whisper": whisper, "reason": "open loop"})


def make(reply, cfg=None, state=None, rng=None, speak=None, clock=None,
         mood_update=None, subconscious=None):
    clock = clock or Clock()
    injected, notified = [], []
    llm = Recorder(reply)
    base_cfg = {
        "supervisor_enabled": True,
        "supervisor_feedback_path": os.path.join(
            tempfile.mkdtemp(), "feedback.jsonl"),
    }
    base_cfg.update(cfg or {})
    sup = Supervisor(
        cfg=base_cfg,
        state_provider=(lambda: state) if state is not None else None,
        inject=injected.append,
        notify=notified.append,
        llm=llm,
        speak=speak,
        rng=rng,
        clock=clock,
        mood_update=mood_update,
        subconscious=subconscious,
    )
    return sup, llm, injected, notified, clock


print("Mood: the speak factor follows curiosity, trust and stability")

sup, _, _, _, _ = make(act())
check(sup.mood_speak_factor(urgency=None) == 1.0,
      "missing mood is neutral", sup.mood_speak_factor(urgency=None))

high = sup.mood_speak_factor(
    state={"curiosity": 1.0, "trust": 1.0, "stability": 1.0},
    urgency=None)
low = sup.mood_speak_factor(
    state={"curiosity": 0.0, "trust": 0.0, "stability": 0.2},
    urgency=None)
neutral = sup.mood_speak_factor(
    state={"curiosity": 0.5, "trust": 0.5, "stability": 1.0},
    urgency=None)
check(high > neutral > low,
      "high curiosity/trust raises the factor, stress lowers it",
      (high, neutral, low))
check(high == 2.0 and abs(low - 0.2) < 1e-9,
      "the factor is clamped to 0.2..2.0", (high, low))

low_trust = sup.mood_speak_factor(
    state={"curiosity": 0.5, "trust": 0.1, "stability": 1.0}, urgency=None)
high_trust = sup.mood_speak_factor(
    state={"curiosity": 0.5, "trust": 0.9, "stability": 1.0}, urgency=None)
check(high_trust > neutral > low_trust,
      "low trust makes him more hesitant, high trust more open",
      (low_trust, neutral, high_trust))

calm = sup.mood_speak_factor(state={"curiosity": 0.5, "trust": 0.5,
                                    "stability": 1.0}, urgency=0.0)
mid = sup.mood_speak_factor(state={"curiosity": 0.5, "trust": 0.5,
                                   "stability": 1.0}, urgency=0.5)
urgent = sup.mood_speak_factor(state={"curiosity": 0.5, "trust": 0.5,
                                      "stability": 1.0}, urgency=1.0)
check(calm < mid < urgent,
      "urgency nudges the speak odds upward", (calm, mid, urgent))

print("Mood: the same roll speaks at high mood and stays quiet at low mood")

spoken = []
sup, _, _, _, clock = make(
    act(urgency=0.5),
    state={"curiosity": 1.0, "trust": 1.0, "stability": 1.0},
    rng=Rng([0.5, 0.45]), speak=spoken.append)
clock.advance(2000)
r = sup.tick()
check(r.get("acted") and r.get("spoke") and spoken,
      "high curiosity/trust takes the floor", r)

spoken = []
sup, _, _, _, clock = make(
    act(urgency=0.5),
    state={"curiosity": 0.0, "trust": 0.0, "stability": 0.2},
    rng=Rng([0.5, 0.45]), speak=spoken.append)
clock.advance(2000)
r = sup.tick()
check(r.get("acted") and not r.get("spoke") and not spoken,
      "low curiosity/trust/stability leaves only a note", r)

spoken = []
sup, _, _, _, clock = make(
    act(urgency=0.7), rng=Rng([1.0, 0.999]), speak=spoken.append)
clock.advance(2000)
r = sup.tick()
check(r.get("spoke"), "the configured top bound still always speaks", r)

print("Curiosity: an idle Adam can still speak on his own")

# Idle subconscious thoughts fire every few minutes on their own timers.
# They must not hold the whisper cooldown, or the real whisper tick can
# never run and curiosity never reaches an unprompted turn.
thoughts = []
spoken = []
sup, llm, injected, _, clock = make(
    act(urgency=0.5),
    state={"curiosity": 1.0, "trust": 1.0, "stability": 1.0},
    rng=Rng([0.5, 0.45]), speak=spoken.append,
    subconscious=lambda whisper, kind="thought": thoughts.append(kind))
r = None
for _ in range(45):
    clock.advance(60)
    r = sup.tick()
    if r.get("spoke"):
        break
check(thoughts, "idle subconscious thoughts still fire", thoughts)
check(r and r.get("spoke") and spoken and llm.calls >= 1,
      "high curiosity still lets him take the floor after idle thoughts",
      (r, llm.calls))
check(injected and injected[-1] == "Finish the pending deb build.",
      "the curious whisper reaches his context", injected)

thoughts = []
spoken = []
sup, llm, injected, _, clock = make(
    act(urgency=0.5),
    state={"curiosity": 0.0, "trust": 0.0, "stability": 0.2},
    rng=Rng([0.5, 0.45]), speak=spoken.append,
    subconscious=lambda whisper, kind="thought": thoughts.append(kind))
whisper_result = None
for _ in range(45):
    clock.advance(60)
    r = sup.tick()
    if r.get("acted") and not r.get("source"):
        whisper_result = r
        break
check(whisper_result is not None and llm.calls >= 1,
      "low curiosity still gets a whisper evaluation", whisper_result)
check(whisper_result and whisper_result.get("acted")
      and not whisper_result.get("spoke") and not spoken,
      "but low curiosity leaves only a note", (whisper_result, spoken))

print("Mood: a high-urgency whisper spikes arousal and dents stability")

state = {"stability": 0.8, "arousal": 0.4}
updates = []


def mood_update(vector, value):
    updates.append((vector, round(value, 4)))
    state[vector] = value


spoken = []
sup, _, _, _, clock = make(
    act(urgency=0.9), state=state, mood_update=mood_update,
    rng=Rng([1.0, 0.0]), speak=spoken.append)
clock.advance(2000)
r = sup.tick()
check(r.get("acted"), "the urgent whisper was accepted", r)
check(state["arousal"] > 0.4,
      "arousal rose after the urgent whisper", state["arousal"])
check(state["stability"] < 0.8,
      "stability fell after the urgent whisper", state["stability"])
shift = r.get("mood_shift") or {}
check(shift.get("arousal", 0) > 0 and shift.get("stability", 0) < 0,
      "the result reports the mood shift", shift)
check(any(v == "arousal" for v, _ in updates)
      and any(v == "stability" for v, _ in updates),
      "both vectors went through the engine setter", updates)

state = {"stability": 0.8, "arousal": 0.4}
sup, _, _, _, clock = make(
    act(urgency=0.2), state=state, mood_update=mood_update,
    rng=Rng([1.0, 0.0]), speak=spoken.append)
clock.advance(2000)
r = sup.tick()
check(state == {"stability": 0.8, "arousal": 0.4},
      "a calm whisper leaves the mood alone", state)
check("mood_shift" not in r, "and reports no shift", r)

sup, _, _, _, clock = make(
    act(urgency=0.9), state={"stability": 0.8, "arousal": 0.4},
    rng=Rng([1.0, 0.0]), speak=spoken.append)
clock.advance(2000)
try:
    r = sup.tick()
    check(r.get("acted"), "no mood hook is harmless", r)
except Exception as e:
    check(False, "no mood hook is harmless", e)

print("Feedback: a reply, a timeout and an interrupt are recorded")

with tempfile.TemporaryDirectory() as work:
    path = os.path.join(work, "feedback.jsonl")
    spoken = []
    sup, _, _, _, clock = make(
        act(), cfg={"supervisor_feedback_path": path,
                    "supervisor_feedback_window_s": 60},
        rng=Rng([1.0, 0.0]), speak=spoken.append)
    clock.advance(2000)
    r = sup.tick()
    check(r.get("spoke") and sup.has_pending_feedback(),
          "a spoken whisper waits for feedback", r)
    clock.advance(10)
    sup.mark_user_turn("yes, do that now")
    check(not sup.has_pending_feedback(),
          "a user reply clears the pending whisper")
    summary = sup.feedback_summary()
    check(summary["counts"]["replied"] == 1,
          "the reply is recorded as replied", summary)
    check(summary["total"] == 1 and os.path.exists(path),
          "the row is persisted to the feedback file", summary)
    rows = [json.loads(line) for line in open(path, encoding="utf-8")
            if line.strip()]
    check(rows and rows[-1]["outcome"] == "replied"
          and "Finish the pending deb build." in rows[-1]["whisper"],
          "the row keeps the whisper it judged", rows)

with tempfile.TemporaryDirectory() as work:
    path = os.path.join(work, "feedback.jsonl")
    sup, _, _, _, clock = make(
        act(), cfg={"supervisor_feedback_path": path,
                    "supervisor_feedback_window_s": 60},
        rng=Rng([1.0, 0.0]), speak=lambda text: None)
    clock.advance(2000)
    sup.tick()
    clock.advance(61)
    sup.tick()          # expired at the top of the next tick
    summary = sup.feedback_summary()
    check(summary["counts"]["ignored"] == 1,
          "a timed-out whisper is recorded as ignored", summary)
    check(not sup.has_pending_feedback(),
          "the ignored whisper is no longer pending")

with tempfile.TemporaryDirectory() as work:
    path = os.path.join(work, "feedback.jsonl")
    sup, _, _, _, clock = make(
        act(), cfg={"supervisor_feedback_path": path},
        rng=Rng([1.0, 0.0]), speak=lambda text: None)
    clock.advance(2000)
    sup.tick()
    row = sup.record_feedback("interrupted", text="user interrupted")
    check(row and row["outcome"] == "interrupted",
          "an interrupt is recorded with its row", row)
    check(sup.feedback_summary()["counts"]["interrupted"] == 1,
          "the summary counts the interrupt")

print("Feedback: an interrupt from the Stop path is wired to the supervisor")

from sepian_app_voice import AppVoice


class FakeHead:
    def clear_tts_text(self):
        pass

    def set_state(self, state):
        pass

    def end_tool_wait(self):
        pass


class FakeTTS:
    def stop(self):
        pass


with tempfile.TemporaryDirectory() as work:
    path = os.path.join(work, "feedback.jsonl")
    sup, _, _, _, clock = make(
        act(), cfg={"supervisor_feedback_path": path},
        rng=Rng([1.0, 0.0]), speak=lambda text: None)
    clock.advance(2000)
    sup.tick()
    app = type("FakeApp", (), {})()
    app.cancel_event = threading.Event()
    app.tts = FakeTTS()
    app.plugin_manager = None
    app.supervisor = sup
    app.wake_word = "adam"
    app.head = FakeHead()
    app._set_status = lambda text: None
    AppVoice._interrupt(app)
    check(sup.feedback_summary()["counts"]["interrupted"] == 1,
          "App._interrupt records an interrupted spoken whisper")

print("Feedback: recent outcomes adjust the odds and survive a restart")

with tempfile.TemporaryDirectory() as work:
    path = os.path.join(work, "feedback.jsonl")
    cfg = {"supervisor_feedback_path": path}
    sup, _, _, _, _ = make(act(), cfg=cfg)
    check(sup.feedback_speak_factor() == 1.0,
          "no feedback is neutral")
    sup.record_feedback("replied", whisper="one")
    check(sup.feedback_speak_factor() == 1.0,
          "one row is too few to shift the odds",
          sup.feedback_speak_factor())
    sup.record_feedback("replied", whisper="two")
    check(sup.feedback_speak_factor() > 1.0,
          "two replies raise the speak odds", sup.feedback_speak_factor())
    sup.record_feedback("ignored", whisper="three")
    sup.record_feedback("ignored", whisper="four")
    check(abs(sup.feedback_speak_factor() - 1.0) < 1e-9,
          "a balanced record is neutral again",
          sup.feedback_speak_factor())

    again, _, _, _, _ = make(act(), cfg=cfg)
    check(again.feedback_summary()["total"] == 4,
          "a restarted supervisor reloads the feedback rows",
          again.feedback_summary())
    check(abs(again.feedback_speak_factor() - 1.0) < 1e-9,
          "and learns the same factor after restart",
          again.feedback_speak_factor())

    sup2, _, _, _, _ = make(
        act(), cfg={"supervisor_feedback_path": path + ".neg"})
    sup2.record_feedback("ignored", whisper="a")
    sup2.record_feedback("interrupted", whisper="b")
    check(sup2.feedback_speak_factor() < 1.0,
          "negative outcomes lower the speak odds",
          sup2.feedback_speak_factor())

    # Feedback changes a real draw: base 0.625 at the midpoint draw;
    # with a 0.75 factor it is 0.469, so 0.6 no longer speaks.
    spoken = []
    sup3, _, _, _, clock = make(
        act(urgency=0.5), cfg={"supervisor_feedback_path": path + ".neg"},
        rng=Rng([0.5, 0.6]), speak=spoken.append)
    clock.advance(2000)
    r = sup3.tick()
    check(r.get("acted") and not r.get("spoke"),
          "learned low odds turn the same roll into a note", r)

with tempfile.TemporaryDirectory() as work:
    path = os.path.join(work, "feedback.jsonl")
    sup, _, _, _, clock = make(
        act(), cfg={"supervisor_feedback_path": path,
                    "supervisor_feedback_enabled": False},
        rng=Rng([1.0, 0.0]), speak=lambda text: None)
    clock.advance(2000)
    r = sup.tick()
    check(r.get("spoke") and not sup.has_pending_feedback(),
          "disabled feedback never tracks a pending whisper", r)
    check(sup.record_feedback("replied", whisper="x") is None,
          "disabled feedback refuses to record")
    check(not os.path.exists(path),
          "disabled feedback writes no file")
    check(sup.feedback_speak_factor() == 1.0,
          "disabled feedback stays neutral")
    check(sup.record_feedback("bogus") is None,
          "an unknown outcome is refused")

print("Snapshot: mood and feedback are visible")

sup, _, _, _, clock = make(act(), rng=Rng([1.0, 0.0]),
                           speak=lambda text: None)
clock.advance(2000)
sup.tick()
snap = sup.snapshot()
check("mood factor:" in snap and "feedback factor:" in snap,
      "the snapshot reports the speak factors", snap)
sup.record_feedback("replied", text="thanks")
snap = sup.snapshot()
check("feedback: replied 1" in snap,
      "the snapshot reports the feedback counts", snap)

print(f"\nfailures: {len(FAILURES)}")
if FAILURES:
    for name in FAILURES:
        print("  - " + name)
sys.exit(1 if FAILURES else 0)
