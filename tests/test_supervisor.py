#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_supervisor.py -- the Supervisor must decide, and must stay quiet.

Run:  ./venv/bin/python tests/test_supervisor.py
No Tk, no model, no network, no waiting: the clock and the LLM are
injected, so a thirty-minute silence is one line of test.

The bias under test is silence. Every malformed, missing, empty or
repeated reply must end in "do nothing", because a proactive agent that
speaks because of a bug is worse than one that never speaks.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from supervisor import (MAX_WHISPER_CHARS, MODEL_DEFAULT, URL_DEFAULT,
                        Supervisor)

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


class Recorder:
    """Stands in for the model: canned reply, counts calls."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = 0
        self.prompts = []

    def __call__(self, prompt):
        self.calls += 1
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def make(reply, cfg=None, notebook="", clock=None, state=None, rng=None,
         speak=None):
    clock = clock or Clock()
    injected, notified = [], []
    llm = Recorder(reply)
    sup = Supervisor(
        cfg=dict({"supervisor_enabled": True}, **(cfg or {})),
        state_provider=(lambda: state) if state is not None else None,
        notebook_provider=lambda: notebook,
        inject=injected.append,
        notify=notified.append,
        llm=llm,
        speak=speak,
        rng=rng,
        clock=clock,
    )
    return sup, llm, injected, notified, clock


class Rng:
    """Stands in for random.Random: canned draws in order, never seeded."""

    def __init__(self, values):
        self.values = list(values)
        self.i = 0

    def random(self):
        v = self.values[min(self.i, len(self.values) - 1)]
        self.i += 1
        return v


def act(whisper="Finish the pending deb build.", urgency=0.7,
        reason="open loop"):
    return json.dumps({"act": True, "urgency": urgency,
                       "whisper": whisper, "reason": reason})


print("Supervisor: defaults point at the embedding box")

sup, llm, _, _, _ = make(act())
check(sup.model == MODEL_DEFAULT == "gemma4:cloud",
      "the model is the cloud tag peer_relay already uses", sup.model)
check(sup.url == URL_DEFAULT, "with nothing configured it is loopback", sup.url)

sup, _, _, _, _ = make(act(), cfg={"embeddings_url": "http://10.0.0.9:11434"})
check(sup.url == "http://10.0.0.9:11434",
      "the model comes from the embeddings machine by default", sup.url)

sup, _, _, _, _ = make(act(), cfg={"embeddings_url": "http://10.0.0.9:11434",
                                   "supervisor_url": "http://10.0.0.7:11434"})
check(sup.url == "http://10.0.0.7:11434",
      "an explicit supervisor_url still wins", sup.url)

sup, _, _, _, _ = make(act(), cfg={"embeddings_url": "http://10.0.0.9:11434",
                                   "server_url": "http://127.0.0.1:11434"})
check(sup.url == "http://10.0.0.9:11434",
      "the embedding host outranks the chat host", sup.url)
check(sup.silence_s == 1800.0 and sup.cooldown_s == 900.0,
      "a half hour of silence and a quarter hour of cooldown",
      (sup.silence_s, sup.cooldown_s))

print("Supervisor: silence is the default")

sup, llm, injected, _, clock = make(act())
r = sup.tick()
check(r["acted"] is False and "silence" in r["skipped"],
      "no silence, no call to the model", r)
check(llm.calls == 0, "and the model is never contacted", llm.calls)

clock.advance(1799)
r = sup.tick()
check(llm.calls == 0, "one second short of the threshold is still silent",
      r)

clock.advance(2)            # now 1801s of silence
r = sup.tick()
check(llm.calls == 1, "at the threshold the supervisor evaluates once",
      llm.calls)
check(r["acted"] is True, "and acts on a useful whisper", r)
check(injected == ["Finish the pending deb build."],
      "the whisper is injected into Adam's context", injected)

# The prompt must carry the dossier, not the raw conversation.
check("DOSSIER" in llm.prompts[0], "the prompt contains the dossier")
check("\"minutes_since_user\"" in llm.prompts[0],
      "the dossier reports the silence it measured",
      llm.prompts[0][:200])
check("ADAM OPERATING BRIEF" in llm.prompts[0],
      "the supervisor reads its own operating brief")
check("SUPERVISOR — DO NOT FORGET" in llm.prompts[0],
      "the protected Do Not Forget block is injected")
check("point_left" in llm.prompts[0] and "Home Assistant" in llm.prompts[0],
      "the brief names real Adam abilities", llm.prompts[0][:300])
check("You are the Supervisor, not Adam" in llm.prompts[0],
      "the brief carries the supervisor-only safety rule")

print("Supervisor: the model's 'no' is respected")

sup, llm, injected, notified, clock = make(
    json.dumps({"act": False, "urgency": 0, "whisper": "",
                "reason": "user said they were finished"}))
clock.advance(2000)
r = sup.tick()
check(r["acted"] is False and not injected,
      "act=false is never delivered", r)
check(r["reason"] == "user said they were finished",
      "but the reason is kept for the log", r)

# A declined evaluation still starts the cooldown, so a 60 s tick does
# not ask the model again on every wake while the room is silent.
sup, llm, injected, _, clock = make(
    json.dumps({"act": False, "urgency": 0, "whisper": "",
                "reason": "nothing useful yet"}))
clock.advance(2000)
sup.tick()
clock.advance(60)
r = sup.tick()
check(llm.calls == 1 and "cooldown" in r.get("skipped", ""),
      "a declined evaluation is throttled by the cooldown", (llm.calls, r))

print("Supervisor: malformed replies are silence, not a guess")

for label, reply in [
    ("empty", ""),
    ("prose", "Sure! Adam should probably say hello now."),
    ("broken json", '{"act": true, "whisper": '),
    ("json list", "[1, 2, 3]"),
]:
    sup, llm, injected, _, clock = make(reply)
    clock.advance(2000)
    r = sup.tick()
    check(not r["acted"] and not injected,
          f"{label}: nothing is said", r)

sup, llm, injected, _, clock = make(
    json.dumps({"act": True, "whisper": "", "reason": "act but silent"}))
clock.advance(2000)
r = sup.tick()
check(not r["acted"],
      "act=true with an empty whisper is not an action", r)

sup, llm, injected, _, clock = make(json.dumps({"whisper": "no act key"}))
clock.advance(2000)
r = sup.tick()
check(not r["acted"], "a missing act key defaults to silence", r)

print("Supervisor: tolerant parsing (fenced, stringy, overlong)")

fenced = '```json\n' + act() + '\n```'
sup, llm, injected, _, clock = make(fenced)
clock.advance(2000)
r = sup.tick()
check(r["acted"], "a ```json fence is stripped", r)

sup, llm, injected, _, clock = make(
    "Here is my answer:\n" + act() + "\nHope that helps.")
clock.advance(2000)
r = sup.tick()
check(r["acted"], "an embedded JSON block is still found", r)

sup, llm, injected, _, clock = make(
    json.dumps({"act": "true", "urgency": "0.9", "whisper": "stringy bool"}))
clock.advance(2000)
r = sup.tick()
check(r["acted"] and abs(r["urgency"] - 0.9) < 1e-9,
      "a stringified act and urgency are coerced", r)

sup, llm, injected, _, clock = make(act(urgency=42))
clock.advance(2000)
r = sup.tick()
check(r["urgency"] == 1.0, "urgency is clamped to 0..1", r["urgency"])

long = "x" * (MAX_WHISPER_CHARS * 3)
sup, llm, injected, _, clock = make(act(whisper=long))
clock.advance(2000)
r = sup.tick()
check(len(injected[0]) == MAX_WHISPER_CHARS,
      "an essay is trimmed to a whisper", len(injected[0] or ""))

print("Supervisor: it does not nag")

sup, llm, injected, _, clock = make(act())
clock.advance(2000)
sup.tick()
clock.advance(60)                    # well inside the cooldown
r = sup.tick()
check(r["acted"] is False and "cooldown" in r["skipped"],
      "a second whisper inside the cooldown is blocked", r)
check(len(injected) == 1, "only one whisper was delivered", injected)

clock.advance(sup.cooldown_s)        # past cooldown, same words
r = sup.tick()
check(r["acted"] is False and "repeat" in r["skipped"],
      "the same whisper is not repeated", r)

sup, llm, injected, _, clock = make(act(), cfg={"supervisor_max_per_session": 1})
clock.advance(2000)
sup.tick()
clock.advance(2000)
sup._last_whisper_ts = 0.0           # cooldown cleared, cap is what is left
llm.reply = act(whisper="Something completely different.")
r = sup.tick()
check(r["acted"] is False and "session cap" in r["skipped"],
      "the per-session cap stops unprompted speech", r)

sup.mark_user_turn("hello")
check(sup._session_whispers == 0, "a new user turn re-arms the cap")
clock.advance(2000)
r = sup.tick()
check(r["acted"], "and the supervisor may speak again later", r)

print("Supervisor: silence is measured from the user, not from boot")

sup, llm, injected, _, clock = make(act())
clock.advance(5000)
sup.mark_user_turn("still here, keep going")
r = sup.tick()
check(r["acted"] is False and "silence" in r["skipped"],
      "a user turn resets the clock", r)
check(sup._last_user_text == "still here, keep going",
      "the last thing said is on record", sup._last_user_text)

print("Supervisor: a broken model or hook cannot break the app")

sup, llm, injected, _, clock = make(RuntimeError("401 unauthorized"))
clock.advance(2000)
r = sup.tick()
check(r["acted"] is False and not injected,
      "an LLM exception is silence, not a crash", r)

sup, llm, injected, _, clock = make(act())
sup.inject = lambda text: (_ for _ in ()).throw(RuntimeError("boom"))
clock.advance(2000)
try:
    sup.tick()
    check(True, "a broken inject hook is swallowed")
except Exception as e:
    check(False, "a broken inject hook is swallowed", e)

sup, llm, injected, _, clock = make(act())
sup.notebook_provider = lambda: (_ for _ in ()).throw(OSError("no notebook"))
clock.advance(2000)
try:
    r = sup.tick()
    check(r["acted"], "a missing notebook still allows a decision", r)
except Exception as e:
    check(False, "a missing notebook still allows a decision", e)

sup, llm, injected, _, clock = make(act(), cfg={"supervisor_enabled": False})
clock.advance(20000)
r = sup.tick()
check(r["acted"] is False and r["skipped"] == "disabled",
      "supervisor_enabled=False never evaluates", r)
check(llm.calls == 0, "and never contacts the model", llm.calls)

print("Supervisor: the context auditor finds open loops")

notebook = """# Notebook

