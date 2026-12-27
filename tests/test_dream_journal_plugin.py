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
import threading
from datetime import date, datetime, timezone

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


class FakeImageManager:
    def __init__(self, plugin):
        self.plugin = plugin

    def get_plugin(self, name):
        return self.plugin if name == "ImageGenerationPlugin" else None


class FakeImages:
    enabled = True

    def __init__(self):
        self.calls = []

    def execute(self, command, args):
        self.calls.append((command, args))
        if command == "local_generate":
            return {"ok": False, "error": "local model unavailable"}
        return {"ok": True, "path": "generated_images/dream.jpg",
                "image_path": os.path.join(os.getcwd(), "dream.jpg"),
                "provider": "pollinations"}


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


class FakeTTS:
    def __init__(self):
        self.spoken = []

    def speak(self, text, *args, **kwargs):
        self.spoken.append(text)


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
    check(plugin.get_commands() == ["open", "status", "retention", "prune",
                                     "dream", "dream_all"],
          "the plugin exposes status, retention, prune, dream, and batch commands",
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
    today = datetime.now().astimezone().strftime("%Y-%m-%d")
    write_day(cfg, today, ["side one", "side two"])
    app = FakeApp(cfg)
    app.tts = FakeTTS()
    plugin = DreamJournalPlugin()
    plugin.set_app(app)
    check(plugin.web_state().get("pending") == 2,
          "two ambient turns are waiting before replay",
          plugin.web_state())

    plugin._generate_dream = lambda entries: "A table under a garden moon."
    plugin._generate_dream_image = lambda dream: {
        "ok": True,
        "path": "generated_images/dream.jpg",
        "image_path": os.path.join(work, "dream.jpg"),
        "provider": "local-sd15",
        "width": 512,
        "height": 512,
    }
    plugin._reflect_on_dream = lambda dream, image: (
        "The garden feels like a promise I have not kept yet.")
    plugin._update_dream_notebook = lambda dream, reflection, image: {
        "ok": True, "section": "Dreams",
    }
    plugin._dream_worker(journal.pending_entries(cfg))
    state = plugin.web_state()
    last = state.get("last_dream") or {}
    check(state.get("pending") == 0,
          "a successful cycle consumes both entries", state)
    check(last.get("text") == "A table under a garden moon.",
          "the dream is available to the status view", state)
    check(app.tts.spoken == ["A table under a garden moon."],
          "the dream is spoken once after the image is made", app.tts.spoken)
    check(last.get("reflection") ==
          "The garden feels like a promise I have not kept yet.",
          "the reflection is stored with the dream", last)
    check((last.get("image") or {}).get("path") ==
          "generated_images/dream.jpg",
          "the dream image is stored with the dream", last)
    check((last.get("notebook") or {}).get("ok") is True,
          "the notebook result is stored with the dream", last)
    check(state.get("dreaming") is False and state.get("dream_error") == "",
          "the replay state returns to idle", state)
    check(journal.dream_path(cfg).exists(),
          "the dream is stored separately", journal.dream_path(cfg))
    check(journal.dreamed_path(cfg).exists(),
          "the source entries are marked dreamed",
          journal.dreamed_path(cfg))
    check(journal.pending_count(cfg) == 0,
          "the journal count drops after replay", journal.pending_count(cfg))

    write_day(cfg, today, ["another side conversation"])
    before = journal.pending_count(cfg)
    app.tts.spoken.clear()

    def fail_image(_dream):
        return {"ok": False, "error": "no dream image"}

    plugin._generate_dream_image = fail_image
    plugin._dream_worker(journal.pending_entries(cfg))
    state = plugin.web_state()
    check(journal.pending_count(cfg) == before,
          "a failed image leaves its source entries pending",
          (before, journal.pending_count(cfg)))
    check("no dream image" in (state.get("dream_error") or ""),
          "the image failure is visible to the UI", state)
    check(app.tts.spoken == [],
          "a failed image does not speak the dream", app.tts.spoken)

    calls = []
    plugin._run_dream_cycle = lambda entries: (calls.append(entries) or False)
    plugin._dreaming = True
    plugin._dream_all_worker(1)
    check(len(calls) == 1,
          "a failed batch stops after one attempt instead of spinning", calls)
    check(plugin.web_state().get("dreaming") is False,
          "a failed batch releases the dreaming state")
    plugin.shutdown()

print("Dream journal plugin: Dream now reads the whole day")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
        "ambient_journal_retention_days": 30,
        "log_path": os.path.join(work, "chat"),
    }
    os.makedirs(cfg["log_path"])
    now = datetime.now(timezone.utc)
    local_day = datetime.now().astimezone().strftime("%Y-%m-%d")
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    log_day = now.date().isoformat()
    with open(os.path.join(cfg["log_path"], f"chat-{log_day}.jsonl"),
              "w", encoding="utf-8") as handle:
        for entry in (
                {"ts": stamp, "role": "user",
                 "content": "We planned the garden."},
                {"ts": stamp, "role": "assistant",
                 "content": "I remembered the table."}):
            handle.write(json.dumps(entry) + "\n")
    write_day(cfg, local_day, ["ambient today"])
    app = FakeApp(cfg)
    plugin = DreamJournalPlugin()
    plugin.set_app(app)
    seen = []
    done = threading.Event()

    def fake_worker(entries):
        seen.append(entries)
        plugin._finish_dream()
        done.set()

    plugin._dream_worker = fake_worker
    result = plugin.start_dream()
    check(result.get("started") is True,
          "Dream now starts without waiting for an ambient backlog", result)
    check(result.get("dream_chat_count") == 2
          and result.get("dream_ambient_count") == 1,
          "Dream now reports the whole-day input", result)
    check(done.wait(3),
          "the whole-day input reaches the dream worker", seen)
    check(seen and isinstance(seen[0], dict)
          and len(seen[0].get("dialogue") or []) == 2,
          "the worker receives answered conversation", seen)
    plugin.shutdown()

print("Dream journal plugin: dream image uses a hosted fallback")

with tempfile.TemporaryDirectory() as work:
    cfg = {
        "ambient_journal_enabled": True,
        "ambient_journal_dir": os.path.join(work, "ambient"),
    }
    app = FakeApp(cfg)
    images = FakeImages()
    app.plugin_manager = FakeImageManager(images)
    plugin = DreamJournalPlugin()
    plugin._app = app
    result = plugin._generate_dream_image("A table under a garden moon.")
    check(result.get("ok") is True and result.get("provider") == "pollinations",
          "a failed local image falls back to the hosted image", result)
    check([call[0] for call in images.calls] == ["local_generate", "generate"],
          "both image paths are attempted in order", images.calls)
    check("garden moon" in images.calls[0][1].get("prompt", ""),
          "the dream is passed to the image plugin", images.calls)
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
