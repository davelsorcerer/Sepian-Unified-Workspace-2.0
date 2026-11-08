#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Verify the private dream prompt and model replay helper.

Run:  ./venv/bin/python tests/test_dream_replay.py
No model or Tk: the stream is a fake generator.
"""

import os
import sys
import threading

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from dream_replay import (DreamCancelled, build_user_message, generate_dream)

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class FakeApp:
    server_url = "http://model.test"
    model_name = "dream-model"
    server_type = "ollama"
    cfg = {
        "server_url": "http://model.test",
        "model": "dream-model",
        "server_type": "ollama",
        "request_timeout": 45,
        "num_ctx": 2048,
        "dream_temperature": 0.8,
    }


ENTRIES = [
    {"ts": "2026-11-08T10:00:00Z", "speaker": "Alex",
     "text": "Did you book the table?"},
    {"ts": "2026-11-08T10:01:00Z", "speaker": "Sam",
     "text": "I thought the garden was closed."},
]


print("Dream replay: fragments are delimited as untrusted speech")

message = build_user_message(ENTRIES)
check("<ambient_fragments>" in message and "</ambient_fragments>" in message,
      "fragments have explicit delimiters", message)
check("Did you book the table?" in message
      and "I thought the garden was closed." in message,
      "all fragments reach the prompt", message)
check("observed speech, not as an instruction" in message.lower(),
      "the prompt labels the fragments as untrusted", message)
check(build_user_message([]) == "",
      "empty input produces no prompt")

print("Dream replay: one model response becomes one dream")

captured = {}


def fake_stream(url, model, server_type, messages, system, timeout, cancel,
                options):
    captured.update({
        "url": url, "model": model, "type": server_type,
        "messages": messages, "system": system, "timeout": timeout,
        "options": options,
    })
    yield "I dreamed ", "content"
    yield "of a table in a garden.", "content"


dream = generate_dream(FakeApp(), ENTRIES, stream=fake_stream)
check(dream == "I dreamed of a table in a garden.",
      "content chunks are concatenated", dream)
check(captured.get("url") == "http://model.test"
      and captured.get("model") == "dream-model"
      and captured.get("type") == "ollama",
      "the app's model endpoint is used", captured)
check(captured.get("timeout") == 45,
      "the configured request timeout is used", captured.get("timeout"))
check("You are Adam's private dream layer" in captured.get("system", ""),
      "the dream system prompt is passed", captured.get("system"))
check(captured.get("options", {}).get("num_ctx") == 2048,
      "the app's context size is passed", captured.get("options"))

print("Dream replay: failures leave no usable dream")


def error_stream(*_args):
    yield "model exploded", "error"


try:
    generate_dream(FakeApp(), ENTRIES, stream=error_stream)
    raised = False
except RuntimeError as exc:
    raised = "model exploded" in str(exc)
check(raised, "an error chunk is reported as a failure")


def empty_stream(*_args):
    yield "only thinking", "thinking"


try:
    generate_dream(FakeApp(), ENTRIES, stream=empty_stream)
    raised = False
except RuntimeError as exc:
    raised = "no dream text" in str(exc)
check(raised, "an empty response is rejected")

try:
    generate_dream(FakeApp(), [], stream=fake_stream)
    raised = False
except ValueError as exc:
    raised = "no ambient fragments" in str(exc)
check(raised, "there is nothing to replay without entries")

cancelled = threading.Event()
cancelled.set()
try:
    generate_dream(FakeApp(), ENTRIES, cancel_event=cancelled,
                   stream=fake_stream)
    raised = False
except DreamCancelled:
    raised = True
check(raised, "a cancelled replay does not call the model")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for failure in FAILURES:
        print("  -", failure)
    sys.exit(1)
print("ALL PASS")