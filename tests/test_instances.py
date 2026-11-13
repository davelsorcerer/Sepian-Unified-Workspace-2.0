#!/usr/bin/env python3
"""Checks for Sepian's bounded process-instance manager."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import psutil
import sepian_instances as instances

results = []


def check(name, condition, detail=""):
    print(f"[{'PASS' if condition else 'FAIL'}] {name}")
    if not condition:
        results.append(name)
    if detail:
        print(f"        {detail}")


class FakeProc:
    def __init__(self, pid, argv, created, status=psutil.STATUS_SLEEPING):
        self.pid = pid
        self.info = {
            "pid": pid,
            "cmdline": argv,
            "create_time": created,
            "status": status,
        }
        self.terminated = False

    def cmdline(self):
        return self.info["cmdline"]

    def create_time(self):
        return self.info["create_time"]

    def terminate(self):
        self.terminated = True


print("--- program detection ---")
check("Layer Cam is recognized",
      instances.detect_program(["python3", "/srv/layer_cam/app.py"]) == "Layer Cam")
check("Sepian Web is recognized",
      instances.detect_program(["python3", "-u", "/srv/sepian_web.py"]) == "Sepian Web")
check("Sepian Desktop is recognized",
      instances.detect_program(["python3", "/srv/sepianai.py"]) == "Sepian Desktop")
check("shell helpers are ignored",
      instances.detect_program(["bash", "-c", "grep sepian_web.py"]) is None)
check("unrelated Python is ignored",
      instances.detect_program(["python3", "/srv/other.py"]) is None)

print("\n--- listing ---")
current = os.getpid()
camera = FakeProc(4101, ["python3", "/srv/layer_cam/app.py"], 100.0)
web = FakeProc(current, ["python3", "/srv/sepian_web.py"], 200.0)
other = FakeProc(4999, ["python3", "/srv/other.py"], 300.0)
with patch.object(instances.psutil, "process_iter",
                  return_value=[other, web, camera]):
    listing = instances.list_instances()
check("listing succeeds", listing.get("ok") is True, str(listing))
check("only monitored programs are listed",
      [item["program"] for item in listing["instances"]]
      == ["Layer Cam", "Sepian Web"], str(listing))
check("current web session is marked non-closeable",
      listing["instances"][1]["current"] is True
      and listing["instances"][1]["can_close"] is False, str(listing))
check("other instances are closeable",
      listing["instances"][0]["can_close"] is True, str(listing))

print("\n--- closing ---")
closed = FakeProc(4101, ["python3", "/srv/layer_cam/app.py"], 100.0)
with patch.object(instances.psutil, "Process", return_value=closed):
    result = instances.close_instance(4101, 100.0)
check("known instance can be terminated",
      result.get("ok") is True and closed.terminated is True, str(result))
check("close reports the program and PID",
      result.get("program") == "Layer Cam" and result.get("pid") == 4101,
      str(result))

refused = FakeProc(4101, ["python3", "/srv/other.py"], 100.0)
with patch.object(instances.psutil, "Process", return_value=refused):
    result = instances.close_instance(4101, 100.0)
check("unknown instance is refused",
      result.get("ok") is False and refused.terminated is False, str(result))

refused = FakeProc(4101, ["python3", "/srv/layer_cam/app.py"], 100.0)
with patch.object(instances.psutil, "Process", return_value=refused):
    result = instances.close_instance(4101, 999.0)
check("stale start time is refused",
      result.get("ok") is False and refused.terminated is False, str(result))

result = instances.close_instance(current, 200.0)
check("the current Sepian web session is refused",
      result.get("ok") is False, str(result))

print(f"\nfailures: {len(results)}")
if results:
    print("failed:", results)
    sys.exit(1)
