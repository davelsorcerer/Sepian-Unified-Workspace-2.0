#!/usr/bin/env python3
"""SelfDevPlugin: Adam can discover and run regression tests on his own code.

Run: ./venv/bin/python tests/test_self_dev_plugin.py
No Tk, no modal: a fake approval callback approves the test subprocess.
"""

import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)

from prompts import build_system_prompt
from plugins.self_dev_plugin import SelfDevPlugin

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


print("Self-dev testing: discovery, execution, and prompt gate")

plugin = SelfDevPlugin()
plugin.enabled = True
plugin.config.update({
    "allowed_paths": [BASE],
    "audit_enabled": False,
    "default_test_timeout": 60,
    "max_test_timeout": 120,
})

check("list_tests" in plugin.get_commands(),
      "list_tests is exposed",
      str(plugin.get_commands()))
check("run_test" in plugin.get_commands(),
      "run_test remains exposed",
      str(plugin.get_commands()))

listed = plugin.execute("list_tests", {})
check(listed.get("ok") is True,
      "list_tests succeeds", str(listed)[:500])
names = {entry.get("name") for entry in listed.get("tests") or []}
check("test_internal_output" in names,
      "test_internal_output is discoverable")
check("test_self_dev_plugin" in names,
      "the plugin's own test is discoverable")
check(any(entry.get("description") for entry in listed.get("tests") or []),
      "discovery includes descriptions")

prompt = build_system_prompt({}, [])
check("CODEBASE TESTING RULE" in prompt,
      "system prompt requires testing")
check("SelfDevPlugin.list_tests" in prompt,
      "system prompt names list_tests")
check("SelfDevPlugin.run_test" in prompt,
      "system prompt names run_test")
check("ok=true and exit_code=0" in prompt,
      "system prompt requires ok=true proof")

approvals = []


def approve(payload):
    approvals.append(payload)
    return {"ok": True, "decision": "approve"}


plugin.set_approval_callback(approve)
result = plugin.execute("run_test", {
    "test": "test_internal_output",
    "timeout": 60,
    "reason": "verify Adam's test runner",
})
combined = (result.get("stdout") or "") + (result.get("stderr") or "")
check(result.get("ok") is True and result.get("exit_code") == 0,
      "run_test runs a discovered test to completion",
      f"exit={result.get('exit_code')} out={combined[-600:]}")
check(result.get("test") == "test_internal_output",
      "run_test reports the test name", str(result)[:500])
check("ModuleNotFoundError" not in combined,
      "project root was added to PYTHONPATH", combined[-600:])
check("Ran " in combined and "OK" in combined,
      "the inner test suite actually ran", combined[-600:])
check(any(item.get("test") == "test_internal_output"
          for item in approvals),
      "approval request identifies the test")

before = len(approvals)
rejected = plugin.execute("run_test", {"test": "../outside"})
check(rejected.get("ok") is False,
      "path traversal is rejected", str(rejected)[:500])
check(len(approvals) == before,
      "invalid test is rejected before approval")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S)")
    sys.exit(1)
print("ALL PASS")
