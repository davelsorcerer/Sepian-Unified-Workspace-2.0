#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify ambient conversations Adam ignores survive a restart.

Run:  ./venv/bin/python tests/test_ambient_journal.py
No Tk, no model, no real docs directory: the journal lives in a temp dir.
"""

import os
import sys
import tempfile
from datetime import datetime, timezone

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from ambient_journal import (append_unanswered, journal_dir, journal_path,
                             mark_dreamed, pending_entries, read_day,
                             recent_entries)
from sepian_app_llm import AppLLM

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class FakeBoundary:
    def identity_state(self):
        return ("voice", "Alex")


class FakeSupervisor:
    def __init__(self, respond):
        self.respond = respond

    def observe_turn(self, text, speaker="", source="", direct=True):
        return {
            "respond": self.respond,
            "likelihood": 0.16 if not self.respond else 0.91,
            "addressed_to": "not Adam" if not self.respond else "Adam",
            "topic": "the garden",
            "clue": "They are talking to each other." if not self.respond
                    else "They are talking to Adam.",
            "reason": "test",
        }


def make_app(cfg, respond=False):
    app = AppLLM()
    app.cfg = cfg
    app.boundary = FakeBoundary()
    app.supervisor = FakeSupervisor(respond)
    return app


print("Ambient journal: an ignored turn is durable and readable")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
    }
    when = datetime(2026, 11, 8, 22, 30, tzinfo=timezone.utc)
    day = when.astimezone().strftime("%Y-%m-%d")
    saved = append_unanswered(
        cfg,
        text="  Did   you book the table?  ",
        speaker="Alex",
        source="voice-ambient",
        decision={
            "respond": False,
            "likelihood": 0.22,
            "addressed_to": "not Adam",
            "topic": "lunch",
            "clue": "Side conversation.",
        },
        when=when,
    )
    check(saved is not None, "the turn was written")
    check(os.path.exists(saved), "the journal file exists", saved)
    check(os.path.basename(saved) == f"ambient-{day}.jsonl",
          "the file is named for the local day", saved)
    entries = read_day(cfg, day=day)
    check(len(entries) == 1, "the day reader returns the turn", entries)
    if entries:
        entry = entries[0]
        check(entry.get("text") == "Did you book the table?",
              "whitespace is normalised", entry)
        check(entry.get("speaker") == "Alex",
              "the speaker is preserved", entry)
        check(entry.get("source") == "voice-ambient",
              "the source is preserved", entry)
        check(entry.get("decision", {}).get("respond") is False,
              "the rejection is preserved", entry)
        check(entry.get("decision", {}).get("likelihood") == 0.22,
              "the likelihood is preserved", entry)
        check(entry.get("decision", {}).get("topic") == "lunch",
              "the topic is preserved", entry)

    check(read_day(cfg, day="2026-11-09") == [],
          "another day is empty")
    check(journal_dir(cfg) == journal_path(cfg, day).parent,
          "the directory helper agrees with the file helper")

print("Ambient journal: direct and answered turns are not recorded")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
    }
    app = make_app(cfg, respond=False)
    app._observe_conversation(
        "This is a side conversation.",
        speaker={"name": "Alex"}, source="voice-ambient", direct=False)
    check(len(read_day(cfg)) == 1,
          "an ignored ambient turn is journaled")
    app.supervisor.respond = True
    app._observe_conversation(
        "Adam, what time is it?",
        speaker={"name": "David"}, source="voice-ambient", direct=False)
    check(len(read_day(cfg)) == 1,
          "an answered ambient turn is not journaled")
    app.supervisor.respond = False
    app._observe_conversation(
        "A direct request.",
        speaker={"name": "David"}, source="voice-direct", direct=True)
    check(len(read_day(cfg)) == 1,
          "a direct turn is not journaled")

print("Ambient journal: disabled, bounded, and malformed input")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": False,
        "ambient_journal_dir": os.path.join(work, "ambient"),
    }
    check(append_unanswered(
        cfg, text="Not for Adam", speaker="Alex",
        decision={"respond": False}) is None,
        "disabled journal writes nothing")
    check(read_day(cfg) == [], "disabled journal reads nothing")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_max_entries": 2,
    }
    for i in range(3):
        append_unanswered(
            cfg, text=f"side conversation {i}", speaker="Alex",
            decision={"respond": False})
    entries = read_day(cfg, max_entries=2)
    check([e.get("text") for e in entries] == [
        "side conversation 1", "side conversation 2"],
        "the day reader keeps the most recent entries", entries)

    long_text = "x" * 900
    append_unanswered(
        cfg, text=long_text, speaker="Alex",
        decision={"respond": False, "clue": "y" * 900})
    entries = read_day(cfg, max_entries=1)
    check(entries and len(entries[0]["text"]) == 400,
          "journal text is bounded", entries)

    path = journal_path(cfg)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("not json\n")
    check(len(read_day(cfg, max_entries=10)) >= 1,
          "a malformed line is skipped")

print("Ambient journal: recent side conversations include dreamed entries")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
    }
    for i in range(4):
        append_unanswered(cfg, text=f"side conversation {i}",
                          speaker="Alex",
                          decision={"respond": False, "topic": "testing"})
    recent = recent_entries(cfg, max_entries=2)
    check([e.get("text") for e in recent] == [
        "side conversation 2", "side conversation 3"],
        "recent side conversations keep the newest turns", recent)
    all_entries = recent_entries(cfg, max_entries=10)
    check(len(all_entries) == 4, "the recent map can see all retained turns",
          all_entries)
    mark_dreamed(cfg, all_entries[:1])
    check(len(recent_entries(cfg, max_entries=10)) == 4,
          "a dreamed turn remains available as side context")
    check(len(pending_entries(cfg, max_entries=10)) == 3,
          "dreaming still advances the pending queue")
    check(recent_entries({**cfg, "ambient_journal_enabled": False}) == [],
          "disabled journals expose no side context")

print("Ambient journal: the chat log is untouched")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "log_enabled": True,
    }
    app = make_app(cfg, respond=False)
    app.messages = []
    app._save_chat_history = lambda: None
    app._observe_conversation(
        "They are only talking to each other.",
        speaker={"name": "Alex"}, source="voice-ambient", direct=False)
    check(app.messages == [],
          "an ignored ambient turn never enters Adam's conversation",
          app.messages)
    check(len(read_day(cfg)) == 1,
          "but it is still in the dream journal")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for failure in FAILURES:
        print("  -", failure)
    sys.exit(1)
print("ALL PASS")
