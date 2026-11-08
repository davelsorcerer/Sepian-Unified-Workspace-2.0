#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify dream-journal retention, pending counts, and the web plugin bridge.

Run:  ./venv/bin/python tests/test_dream_journal_plugin.py
No Tk: the test app is headless, so the plugin uses its web surface only.
"""

import json
import os
import sys
import tempfile
from datetime import date

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import ambient_journal as journal
from plugins.dream_journal_plugin import DreamJournalPlugin

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def write_day(cfg, day, texts):
    path = journal.journal_path(cfg, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for index, text in enumerate(texts):
            handle.write(json.dumps({
                "ts": f"{day}T12:00:0{index}Z",
                "day": day,
                "speaker": "Alex",
                "source": "voice-ambient",
                "text": text,
                "decision": {"respond": False},
            }) + "\n")
    return path


class FakeApp:
    def __init__(self, cfg):
        self.cfg = cfg
        self.web_ui = True
        self.saved = 0
        self.messages = []

    def _save_config(self):
        self.saved += 1

    def _display(self, sender, message, system=False):
        self.messages.append((sender, message, system))


print("Dream journal: pending count covers every retained day")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_retention_days": 30,
    }
    write_day(cfg, "2026-08-01", ["old side conversation"])
    write_day(cfg, "2026-11-07", ["recent one", "recent two"])
    write_day(cfg, "2026-11-08", ["today"])
    check(journal.pending_count(cfg) == 4,
          "pending counts every valid entry", journal.pending_count(cfg))
    state = journal.status(cfg)
    check(state.get("pending") == 4 and state.get("waiting") == 4,
          "status exposes the same waiting count", state)
    check(state.get("days") == 3,
          "status counts retained day files", state)
    check(state.get("oldest") == "2026-08-01"
          and state.get("newest") == "2026-11-08",
          "status reports the retained date range", state)
    check(state.get("retention_days") == 30,
          "status reports the configured retention", state)

print("Dream journal: retention prunes whole old days")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_retention_days": 30,
    }
    old = write_day(cfg, "2026-09-01", ["old"])
    recent = write_day(cfg, "2026-11-01", ["recent"])
    today = write_day(cfg, "2026-11-08", ["today"])
    result = journal.prune(cfg, now=date(2026, 11, 8))
    check(result.get("ok") is True and result.get("removed") == 1,
          "one day outside the retention window is removed", result)
    check(not old.exists() and recent.exists() and today.exists(),
          "only the old day file is deleted", result)
    check(journal.pending_count(cfg) == 2,
          "the pending count drops after pruning", journal.pending_count(cfg))

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_retention_days": 0,
    }
    old = write_day(cfg, "2020-01-01", ["kept forever"])
    result = journal.prune(cfg, now=date(2026, 11, 8))
    check(result.get("removed") == 0 and old.exists(),
          "retention zero keeps every day", result)
    check(journal.retention_days(cfg) == 0,
          "zero is a valid retention setting", journal.retention_days(cfg))

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_retention_days": 999999,
    }
    check(journal.retention_days(cfg) == journal.MAX_RETENTION_DAYS,
          "retention is bounded for a hand-edited config",
          journal.retention_days(cfg))

print("Dream journal: malformed lines do not inflate the count")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
    }
    path = write_day(cfg, "2026-11-08", ["valid"])
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("not json\n")
        handle.write(json.dumps({"text": ""}) + "\n")
    check(journal.pending_count(cfg) == 1,
          "only structurally valid entries are counted",
          journal.pending_count(cfg))

print("Dream journal plugin: state, save, and prune")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_retention_days": 30,
    }
    app = FakeApp(cfg)
    plugin = DreamJournalPlugin()
    check(plugin.get_commands() == ["open", "status", "retention", "prune", "dream"],
          "the plugin exposes status, retention, prune, and dream commands",
          plugin.get_commands())
    plugin.set_app(app)
    state = plugin.web_state()
    check(state.get("ok") is True and state.get("pending") == 0,
          "an empty journal reports zero waiting", state)
    check(state.get("retention_days") == 30,
          "the plugin reads retention from the main config", state)
    check(state.get("dreaming") is False and state.get("last_dream") is None,
          "the status includes replay state", state)

    saved_before = app.saved
    result = plugin.web_save(7)
    check(result.get("ok") is True and result.get("retention_days") == 7,
          "web save accepts a retention value", result)
    check(cfg.get("ambient_journal_retention_days") == 7,
          "retention is written to the app config", cfg)
    check(app.saved == saved_before + 1,
          "web save persists the app config", app.saved)
    check("7 day" in (result.get("message") or ""),
          "web save reports the new retention", result)

    bad = plugin.web_save("not a number")
    check(bad.get("ok") is False and "whole number" in bad.get("error", ""),
          "invalid retention is rejected", bad)
    check(cfg.get("ambient_journal_retention_days") == 7,
          "invalid retention does not change the config", cfg)

    write_day(cfg, "2020-01-01", ["old"])
    cfg["ambient_journal_retention_days"] = 1
    pruned = plugin.web_prune()
    check(pruned.get("ok") is True and pruned.get("pruned", {}).get("removed") == 1,
          "web prune removes an old day", pruned)
    check(pruned.get("pending") == 0,
          "web prune refreshes the pending count", pruned)

    status = plugin.execute("status", {})
    check(status.get("ok") is True and "pending" in status,
          "the command surface returns the status", status)
    retention = plugin.execute("retention", {"days": 0})
    check(retention.get("retention_days") == 0,
          "the command surface can change retention", retention)
    check(any("[Dream Journal]" in message for _, message, _ in app.messages),
          "changes are visible in the chat/system stream", app.messages)
    plugin.shutdown()

print("Dream journal plugin: replay marks entries only after a dream is saved")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_retention_days": 30,
    }
    write_day(cfg, "2026-11-08", ["side one", "side two"])
    app = FakeApp(cfg)
    plugin = DreamJournalPlugin()
    plugin.set_app(app)
    check(plugin.web_state().get("pending") == 2,
          "two ambient turns are waiting before replay",
          plugin.web_state())

    plugin._generate_dream = lambda entries: "A table under a garden moon."
    plugin._dream_worker(journal.pending_entries(cfg))
    state = plugin.web_state()
    check(state.get("pending") == 0,
          "a successful replay consumes both entries", state)
    check((state.get("last_dream") or {}).get("text") ==
          "A table under a garden moon.",
          "the dream is available to the status view", state)
    check(state.get("dreaming") is False and state.get("dream_error") == "",
          "the replay state returns to idle", state)
    check(journal.dream_path(cfg).exists(),
          "the dream is stored separately", journal.dream_path(cfg))
    check(journal.dreamed_path(cfg).exists(),
          "the source entries are marked dreamed",
          journal.dreamed_path(cfg))
    check(journal.pending_count(cfg) == 0,
          "the journal count drops after replay", journal.pending_count(cfg))

    write_day(cfg, "2026-11-08", ["another side conversation"])
    before = journal.pending_count(cfg)

    def fail(_entries):
        raise RuntimeError("model down")

    plugin._generate_dream = fail
    plugin._dream_worker(journal.pending_entries(cfg))
    state = plugin.web_state()
    check(journal.pending_count(cfg) == before,
          "a failed dream leaves its source entries pending",
          (before, journal.pending_count(cfg)))
    check("model down" in (state.get("dream_error") or ""),
          "the failure is visible to the UI", state)
    plugin.shutdown()

print("Dream journal plugin: startup cleanup")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_retention_days": 1,
    }
    old = write_day(cfg, "2020-01-01", ["old"])
    app = FakeApp(cfg)
    plugin = DreamJournalPlugin()
    plugin.set_app(app)
    check(not old.exists(),
          "binding the plugin prunes expired journal days", old)
    plugin.shutdown()

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for failure in FAILURES:
        print("  -", failure)
    sys.exit(1)
print("ALL PASS")
