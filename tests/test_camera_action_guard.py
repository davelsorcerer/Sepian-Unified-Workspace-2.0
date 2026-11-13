#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A camera request must call the camera plugin, not just narrate it.

Regression for the production turn where the model said
"let me grab that snapshot" and emitted no tool call. The ordinary
claim detector did not recognise snapshot language, so the reply was
spoken as if the camera had actually run.
"""

import os
import sys

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, WS)

from sepian_text import _reply_claims_action_without_call

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


print("Camera action guard: narration without a tool call is caught")

check(
    _reply_claims_action_without_call(
        "Here we go, David—let me grab that snapshot right now."
    ),
    "a spoken snapshot claim is detected",
)

check(
    _reply_claims_action_without_call(
        "I'll take a snapshot and look at it for you."
    ),
    "an I'll-take-a-snapshot claim is detected",
)

real_call = (
    'Here it is.\n\n'
    '<tool_call>{"tool": "CameraVisionPlugin", '
    '"command": "send_snapshot", "args": {}}</tool_call>'
)
check(
    not _reply_claims_action_without_call(real_call),
    "a real CameraVisionPlugin call is not treated as a false claim",
)

check(
    not _reply_claims_action_without_call(
        "Yes, I can hear you loud and clear, David."
    ),
    "ordinary conversation is not treated as an action claim",
)

if FAILURES:
    print(f"\nFAILED: {len(FAILURES)}")
    sys.exit(1)

print("\nAll camera action guard checks passed.")
