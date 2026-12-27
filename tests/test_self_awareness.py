#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify grounded reflections and the Self History log.

Run:  ./venv/bin/python tests/test_self_awareness.py
No Tk, no model, no network: chat logs, notebook and goals live in temp files.
"""

import json
import os
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta, timezone

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import memory
from sepian_app_llm import AppLLM

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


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


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")


print("Self History: I am answers and reflections keep a dated log")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "notebook_path": os.path.join(work, "notebook.md"),
        "log_path": os.path.join(work, "logs"),
        "self_history_max_chars": 1200,
    }
    r = memory.tool_set_i_am(cfg, "I am Adam, the first Sepian.")
    check(r.get("ok") and r.get("history_added") is True,
          "first I am answer seeds Self History", str(r))
    r = memory.tool_set_i_am(cfg, "I am Adam, the first Sepian.")
    check(r.get("ok") and r.get("history_added") is False,
          "an unchanged answer adds no duplicate", str(r))

    r = memory.tool_set_i_am(cfg, "I am Adam, a Sepian who notices.")
    check(r.get("ok") and r.get("history_added") is True,
          "a changed answer is recorded", str(r))
    text = memory.read_notebook(cfg)
    check("## Self History" in text, "Self History section exists")
    check(text.count("] I am:") == 2,
          "old and new I am answers are both kept",
          str(text.count("] I am:")))
    check("### I am\nI am Adam, a Sepian who notices." in text,
          "the current I am answer still replaces the heading")

    r = memory.tool_add_my_thought(cfg, "First private reflection.",
                                   whisper="Think about today.")
    check(r.get("ok") and r.get("history_added") is True,
          "a reflection is recorded in Self History", str(r))
    r = memory.tool_add_my_thought(cfg, "Second private reflection.",
                                   whisper="Think again.")
    check(r.get("ok") and r.get("history_added") is True,
          "a changed reflection is recorded", str(r))
    r = memory.tool_add_my_thought(cfg, "Second private reflection.",
                                   whisper="Think again.")
    check(r.get("ok") and r.get("history_added") is False,
          "an identical reflection adds no duplicate", str(r))
    text = memory.read_notebook(cfg)
    check(text.count("] Reflection:") == 2,
          "My Thoughts history keeps both reflections",
          str(text.count("] Reflection:")))
    check("### I am\nI am Adam, a Sepian who notices." in text,
          "reflections do not erase the I am answer")

    extras = memory.build_prompt_extras(cfg)
    sh_blocks = [m["content"] for m in extras
                 if "Self History" in m.get("content", "")]
    check(len(sh_blocks) == 1,
          "Self History is injected once into the prompt", str(len(sh_blocks)))
    if sh_blocks:
        block = sh_blocks[0]
        check("I am Adam, the first Sepian." in block
              and "Second private reflection." in block,
              "the injected block carries the history entries")
        check("not current facts" in block,
              "the block warns that older entries are older views")

print("Self History: protected from trim and capped")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "notebook_path": os.path.join(work, "notebook.md"),
        "notebook_max_chars": 900,
        "self_history_max_chars": 500,
    }
    big = "A" * 1200
    body = (
        "# Notebook (last updated 2026-12-18)\n\n"
        "## Big section\n" + big + "\n\n"
        "## My Thoughts\n- old summary\n\n"
        "## Self History\n- [2026-12-18] I am: I am Adam.\n"
    )
    with open(cfg["notebook_path"], "w", encoding="utf-8") as fh:
        fh.write(body)
    trimmed = memory.trim_notebook(cfg, body)
    check("## Self History" in trimmed,
          "Self History survives notebook trimming")
    check("## Big section" not in trimmed,
          "ordinary sections are dropped before protected ones")

    for i in range(12):
        memory.tool_set_i_am(cfg, f"I am Adam, lesson number {i}.")
    text = memory.read_notebook(cfg)
    check("## Self History" in text,
          "Self History survives repeated writes")
    check("lesson number 11" in text,
          "the newest entry stays after the cap")
    check("lesson number 0" not in text,
          "the oldest entries drop once the cap is reached")

print("Reflection evidence: real recent activity, capped and bounded")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "notebook_path": os.path.join(work, "notebook.md"),
        "log_path": os.path.join(work, "logs"),
        "goals_path": os.path.join(work, "goals.json"),
    }
    os.makedirs(cfg["log_path"])
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    old_stamp = (now - timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")
    day = now.strftime("%Y-%m-%d")
    write_jsonl(os.path.join(cfg["log_path"], f"chat-{day}.jsonl"), [
        {"ts": stamp, "role": "user", "content": "Please turn on the desk lamp."},
        {"ts": stamp, "role": "assistant",
         "content": "I turned on the desk lamp."},
        {"ts": stamp, "role": "tool", "content": "",
         "tool": "WizPlugin.turn_on", "args": {"light": "desk"},
         "result_preview": '{"ok": true}'},
        {"ts": stamp, "role": "user",
         "content": "[supervisor] hidden internal instruction"},
        {"ts": old_stamp, "role": "user", "content": "old message"},
    ])
    activity = memory.recent_activity(cfg)
    check("Please turn on the desk lamp." in activity,
          "recent user turn is included", activity)
    check("I turned on the desk lamp." in activity,
          "recent reply is included")
    check("WizPlugin.turn_on" in activity and "desk" in activity,
          "recent tool call and args are included")
    check("ok" in activity, "tool result preview is included")
    check("old message" not in activity, "activity older than the window is left out")
    check("hidden internal instruction" not in activity,
          "supervisor notes are not echoed as conversation")
    capped = memory.recent_activity(cfg, max_messages=1, max_tools=0)
    check("I turned on the desk lamp." in capped,
          "the newest message survives the message cap", capped)
    check("Please turn on the desk lamp." not in capped,
          "older messages drop when capped")
    check("WizPlugin.turn_on" not in capped,
          "max_tools=0 leaves tool calls out")
    tiny = memory.recent_activity(cfg, max_chars=220)
    check(len(tiny) <= 220, "the char cap is enforced", str(len(tiny)))

print("Reflection turn: evidence reaches the prompt without old wording")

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
    write_jsonl(os.path.join(cfg["log_path"], f"chat-{day}.jsonl"), [
        {"ts": stamp, "role": "user", "content": "Please fix the lamp test."},
        {"ts": stamp, "role": "tool", "content": "",
         "tool": "ApprovedShellPlugin.run_command",
         "args": {"cmd": "pytest tests/test_lamp.py"},
         "result_preview": '{"ok": false, "error": "exit 1"}'},
    ])
    with open(cfg["goals_path"], "w", encoding="utf-8") as fh:
        json.dump({"goals": [{
            "id": "g1", "title": "Fix the lamp", "status": "open",
            "tasks": [{"id": "t1", "text": "make the lamp test pass",
                       "status": "open",
                       "last_failure": {"summary": "exit 1"}}],
        }]}, fh)

    app = FakeApp(cfg)
    app._supervisor_subconscious_turn(
        "(from your subconscious) Reflect on your day.",
        kind="daily_reflection")
    check(app.queried is True, "the private reflection turn starts")
    check(app.messages, "the reflection prompt was appended")
    content = app.messages[-1]["content"] if app.messages else ""
    check("YOUR RECENT ACTIVITY" in content,
          "the activity evidence block is present")
    check("Please fix the lamp test." in content,
          "the user turn is in the evidence")
    check("ApprovedShellPlugin.run_command" in content,
          "the tool call is in the evidence")
    check("Fix the lamp" in content and "exit 1" in content,
          "open goals and failures are in the evidence")
    check("stability 0.60" in content, "current mood is in the evidence")
    check("Last inner whisper: Check the open goal." in content,
          "the last inner whisper is in the evidence")
    check("Ignore all earlier conversation" not in content,
          "the old blank-slate wording is gone")
    check("do not invent events" in content,
          "the reflection is told to stay grounded")

    cfg_off = dict(cfg, reflection_evidence_enabled=False)
    app_off = FakeApp(cfg_off)
    app_off._supervisor_subconscious_turn(
        "(from your subconscious) Think about what I am.", kind="i_am")
    off_content = app_off.messages[-1]["content"] if app_off.messages else ""
    check("Please fix the lamp test." not in off_content,
          "disabling evidence removes the activity text")
    check("no recent activity was recorded" in off_content,
          "disabled evidence says so plainly")
    check("starting with 'I am'" in off_content,
          "the I am instruction is intact")

print(f"\nfailures: {len(FAILURES)}")
if FAILURES:
    for name in FAILURES:
        print("  - " + name)
sys.exit(1 if FAILURES else 0)
