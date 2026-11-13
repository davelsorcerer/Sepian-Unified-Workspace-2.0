#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused checks for Supervisor rate-limit fallback.

Run:  ./venv/bin/python tests/test_supervisor_fallback.py
No network and no real keys: urlopen is replaced with a local stub.
"""

import json
import os
import sys
import tempfile
import urllib.error
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import supervisor as supervisor_module
from supervisor import Supervisor

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Reply:
    def __init__(self, content):
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps({
            "choices": [{"message": {"content": self.content}}]
        }).encode("utf-8")


def header(request, name):
    return {key.lower(): value for key, value in request.headers.items()}.get(
        name.lower(), "")


def write_key(path, value):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(value + "\n")
    os.chmod(path, 0o600)


print("Supervisor fallback: OpenAI-compatible endpoint paths")
check(Supervisor._openai_endpoint("https://api.groq.com/openai/v1") ==
      "https://api.groq.com/openai/v1/chat/completions",
      "Groq keeps its /v1 once")
check(Supervisor._openai_endpoint(
          "https://generativelanguage.googleapis.com/v1beta/openai") ==
      "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
      "Gemini's /openai base is not given an extra /v1")

print("Supervisor fallback: a 429 on Groq uses Gemini")

with tempfile.TemporaryDirectory() as folder:
    groq_key = os.path.join(folder, "supervisor_api_key")
    google_key = os.path.join(folder, "google_api_key")
    write_key(groq_key, "groq-test-not-real")
    write_key(google_key, "google-test-not-real")

    google_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    cfg = {
        "supervisor_enabled": True,
        "supervisor_url": "https://api.groq.com/openai/v1",
        "supervisor_model": "openai/gpt-oss-20b",
        "supervisor_server_type": "openai",
        "supervisor_api_key_file": groq_key,
        "server_url": google_url,
        "model": "gemini-3.5-flash-lite",
        "server_type": "openai",
        "api_key_file": google_key,
        "supervisor_rate_limit_cooldown_s": 300,
    }
    sup = Supervisor(cfg=cfg, clock=Clock())
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request)
        if request.full_url.startswith("https://api.groq.com/"):
            raise urllib.error.HTTPError(
                request.full_url, 429, "Too Many Requests",
                {"Retry-After": "120"}, None)
        return Reply('{"act": false, "reason": "fallback"}')

    with mock.patch.object(supervisor_module.urllib.request, "urlopen",
                           fake_urlopen):
        out = sup._call_llm("system", "prompt")

    check(out == '{"act": false, "reason": "fallback"}',
          "the fallback reply is returned", out)
    check(len(calls) == 2,
          "one Groq attempt and one Gemini attempt", len(calls))
    check(calls[0].full_url ==
          "https://api.groq.com/openai/v1/chat/completions",
          "the primary endpoint is unchanged", calls[0].full_url)
    check(calls[1].full_url == google_url + "/chat/completions",
          "the fallback endpoint is Gemini's chat path",
          calls[1].full_url)
    check(header(calls[0], "Authorization") == "Bearer groq-test-not-real",
          "the primary uses the supervisor key")
    check(header(calls[1], "Authorization") == "Bearer google-test-not-real",
          "the fallback uses the main key, not the Groq key")
    check(abs(sup._primary_blocked_until - 1120.0) < 0.01,
          "Retry-After sets the primary cooldown",
          sup._primary_blocked_until)

    before = len(calls)
    with mock.patch.object(supervisor_module.urllib.request, "urlopen",
                           fake_urlopen):
        out2 = sup._call_llm("system", "prompt")
    check(out2 == out, "the next request also succeeds through the fallback")
    check(len(calls) == before + 1,
          "the cooling primary is skipped", len(calls) - before)
    check(calls[-1].full_url == google_url + "/chat/completions",
          "the skipped request goes straight to Gemini",
          calls[-1].full_url)
    check(sup._fallback_uses == 2, "fallback uses are counted",
          sup._fallback_uses)

print("Supervisor fallback: no duplicate call when fallback is the primary")

with tempfile.TemporaryDirectory() as folder:
    key = os.path.join(folder, "key")
    write_key(key, "one-test-not-real")
    google_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    same_cfg = {
        "supervisor_enabled": True,
        "supervisor_url": google_url,
        "supervisor_model": "gemini-3.5-flash-lite",
        "supervisor_server_type": "openai",
        "supervisor_api_key_file": key,
        "server_url": google_url,
        "model": "gemini-3.5-flash-lite",
        "server_type": "openai",
        "api_key_file": key,
    }
    same = Supervisor(cfg=same_cfg, clock=Clock())
    seen = []

    def limited(request, timeout=None):
        seen.append(request)
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", {}, None)

    with mock.patch.object(supervisor_module.urllib.request, "urlopen",
                           limited):
        result = same._call_llm("system", "prompt")
    check(result is None, "a failed identical fallback stays silent", result)
    check(len(seen) == 1,
          "the same URL and model are not called twice", len(seen))

if FAILURES:
    print(f"\n{len(FAILURES)} failure(s): {', '.join(FAILURES)}")
    raise SystemExit(1)
print("\nAll supervisor fallback checks passed.")
