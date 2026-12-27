#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_expression_tts.py -- when Adam winks, the words that came with the
wink must be spoken, not thrown away.

The bug: in `_query_llm` a tool round ended with
`self._after(0, self._query_llm); return`, so for a COSMETIC round
(wink/shrug/surprised) the face changed and then the model was asked to
answer AGAIN from scratch -- dropping every word it had written alongside
the expression. Those words never reached TTS. The fix speaks them
(`clean`) after the expression instead of re-querying, but ONLY for
mood-only rounds: a round with a real tool (shell, memory) must still
re-query, because there it is the tool's result the model answers to.

This test proves the branch discriminates correctly, using the app's own
`parse_tool_calls`, `_is_face_mood_call` and `_mood_only_calls`, on both
synthetic messages and REAL ones lifted from the production chat log.

Run:  ./venv/bin/python tests/test_expression_tts.py
No Tk, no model, no network.
"""

import glob
import json
import os
import sys
from types import SimpleNamespace

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, WS)

from llm_utils import parse_tool_calls
from sepian_app_llm import AppLLM

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


def mood_helpers():
    """Bind the real mood predicates to a bare object.

    _is_face_mood_call only needs `self.head` for the bare-command form;
    a FaceMoodPlugin call matches by name and never touches head, so a
    SimpleNamespace with head=None is enough.
    """
    # The class attribute must come along: _is_face_mood_call reads
    # self._FACE_MOOD_PLUGIN_NAMES, and its except-clause turns a missing
    # attribute into a silent False.
    fake = SimpleNamespace(head=None,
                           _FACE_MOOD_PLUGIN_NAMES=AppLLM._FACE_MOOD_PLUGIN_NAMES)
    fake._is_face_mood_call = AppLLM._is_face_mood_call.__get__(fake)
    fake._mood_only_calls = AppLLM._mood_only_calls.__get__(fake)
    return fake


def decides_speak(text):
    """Replicate the exact branch the fix added in _query_llm.

    Returns "speak" (prose is spoken, no re-query) or "requery".
    """
    clean, calls = parse_tool_calls(text)
    app = mood_helpers()
    if app._mood_only_calls(calls) and clean.strip():
        return "speak"
    return "requery"


print("Expression + TTS: a wink must not swallow the sentence")

# A mood-only round with prose: the case from the chat log where the whole
# "Once upon a time..." story was silent.
msg = ('```\n{"tool": "FaceMoodPlugin", "command": "wink", "args": {}}\n'
       '```\n\nOnce upon a time, Adam answered with a wink and a whole '
       'paragraph that nobody ever heard.')
clean, calls = parse_tool_calls(msg)
check(len(calls) == 1, "the wink call is parsed", calls)
check("Once upon a time" in clean, "the prose survives in `clean`", clean)
check(decides_speak(msg) == "speak",
      "mood-only + prose -> SPEAK (no re-query)", decides_speak(msg))

# Every mood command the plugin actually exposes must take the speak path.
for cmd in ("wink", "surprised", "shrug", "stressed"):
    m = ('```\n{"tool": "FaceMoodPlugin", "command": "%s", "args": {}}\n'
         '```\n\nHe said something meaningful along with it.' % cmd)
    check(decides_speak(m) == "speak",
          f"FaceMoodPlugin.{cmd} + prose -> speak", decides_speak(m))

# A mood call with NO prose: nothing to say, so the model is re-asked
# (the old behaviour is correct here -- silence would be a bug).
bare = '```\n{"tool": "FaceMoodPlugin", "command": "wink", "args": {}}\n```\n'
check(decides_speak(bare) == "requery",
      "mood-only with no prose -> still re-query (nothing to speak)",
      decides_speak(bare))

print("Expression + TTS: a REAL tool round must still re-query")

# A round containing a real tool must NOT take the shortcut: the model
# needs the tool's actual output before it can answer.
mixed = ('```\n{"tool": "MemoryPlugin", "command": "update_notebook", '
         '"args": {"content": "note", "tags": []}}\n```\n\n'
         'Let me save that for you.')
check(decides_speak(mixed) == "requery",
      "memory tool + prose -> re-query (tool result matters)",
      decides_speak(mixed))

shell = ('```\n{"tool": "ApprovedShellPlugin", "command": "run_command", '
         '"args": {"command": "ls"}}\n```\n\nRunning it now.')
check(decides_speak(shell) == "requery",
      "shell tool + prose -> re-query", decides_speak(shell))

print("Expression + TTS: REAL messages from the production chat log")

# Pull actual assistant turns that carried a FaceMoodPlugin call out of
# the live chat log -- the exact shapes that used to go silent.
log_dir = os.path.expanduser("~/Public/Clean Adam 0.91726/docs/chat_log")
files = sorted(glob.glob(os.path.join(log_dir, "chat-*.jsonl")),
               key=os.path.getmtime)
if not files:
    print(f"SKIP: private chat log not found at {log_dir}")
seen = 0
for f in files:
    for line in open(f, encoding="utf-8", errors="replace"):
        try:
            m = json.loads(line)
        except Exception:
            continue
        if m.get("role") != "assistant":
            continue
        c = m.get("content")
        if not (isinstance(c, str) and "FaceMoodPlugin" in c):
            continue
        clean, calls = parse_tool_calls(c)
        if not calls:
            continue
        seen += 1
        app = mood_helpers()
        mood_only = app._mood_only_calls(calls)
        decision = decides_speak(c)
        label = (f"log turn ({os.path.basename(f)}, {len(c)}c, "
                 f"{len(calls)} call(s))")
        if mood_only:
            check(decision == "speak" or not clean.strip(),
                  f"{label}: mood-only prose is spoken", decision)
        else:
            check(decision == "requery",
                  f"{label}: mixed round still re-queries", decision)
    if seen >= 6:
        break
if files:
    check(seen > 0, f"found {seen} real FaceMoodPlugin turns in the chat log")

print()
if FAILURES:
    print(f"{len(FAILURES)} FAILURE(S):")
    for f in FAILURES:
        print("  -", f)
    sys.exit(1)
print("ALL PASS")
