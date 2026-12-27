#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify the self-improvement reflection loop.

Run:  ./venv/bin/python tests/test_self_improvement.py
No Tk, no model, no network: clock, notebook and chat log live in temp files.
"""

import json
import os
import sys
import tempfile
import types
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import memory
from sepian_app_llm import AppLLM
from supervisor import Supervisor, SELF_IMPROVE_THOUGHT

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


class FakeApp(AppLLM):
    """Just enough of the app for the private reflection turn."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.messages = []
        self.queried = False
        self.emotion_engine = types.SimpleNamespace(state={
            "stability": 0.6, "valence": 0.66, "arousal": 0.63,
            "curiosity": 0.26, "trust": 0.51, "love": 0.50,
        })
        self.supervisor = types.SimpleNamespace(_last_result={
            "acted": True, "whisper": "Check the open goal."})

    def _query_llm(self):
        self.queried = True


def make_supervisor(cfg=None, subconscious=None, clock=None, busy=None):
    clock = clock or Clock()
    injected, notified = [], []
    base_cfg = {
        "supervisor_enabled": True,
        "supervisor_feedback_path": os.path.join(
            tempfile.mkdtemp(), "feedback.jsonl"),
    }
    base_cfg.update(cfg or {})
    sup = Supervisor(
        cfg=base_cfg,
        inject=injected.append,
        notify=notified.append,
        llm=lambda prompt: json.dumps({"act": False}),
        clock=clock,
        subconscious=subconscious,
        busy_provider=busy,
    )
    return sup, injected, clock


print("Supervisor: the self-improvement reflection fires on its timer")

kinds = []
sup, injected, clock = make_supervisor(
    subconscious=lambda whisper, kind="thought": kinds.append(kind))
check(sup.self_improve_enabled, "the loop is on by default")
check(sup.self_improve_interval_s == 10800.0,
      "default interval is three hours", sup.self_improve_interval_s)
r = sup._self_improve_tick(clock())
check(r is None and not kinds,
      "nothing is sent before the interval passes")
clock.advance(3600)
r = sup._self_improve_tick(clock())
check(r is None and not kinds,
      "one hour is still too early for self improvement")
clock.advance(7200)
r = sup._self_improve_tick(clock())
check(r is not None and r.get("acted"), "the round fires at the interval", r)
check(r.get("kind") == "self_improvement" and kinds == ["self_improvement"],
      "the private turn gets the self_improvement kind", (r, kinds))
check(injected and injected[-1] == SELF_IMPROVE_THOUGHT,
      "the whisper reaches his context", injected)
r2 = sup._self_improve_tick(clock())
check(r2 is None, "a second call inside the interval is skipped")

kinds = []
sup, _, clock = make_supervisor(
    cfg={"supervisor_self_improve_enabled": False},
    subconscious=lambda whisper, kind="thought": kinds.append(kind))
clock.advance(100000)
r = sup._self_improve_tick(clock())
check(r is None and not kinds, "the config switch turns the loop off")

kinds = []
busy = [True]
sup, _, clock = make_supervisor(
    subconscious=lambda whisper, kind="thought": kinds.append(kind),
    busy=lambda: busy[0])
clock.advance(20000)
r = sup._self_improve_tick(clock())
check(r is not None and not r.get("acted") and "busy" in r.get("skipped", ""),
      "a busy moment skips the round without losing it", r)
busy[0] = False
r = sup._self_improve_tick(clock())
check(r is not None and r.get("acted") and kinds == ["self_improvement"],
      "the round runs once the busy moment ends", (r, kinds))

print("Reflection: the self-improvement turn is grounded and saves a lesson")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "notebook_path": os.path.join(work, "notebook.md"),
        "log_path": os.path.join(work, "logs"),
        "goals_path": os.path.join(work, "goals.json"),
    }
    os.makedirs(cfg["log_path"])
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    day = now.strftime("%Y-%m-%d")
    with open(os.path.join(cfg["log_path"], f"chat-{day}.jsonl"), "w",
              encoding="utf-8") as fh:
        fh.write(json.dumps(
            {"ts": stamp, "role": "user",
             "content": "No, I wanted the blue one, not the red one."}) + "\n")

    app = FakeApp(cfg)
    app._supervisor_subconscious_turn(
        SELF_IMPROVE_THOUGHT, kind="self_improvement")
    check(app.queried is True, "the private reflection turn starts")
    content = app.messages[-1]["content"] if app.messages else ""
    check("YOUR RECENT ACTIVITY" in content,
          "the activity evidence block is present")
    check("blue one, not the red one" in content,
          "the correction is in the evidence", content[:400])
    check("one short first-person lesson" in content
          and "Personal Thoughts" in content,
          "the instruction asks for one lesson for Personal Thoughts")
    check("no tool calls" in content,
          "the reflection stays plain text")
    check("do not invent events" in content,
          "the reflection is told to stay grounded")

    result = app._save_subconscious_thought(
        "I will check which colour David means before I change a picture.",
        "self_improvement", whisper=SELF_IMPROVE_THOUGHT)
    check(isinstance(result, dict) and result.get("ok"),
          "the reflection saves under My Thoughts", result)
    text = memory.read_notebook(cfg)
    check("## Personal Thoughts" in text, "Personal Thoughts section exists")
    check("I will check which colour David means before I change a picture."
          in text, "the lesson is appended to Personal Thoughts", text)
    check("My subconscious said to me" in text,
          "the whisper is saved with the reflection")
    extras = memory.build_prompt_extras(cfg)
    pt_blocks = [m["content"] for m in extras
                 if "Personal Thoughts" in m.get("content", "")
                 and "colour David means" in m.get("content", "")]
    check(len(pt_blocks) == 1,
          "the lesson is injected into later talks", len(pt_blocks))

print(f"\nfailures: {len(FAILURES)}")
if FAILURES:
    for name in FAILURES:
        print("  - " + name)
sys.exit(1 if FAILURES else 0)