## Don't Forget

- David's birthday is in May.

## Project

- [ ] publish the deb
- The Android build is blocked on a missing JDK.
- TODO: pin the tunnel hostname
- we had a nice chat about tea
- Waiting on the Xeon server to come back
- disk cleanup is pending
- one more: still need to test on the phone
- seventh open loop needs a bigger cap to appear
"""
sup, llm, injected, _, clock = make(act(), notebook=notebook)
loops = sup.dossier(2000)["open_loops"]
check(len(loops) <= 6, "the dossier caps open loops", loops)
check(len(loops) == 6, "exactly the cap is kept", loops)
check(any("JDK" in x for x in loops), "a blocked item is found", loops)
check(any("Xeon" in x for x in loops), "a waiting-on item is found", loops)
check(not any("nice chat about tea" in x for x in loops),
      "small talk is not an open loop", loops)
check(not any("publish the deb" in x for x in loops),
      "the oldest loop is dropped once the cap is reached", loops)
check(any("phone" in x for x in loops), "the newest loops survive the cap", loops)

sup, llm, _, _, clock = make(act())
check(sup.dossier(0)["open_loops"] == [], "an empty notebook is no loops")

print("Supervisor: the dossier is honest about the machine")

sup, llm, _, _, clock = make(act(), state={"stability": 0.42, "valence": 0.3})
d = sup.dossier(0)
check(d["mood"]["stability"] == 0.42 and d["mood"]["valence"] == 0.3,
      "the emotion engine's state is carried", d["mood"])
check(isinstance(d["health"], dict), "health is a dict", d["health"])
for key in ("ram_used_pct", "disk_used_pct"):
    if key in d["health"]:
        check(0 <= d["health"][key] <= 100, f"{key} is a percentage",
              d["health"][key])
check(d["minutes_since_user"] == 0.0, "zero silence reads as zero", d)
check(d["last_user_message"] == "(none this session)",
      "an empty session says so", d["last_user_message"])

# mood trend needs a few samples to exist at all
sup, llm, _, _, clock = make(act(), state={"stability": 0.9})
for _ in range(6):
    sup.dossier(0)
state = {"stability": 0.2}
sup.state_provider = lambda: state
for _ in range(6):
    sup.dossier(0)
check(sup.dossier(0)["mood"]["trend"] == "destabilising",
      "a falling stability reads as destabilising",
      sup.dossier(0)["mood"])

print("Supervisor: he may take the floor on his own odds")

spoken = []
sup, llm, injected, notified, clock = make(
    act(), rng=Rng([1.0, 0.0]), speak=spoken.append)
clock.advance(2000)
r = sup.tick()
check(r["acted"] and r["spoke"], "a whisper can become a spoken turn", r)
check(spoken == ["Finish the pending deb build."],
      "and the app is handed the words to say", spoken)
check(injected == spoken and notified == spoken,
      "the note is still injected and still shown", (injected, notified))
check("voice: speaks" in sup.snapshot(),
      "the snapshot reports the odds", sup.snapshot())

# Low bound: odds are 1 in 4, and a draw above them leaves only a note.
spoken = []
sup, llm, injected, _, clock = make(
    act(), rng=Rng([0.0, 0.9]), speak=spoken.append)
clock.advance(2000)
r = sup.tick()
check(r["acted"] and not r["spoke"] and spoken == [],
      "a 1-in-4 draw that misses leaves a note instead", r)
check(len(injected) == 1, "but the note still exists", injected)

# High bound: odds are 1 in 1, so even a high draw is beaten.
spoken = []
sup, llm, _, _, clock = make(act(), rng=Rng([1.0, 0.999]),
                             speak=spoken.append)
clock.advance(2000)
r = sup.tick()
check(r["spoke"], "the top of the range always speaks", r)

sup, _, _, _, _ = make(act(), cfg={"supervisor_speak_chance_min": 2.0})
check(sup.speak_chance_min == 1.0 and sup.speak_chance_max == 1.0,
      "odds are clamped to 0..1",
      (sup.speak_chance_min, sup.speak_chance_max))

sup, _, _, _, _ = make(act(), cfg={"supervisor_speak_chance_min": 0.9,
                                   "supervisor_speak_chance_max": 0.1})
check(sup.speak_chance_max == 0.9,
      "the upper bound never drops below the lower one",
      (sup.speak_chance_min, sup.speak_chance_max))

sup, _, _, _, _ = make(act(), cfg={"supervisor_speak_chance_min": "x"})
check(sup.speak_chance_min == 0.25,
      "a malformed odds value falls back to the default",
      sup.speak_chance_min)

# A voice that raises must not lose the note or kill the loop.
def _boom(_text):
    raise RuntimeError("tts exploded")

sup, llm, injected, _, clock = make(act(), rng=Rng([1.0, 0.0]), speak=_boom)
clock.advance(2000)
try:
    r = sup.tick()
    check(r["acted"] and injected,
          "a broken voice is swallowed, the note survives", r)
except Exception as e:
    check(False, "a broken voice is swallowed, the note survives", e)

# No hook at all: every whisper is just a note.
sup, llm, injected, _, clock = make(act(), rng=Rng([1.0, 0.0]))
clock.advance(2000)
r = sup.tick()
check(r["acted"] and not r["spoke"],
      "without a voice the whisper stays a note", r)

print("Supervisor: reporting")

sup, llm, injected, _, clock = make(act())
snap = sup.snapshot()
check("Supervisor (on)" in snap and MODEL_DEFAULT in snap,
      "the snapshot names the model", snap)
check("silence:" in snap, "and the silence clock", snap)
clock.advance(2000)
sup.tick()
snap = sup.snapshot()
check("last: act=True" in snap, "after acting, the snapshot shows it", snap)

print("Supervisor: the background thread runs without a GUI")

sup, llm, injected, _, clock = make(act(), cfg={"supervisor_tick_s": 1})
started = sup.start()
check(started is True, "start() launches the loop")
check(sup.start() is False, "and a second start() is a no-op")
sup.stop()
check(sup._thread is not None and not sup._thread.is_alive(),
      "stop() joins the thread")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for f in FAILURES:
        print("  -", f)
    sys.exit(1)
print("ALL PASS")
