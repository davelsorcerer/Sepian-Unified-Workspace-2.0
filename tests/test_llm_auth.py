#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focused checks for hosted-model authentication.

Run:  ./venv/bin/python tests/test_llm_auth.py
No network and no real key: the supervisor's urlopen is replaced with a
tiny local stub, and every credential below is a dummy value.
"""

import json
import os
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from llm_auth import (api_key_for, auth_headers, is_google, is_nvidia,
                      is_openrouter, missing_key_message)
from llm_utils import convert_messages_for_server
from sepian_llm import (_chat_endpoint, _ensure_openai_user_tail,
                        _models_endpoint)
from supervisor import Supervisor

FAILURES = []


def check(ok, label, detail=""):
    print(f"  {'PASS' if ok else 'FAIL'}  {label}"
          + (f" :: {detail}" if detail and not ok else ""))
    if not ok:
        FAILURES.append(label)


OR_URL = "https://openrouter.ai/api"
ENV_NAME = "SEPIAN_TEST_OPENROUTER_KEY"
MISSING = "SEPIAN_TEST_MISSING_KEY"
old_env = os.environ.pop(ENV_NAME, None)
os.environ[ENV_NAME] = "sk-or-test-not-a-real-key"

try:
    print("Auth: key sources")

    check(is_openrouter(OR_URL) is True, "OpenRouter URLs are recognized")
    check(is_openrouter("https://openrouter.ai.evil.example/api") is False,
          "lookalike hosts are not OpenRouter")
    check(api_key_for(OR_URL, {"api_key_env": ENV_NAME}) ==
          "sk-or-test-not-a-real-key", "the environment variable is used")
    headers = auth_headers(OR_URL, {"api_key_env": ENV_NAME})
    check(headers.get("Authorization") ==
          "Bearer sk-or-test-not-a-real-key", "the bearer header is formed")

    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "openrouter_api_key")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("  sk-or-file-test  \n")
        os.chmod(path, 0o600)
        check(api_key_for(OR_URL, {"api_key_env": MISSING,
                                   "api_key_file": path}) ==
              "sk-or-file-test", "the private key file is used")
        check(missing_key_message(OR_URL, {"api_key_env": MISSING,
                                           "api_key_file": path}) == "",
              "a configured file has no missing-key warning")

    check(api_key_for("http://127.0.0.1:11434",
                      {"api_key_env": MISSING,
                       "api_key_file": "/nonexistent"}) == "",
          "non-OpenRouter URLs have no OpenRouter default key")
    check(missing_key_message(OR_URL, {"api_key_env": MISSING,
                                       "api_key_file": "/nonexistent"}) != "",
          "a missing OpenRouter key produces a setup hint")
    check("sk-or-" not in missing_key_message(
              OR_URL, {"api_key_env": MISSING,
                       "api_key_file": "/nonexistent"}),
          "the missing-key hint never contains a key")

    print("Google: OpenAI-compatible main model")
    google_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    check(is_google(google_url) is True, "Google Gemini URLs are recognized")
    check(is_google("https://generativelanguage.googleapis.com.evil.example")
          is False, "Google lookalike hosts are not recognized")
    check(_chat_endpoint(google_url, "openai") ==
          google_url + "/chat/completions",
          "the Gemini chat endpoint has no extra /v1")
    check(_models_endpoint(google_url, "openai") ==
          google_url + "/models",
          "the Gemini models endpoint has no extra /v1")
    converted = convert_messages_for_server([
        {"role": "user", "content": "Earlier turn."},
        {"role": "assistant", "content": "I can do that."},
        {"role": "tool", "name": "FaceMoodPlugin.shrug",
         "tool_name": "FaceMoodPlugin.shrug",
         "content": '{"ok": true, "animation": "shrug"}'},
        {"role": "user", "content": "I haven't heard you"},
    ], "openai", {"enable_context_capping": False})
    check(all(m.get("role") != "tool" for m in converted),
          "hosted requests contain no standalone tool role")
    tool_turns = [m for m in converted
                  if "[tool result: FaceMoodPlugin.shrug]" in m.get("content", "")]
    check(bool(tool_turns) and tool_turns[0].get("role") == "user",
          "tool output is preserved as user context")
    check(bool(tool_turns) and "name" not in tool_turns[0]
          and "tool_name" not in tool_turns[0],
          "tool-only metadata is not sent to the provider")
    tail = _ensure_openai_user_tail([
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
        {"role": "system", "content": "note"},
    ])
    check(tail[-1].get("role") == "user",
          "an OpenAI request is given a final user turn")
    check(tail[-2].get("role") == "system",
          "the trailing system note is preserved")
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "google_api_key")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("google-test-not-a-real-key\n")
        os.chmod(path, 0o600)
        check(api_key_for(google_url, {"api_key_env": MISSING,
                                       "api_key_file": path}) ==
              "google-test-not-a-real-key",
              "the private Google key file is used")
        check(missing_key_message(google_url, {"api_key_env": MISSING,
                                               "api_key_file": path}) == "",
              "a configured Google key has no missing-key warning")
    google_hint = missing_key_message(
        google_url, {"api_key_env": MISSING, "api_key_file": "/nonexistent"})
    check("Google Gemini" in google_hint,
          "a missing Google key produces a setup hint")
    check("google-test" not in google_hint,
          "the Google missing-key hint never contains a key")

    print("NVIDIA: OpenAI-compatible model catalog")
    nvidia_url = "https://integrate.api.nvidia.com/v1"
    check(is_nvidia(nvidia_url) is True, "NVIDIA URLs are recognized")
    check(is_nvidia("https://integrate.api.nvidia.com.evil.example/v1")
          is False, "NVIDIA lookalike hosts are not recognized")
    check(_chat_endpoint(nvidia_url, "openai") ==
          nvidia_url + "/chat/completions",
          "the NVIDIA chat endpoint keeps one /v1")
    check(_models_endpoint(nvidia_url, "openai") ==
          nvidia_url + "/models",
          "the NVIDIA models endpoint keeps one /v1")
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "nvidia_api_key")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("nvapi-test-not-a-real-key\n")
        os.chmod(path, 0o600)
        nvidia_cfg = {"api_key_env": MISSING, "api_key_file": path}
        check(api_key_for(nvidia_url, nvidia_cfg) ==
              "nvapi-test-not-a-real-key",
              "the private NVIDIA key file is used")
        check(missing_key_message(nvidia_url, nvidia_cfg) == "",
              "a configured NVIDIA key has no missing-key warning")
    nvidia_hint = missing_key_message(
        nvidia_url, {"api_key_env": MISSING, "api_key_file": "/nonexistent"})
    check("NVIDIA API key" in nvidia_hint,
          "a missing NVIDIA key produces a setup hint")
    check("nvapi-test" not in nvidia_hint,
          "the NVIDIA missing-key hint never contains a key")

    print("Supervisor: authenticated OpenAI-compatible call")
    seen = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps({
                "choices": [{"message": {"content":
                    '{"act": false, "reason": "test"}'}}]
            }).encode("utf-8")

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        return Reply()

    cfg = {
        "supervisor_enabled": True,
        "supervisor_url": OR_URL,
        "supervisor_model": "nvidia/nemotron-3.5-lightning:free",
        "supervisor_server_type": "openai",
        "api_key_env": ENV_NAME,
        "api_key_file": "/nonexistent",
    }
    sup = Supervisor(cfg=cfg)
    with mock.patch.object(__import__("supervisor").urllib.request,
                           "urlopen", fake_urlopen):
        out = sup._call_llm("system", "prompt")
    check(out == '{"act": false, "reason": "test"}',
          "the supervisor parses an OpenAI-style reply", out)
    check(bool(seen), "the supervisor made one request")
    if seen:
        request = seen[0]
        check(request.full_url ==
              "https://openrouter.ai/api/v1/chat/completions",
              "the OpenRouter endpoint is assembled once", request.full_url)
        sent = {key.lower(): value for key, value in request.headers.items()}
        check(sent.get("authorization") ==
              "Bearer sk-or-test-not-a-real-key",
              "the supervisor sends the bearer token")
        check(sent.get("user-agent") == "Sepian/1.0",
              "the supervisor sends a User-Agent")

    print("Supervisor: independent provider key")
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "supervisor_api_key")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("groq-supervisor-test\n")
        os.chmod(path, 0o600)
        groq_seen = []

        def fake_groq(req, timeout=None):
            groq_seen.append(req)
            return Reply()

        groq_cfg = {
            "supervisor_enabled": True,
            "supervisor_url": "https://api.groq.com/openai/v1",
            "supervisor_model": "openai/gpt-oss-20b",
            "supervisor_server_type": "openai",
            "api_key_env": ENV_NAME,
            "supervisor_api_key_file": path,
        }
        groq_sup = Supervisor(cfg=groq_cfg)
        with mock.patch.object(__import__("supervisor").urllib.request,
                               "urlopen", fake_groq):
            groq_out = groq_sup._call_llm("system", "prompt")
        check(groq_out == '{"act": false, "reason": "test"}',
              "the Groq supervisor parses an OpenAI-style reply", groq_out)
        check(bool(groq_seen), "the Groq supervisor made one request")
        if groq_seen:
            request = groq_seen[0]
            check(request.full_url ==
                  "https://api.groq.com/openai/v1/chat/completions",
                  "the Groq endpoint is assembled once", request.full_url)
            sent = {key.lower(): value
                    for key, value in request.headers.items()}
            check(sent.get("authorization") ==
                  "Bearer groq-supervisor-test",
                  "the supervisor key is used instead of the OpenRouter key")
finally:
    os.environ.pop(ENV_NAME, None)
    if old_env is not None:
        os.environ[ENV_NAME] = old_env

if FAILURES:
    print(f"\n{len(FAILURES)} failure(s): {', '.join(FAILURES)}")
    raise SystemExit(1)
print("\nAll llm auth checks passed.")
