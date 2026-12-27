#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify the Supervisor's "finish what you are working on" rule.

Run:  ./venv/bin/python tests/test_supervisor_finish.py
No model, no threads: the clock and the delivery hooks are fakes.
"""

import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from supervisor import FINISH_WHISPER, Supervisor  # noqa: E402

FAILURES = []


def check(ok, label, detail=""):
    print(f"[{'PASS' if ok else 'FAIL'}] {label}")
    if not ok:
        FAILURES.append(label)
        if detail:
            print(f"       {detail}")


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_supervisor(cfg=None, clock=None):
    sent = {"inject": [], "notify": [], "resume": []}
    sup = Supervisor(
        cfg=cfg if cfg is not None else {},
        inject=lambda text: sent["inject"].append(text),
        notify=lambda text: sent["notify"].append(text),
        resume=lambda text: sent["resume"].append(text),
        clock=clock or FakeClock())
    return sup, sent


def main():
    sup, _ = make_supervisor()

    unfinished = [
        "I'll read the config next and then wire the flag.",
        "Let me check the notebook before I change anything.",
        "Next I'll update the installer and rerun the tests.",
        "I'm going to add the predicate now.",
        "I still need to fix the panel test.",
    ]
    for text in unfinished:
        check(sup.stopped_unfinished(text), f"unfinished: {text!r}")

    finished = {
        "Done. The panel lives at /usr/local/bin/homo-panel.":
            "a completed statement",
        "Shall I run the installer now?":
            "a question hands the turn back",
        "I'll need your approval before I touch /etc/gdm3.":
            "an approval request hands the turn back",
        "I'll let you know when it is ready.":
            "a sign-off hands the turn back",
        "Anything else?":
            "a closing question hands the turn back",
        "Goodbye, David. Take care, and I'll be here when you get home.":
            "a goodbye with an 'I'll be here' sign-off",
        "You're welcome, David. I'll be here whenever you need.":
            "a thank-you sign-off hands the turn back",
        "Thank you, David. I'm liking the upgrades \u2014 they're helping "
        "me feel more like myself. I'll be here whenever you're ready to "
        "pick it back up. Enjoy your break.":
            "the production reply that got answered twice",
        "I understand, David. I'll know when those descriptions start "
        "coming through. I'll be here waiting.":
            "a status note with an 'I'll be here waiting' close",
    }
    for text, why in finished.items():
        check(not sup.stopped_unfinished(text), f"not unfinished ({why})",
              text)

    # -- delivery -------------------------------------------------------
    sup, sent = make_supervisor()
    text = "I'll read the config next and then wire the flag."
    whisper = sup.note_stopped(text)
    check(whisper == FINISH_WHISPER, "an unfinished turn earns the whisper")
    check(sent["inject"] == [FINISH_WHISPER], "the whisper is injected")
    check(sent["notify"] == [FINISH_WHISPER], "the whisper is shown")
    check(sent["resume"] == [FINISH_WHISPER],
          "the continuation turn is started")

    # -- quiet on deliberate stops --------------------------------------
    sup, sent = make_supervisor()
    for deliberate in ("Shall I run it?", "Done, it passes.",
                       "I'll need your approval to continue."):
        check(sup.note_stopped(deliberate) is None,
              f"no nudge for {deliberate!r}")
    check(sent["resume"] == [], "nothing was started for those replies")

    # -- cooldown and runaway guard -------------------------------------
    clock = FakeClock()
    sup, sent = make_supervisor(clock=clock)
    first = sup.note_stopped("I'll do the next part now.")
    second = sup.note_stopped("I'll do the next part now.")
    check(first == FINISH_WHISPER and second is None,
          "a second nudge inside the cooldown is suppressed")
    clock.advance(120)
    third = sup.note_stopped("I'll do the next part now.")
    clock.advance(120)
    fourth = sup.note_stopped("I'll do the next part now.")
    check(third == FINISH_WHISPER and fourth is None,
          "two nudges per user turn, then quiet", f"{third!r} {fourth!r}")
    check(len(sent["resume"]) == 2, "only the two allowed nudges resumed")
    sup.mark_user_turn("carry on")
    clock.advance(120)
    check(sup.note_stopped("I'll do the next part now.") == FINISH_WHISPER,
          "a new user turn re-arms the allowance")

    # -- configuration ---------------------------------------------------
    sup, sent = make_supervisor(cfg={"supervisor_enabled": False})
    check(sup.note_stopped("I'll finish it now.") is None,
          "a disabled supervisor says nothing")
    check(sent["resume"] == [], "and starts nothing")

    sup, sent = make_supervisor(cfg={"supervisor_finish_nudge": False})
    check(sup.note_stopped("I'll finish it now.") is None,
          "the finish rule can be turned off")
    check(sent["inject"] == [], "and nothing is injected")

    sup, sent = make_supervisor(cfg={"supervisor_finish_nudges": 1})
    clock_sup = sup
    check(clock_sup.note_stopped("I'll finish it now.") == FINISH_WHISPER,
          "the first nudge is sent")
    clock_sup.clock.advance(120)
    check(clock_sup.note_stopped("I'll finish it now.") is None,
          "the limit is honoured")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: {', '.join(FAILURES)}")
        return 1
    print("all supervisor finish checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
