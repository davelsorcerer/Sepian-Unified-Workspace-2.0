#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused tests for the ResponsibilitiesPlugin.

Run:  ./venv/bin/python tests/test_responsibilities_plugin.py
No display is required: the plugin is bound to a tiny fake app so the Tk
callbacks are captured instead of opened.
"""

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from plugins.responsibilities_plugin import (
    DEFAULT_INTERVAL_S,
    MAX_INTERVAL_S,
    MIN_INTERVAL_S,
    SLOT_COUNT,
    ResponsibilitiesPlugin,
    active_tasks,
    normalize_tasks,
)

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class FakeMaster:
    def __init__(self):
        self.jobs = []
        self.cancelled = []

    def after(self, milliseconds, callback):
        job = f"job-{len(self.jobs) + 1}"
        self.jobs.append((job, milliseconds, callback))
        return job

    def after_cancel(self, job):
        self.cancelled.append(job)


class FakePluginManager:
    def __init__(self):
        self.saves = 0
        self.temp_dir = tempfile.mkdtemp(prefix="sepian-resp-test-")
        self.config_file = os.path.join(self.temp_dir, "plugin_config.json")

    def save_config(self):
        self.saves += 1

    def cleanup(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)


class FakeApp:
    def __init__(self):
        self.plugin_manager = FakePluginManager()
        self.master = FakeMaster()
        self.ui_queue = []
        self.messages = []
        self.web_ui = False
        # Plugin binding happens before _build_ui(); no menubar yet.
        self.menubar = None

    def _after(self, milliseconds, callback, *args):
        self.ui_queue.append((callback, args))

    def _display(self, sender, message, system=False):
        self.messages.append((sender, message, system))


print("Responsibilities: ten stable fields")

p = ResponsibilitiesPlugin()
check(p.name == "ResponsibilitiesPlugin", "plugin has its own name", p.name)
check(len(p.tasks) == SLOT_COUNT == 10,
      "there are exactly ten responsibility fields", p.tasks)
check(p.get_commands() == ["open", "status", "add", "remind", "done", "wait"],
      "the plugin exposes editor, status, assignment, reminder and completion commands",
      p.get_commands())
check(p.get_default_config()["reminder_interval_s"] == DEFAULT_INTERVAL_S,
      "the default reminder is hourly", p.get_default_config())

print("Responsibilities: stored values are clean and bounded")

raw = ["  wash   dishes ", "", "call the dentist", "x"] + \
      [f"task {i}" for i in range(4, 13)]
tasks = normalize_tasks(raw)
check(len(tasks) == 10, "a longer list is truncated to ten slots", tasks)
check(tasks[0] == "wash dishes", "whitespace is normalised", tasks)
check(tasks[-1] == "task 9",
      "only the first ten slots are kept", tasks)
check("task 12" not in tasks, "extra slots are dropped", tasks)
check(normalize_tasks("one task")[0] == "one task" and
      normalize_tasks("one task")[1] == "",
      "a string config fills only the first slot")
check(len(normalize_tasks(["x" * 500])[0]) == 240,
      "task text is bounded")
check(active_tasks(["a", "", "c"]) == [(0, "a"), (2, "c")],
      "active tasks keep their one-based field positions",
      active_tasks(["a", "", "c"]))

print("Responsibilities: completion and persistence")

app = FakeApp()
p.set_app(app)
check(bool(app.master.jobs), "set_app starts the hourly timer", app.master.jobs)
check(bool(app.ui_queue), "the menu install is deferred until the UI exists",
      app.ui_queue)

p.set_config({
    "tasks": ["wash dishes", "water plants", "call the dentist"],
    "reminder_interval_s": 120,
})
check(p.tasks[:3] == ["wash dishes", "water plants", "call the dentist"],
      "config loads the responsibilities", p.tasks)
check(p.reminder_interval_s == 120, "the interval is configurable",
      p.reminder_interval_s)
note = p.context_note()
check("wash dishes" in note and "ASSIGNED TO YOU" in note,
      "active responsibilities are injected into Adam's context", note)

saved_before = app.plugin_manager.saves
result = p.execute("done", {"indices": [1, 3]})
check(result.get("ok") is True, "done accepts one-based task numbers", result)
check(p.tasks[0] == "" and p.tasks[2] == "",
      "selected responsibilities are cleared", p.tasks)
check(p.tasks[1] == "water plants",
      "unselected responsibilities remain", p.tasks)
check(app.plugin_manager.saves == saved_before + 1,
      "completion is persisted through the plugin config",
      app.plugin_manager.saves)
check(len(p.execute("done", {"indices": [99]}).get("error", "")) > 0,
      "out-of-range completion is rejected")

added = p.execute("add", {"text": "take out the trash"})
check(added.get("ok") is True and "take out the trash" in p.tasks,
      "a responsibility can be assigned from chat", added)
check("take out the trash" in p.context_note(),
      "the chat assignment reaches Adam's context", p.context_note())
voice_add = p.handle_voice_command(
    "add a responsibility to sweep the porch")
check("Added" in (voice_add or "") and "sweep the porch" in p.tasks,
      "a voice assignment reaches the same list", (voice_add, p.tasks))

status = p.execute("status", {})
check(status.get("ok") and status.get("count") == 3,
      "status reports the remaining and newly added responsibilities", status)
water = next((item for item in status["tasks"]
               if item["task"] == "water plants"), None)
check(water is not None and water["number"] == 2,
      "status keeps the original field number", status)

print("Responsibilities: wait resets the hourly clock")

queued_before = len(app.ui_queue)
wait = p.execute("wait", {})
check(wait.get("ok") is True, "wait is accepted", wait)
check(len(app.ui_queue) == queued_before + 1,
      "wait schedules its Tk action on the UI queue", app.ui_queue)

print("Responsibilities: interval bounds")

p.set_config({"tasks": [], "reminder_interval_s": 0})
check(p.reminder_interval_s == MIN_INTERVAL_S,
      "too-short intervals are clamped", p.reminder_interval_s)
p.set_config({"tasks": [], "reminder_interval_s": 999999})
check(p.reminder_interval_s == MAX_INTERVAL_S,
      "too-long intervals are clamped", p.reminder_interval_s)

p.shutdown()
check(app.master.cancelled, "shutdown cancels the timer", app.master.cancelled)

print("Responsibilities: web bridge")

web_app = FakeApp()
web_app.web_ui = True
wp = ResponsibilitiesPlugin()
wp.set_app(web_app)
check(not web_app.ui_queue,
      "the headless web app does not queue a Tk menu", web_app.ui_queue)
check(not web_app.master.jobs,
      "the headless web app does not schedule a Tk timer", web_app.master.jobs)
check(wp._seconds_to_next() is not None,
      "the web bridge still starts the hourly clock", wp._seconds_to_next())

saved_before = web_app.plugin_manager.saves
web_state = wp.web_save(["water plants", "", "call the dentist"])
check(web_state.get("count") == 2,
      "web save accepts ten fields and ignores blanks", web_state)
check(web_app.plugin_manager.saves == saved_before + 1,
      "web save persists through the plugin config",
      web_app.plugin_manager.saves)
check(web_state.get("due") is False and web_state.get("next_reminder_s") > 0,
      "web save resets the hourly clock", web_state)

web_done = wp.web_done([1])
check(web_done.get("ok") is True and web_done.get("count") == 1,
      "web done clears a selected one-based field", web_done)
check(wp.tasks[0] == "" and wp.tasks[2] == "call the dentist",
      "web done leaves the other fields in place", wp.tasks)

wp._next_due = time.monotonic() - 1
check(wp.web_state().get("due") is True,
      "the web state reports a due reminder", wp.web_state())
check(wp.web_wait().get("due") is False,
      "web wait defers the reminder", wp.web_state())
check(not web_app.ui_queue and not web_app.master.jobs,
      "web operations never fall through to Tk widgets",
      (web_app.ui_queue, web_app.master.jobs))
wp.shutdown()
web_app.plugin_manager.cleanup()
app.plugin_manager.cleanup()

print()
if FAILURES:
    print(f"FAILED ({len(FAILURES)}): " + ", ".join(FAILURES))
    sys.exit(1)
print("ALL PASS")
